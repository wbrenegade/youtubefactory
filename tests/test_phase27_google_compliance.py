"""Phase 27: Google OAuth verification / YouTube API audit readiness. Minimum scopes (no analytics scope while analytics is off),
access removed in the Google account deletes the stored token and API-derived analytics, and the scheduler checks tokens weekly."""

from __future__ import annotations

import unittest
import urllib.parse
from datetime import timedelta

from sqlalchemy import select

from saas import scheduler
from saas.models import AnalyticsConnection, AnalyticsDaily, Channel, YouTubeCredential
from saas.youtube import SCOPES, check_credentials, sync_due_analytics
from tests.saas_helpers import SaasEnv


class GoogleComplianceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.env.settings.session_ttl_hours = self.env.settings.session_idle_hours = 24 * 60
        self.c = self.env.signup("yt@example.com", workspace="YT")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "pro")
        self.env.google.add_authorization("code-y", refresh_token="RT-Y", channels=[{"id": "UCyyyyyyyyyyyyyyyyyyyyyy", "title": "Chan Y", "handle": "@y"}])

    def tearDown(self) -> None:
        self.env.close()

    def scopes(self) -> list[str]:
        r = self.c.post("/api/channels/connect")
        self.assertEqual(r.status_code, 200, r.text)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.json()["authUrl"]).query)
        return q["scope"][0].split(), q["state"][0]

    def connect(self) -> str:
        _scopes, state = self.scopes()
        r = self.c.get(f"/api/oauth/youtube/callback?state={state}&code=code-y", follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        return self.c.get("/api/channels").json()[0]["id"]

    def test_analytics_scope_only_when_analytics_is_on(self) -> None:
        self.env.settings.flags["analytics"] = True
        self.assertEqual(self.scopes()[0], SCOPES)
        self.env.settings.flags["analytics"] = False
        self.assertEqual(self.scopes()[0], SCOPES[:2])
        self.assertNotIn("https://www.googleapis.com/auth/yt-analytics.readonly", self.scopes()[0])

    def test_access_removed_in_google_deletes_token_and_analytics(self) -> None:
        ch = self.connect()
        with self.env.platform.db.session() as s:
            s.add(AnalyticsDaily(workspace_id=self.ws, channel_id=ch, day="2026-11-01", metrics={"views": 5}))
        self.env.google.revoked.add("RT-Y")
        self.env.clock.advance(days=8)
        self.assertEqual(check_credentials(self.env.platform), 1)
        with self.env.platform.db.session() as s:
            self.assertIsNone(s.scalar(select(YouTubeCredential)))
            self.assertIsNone(s.scalar(select(AnalyticsDaily.id)))
            self.assertEqual(s.get(Channel, ch).status, "revoked")
        self.assertTrue(any(n["kind"] == "youtube_disconnected" for n in self.c.get("/api/notifications").json()))
        self.assertEqual(self.c.get("/api/channels").json()[0]["status"], "revoked")

    def test_weekly_check_skips_fresh_tokens_and_records_refresh(self) -> None:
        self.connect()
        self.assertEqual(check_credentials(self.env.platform), 0)          # connected just now
        self.env.clock.advance(days=8)
        self.assertEqual(scheduler.tick(self.env.platform)["credentialsChecked"], 1)
        with self.env.platform.db.session() as s:
            self.assertIsNotNone(s.scalar(select(YouTubeCredential.last_refreshed_at)))
        self.assertEqual(check_credentials(self.env.platform), 0)          # refreshed: not due again for a week
        self.assertEqual(self.c.get("/api/channels").json()[0]["status"], "connected")

    def test_reconnect_after_revocation_works(self) -> None:
        ch = self.connect()
        self.env.google.revoked.add("RT-Y")
        with self.env.platform.db.session() as s:   # age the token instead of moving the clock (keeps the login session fresh)
            s.scalar(select(YouTubeCredential)).last_refreshed_at = self.env.clock() - timedelta(days=8)
        self.assertEqual(check_credentials(self.env.platform), 1)
        self.env.google.add_authorization("code-y2", refresh_token="RT-Y2", channels=[{"id": "UCyyyyyyyyyyyyyyyyyyyyyy", "title": "Chan Y", "handle": "@y"}])
        r = self.c.post(f"/api/channels/{ch}/reconnect")
        self.assertEqual(r.status_code, 200, r.text)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(r.json()["authUrl"]).query)["state"][0]
        self.assertEqual(self.c.get(f"/api/oauth/youtube/callback?state={state}&code=code-y2", follow_redirects=False).status_code, 303)
        self.assertEqual(self.c.get("/api/channels").json()[0]["status"], "connected")
        with self.env.platform.db.session() as s:
            self.assertEqual(self.env.platform.cipher.decrypt(s.scalar(select(YouTubeCredential)).encrypted_refresh_token), "RT-Y2")


class AnalyticsAutoSyncTests(GoogleComplianceTests):
    """With analytics on, the scheduler refreshes each connected channel about once a day; off, it never calls the Analytics API."""

    def test_daily_sync_runs_only_when_due_and_only_with_the_feature_on(self) -> None:
        self.env.settings.flags["analytics"] = True
        ch = self.connect()
        self.env.google.analytics_rows = [["2026-11-01", 12, 30.0, 95, 41.0, 1, 0, 2, 0]]
        self.assertEqual(sync_due_analytics(self.env.platform), 1)
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(AnalyticsConnection.status).where(AnalyticsConnection.channel_id == ch)), "ok")
            self.assertIsNotNone(s.scalar(select(AnalyticsDaily.id).where(AnalyticsDaily.channel_id == ch)))
        self.assertEqual(sync_due_analytics(self.env.platform), 0)   # not due again yet
        self.env.clock.advance(hours=25)
        self.assertEqual(sync_due_analytics(self.env.platform), 1)
        self.env.settings.flags["analytics"] = False
        self.env.clock.advance(hours=25)
        calls = len(self.env.google.calls)
        self.assertEqual(sync_due_analytics(self.env.platform), 0)
        self.assertEqual(len(self.env.google.calls), calls)

    def test_a_failed_sync_backs_off(self) -> None:
        self.env.settings.flags["analytics"] = True
        ch = self.connect()
        self.env.google.revoked.add("RT-Y")
        self.assertEqual(sync_due_analytics(self.env.platform), 0)
        self.env.clock.advance(hours=1)
        calls = len(self.env.google.calls)
        self.assertEqual(sync_due_analytics(self.env.platform), 0)
        self.assertEqual(len(self.env.google.calls), calls)   # waits out the back-off; never hammers Google

    def test_channel_connected_without_the_analytics_scope_is_told_to_reconnect(self) -> None:
        self.env.google.add_authorization("code-y", refresh_token="RT-Y", channels=[{"id": "UCyyyyyyyyyyyyyyyyyyyyyy", "title": "Chan Y", "handle": "@y"}],
                                          scope=" ".join(SCOPES[:2]))
        ch = self.connect()
        self.env.settings.flags["analytics"] = True
        r = self.c.get(f"/api/analytics?channelId={ch}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["connection"]["status"], "not_connected")
        self.assertEqual(sync_due_analytics(self.env.platform), 0)


if __name__ == "__main__":
    unittest.main()
