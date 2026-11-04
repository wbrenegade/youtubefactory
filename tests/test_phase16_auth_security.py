"""Phase 16: authentication, sessions/CSRF, invite/approval signup, password reset, staged deletion, admin, SSRF, redaction,
security headers/limits, rate limits, cloud scheduler, migration dry-run, and LOCAL mode isolation."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.config import SaasSettings, load_settings
from saas.models import AuditEvent, AutomationSlot, Channel, EmailOutbox, GenerationJob, Topic, User, Workspace, YouTubeCredential
from saas.security import UnsafeURL, redact, validate_outbound_url

REPO = Path(__file__).resolve().parents[1]


class AuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv(signup_mode="invite_only")

    def tearDown(self) -> None:
        self.env.close()

    def invite(self) -> str:
        from saas.auth import create_invite

        with self.env.platform.db.session() as s:
            return create_invite(self.env.platform, created_by=None, s=s) if False else create_invite(s, self.env.platform, created_by=None)

    def test_invite_only_is_the_default(self) -> None:
        self.assertEqual(load_settings({"APP_MODE": "test"}).signup_mode, "invite_only")
        c = self.env.client()
        r = c.post("/api/auth/signup", json={"email": "x@example.com", "password": "long-enough-pass", "workspaceName": "X"})
        self.assertEqual(r.status_code, 403)
        code = self.invite()
        self.env.signup("x@example.com", invite=code)
        c2 = self.env.client()
        self.assertEqual(c2.post("/api/auth/signup", json={"email": "y@example.com", "password": "long-enough-pass", "inviteCode": code}).status_code, 403)  # single use

    def test_cookies_csrf_logout_and_expiry(self) -> None:
        c = self.env.signup("c@example.com", invite=self.invite())
        set_cookie = " ".join(v for k, v in c.cookies.jar._cookies.items()) if False else ""
        raw = self.env.client().post("/api/auth/login", json={"email": "c@example.com", "password": "correct-horse-battery"})
        headers = raw.headers.get_list("set-cookie")
        sess = next(h for h in headers if h.startswith("ytf_session="))
        self.assertIn("HttpOnly", sess)
        self.assertIn("Secure", sess)
        self.assertIn("samesite=lax", sess.lower())
        no_csrf = self.env.client()
        no_csrf.cookies.update(c.cookies)
        self.assertEqual(no_csrf.post("/api/topics", json={"title": "A topic without CSRF header"}).status_code, 403)
        self.assertEqual(c.post("/api/topics", json={"title": "A topic with the CSRF header"}).status_code, 201)
        stolen = dict(c.cookies)
        self.assertEqual(c.post("/api/auth/logout").status_code, 200)
        replay = self.env.client()
        replay.cookies.update(stolen)
        self.assertEqual(replay.get("/api/auth/me").status_code, 401)   # revoked server-side
        c3 = self.env.client()
        c3.post("/api/auth/login", json={"email": "c@example.com", "password": "correct-horse-battery"})
        self.env.clock.advance(hours=self.env.settings.session_idle_hours + 1)
        self.assertEqual(c3.get("/api/auth/me").status_code, 401)        # idle expiry

    def test_login_errors_lockout_and_rate_limit(self) -> None:
        self.env.signup("d@example.com", invite=self.invite())
        c = self.env.client()
        unknown = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"})
        wrong = c.post("/api/auth/login", json={"email": "d@example.com", "password": "wrong-password-1"})
        self.assertEqual((unknown.status_code, unknown.json()), (wrong.status_code, wrong.json()))   # no account enumeration
        for _ in range(4):
            c.post("/api/auth/login", json={"email": "d@example.com", "password": "wrong-password-1"})
        locked = c.post("/api/auth/login", json={"email": "d@example.com", "password": "correct-horse-battery"})
        self.assertEqual(locked.status_code, 429)
        for _ in range(12):
            r = c.post("/api/auth/login", json={"email": "e@example.com", "password": "x" * 12})
        self.assertEqual(r.status_code, 429)   # per-IP/email rate limit

    def test_password_reset_and_email_verification(self) -> None:
        c = self.env.signup("r@example.com", invite=self.invite())
        anon = self.env.client()
        self.assertEqual(anon.post("/api/auth/password-reset/request", json={"email": "ghost@example.com"}).json(), {"ok": True})
        self.assertEqual(anon.post("/api/auth/password-reset/request", json={"email": "r@example.com"}).json(), {"ok": True})
        with self.env.platform.db.session() as s:
            mails = s.scalars(select(EmailOutbox).order_by(EmailOutbox.id)).all()
            self.assertEqual([m.to_address for m in mails], ["r@example.com", "r@example.com"])   # verify + reset; nothing for ghost
            reset_token = re.search(r"token=([A-Za-z0-9_-]+)", mails[-1].body).group(1)
            verify_token = re.search(r"token=([A-Za-z0-9_-]+)", mails[0].body).group(1)
        self.assertEqual(anon.post("/api/auth/verify-email", json={"token": verify_token}).status_code, 200)
        self.assertTrue(c.get("/api/auth/me").json()["emailVerified"])
        self.assertEqual(anon.post("/api/auth/password-reset/confirm", json={"token": reset_token, "password": "brand-new-password-9"}).status_code, 200)
        self.assertEqual(c.get("/api/auth/me").status_code, 401)   # all sessions revoked by reset
        self.assertEqual(anon.post("/api/auth/password-reset/confirm", json={"token": reset_token, "password": "another-password-9"}).status_code, 400)
        self.assertEqual(anon.post("/api/auth/login", json={"email": "r@example.com", "password": "brand-new-password-9"}).status_code, 200)

    def test_approval_mode(self) -> None:
        with self.env.platform.db.session() as s:
            self.env.platform.set_setting(s, "signup_mode", "approval", None)
        c = self.env.client()
        r = c.post("/api/auth/signup", json={"email": "p@example.com", "password": "long-enough-pass", "workspaceName": "P"})
        self.assertEqual(r.json()["status"], "pending_approval")
        self.assertEqual(c.post("/api/auth/login", json={"email": "p@example.com", "password": "long-enough-pass"}).status_code, 403)
        with self.env.platform.db.session() as s:
            self.env.platform.set_setting(s, "signup_mode", "open", None)
        admin = self.env.admin("boss@example.com")
        with self.env.platform.db.session() as s:
            uid = s.scalar(select(User.id).where(User.email == "p@example.com"))
        self.assertEqual(admin.post(f"/api/admin/users/{uid}/approve").json()["status"], "active")
        self.assertEqual(c.post("/api/auth/login", json={"email": "p@example.com", "password": "long-enough-pass"}).status_code, 200)


class DeletionAdminTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("del@example.com", workspace="Del")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")

    def tearDown(self) -> None:
        self.env.close()

    def test_staged_workspace_deletion(self) -> None:
        from saas.account import purge_due_workspaces
        from saas.jobs import Worker

        ch = self.env.add_channel(self.ws)
        t = self.c.post("/api/topics", json={"title": "A topic that will be deleted later"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": t, "channelId": ch, "requestId": "del-req-0001"})
        Worker(self.env.platform, "w").run_once()
        self.env.clock.advance(minutes=20)
        self.assertEqual(self.c.post("/api/workspace/delete").status_code, 401)   # recent password confirmation required
        self.assertEqual(self.c.post("/api/auth/reauth", json={"password": "correct-horse-battery"}).status_code, 200)
        r = self.c.post("/api/workspace/delete").json()
        self.assertEqual(r["status"], "deletion_pending")
        self.assertEqual(self.c.post("/api/workspace/delete/cancel").json()["status"], "active")   # recoverable
        self.c.post("/api/workspace/delete")
        self.assertEqual(purge_due_workspaces(self.env.platform), [])                   # still in the grace period
        self.env.clock.advance(days=self.env.settings.deletion_grace_days + 1)
        self.assertEqual(purge_due_workspaces(self.env.platform), [self.ws])
        with self.env.platform.db.session() as s:
            self.assertEqual(s.get(Workspace, self.ws).status, "deleted")
            for model in (Topic, Channel, YouTubeCredential, GenerationJob):
                self.assertIsNone(s.scalar(select(model.id).where(model.workspace_id == self.ws)), model.__name__)
        self.assertFalse((Path(self.env.settings.storage_local_root) / "ws" / self.ws).exists())
        self.assertEqual(self.env.google.uploads, [])        # nothing on YouTube was touched

    def test_admin_actions_are_audited_and_redacted(self) -> None:
        admin = self.env.admin("ops@example.com")
        for path in ("/api/admin/overview", "/api/admin/users", "/api/admin/workspaces", "/api/admin/jobs", "/api/admin/reports"):
            r = admin.get(path)
            self.assertEqual(r.status_code, 200, path)
            for bad in ("password_hash", "scrypt$", "encrypted_refresh_token", "whsec_", "token_hash"):
                self.assertNotIn(bad, r.text, path)
        rep = admin.get("/api/admin/reports").json()
        self.assertIn("UNKNOWN", rep["subscriptionRevenue"])
        self.assertEqual(admin.post("/api/admin/maintenance", json={"enabled": True, "message": "Upgrading"}).json()["enabled"], True)
        self.assertEqual(self.c.post("/api/admin/maintenance", json={"enabled": False}).status_code, 404)
        with self.env.platform.db.session() as s:
            actions = {a.action for a in s.scalars(select(AuditEvent))}
        self.assertTrue({"admin.view_overview", "admin.view_users", "admin.maintenance"} <= actions)


class SecurityTests(unittest.TestCase):
    def test_ssrf_validator(self) -> None:
        public = lambda h: ["93.184.216.34"]   # noqa: E731
        self.assertEqual(validate_outbound_url("https://example.com/a", resolver=public), "https://example.com/a")
        for url, resolver in [("file:///etc/passwd", public), ("http://127.0.0.1/", public), ("http://localhost:8765/", public),
                              ("http://169.254.169.254/latest/meta-data/", public), ("http://10.0.0.5/", public), ("http://[::1]/", public),
                              ("http://metadata.google.internal/", public), ("https://user:pw@example.com/", public), ("http://example.com:8765/", public),
                              ("https://rebind.example/", lambda h: ["192.168.1.10"]), ("gopher://example.com/", public), ("http://[::ffff:127.0.0.1]/", public)]:
            with self.assertRaises(UnsafeURL, msg=url):
                validate_outbound_url(url, resolver=resolver)

    def test_factory_fetches_are_guarded_only_in_saas_mode(self) -> None:
        from scripts.youtube_factory.phase3 import net

        with patch.dict(os.environ, {"YTF_OUTBOUND_GUARD": "1"}), patch("urllib.request.urlopen") as op, patch("urllib.request.OpenerDirector.open") as op2:
            for url in ("http://127.0.0.1:8765/api/health", "file:///C:/Windows/win.ini", "http://169.254.169.254/"):
                with self.assertRaises(net.FetchError):
                    net.http_request(url, retries=0)
            op.assert_not_called()
            op2.assert_not_called()

    def test_proxied_fetches_leave_name_resolution_to_the_egress_proxy(self) -> None:
        """Production workers have no public DNS: names go to the egress proxy, which resolves and checks them itself."""
        from scripts.youtube_factory.phase3 import net

        def no_dns(*a, **k):
            raise OSError("no DNS inside the internal network")

        proxy = {"YTF_OUTBOUND_GUARD": "1", "HTTPS_PROXY": "http://egress-proxy:3128", "HTTP_PROXY": "http://egress-proxy:3128",
                 "NO_PROXY": "db,s3,localhost,127.0.0.1"}
        with patch.dict(os.environ, proxy), patch("socket.getaddrinfo", no_dns):
            net._check_outbound("https://api.openai.com/v1/responses")
            for url in ("http://169.254.169.254/", "https://user:pw@example.com/", "http://metadata.google.internal/", "file:///etc/passwd",
                        "https://example.com:8765/", "http://s3:8333/bucket"):
                with self.assertRaises(net.FetchError, msg=url):
                    net._check_outbound(url)
        with patch.dict(os.environ, {"YTF_OUTBOUND_GUARD": "1", "HTTPS_PROXY": "", "HTTP_PROXY": "", "https_proxy": "", "http_proxy": ""}), \
                patch("socket.getaddrinfo", no_dns), self.assertRaises(net.FetchError):
            net._check_outbound("https://api.openai.com/v1/responses")      # without a proxy the name must resolve to a public address
        with patch.dict(os.environ, {"YTF_OUTBOUND_GUARD": ""}), patch("urllib.request.urlopen", side_effect=OSError("offline test")):
            with self.assertRaises(net.FetchError) as ctx:   # local desktop mode: no guard (unchanged behavior)
                net.http_request("http://127.0.0.1:1/", retries=0)
            self.assertNotIn("blocked", str(ctx.exception))

    def test_a_response_cut_off_mid_read_is_a_failed_fetch(self) -> None:
        """Production: a 6 MB PDF cut off mid-download raised IncompleteRead and stopped a video at research instead of skipping one source."""
        import http.client

        from scripts.youtube_factory.phase3 import net

        with patch.dict(os.environ, {"YTF_OUTBOUND_GUARD": ""}), \
                patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"x" * 53248, 6158398)) as op, patch("time.sleep"):
            with self.assertRaises(net.FetchError):
                net.http_request("https://example.com/big.pdf", retries=1)
            self.assertEqual(op.call_count, 2)   # retried once, like any other dropped connection

    def test_redaction(self) -> None:
        out = json.dumps(redact({"access_token": "ya29.abcdefghijk", "note": "key sk_live_abcdefghijklmnop and whsec_abcdefghijklmn", "nested": [{"refresh_token": "1//abcdefghij"}]}))   # secret-scan: allow (fake test value)
        for secret in ("ya29.abcdefghijk", "sk_live_abcdefghijklmnop", "whsec_abcdefghijklmn", "1//abcdefghij"):   # secret-scan: allow (fake test value)
            self.assertNotIn(secret, out)

    def test_headers_limits_cors(self) -> None:
        env = SaasEnv()
        try:
            c = env.client()
            r = c.get("/health")
            for h in ("X-Content-Type-Options", "X-Frame-Options", "Content-Security-Policy", "Referrer-Policy", "x-request-id"):
                self.assertIn(h, r.headers)
            self.assertEqual(c.get("/health").json(), {"ok": True})   # liveness reveals nothing else
            self.assertEqual(c.post("/api/auth/login", content=b"x" * (env.settings.max_request_bytes + 10),
                                    headers={"content-type": "application/json"}).status_code, 413)
            evil = c.options("/api/topics", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
            self.assertNotEqual(evil.headers.get("access-control-allow-origin"), "https://evil.example")
            good = c.options("/api/topics", headers={"Origin": "https://app.test", "Access-Control-Request-Method": "POST"})
            self.assertEqual(good.headers.get("access-control-allow-origin"), "https://app.test")
            self.assertEqual(c.get("/api/topics").status_code, 401)
            ready = c.get("/ready").json()
            self.assertNotIn("postgres", json.dumps(ready).lower())
        finally:
            env.close()

    def test_cross_origin_mutations_and_chunked_uploads(self) -> None:
        env = SaasEnv()
        try:
            c = env.signup("o@example.com")
            r = c.post("/api/topics", json={"title": "Cross-origin topic attempt"}, headers={"Origin": "https://evil.example"})
            self.assertEqual(r.status_code, 403)
            anon = env.client()
            r = anon.post("/api/auth/login", json={"email": "o@example.com", "password": "correct-horse-battery"}, headers={"Origin": "https://evil.example"})
            self.assertEqual(r.status_code, 403)   # login CSRF from a foreign site
            self.assertEqual(c.post("/api/topics", json={"title": "Same-origin topic is fine"}, headers={"Origin": "https://app.test"}).status_code, 201)

            def chunks():
                yield b"\x89PNG\r\n\x1a\n"
                for _ in range(40):
                    yield b"\x00" * (1024 * 1024)   # no Content-Length header: streamed, must still be capped

            self.assertEqual(c.post("/api/uploads?kind=image", content=chunks()).status_code, 413)
        finally:
            env.close()

    def test_lease_keeper_extends_only_its_own_attempt(self) -> None:
        from saas.jobs import Worker, lease_keeper

        env = SaasEnv()
        try:
            c = env.signup("l@example.com")
            t = c.post("/api/topics", json={"title": "Lease keeper topic about storms"}).json()["id"]
            job = c.post("/api/generate", json={"topicId": t, "requestId": "lease-req-001"}).json()
            job_id, attempt = Worker(env.platform, "w1").queue.claim("w1")
            env.clock.advance(minutes=10)                        # the original lease is long past
            import time as _t

            with lease_keeper(env.platform, job_id, attempt, "w1", interval=0.05):
                _t.sleep(0.3)
            with env.platform.db.session() as s:
                row = s.get(GenerationJob, job_id)
                exp = row.lease_expires_at if row.lease_expires_at.tzinfo else row.lease_expires_at.replace(tzinfo=env.clock().tzinfo)
                self.assertGreater(exp, env.clock())              # extended: recovery will not steal a live job
            with lease_keeper(env.platform, job_id, "someone-else", "w9", interval=0.05):
                _t.sleep(0.2)
            self.assertEqual(Worker(env.platform, "w2").recover_stale(), [])
        finally:
            env.close()

    def test_saas_mode_fails_closed_on_bad_configuration(self) -> None:
        s = SaasSettings(mode="saas", database_url="sqlite:///x.db", stripe_secret_key="sk_live_" + "a" * 20)
        problems = " ".join(s.validate())
        for expected in ("PostgreSQL", "TOKEN_ENCRYPTION_KEY", "URL_SIGNING_SECRET", "LIVE Stripe key", "CORS_ORIGINS"):
            self.assertIn(expected, problems)
        from saas.bootstrap import build_platform

        with self.assertRaises(RuntimeError):
            build_platform(SaasSettings(mode="local"))
        with self.assertRaises(RuntimeError):
            build_platform(s)

    def test_no_shell_execution_anywhere(self) -> None:
        offenders = []
        for base in ("saas", "scripts", "ui/backend"):
            for f in (REPO / base).rglob("*.py"):
                text = f.read_text(encoding="utf-8", errors="replace")
                if re.search(r"shell\s*=\s*True|os\.system\(|os\.popen\(", text):
                    offenders.append(str(f.relative_to(REPO)))
        self.assertEqual(offenders, [])

    def test_local_mode_is_untouched(self) -> None:
        code = "import sys, ui.backend.app as a; print(any(m.startswith('saas.web') or m == 'sqlalchemy' for m in sys.modules))"
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.stdout.strip(), "False", out.stderr[-500:])
        self.assertEqual(load_settings({}).mode, "local")


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("auto@example.com", workspace="Auto")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws)
        self.c.post("/api/topics", json={"title": "Why do leaves change color in autumn?"})
        # clock: Monday 15:00 UTC; publish Tuesdays 09:00 UTC with a 24 h lead -> production time (Mon 09:00) has arrived
        self.p = self.c.post("/api/automation", json={"channelId": self.ch, "name": "Tuesdays", "weekdays": ["TUE"], "publishTime": "09:00", "timezone": "UTC"}).json()

    def tearDown(self) -> None:
        self.env.close()

    def test_disabled_profiles_never_run_and_enabled_runs_once(self) -> None:
        from saas.scheduler import tick

        self.assertEqual(tick(self.env.platform)["created"], 0)   # automation defaults OFF
        self.c.post(f"/api/automation/{self.p['id']}/enabled", json={"enabled": True})
        self.assertEqual(tick(self.env.platform)["created"], 1)
        self.assertEqual(tick(self.env.platform)["created"], 0)   # idempotent per slot
        with self.env.platform.db.session() as s:
            job = s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == self.ws))
            self.assertEqual((job.source, job.automation_profile_id, job.channel_id), ("automation", self.p["id"], self.ch))

    def test_rechecks_subscription_channel_and_topics(self) -> None:
        from saas.scheduler import tick

        self.c.post(f"/api/automation/{self.p['id']}/enabled", json={"enabled": True})
        self.env.set_plan(self.ws, "creator", status="unpaid")
        res = tick(self.env.platform)
        self.assertEqual((res["created"], res["skipped"]), (0, 1))
        with self.env.platform.db.session() as s:
            slot = s.scalar(select(AutomationSlot))
            self.assertEqual(slot.status, "skipped")
        self.assertTrue(any(n["kind"] == "automation_stopped" for n in self.c.get("/api/notifications").json()))

    def test_plan_without_automation(self) -> None:
        from saas.scheduler import tick

        self.c.post(f"/api/automation/{self.p['id']}/enabled", json={"enabled": True})
        self.env.set_plan(self.ws, "starter")   # downgraded after the profile was created
        self.assertEqual(tick(self.env.platform)["created"], 0)


class ToolTests(unittest.TestCase):
    def test_migration_dry_run_writes_nothing_and_has_no_secrets(self) -> None:
        from saas.tools.migrate_local import build_report, main

        before = {p: p.stat().st_mtime for p in (REPO / "projects").rglob("*") if p.is_file()} if (REPO / "projects").exists() else {}
        report = build_report(REPO, "00000000-0000-0000-0000-000000000000")
        text = json.dumps(report)
        self.assertEqual(report["mode"], "DRY RUN (no writes)")
        for bad in ("refresh_token", "client_secret", "ya29.", "youtube_token.json"):
            self.assertNotIn(bad, text)
        self.assertTrue(all("NOT MIGRATED" in c["credential"] for c in report["channels"]))
        self.assertEqual(main(["--target-workspace", "x", "--apply"]), 3)
        after = {p: p.stat().st_mtime for p in (REPO / "projects").rglob("*") if p.is_file()} if (REPO / "projects").exists() else {}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
