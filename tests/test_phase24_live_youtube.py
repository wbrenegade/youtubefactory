"""Phase 24: LIVE YOUTUBE mode — any customer's channel, with every upload sent as Private until Google's YouTube audit passes."""
from __future__ import annotations

import unittest
import urllib.parse
from datetime import timedelta

from saas.config import load_settings
from saas.jobs import Worker
from saas.models import PublishAttempt
from tests.saas_helpers import SaasEnv

CUSTOMER = "UCcustomerXXXXXXXXXXXXXX"
BLOCKED = "UCblockedXXXXXXXXXXXXXXX"


def connect(env: SaasEnv, client, code: str):
    r = client.post("/api/channels/connect")
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(r.json()["authUrl"]).query)["state"][0]
    return client.get(f"/api/oauth/youtube/callback?state={state}&code={code}", follow_redirects=False)


class LiveModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.env.settings.youtube_mode = "live"
        self.env.settings.youtube_real_test_channel_ids = ["UCsomeoneElseXXXXXXXXXXX"]   # ignored in live mode
        self.env.settings.youtube_blocked_channel_ids = [BLOCKED]
        self.c = self.env.signup("live@example.com", workspace="Live")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")

    def tearDown(self) -> None:
        self.env.close()

    def test_any_customer_channel_connects_but_blocked_ones_never_do(self) -> None:
        self.env.google.add_authorization("code-1", refresh_token="RT-1", channels=[{"id": CUSTOMER, "title": "Customer"}, {"id": BLOCKED, "title": "Ours"}])
        loc = connect(self.env, self.c, "code-1").headers["location"]
        self.assertIn("added=1&skipped=1", loc)
        why = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)["why"][0]
        self.assertEqual(why, "Ours: this channel cannot be connected in this environment")
        self.assertEqual([c["youtubeChannelId"] for c in self.c.get("/api/channels").json()], [CUSTOMER])

    def _ready_video(self) -> tuple[str, str]:
        ch = self.env.add_channel(self.ws, CUSTOMER)
        vid = self.env.ready_video(self.c, ch)
        self.c.post(f"/api/videos/{vid}/approve")
        return ch, vid

    def test_uploads_are_private_without_a_schedule_until_the_audit_passes(self) -> None:
        self.assertTrue(self.env.settings.youtube_private_lock)
        self.assertTrue(self.c.get("/api/public/config").json()["youtubePrivateLock"])
        _, vid = self._ready_video()
        when = (self.env.platform.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        body = {"title": "Live test", "visibility": "public", "publishAt": when, "timezone": "UTC", "requestId": "live-0001"}
        chk = self.c.post(f"/api/videos/{vid}/publish/check", json=body).json()
        self.assertTrue(chk["privateLock"])
        self.assertIn("private_lock", [i["key"] for i in chk["items"]])
        r = self.c.post(f"/api/videos/{vid}/publish", json=body)
        self.assertEqual(r.status_code, 202, r.text)
        self.assertTrue(r.json()["privateLock"])
        self.assertIn("YouTube Studio", r.json()["privateLockNote"])
        with self.env.platform.db.session() as s:
            a = s.query(PublishAttempt).one()
            self.assertEqual((a.visibility, a.publish_at, a.request["customerVisibility"]), ("private", None, "public"))
        Worker(self.env.platform, "w").run_once()
        status = self.env.google.uploads[0]["metadata"]["status"]
        self.assertEqual(status["privacyStatus"], "private")
        self.assertNotIn("publishAt", status)
        self.assertEqual(self.c.get(f"/api/videos/{vid}").json()["status"], "published")

    def test_after_the_audit_the_customers_choice_is_kept(self) -> None:
        self.env.settings.youtube_audit_approved = True
        self.assertFalse(self.env.settings.youtube_private_lock)
        _, vid = self._ready_video()
        r = self.c.post(f"/api/videos/{vid}/publish", json={"title": "Live test", "visibility": "public", "requestId": "live-0002"})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertFalse(r.json()["privateLock"])
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.env.google.uploads[0]["metadata"]["status"]["privacyStatus"], "public")


class LiveConfigTests(unittest.TestCase):
    BASE = {"SAAS_MODE": "saas", "YOUTUBE_MODE": "live"}

    def test_live_needs_google_but_no_allowlist(self) -> None:
        st = load_settings({**self.BASE})
        self.assertEqual(st.youtube_label, "LIVE YOUTUBE")
        problems = " ".join(st._hosted_problems())
        self.assertIn("required for LIVE YOUTUBE", problems)
        self.assertNotIn("YOUTUBE_REAL_TEST_CHANNEL_IDS", problems)
        st = load_settings({**self.BASE, "GOOGLE_CLIENT_ID": "id", "GOOGLE_CLIENT_SECRET": "secret",
                            "GOOGLE_REDIRECT_URI": "https://x.example/api/oauth/youtube/callback", "PUBLIC_BASE_URL": "https://x.example"})
        self.assertNotIn("LIVE YOUTUBE", " ".join(st._hosted_problems()))
        self.assertTrue(st.youtube_private_lock)
        self.assertFalse(load_settings({**self.BASE, "YOUTUBE_AUDIT_APPROVED": "true"}).youtube_private_lock)

    def test_unknown_mode_is_refused_and_mock_never_locks(self) -> None:
        self.assertIn("YOUTUBE_MODE must be mock, real_test or live", load_settings({"YOUTUBE_MODE": "public"})._hosted_problems())
        self.assertFalse(load_settings({}).youtube_private_lock)


if __name__ == "__main__":
    unittest.main()
