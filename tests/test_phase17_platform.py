"""Phase 17: production config refusal, health endpoints, storage contract, data export + deletion, support, enforcement, beta
controls, cost guards, observability, scheduler parity (discovery + ready buffer), analytics parity + derived-analytics flag,
duplicate-subscription guard and the staging MOCK YOUTUBE."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import func, select, text

from tests.saas_helpers import SaasEnv
from saas.config import SaasSettings, weak_fernet_key, weak_secret
from saas.crypto import CredentialCipher
from saas.jobs import FakeEngine, Worker
from saas.models import (TENANT_TABLES, AutomationSlot, Channel, GenerationJob, Topic, UsageLedger, User, Workspace)
from saas.storage import LocalStorageBackend, S3CompatibleStorageBackend, make_key

GOOD_KEY = CredentialCipher.generate_key()
GOOD_SECRET = "pZ7wq2Lr9Xv4Tn8Ks3Jm6Hb1Gd5Fc0Ae" * 2   # secret-scan: allow (deliberately fake test value)


def hosted(**kw) -> SaasSettings:
    base = dict(mode="saas", environment="production", database_url="postgresql://db/ytf", token_encryption_keys=[GOOD_KEY], session_secret=GOOD_SECRET,
                cors_origins=["https://app.example.com"], public_base_url="https://app.example.com", storage_backend="s3", s3_bucket="b",
                s3_access_key="k", s3_secret_key="s", youtube_mode="real_test", youtube_real_test_channel_ids=["UCtest"], google_client_id="cid",
                google_client_secret="gs", google_redirect_uri="https://app.example.com/api/oauth/youtube/callback", email_mode="live_provider",
                email_provider="postmark", email_provider_key="pm", stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x")
    base.update(kw)
    return SaasSettings(**base)


class ConfigRefusalTests(unittest.TestCase):
    def test_a_complete_production_configuration_passes(self) -> None:
        self.assertEqual(hosted().validate(), [])

    def test_every_refusal(self) -> None:
        cases = {
            "weak encryption key": dict(token_encryption_keys=["A" * 43 + "="]),
            "placeholder encryption key": dict(token_encryption_keys=["REPLACE_ME"]),
            "weak session secret": dict(session_secret="short"),
            "placeholder session secret": dict(session_secret="change-me-change-me-change-me-change-me-123"),
            "sqlite": dict(database_url="sqlite:///prod.db"),
            "local storage in production": dict(storage_backend="local"),
            "stripe live without allow": dict(stripe_secret_key="sk_live_abc"),
            "invalid redirect": dict(google_redirect_uri="https://evil.example.com/api/oauth/youtube/callback"),
            "http callback": dict(public_base_url="http://app.example.com", google_redirect_uri="http://app.example.com/api/oauth/youtube/callback",
                                  cors_origins=["http://app.example.com"]),
            "insecure cookies": dict(secure_cookies=False),
            "missing stripe secret": dict(stripe_secret_key="", stripe_webhook_secret=""),
            "missing email key": dict(email_provider_key=""),
            "mock youtube in production": dict(youtube_mode="mock"),
            "real test without allowlist": dict(youtube_real_test_channel_ids=[]),
            "missing storage creds": dict(s3_secret_key=""),
            "outbox email in production": dict(email_mode="outbox"),
        }
        for label, kw in cases.items():
            with self.subTest(label):
                self.assertTrue(hosted(**kw).validate(), f"{label} should be refused")
        self.assertTrue(any("PLATFORM_MAX_TOTAL_STAGING_SPEND_USD" in p for p in hosted(environment="staging").validate()))
        self.assertTrue(any("LIVE Stripe" in p for p in hosted(environment="staging", stripe_secret_key="sk_live_abc", stripe_allow_live=True,
                                                                  platform_max_total_spend_usd=5).validate()))

    def test_refusal_messages_never_contain_secret_values(self) -> None:
        s = hosted(session_secret="short-but-SECRETVALUE", stripe_secret_key="sk_live_SECRETVALUE")   # secret-scan: allow (deliberately fake test value)
        self.assertNotIn("SECRETVALUE", " ".join(s.validate()))

    def test_bootstrap_and_app_refuse_to_start(self) -> None:
        from saas.bootstrap import build_platform

        with self.assertRaises(RuntimeError):
            build_platform(hosted(session_secret="weak"))

    def test_helpers(self) -> None:
        self.assertTrue(weak_secret("a" * 40))
        self.assertFalse(weak_secret(GOOD_SECRET))
        self.assertFalse(weak_fernet_key(GOOD_KEY))
        self.assertTrue(weak_fernet_key("not-base64!"))


class HealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()

    def tearDown(self) -> None:
        self.env.close()

    def test_public_health_is_minimal_and_admin_health_has_no_secrets(self) -> None:
        self.assertEqual(self.env.client().get("/health").json(), {"ok": True})
        user = self.env.signup("u@example.com")
        self.assertEqual(user.get("/api/admin/health").status_code, 404)
        h = self.env.admin().get("/api/admin/health").json()
        self.assertTrue(h["database"]["current"])
        self.assertEqual(h["google"]["youtubeMode"], "MOCK YOUTUBE")
        self.assertTrue(h["google"]["redirectValid"])
        blob = json.dumps(h)
        for secret in ("test-secret", "u" * 40, self.env.settings.token_encryption_keys[0], "whsec_test_"):
            self.assertNotIn(secret, blob)


class StorageContractTests(unittest.TestCase):
    """The same contract for every backend: server-side keys, tenant prefixes, private reads, deletion."""

    def contract(self, backend) -> None:
        ws_a, ws_b = str(uuid.uuid4()), str(uuid.uuid4())
        key = make_key(ws_a, "video", ".mp4")
        backend.put_bytes(key, b"\x00\x00\x00\x18ftypmp42", "video/mp4")
        self.assertTrue(backend.exists(key))
        with backend.open(key) as fh:
            self.assertEqual(fh.read(), b"\x00\x00\x00\x18ftypmp42")
        for bad in ("../../etc/passwd", f"ws/{ws_a}/video/../../x.mp4", f"ws/{ws_a}/script/{uuid.uuid4()}.sh"):
            with self.assertRaises((ValueError, PermissionError)):
                backend.put_bytes(bad, b"x", "text/plain")
        backend.put_bytes(make_key(ws_b, "image", ".png"), b"png", "image/png")
        self.assertEqual(backend.delete_prefix(ws_a), 1)
        self.assertFalse(backend.exists(key))
        with self.assertRaises(PermissionError):
            backend.delete_prefix("../" + ws_b)

    def test_local_backend(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.contract(LocalStorageBackend(Path(td)))

    def test_public_bucket_is_refused(self) -> None:
        class Client:
            def put_object(self, **kw): pass
            def delete_object(self, **kw): pass

        b = S3CompatibleStorageBackend(bucket="b", endpoint="http://s3:8333", client=Client(), sse="none")
        b.assert_private(http_get=lambda url: 403)                       # private: allowed
        with self.assertRaises(RuntimeError):
            b.assert_private(http_get=lambda url: 200)                   # anonymous read works: refuse to start


S3 = os.environ.get("YTF_TEST_S3_ENDPOINT")


@unittest.skipUnless(S3, "set YTF_TEST_S3_ENDPOINT (+ _BUCKET/_ACCESS_KEY/_SECRET_KEY) to validate a real S3-compatible server")
class RealS3Tests(StorageContractTests):
    """Runs the contract plus S3-specific checks against a real server (staging: SeaweedFS) with boto3."""

    def backend(self) -> S3CompatibleStorageBackend:
        return S3CompatibleStorageBackend(bucket=os.environ["YTF_TEST_S3_BUCKET"], endpoint=S3, region="us-east-1",
                                          access_key=os.environ["YTF_TEST_S3_ACCESS_KEY"], secret_key=os.environ["YTF_TEST_S3_SECRET_KEY"],
                                          sse=os.environ.get("YTF_TEST_S3_SSE", "none"))

    def test_local_backend(self) -> None:   # replaced: run the contract against the real server
        self.contract(self.backend())

    def test_private_signed_url_expiry_and_multipart(self) -> None:
        import time

        import httpx

        b = self.backend()
        b.assert_private()                                                  # anonymous GET + LIST are refused
        ws = str(uuid.uuid4())
        key = make_key(ws, "thumbnail", ".png")
        b.put_bytes(key, b"\x89PNG\r\n\x1a\nhello", "image/png")
        self.assertEqual(httpx.get(b.anonymous_url(key)).status_code in (401, 403), True)
        url = b.presigned_get(key, 8)                                    # SeaweedFS rejects TTLs of ~2 s as already expired
        self.assertEqual(httpx.get(url).content, b"\x89PNG\r\n\x1a\nhello")
        time.sleep(10)
        self.assertIn(httpx.get(url).status_code, (400, 401, 403))           # expired
        with tempfile.TemporaryDirectory() as td:
            big = Path(td) / "big.mp4"
            big.write_bytes(os.urandom(20 * 1024 * 1024))                    # > 8 MiB -> boto3 multipart upload
            vkey = make_key(ws, "video", ".mp4")
            b.put_file(vkey, big, "video/mp4")
            head = b.client.head_object(Bucket=b.bucket, Key=vkey)
            self.assertEqual(head["ContentLength"], 20 * 1024 * 1024)
            self.assertIn("-", head["ETag"])                                 # multipart ETag
            with b.open(vkey) as fh:
                self.assertEqual(fh.read(), big.read_bytes())
        self.assertEqual(b.delete_prefix(ws), 2)
        self.assertFalse(b.exists(key))


class AccountDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("own@example.com", workspace="Mine")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")
        self.ch = self.env.add_channel(self.ws, "UCdataXXXXXXXXXXXXXXXXXX")
        self.vid = self.env.ready_video(self.c, self.ch)
        self.c.post(f"/api/videos/{self.vid}/publish", json={"title": "T", "requestId": "data-pub-01"})
        Worker(self.env.platform, "w").run_once()
        self.c.post("/api/support", json={"subject": "Help please", "message": "My token is ya29.SECRETTOKENVALUE123 and it broke"})

    def tearDown(self) -> None:
        self.env.close()

    def test_export_contains_my_data_and_no_secrets(self) -> None:
        self.assertEqual(self.c.post("/api/account/export").status_code, 200)      # signup counts as a recent login
        self.env.clock.advance(minutes=11)
        self.assertEqual(self.c.post("/api/account/export").status_code, 401)      # needs a fresh password confirmation
        self.c.post("/api/auth/reauth", json={"password": "correct-horse-battery"})
        r = self.c.post("/api/account/export")
        data = r.json()
        self.assertEqual(data["format"], "youtubefactory-export-v1")
        self.assertEqual(len(data["videos"]), 1)
        self.assertEqual(data["publish_attempts"][0]["state"], "PUBLISHED")
        self.assertEqual(data["channels"][0]["youtube_channel_id"], "UCdataXXXXXXXXXXXXXXXXXX")
        blob = r.text
        for forbidden in ("password_hash", "token_hash", "encrypted_refresh_token", "refresh-UCdata", "storage_key", "scrypt", "SECRETTOKENVALUE"):
            self.assertNotIn(forbidden, blob)
        other = self.env.signup("x@example.com")
        self.assertNotIn(self.vid, other.post("/api/account/export").text)

    def test_support_ticket_carries_only_safe_context(self) -> None:
        tickets = self.env.admin().get("/api/admin/support").json()
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["workspaceId"], self.ws)
        self.assertTrue(tickets[0]["requestId"])
        self.assertNotIn("SECRETTOKENVALUE", json.dumps(tickets))

    def test_deletion_end_to_end_leaves_nothing_behind(self) -> None:
        self.c.post("/api/auth/reauth", json={"password": "correct-horse-battery"})
        self.assertEqual(self.c.post("/api/workspace/delete").status_code, 200)
        self.env.clock.advance(days=self.env.settings.deletion_grace_days + 1)
        from saas.account import purge_due_workspaces

        self.assertEqual(purge_due_workspaces(self.env.platform), [self.ws])
        with self.env.platform.db.session() as s:
            for table in TENANT_TABLES:
                if table in ("usage_ledger", "subscriptions"):   # kept by policy: append-only ids-only ledger; subscription marked expired
                    continue
                n = s.execute(text(f"SELECT COUNT(*) FROM {table} WHERE workspace_id = :w"), {"w": self.ws}).scalar()
                self.assertEqual(n, 0, table)
            self.assertIsNone(s.scalar(select(User.id).where(User.email == "own@example.com")))
            self.assertEqual(s.execute(text("SELECT COUNT(*) FROM email_outbox WHERE to_address='own@example.com'")).scalar(), 0)
            self.assertEqual(s.get(Workspace, self.ws).status, "deleted")
        objects = Path(self.env.settings.storage_local_root) / "ws" / self.ws
        self.assertFalse(objects.exists() and any(objects.rglob("*")))
        self.assertEqual(self.c.get("/api/auth/me").status_code, 401)
        self.assertEqual(len(self.env.google.uploads), 1)                     # the video on YouTube itself is never touched


class EnforcementAndBetaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv(signup_mode="invite_only")

    def tearDown(self) -> None:
        self.env.close()

    def invite(self) -> str:
        from saas.auth import create_invite

        with self.env.platform.db.session() as s:
            return create_invite(s, self.env.platform, created_by=None, note="test")

    def test_invites_can_be_revoked_and_the_beta_user_cap_holds(self) -> None:
        code = self.invite()
        with self.env.platform.db.session() as s:
            from saas.models import Invite

            inv_id = s.scalar(select(Invite.id))
        boss = self.env.signup("boss@example.com", invite=self.invite())
        self.env.settings.admin_emails = ["boss@example.com"]
        self.env.verify_email("boss@example.com")
        self.assertEqual(boss.post(f"/api/admin/invites/{inv_id}/revoke").status_code, 200)
        r = self.env.client().post("/api/auth/signup", json={"email": "late@example.com", "password": "correct-horse-battery", "inviteCode": code})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("code", json.dumps(boss.get("/api/admin/invites").json()).replace('"code_', ""))   # codes are never listed
        self.env.settings.beta_max_users = 1
        r = self.env.client().post("/api/auth/signup", json={"email": "full@example.com", "password": "correct-horse-battery", "inviteCode": self.invite()})
        self.assertEqual(r.status_code, 403)
        self.assertIn("sign-ups are full", r.json()["detail"])

    def test_suspension_and_generation_disable_keep_all_data(self) -> None:
        c = self.env.signup("cust@example.com", invite=self.invite())
        ws = self.env.workspace_id(c)
        self.env.set_plan(ws, "pro")
        ch = self.env.add_channel(ws, "UCenfXXXXXXXXXXXXXXXXXXX")
        vid = self.env.ready_video(c, ch)
        admin = self.env.signup("root@example.com", invite=self.invite())
        self.env.settings.admin_emails = ["root@example.com"]
        self.env.verify_email("root@example.com")
        t = c.post("/api/topics", json={"title": "Why do pipes bang when water shuts off?"}).json()["id"]
        r = admin.post(f"/api/admin/workspaces/{ws}/enforcement", json={"suspend": True, "reason": "abuse report under review"})
        self.assertEqual(r.json()["status"], "suspended")
        self.assertEqual(c.post("/api/generate", json={"topicId": t, "requestId": "enf-gen-001"}).status_code, 403)
        self.assertEqual(c.get(f"/api/videos/{vid}").status_code, 200)              # data stays viewable
        self.assertEqual(c.post("/api/account/export").status_code, 200)           # and exportable
        admin.post(f"/api/admin/workspaces/{ws}/enforcement", json={"suspend": False, "generationDisabled": True, "reason": "cost review"})
        r = c.post("/api/generate", json={"topicId": t, "requestId": "enf-gen-002"})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "ENFORCEMENT"))
        admin.post(f"/api/admin/workspaces/{ws}/enforcement", json={"generationDisabled": False})
        self.assertEqual(c.post("/api/generate", json={"topicId": t, "requestId": "enf-gen-003"}).status_code, 202)
        self.assertEqual(c.post("/api/admin/workspaces/{ws}/enforcement", json={"suspend": True}).status_code, 404)   # customers cannot

    def test_beta_caps_for_channels_jobs_and_daily_generations(self) -> None:
        c = self.env.signup("cap@example.com", invite=self.invite())
        ws = self.env.workspace_id(c)
        self.env.set_plan(ws, "pro")
        ch = self.env.add_channel(ws, "UCcapXXXXXXXXXXXXXXXXXXX")
        self.env.settings.beta_max_daily_generations = 1
        topics = [c.post("/api/topics", json={"title": f"Why does question number {i} matter today?"}).json()["id"] for i in range(3)]
        self.assertEqual(c.post("/api/generate", json={"topicId": topics[0], "channelId": ch, "requestId": "cap-gen-001"}).status_code, 202)
        r = c.post("/api/generate", json={"topicId": topics[1], "channelId": ch, "requestId": "cap-gen-002"})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "BETA_DAILY_CAP"))
        self.env.settings.beta_max_daily_generations = 0
        self.env.settings.beta_max_concurrent_jobs = 1
        with self.env.platform.db.session() as s:
            s.scalar(select(GenerationJob)).state = "RENDERING"   # one job busy platform-wide
        c.post("/api/generate", json={"topicId": topics[1], "channelId": ch, "requestId": "cap-gen-003"})
        self.assertIsNone(Worker(self.env.platform, "w").queue.claim("w"))    # nothing else starts while the beta capacity is used
        self.env.settings.beta_max_total_channels = 1
        self.env.google.add_authorization("code-cap", refresh_token="RT-CAP", channels=[{"id": "UCsecondXXXXXXXXXXXXXXXX", "title": "Second"}])
        import urllib.parse

        state = urllib.parse.parse_qs(urllib.parse.urlsplit(c.post("/api/channels/connect").json()["authUrl"]).query)["state"][0]
        loc = c.get(f"/api/oauth/youtube/callback?state={state}&code=code-cap", follow_redirects=False).headers["location"]
        self.assertIn("added=0&skipped=1", loc)


class CostGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine_dir = tempfile.TemporaryDirectory()
        self.env = SaasEnv(engine=FakeEngine(Path(self.engine_dir.name), cost_per_paid_stage=0.10))
        self.c = self.env.signup("cost@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")

    def tearDown(self) -> None:
        self.env.close()
        self.engine_dir.cleanup()

    def gen(self, i: int) -> dict:
        t = self.c.post("/api/topics", json={"title": f"Why does cost test number {i} happen?"}).json()["id"]
        job = self.c.post("/api/generate", json={"topicId": t, "requestId": f"cost-gen-{i:03d}"}).json()
        Worker(self.env.platform, "w").run_once()
        return self.c.get(f"/api/jobs/{job['id']}").json()

    def test_measured_costs_are_recorded_and_percentiles_wait_for_data(self) -> None:
        self.assertEqual(self.gen(1)["state"], "READY")
        admin = self.env.admin()
        rep = admin.get("/api/admin/costs").json()
        self.assertEqual(rep["videosWithMeasuredCost"], 1)
        self.assertAlmostEqual(rep["totalMeasuredUsd"], 0.30)
        self.assertIn("NOT MEASURED YET", rep["percentiles"])
        self.assertEqual(set(rep["byStageMeasuredUsd"]), {"researching", "scripting", "visuals"})

    def test_total_spend_cap_fails_closed(self) -> None:
        self.env.settings.platform_max_total_spend_usd = 0.25
        self.gen(1)                                            # 0.30 spent: over the total cap
        job = self.gen(2)
        self.assertEqual(job["state"], "QUEUED")               # waits; nothing paid ran, no credit used
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(UsageLedger).where(UsageLedger.event_type == "VIDEO_GENERATION_RESERVED")), 1)

    def test_paid_generations_per_day_cap(self) -> None:
        self.env.settings.platform_max_paid_generations_per_day = 1
        self.assertEqual(self.gen(1)["state"], "READY")
        self.assertEqual(self.gen(2)["state"], "QUEUED")

    def test_unknown_cost_counts_as_the_maximum_for_guards_only(self) -> None:
        self.env.engine.cost = None                            # provider did not report a cost
        self.gen(1)
        self.env.settings.platform_max_cost_per_video_usd = 1.0
        self.env.settings.platform_max_daily_spend_usd = 0.9
        self.assertEqual(self.gen(2)["state"], "QUEUED")       # unknown counted as $1.00 -> daily cap reached (fail closed)
        rep = self.env.admin().get("/api/admin/costs").json()
        self.assertEqual((rep["videosWithUnknownCost"], rep["totalMeasuredUsd"]), (1, 0))   # reports never invent the number
        self.assertEqual(rep["guards"]["blockedReason"], "daily platform spend cap reached")

    def test_observability_snapshot(self) -> None:
        self.gen(1)
        m = self.env.admin().get("/api/admin/observability").json()
        for key in ("activeUsers24h", "jobs", "workers", "scheduler", "uploads", "youtubeQuota", "email", "webhooks", "oauth", "storage", "costs"):
            self.assertIn(key, m)
        self.assertEqual(m["jobs"]["byState"].get("READY"), 1)
        self.assertEqual(m["workers"]["healthy"], 1)


class SchedulerParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("auto@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")
        self.ch = self.env.add_channel(self.ws, "UCautoXXXXXXXXXXXXXXXXXX", domain="science")

    def tearDown(self) -> None:
        self.env.close()

    def profile(self, **kw) -> dict:
        body = {"channelId": self.ch, "name": "Weekdays", "weekdays": ["TUE", "THU"], "publishTime": "09:00", "timezone": "UTC", **kw}
        r = self.c.post("/api/automation", json=body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_auto_discovery_creates_a_topic_and_a_job(self) -> None:
        from saas import scheduler

        p = self.profile(topicStrategy="AUTO_DISCOVERY")
        self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True})
        self.assertEqual(scheduler.tick(self.env.platform)["created"], 1)
        with self.env.platform.db.session() as s:
            t = s.scalar(select(Topic).where(Topic.workspace_id == self.ws))
            self.assertEqual((t.source, t.domain), ("discovery", "science"))
            self.assertEqual(s.scalar(select(GenerationJob.source)), "automation")

    def test_ready_buffer_defaults_to_zero_and_warns_before_enable(self) -> None:
        from saas import scheduler

        self.assertEqual(self.profile()["readyBuffer"], 0)
        p = self.profile(name="Buffered", readyBuffer=2, topicStrategy="MIXED")
        self.assertIn("IMMEDIATELY", p["bufferWarning"])
        r = self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "BUFFER_WARNING"))
        self.assertEqual(self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True, "acknowledgeBufferWarning": True}).status_code, 200)
        out = scheduler.tick(self.env.platform)
        self.assertEqual(out["created"], 3)          # the due slot (Tue) + 2 buffered future slots (Thu, next Tue)
        self.assertEqual(scheduler.tick(self.env.platform)["created"], 0)   # idempotent

    def test_each_run_rechecks_channel_and_enabled_state(self) -> None:
        from saas import scheduler

        p = self.profile(topicStrategy="AUTO_DISCOVERY")
        self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True})
        self.c.post(f"/api/channels/{self.ch}/disconnect")
        self.assertEqual(scheduler.tick(self.env.platform), {"created": 0, "skipped": 1, "posted": 0, "credentialsChecked": 0, "analyticsSynced": 0})
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(AutomationSlot.reason)), "The channel is not connected.")

    def test_admin_can_pause_the_scheduler(self) -> None:
        from saas import scheduler

        self.env.admin().post("/api/admin/scheduler", json={"paused": True})
        self.assertTrue(scheduler.paused(self.env.platform))


class AnalyticsParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("an@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")
        self.ch = self.env.add_channel(self.ws, "UCanaXXXXXXXXXXXXXXXXXXX")
        days = [f"2026-10-{d:02d}" for d in range(18, 32)] + ["2026-11-01"]
        self.env.google.analytics_rows = [[d, 10 * (i + 1), 20.0 * (i + 1), 120.0, 40.0, 1, 0, 2, 1] for i, d in enumerate(days)]
        self.env.google.video_rows = [["fakeVidA", 500, 900.0, 130.0, 45.0, 4, 1], ["fakeVidB", 50, 80.0, 90.0, 30.0, 0, 0],
                                      ["fakeVidC", 200, 400.0, 110.0, 41.0, 1, 0]]
        self.assertEqual(self.c.post(f"/api/analytics/{self.ch}/sync").json()["videos"], 3)

    def tearDown(self) -> None:
        self.env.close()

    def test_metrics_trends_and_per_video(self) -> None:
        a = self.c.get(f"/api/analytics?channelId={self.ch}").json()
        self.assertEqual(a["category"], "api_derived")
        for k in ("views", "watchTimeMinutes", "averageViewDurationSeconds", "averageViewPercentage", "subscriberChange"):
            self.assertIn(k, a["last28Days"])
        self.assertEqual(a["last7Days"]["subscriberChange"], 7)
        self.assertGreater(a["trends"]["viewsChangePct"], 0)
        self.assertEqual([v["youtubeVideoId"] for v in a["videos"]], ["fakeVidA", "fakeVidC", "fakeVidB"])
        self.assertFalse(a["derivedInsightsAvailable"])

    def test_derived_insights_are_behind_the_flag(self) -> None:
        self.assertEqual(self.c.get(f"/api/analytics/insights?channelId={self.ch}").status_code, 404)
        self.env.settings.youtube_derived_analytics_enabled = True
        ins = self.c.get(f"/api/analytics/insights?channelId={self.ch}").json()
        self.assertFalse(ins["stored"])
        self.assertEqual({x["youtubeVideoId"]: x["label"] for x in ins["labels"]}["fakeVidA"], "Above your typical video")
        other = self.env.signup("other@example.com")
        self.assertEqual(other.get(f"/api/analytics/insights?channelId={self.ch}").status_code, 404)


class StripeDuplicateTests(unittest.TestCase):
    def test_plan_change_opens_the_confirm_page_not_a_second_subscription(self) -> None:
        env = SaasEnv()
        try:
            c = env.signup("bill@example.com")
            ws = env.workspace_id(c)
            self.assertEqual(c.post("/api/billing/checkout", json={"plan": "creator"}).status_code, 200)
            env.set_plan(ws, "creator", stripe_customer_id="cus_test_0001", stripe_subscription_id="sub_test_1")
            env.stripe.subscription_prices["sub_test_1"] = env.settings.stripe_prices["creator"]
            r = c.post("/api/billing/checkout", json={"plan": "pro"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["url"].endswith("/confirm"))
            self.assertEqual(len(env.stripe.checkouts), 1)          # never a second subscription
            flow = env.stripe.portals[-1]["flow_data"]
            self.assertEqual(flow["type"], "subscription_update_confirm")
            self.assertEqual(flow["subscription_update_confirm"]["subscription"], "sub_test_1")
            self.assertEqual(flow["subscription_update_confirm"]["items"], [{"id": "si_sub_test_1", "price": env.settings.stripe_prices["pro"], "quantity": 1}])
            self.assertTrue(flow["after_completion"]["redirect"]["return_url"].endswith("/app/settings/billing?checkout=success"))
            self.assertEqual(env.stripe.portals[-1]["configuration"], "bpc_test_0001")
            c.post("/api/billing/checkout", json={"plan": "starter"})
            self.assertEqual(len(env.stripe.configurations), 1)     # the plan-change portal configuration is created once
            self.assertEqual(c.post("/api/billing/checkout", json={"plan": "creator"}).status_code, 409)   # already on it
            self.assertEqual(c.post("/api/billing/portal").status_code, 200)
        finally:
            env.close()


class MockYouTubeTests(unittest.TestCase):
    """The staging MOCK YOUTUBE: consent page, database-backed uploads (works across web/worker processes), failure drills."""

    def setUp(self) -> None:
        from saas.fakes import MockYouTube

        self.env = SaasEnv()
        self.mock = MockYouTube(self.env.platform.db, clock=self.env.clock)
        self.env.platform.google.inner = self.mock
        self.c = self.env.signup("m@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")

    def tearDown(self) -> None:
        self.env.close()

    def connect(self) -> str:
        url = self.c.post("/api/channels/connect").json()["authUrl"]
        self.assertTrue(url.startswith("https://app.test/api/oauth/youtube/mock-consent?"))
        self.assertIn("MOCK YOUTUBE", self.c.get(url.replace("https://app.test", "")).text)
        import urllib.parse

        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        r = self.c.get(f"/api/oauth/youtube/mock-approve?state={state}&title=Staging+Mock", follow_redirects=False)
        r2 = self.c.get(r.headers["location"], follow_redirects=False)
        self.assertIn("connect=ok&added=1", r2.headers["location"])
        return self.c.get("/api/channels").json()[0]["id"]

    def test_full_mock_publish_and_drills(self) -> None:
        ch = self.connect()
        vid = self.env.ready_video(self.c, ch)
        self.c.post(f"/api/videos/{vid}/publish", json={"title": "Mock upload", "requestId": "mock-pub-01"})
        Worker(self.env.platform, "w").run_once()
        att = self.c.get(f"/api/videos/{vid}/publish-attempts").json()[0]
        self.assertEqual(att["state"], "PUBLISHED")
        self.assertTrue(att["youtubeVideoId"].startswith("mock"))
        vid2 = self.env.ready_video(self.c, ch, title="Why does the mock drill lose confirmations?")
        self.c.post(f"/api/videos/{vid2}/publish", json={"title": "Drill [mock-ambiguous]", "requestId": "mock-pub-02"})
        Worker(self.env.platform, "w").run_once()
        att2 = self.c.get(f"/api/videos/{vid2}/publish-attempts").json()[0]
        self.assertEqual(att2["state"], "AMBIGUOUS")
        r = self.c.post(f"/api/publish-attempts/{att2['id']}/reconcile", json={"action": "check"}).json()
        self.assertEqual(r["result"], "linked")

    def test_mock_consent_is_unavailable_in_production_or_real_mode(self) -> None:
        self.env.settings.environment = "production"
        self.assertEqual(self.c.get("/api/oauth/youtube/mock-consent?state=x").status_code, 404)
        self.assertEqual(self.c.get("/api/oauth/youtube/mock-approve?state=x").status_code, 404)


if __name__ == "__main__":
    unittest.main()
