"""Phase 17: email provider abstraction (OUTBOX / SANDBOX / LIVE_PROVIDER), delivery tracking, verification + reset tokens,
notification preferences and every product email. A fake provider captures messages: nobody is ever emailed by these tests."""

from __future__ import annotations

import json
import re
import unittest
from unittest import mock

import httpx
from sqlalchemy import select

from tests.saas_helpers import WEBHOOK_SECRET, SaasEnv
from saas import email as EM
from saas.billing import sign_test_payload
from saas.config import SaasSettings
from saas.models import AuthSession, EmailOutbox, User


class FakeProvider:
    def __init__(self, fail: int = 0):
        self.sent: list[dict] = []
        self.fail = fail

    def send(self, *, sender: str, to: str, subject: str, body: str) -> str:
        if self.fail:
            self.fail -= 1
            raise EM.SendError("provider unavailable")
        self.sent.append({"from": sender, "to": to, "subject": subject, "body": body})
        return f"<msg-{len(self.sent)}@test>"


def rows(env: SaasEnv) -> list[EmailOutbox]:
    with env.platform.db.session() as s:
        return list(s.scalars(select(EmailOutbox).order_by(EmailOutbox.id)))


def token_from(body: str) -> str:
    return re.search(r"token=([A-Za-z0-9_-]+)", body).group(1)


class ModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.provider = FakeProvider()
        self.env.platform.email_provider = self.provider

    def tearDown(self) -> None:
        self.env.close()

    def test_outbox_mode_stores_and_never_sends(self) -> None:
        self.env.signup("a@example.com")
        self.assertEqual([(r.template, r.status) for r in rows(self.env)], [("verify_email", "stored")])
        self.assertEqual(EM.dispatch_pending(self.env.platform)["sent"], 0)
        self.assertEqual(self.provider.sent, [])

    def test_sandbox_delivers_only_to_the_allowlist_and_scrubs_links(self) -> None:
        self.env.settings.email_mode, self.env.settings.email_sandbox_allowlist = "sandbox", ["@example.com"]
        self.env.signup("a@example.com")
        self.env.signup("stranger@elsewhere.org")
        self.assertEqual([m["to"] for m in self.provider.sent], ["a@example.com"])     # delivered right after the request committed
        self.assertIn("token=", self.provider.sent[0]["body"])
        by_to = {r.to_address: r for r in rows(self.env)}
        self.assertEqual((by_to["a@example.com"].status, by_to["a@example.com"].attempts), ("sent", 1))
        self.assertTrue(by_to["a@example.com"].message_id)
        self.assertIn("[removed-after-delivery]", by_to["a@example.com"].body)          # no live token left in the database
        self.assertEqual(by_to["stranger@elsewhere.org"].status, "suppressed")

    def test_provider_failure_is_retried_then_recorded(self) -> None:
        self.env.settings.email_mode, self.env.settings.email_sandbox_allowlist = "sandbox", ["a@example.com"]
        self.provider.fail = 5
        self.env.signup("a@example.com")
        EM.dispatch_pending(self.env.platform)
        EM.dispatch_pending(self.env.platform)
        r = rows(self.env)[0]
        self.assertEqual((r.status, r.attempts, r.error), ("failed", 3, "provider unavailable"))
        self.env.settings.email_mode = "outbox"     # the admin below verifies through the (never sent) outbox
        admin = self.env.admin()
        self.assertGreaterEqual(admin.get("/api/admin/observability").json()["email"]["failures"], 1)
        self.assertGreaterEqual(admin.get("/api/admin/health").json()["email"]["failures"], 1)

    def test_rolled_back_request_sends_nothing(self) -> None:
        self.env.settings.email_mode, self.env.settings.email_sandbox_allowlist = "sandbox", ["@example.com"]
        with self.assertRaises(RuntimeError):
            with self.env.platform.db.session() as s:
                EM.queue(s, self.env.platform, "a@example.com", "billing_failed", link="https://app.test/x")
                raise RuntimeError("request failed after queuing")
        EM.dispatch_pending(self.env.platform)
        self.assertEqual((rows(self.env), self.provider.sent), ([], []))

    def test_configuration_rules(self) -> None:
        base = dict(mode="saas", environment="staging", database_url="postgresql://x", token_encryption_keys=[__import__("saas.crypto").crypto.CredentialCipher.generate_key()],
                    session_secret="S" + "q8Zr4LmW2xNv7Pt9" * 3, cors_origins=["https://staging.test"], public_base_url="https://staging.test",
                    platform_max_total_spend_usd=5.0)
        probs = SaasSettings(**base, email_mode="sandbox", email_smtp_host="mailpit").validate()
        self.assertIn("EMAIL_SANDBOX_ALLOWLIST is required in SANDBOX email mode", probs)
        probs = SaasSettings(**base, email_mode="live_provider", email_provider="postmark").validate()
        self.assertTrue(any("EMAIL_PROVIDER_KEY" in p for p in probs))
        self.assertTrue(any("LIVE_PROVIDER outside production" in p for p in probs))


class TokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("t@example.com", password="correct-horse-battery")   # secret-scan: allow (fake test value)

    def tearDown(self) -> None:
        self.env.close()

    def latest(self, template: str) -> str:
        return token_from([r for r in rows(self.env) if r.template == template][-1].body)

    def test_verification_link_is_single_use_and_expires(self) -> None:
        tok = self.latest("verify_email")
        self.assertEqual(self.c.post("/api/auth/verify-email", json={"token": tok}).status_code, 200)
        self.assertEqual(self.c.post("/api/auth/verify-email", json={"token": tok}).status_code, 400)
        other = self.env.signup("late@example.com")
        self.env.clock.advance(hours=25)
        self.assertEqual(other.post("/api/auth/verify-email", json={"token": self.latest("verify_email")}).status_code, 400)

    def test_resend_invalidates_the_previous_link(self) -> None:
        first = self.latest("verify_email")
        self.assertEqual(self.c.post("/api/auth/verify-email/resend").status_code, 200)
        second = self.latest("verify_email")
        self.assertNotEqual(first, second)
        self.assertEqual(self.c.post("/api/auth/verify-email", json={"token": first}).status_code, 400)
        self.assertEqual(self.c.post("/api/auth/verify-email", json={"token": second}).status_code, 200)

    def test_password_reset_is_single_use_short_lived_and_revokes_sessions(self) -> None:
        anon = self.env.client()
        self.assertEqual(anon.post("/api/auth/password-reset/request", json={"email": "nobody@example.com"}).json(), {"ok": True})
        self.assertEqual([r.template for r in rows(self.env)].count("reset_password"), 0)      # no email for unknown accounts
        anon.post("/api/auth/password-reset/request", json={"email": "t@example.com"})
        tok = self.latest("reset_password")
        self.assertEqual(anon.post("/api/auth/password-reset/confirm", json={"token": tok, "password": "a-brand-new-passphrase"}).status_code, 200)
        self.assertEqual(anon.post("/api/auth/password-reset/confirm", json={"token": tok, "password": "another-new-passphrase"}).status_code, 400)
        self.assertEqual(self.c.get("/api/auth/me").status_code, 401)                       # every session was revoked
        anon.post("/api/auth/password-reset/request", json={"email": "t@example.com"})
        self.env.clock.advance(minutes=61)          # past the 30-minute lifetime (and into a new rate-limit window)
        self.assertEqual(anon.post("/api/auth/password-reset/confirm", json={"token": self.latest("reset_password"), "password": "too-late-passphrase"}).status_code, 400)


class ProductEmailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("owner@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro", stripe_customer_id="cus_test_owner")
        self.ch = self.env.add_channel(self.ws, "UCmailXXXXXXXXXXXXXXXXXX")

    def tearDown(self) -> None:
        self.env.close()

    def templates(self) -> list[str]:
        return [r.template for r in rows(self.env)]

    def test_video_ready_and_needs_attention(self) -> None:
        vid = self.env.ready_video(self.c, self.ch)
        self.assertIn("video_ready", self.templates())
        self.env.google.upload_error = TimeoutError("lost")
        self.c.post(f"/api/videos/{vid}/publish", json={"title": "T", "requestId": "mail-pub-01"})
        from saas.jobs import Worker

        Worker(self.env.platform, "w").run_once()
        self.assertIn("needs_attention", self.templates())

    def test_billing_problem(self) -> None:
        event = {"id": "evt_fail_1", "type": "invoice.payment_failed", "created": 1793000000, "livemode": False,
                 "data": {"object": {"customer": "cus_test_owner"}}}
        payload = json.dumps(event).encode()
        r = self.env.client().post("/api/stripe/webhook", content=payload,
                                   headers={"stripe-signature": sign_test_payload(payload, WEBHOOK_SECRET)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("billing_failed", self.templates())

    def test_youtube_disconnected(self) -> None:
        self.env.google.revoked.add("refresh-UCmailXXXXXXXXXXXXXXXXXX")
        self.assertEqual(self.c.post(f"/api/analytics/{self.ch}/sync").status_code, 409)
        self.assertIn("youtube_disconnected", self.templates())

    def test_automation_stopped(self) -> None:
        from saas import scheduler

        p = self.c.post("/api/automation", json={"channelId": self.ch, "name": "Tuesdays", "weekdays": ["TUE"], "publishTime": "09:00", "timezone": "UTC"}).json()
        self.assertEqual(self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True}).status_code, 200)
        scheduler.tick(self.env.platform)          # no topics in the queue -> the slot is skipped and the owner is told
        self.assertIn("automation_failed", self.templates())

    def test_preferences_silence_product_email_but_never_security_email(self) -> None:
        r = self.c.patch("/api/account/notifications", json={"email": {"video_ready": False, "not_a_pref": True}})
        self.assertEqual(r.json()["email"]["video_ready"], False)
        self.assertNotIn("not_a_pref", r.json()["email"])
        self.env.ready_video(self.c, self.ch)
        self.assertNotIn("video_ready", self.templates())
        self.c.get("/api/notifications")
        self.env.client().post("/api/auth/password-reset/request", json={"email": "owner@example.com"})
        self.assertIn("reset_password", self.templates())


class ProviderTests(unittest.TestCase):
    def test_resend_http_provider(self) -> None:
        seen = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={"id": "re_123"})

        st = SaasSettings(email_provider="resend", email_provider_key="re_test_key")
        self.assertEqual(EM.ResendProvider(st, transport=httpx.MockTransport(h)).send(sender="A <a@x.test>", to="b@x.test", subject="S", body="B"), "re_123")
        self.assertEqual(seen[0].headers["Authorization"], "Bearer re_test_key")
        self.assertEqual(json.loads(seen[0].content)["to"], ["b@x.test"])
        with self.assertRaises(EM.SendError):
            EM.ResendProvider(st, transport=httpx.MockTransport(lambda r: httpx.Response(422))).send(sender="a@x.test", to="b@x.test", subject="S", body="B")

    def test_smtp_presets(self) -> None:
        calls = []

        class FakeSMTP:
            def __init__(self, host, port, timeout):
                calls.append(("connect", host, port))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def starttls(self):
                calls.append(("starttls",))

            def login(self, user, password):
                calls.append(("login", user, bool(password)))

            def send_message(self, msg):
                calls.append(("send", msg["To"], msg["Subject"]))

        with mock.patch("smtplib.SMTP", FakeSMTP):
            EM.SmtpProvider(SaasSettings(email_provider="sendgrid", email_provider_key="SG.key")).send(sender="a@x.test", to="b@x.test", subject="S", body="B")
            EM.SmtpProvider(SaasSettings(email_provider="smtp", email_smtp_host="mailpit", email_smtp_port=1025, email_smtp_starttls=False)).send(
                sender="a@x.test", to="c@x.test", subject="S2", body="B")
        self.assertEqual(calls[:4], [("connect", "smtp.sendgrid.net", 587), ("starttls",), ("login", "apikey", True), ("send", "b@x.test", "S")])
        self.assertEqual(calls[4:], [("connect", "mailpit", 1025), ("send", "c@x.test", "S2")])   # Mailpit: no TLS, no login


if __name__ == "__main__":
    unittest.main()
