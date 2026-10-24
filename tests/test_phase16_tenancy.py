"""Phase 16: cross-tenant isolation. Workspace A tries to read/change every major resource of workspace B (guessed/known ids).
Expected: 403/404 and never any of B's data. Also covers background job execution and the admin user's normal endpoints."""

from __future__ import annotations

import unittest

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.jobs import JobRun, Worker
from saas.models import Asset, AutomationProfile, GenerationJob, Notification, Video
from saas.platform import notify


class CrossTenantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.a = self.env.signup("alice@example.com", workspace="A")
        self.b = self.env.signup("bob@example.com", workspace="B")
        self.ws_a, self.ws_b = self.env.workspace_id(self.a), self.env.workspace_id(self.b)
        for ws in (self.ws_a, self.ws_b):
            self.env.set_plan(ws, "pro")
        self.ch_b = self.env.add_channel(self.ws_b, "UCbbbbbbbbbbbbbbbbbbbbbb")
        self.topic_b = self.b.post("/api/topics", json={"title": "Bob's private topic about tides"}).json()["id"]
        self.job_b = self.b.post("/api/generate", json={"topicId": self.topic_b, "channelId": self.ch_b, "requestId": "bob-req-0001"}).json()
        Worker(self.env.platform, "w").run_once()
        self.video_b = self.b.get("/api/videos").json()[0]
        self.b.post(f"/api/videos/{self.video_b['id']}/approve")
        self.auto_b = self.b.post("/api/automation", json={"channelId": self.ch_b, "name": "Bob auto"}).json()["id"]
        with self.env.platform.db.session() as s:
            notify(s, self.ws_b, "video_ready", "Bob only", "secret body")
            self.notif_b = s.scalar(select(Notification.id).where(Notification.workspace_id == self.ws_b))
            self.asset_b = s.scalar(select(Asset).where(Asset.workspace_id == self.ws_b))

    def tearDown(self) -> None:
        self.env.close()

    def assertDenied(self, resp, label: str) -> None:
        self.assertIn(resp.status_code, (403, 404), f"{label}: {resp.status_code} {resp.text[:200]}")
        for secret in ("Bob's private topic", "Bob auto", "secret body", self.asset_b.storage_key):
            self.assertNotIn(secret, resp.text, label)

    def test_reads_are_denied(self) -> None:
        a = self.a
        self.assertDenied(a.get(f"/api/jobs/{self.job_b['id']}"), "job")
        self.assertDenied(a.get(f"/api/videos/{self.video_b['id']}"), "video")
        self.assertDenied(a.get(f"/api/analytics?channelId={self.ch_b}"), "analytics")
        for path in ("/api/topics", "/api/videos", "/api/jobs", "/api/channels", "/api/automation", "/api/notifications"):
            body = a.get(path).text
            for secret in (self.topic_b, self.video_b["id"], self.job_b["id"], self.ch_b, self.auto_b, "Bob's private topic"):
                self.assertNotIn(secret, body, path)

    def test_writes_are_denied(self) -> None:
        a = self.a
        self.assertDenied(a.post("/api/generate", json={"topicId": self.topic_b, "requestId": "steal-0000001"}), "generate with B topic")
        mine = a.post("/api/topics", json={"title": "Alice topic about volcanoes"}).json()["id"]
        self.assertDenied(a.post("/api/generate", json={"topicId": mine, "channelId": self.ch_b, "requestId": "steal-0000002"}), "generate to B channel")
        self.assertDenied(a.post(f"/api/jobs/{self.job_b['id']}/cancel"), "cancel")
        self.assertDenied(a.post(f"/api/jobs/{self.job_b['id']}/retry"), "retry")
        self.assertDenied(a.delete(f"/api/topics/{self.topic_b}"), "delete topic")
        self.assertDenied(a.post(f"/api/videos/{self.video_b['id']}/approve"), "approve")
        self.assertDenied(a.post(f"/api/videos/{self.video_b['id']}/publish", json={"title": "x", "requestId": "steal-0000003"}), "publish")
        self.assertDenied(a.patch(f"/api/channels/{self.ch_b}", json={"defaultVisibility": "public"}), "channel patch")
        self.assertDenied(a.post(f"/api/channels/{self.ch_b}/disconnect"), "disconnect")
        self.assertDenied(a.post(f"/api/channels/{self.ch_b}/reconnect"), "reconnect")
        self.assertDenied(a.post("/api/automation", json={"channelId": self.ch_b, "name": "hijack"}), "automation on B channel")
        self.assertDenied(a.post(f"/api/automation/{self.auto_b}/enabled", json={"enabled": True}), "enable B automation")
        self.assertDenied(a.post(f"/api/analytics/{self.ch_b}/sync"), "analytics sync")
        self.assertDenied(a.post(f"/api/notifications/{self.notif_b}/read"), "notification")
        with self.env.platform.db.session() as s:
            self.assertFalse(s.get(AutomationProfile, self.auto_b).enabled)
            self.assertIsNone(s.get(Video, self.video_b["id"]).youtube_video_id)

    def test_billing_is_scoped(self) -> None:
        bill_a = self.a.get("/api/billing").json()
        self.assertEqual(bill_a["videoCreditsUsed"], 0)   # B's committed credit is not counted for A
        self.assertEqual(self.b.get("/api/billing").json()["videoCreditsUsed"], 1)
        self.a.post("/api/billing/checkout", json={"plan": "creator"})
        self.assertEqual({c["workspace_id"] for c in self.env.stripe.checkouts}, {self.ws_a})

    def test_signed_file_links_are_bound_to_asset_and_workspace(self) -> None:
        url = self.video_b["videoUrl"]
        self.assertEqual(self.a.get(url).status_code, 200)   # a signed link is a bearer link: valid for whoever holds B's own URL
        forged = url.replace(f"ws={self.ws_b}", f"ws={self.ws_a}")
        self.assertDenied(self.a.get(forged), "forged workspace in signed link")
        mine = self.a.post("/api/topics", json={"title": "Alice topic about deserts"}).json()["id"]
        self.a.post("/api/generate", json={"topicId": mine, "requestId": "alice-req-001"})
        Worker(self.env.platform, "w").run_once()
        a_url = self.a.get("/api/videos").json()[0]["videoUrl"]
        a_asset = a_url.split("/api/files/")[1].split("?")[0]
        swapped = a_url.replace(a_asset, self.asset_b.id)   # A's signature with B's asset id
        self.assertDenied(self.a.get(swapped), "signature reuse for another asset")

    def test_background_job_cannot_load_other_tenant_data(self) -> None:
        mine = self.a.post("/api/topics", json={"title": "Alice topic about rivers"}).json()["id"]
        job = self.a.post("/api/generate", json={"topicId": mine, "requestId": "alice-req-002"}).json()
        with self.env.platform.db.session() as s:   # simulate a corrupted/forged row pointing at B's topic
            s.get(GenerationJob, job["id"]).topic_id = self.topic_b
        with self.env.platform.db.session() as s:
            row = s.get(GenerationJob, job["id"])
            row.attempt_id, row.lease_owner = "att", "w"
        with self.assertRaises(PermissionError):
            JobRun(self.env.platform, job["id"], "att", "w")

    def test_platform_admin_normal_endpoints_stay_scoped(self) -> None:
        self.env.settings.admin_emails = ["root@example.com"]
        admin = self.env.signup("root@example.com", workspace="Admin WS")
        self.assertFalse(admin.get("/api/auth/me").json()["isAdmin"])          # an unverified email never gets admin rights
        self.assertEqual(admin.get("/api/admin/overview").status_code, 404)
        self.env.verify_email("root@example.com")
        self.assertTrue(admin.get("/api/auth/me").json()["isAdmin"])
        self.assertDenied(admin.get(f"/api/videos/{self.video_b['id']}"), "admin via customer API")
        self.assertDenied(admin.get(f"/api/jobs/{self.job_b['id']}"), "admin via customer API")
        self.assertNotIn(self.topic_b, admin.get("/api/topics").text)
        detail = admin.get(f"/api/admin/jobs/{self.job_b['id']}")   # the explicit admin namespace works, audited and redacted
        self.assertEqual(detail.status_code, 200)
        self.assertNotIn("refresh-", detail.text)
        self.assertEqual(self.a.get("/api/admin/overview").status_code, 404)   # non-admins cannot even see the admin API


if __name__ == "__main__":
    unittest.main()
