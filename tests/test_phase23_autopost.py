"""Phase 23: scheduled videos post themselves to YouTube (auto-post per schedule, or after the customer's approval)."""

from __future__ import annotations

import unittest

from sqlalchemy import select

from tests.saas_helpers import SaasEnv


class AutoPostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("auto@example.com", workspace="Auto")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws)
        self.c.post("/api/topics", json={"title": "Why do leaves change color in autumn?"})

    def tearDown(self) -> None:
        self.env.close()

    # clock: Monday 15:00 UTC; publish Tuesdays 09:00 UTC with a 24 h lead -> production (Mon 09:00) is due now
    def schedule(self, auto: bool, ack: bool = True) -> dict:
        r = self.c.post("/api/automation", json={"channelId": self.ch, "name": "Tuesdays", "weekdays": ["TUE"], "publishTime": "09:00",
                                                  "timezone": "UTC", "autoPublish": auto, "acknowledgeAutoPublish": ack})
        self.assertEqual(r.status_code, 201, r.text)
        p = r.json()
        self.assertEqual(self.c.post(f"/api/automation/{p['id']}/enabled", json={"enabled": True}).status_code, 200)
        return p

    def produce(self) -> str:
        from saas.jobs import Worker
        from saas.models import GenerationJob
        from saas.scheduler import tick

        self.assertEqual(tick(self.env.platform)["created"], 1)
        Worker(self.env.platform, "w1").run_once()
        with self.env.platform.db.session() as s:
            return s.scalar(select(GenerationJob.video_id).where(GenerationJob.kind == "generate"))

    def run_uploads(self) -> None:
        from saas.jobs import Worker

        Worker(self.env.platform, "w1").run_once()

    def test_auto_publish_needs_the_warning_acknowledged(self) -> None:
        r = self.c.post("/api/automation", json={"channelId": self.ch, "name": "Weekly posts", "autoPublish": True})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "AUTO_PUBLISH_WARNING")

    def test_auto_schedule_approves_and_uploads_private_until_the_slot(self) -> None:
        self.schedule(auto=True)
        vid = self.produce()
        v = self.c.get(f"/api/videos/{vid}").json()
        self.assertTrue(v["accepted"])
        self.run_uploads()
        self.assertEqual(len(self.env.google.uploads), 1)
        status = self.env.google.uploads[0]["metadata"]["status"]
        self.assertEqual(status["privacyStatus"], "private")
        self.assertTrue(status["publishAt"].endswith("T09:00:00Z"))
        self.assertTrue(status["containsSyntheticMedia"])
        with self.env.platform.db.session() as s:
            from saas.models import AuditEvent

            self.assertTrue(s.scalar(select(AuditEvent.id).where(AuditEvent.action == "video.auto_accepted")))
        self.assertTrue(any("goes public" in n["body"] for n in self.c.get("/api/notifications").json()))

    def test_wait_schedule_holds_until_approved_then_uploads(self) -> None:
        self.schedule(auto=False)
        vid = self.produce()
        self.assertFalse(self.c.get(f"/api/videos/{vid}").json()["accepted"])
        self.run_uploads()
        self.assertEqual(self.env.google.uploads, [])
        r = self.c.post(f"/api/videos/{vid}/approve").json()
        self.assertIn("goes public", r["autopostMessage"])
        self.run_uploads()
        self.assertEqual(len(self.env.google.uploads), 1)
        self.assertIn("publishAt", self.env.google.uploads[0]["metadata"]["status"])

    def test_late_approval_posts_public_right_away(self) -> None:
        self.schedule(auto=False)
        vid = self.produce()
        self.env.clock.advance(days=1)   # past Tuesday 09:00
        self.c.post(f"/api/videos/{vid}/approve")
        self.run_uploads()
        status = self.env.google.uploads[0]["metadata"]["status"]
        self.assertEqual(status["privacyStatus"], "public")
        self.assertNotIn("publishAt", status)

    def test_a_failed_check_is_retried_by_the_scheduler_and_told_once(self) -> None:
        from unittest.mock import patch

        from saas.scheduler import tick

        self.schedule(auto=True)
        with patch("saas.publishing.Q.can_afford_upload", return_value=False):   # out of YouTube quota for today
            self.produce()
            tick(self.env.platform)
            self.run_uploads()
        self.assertEqual(self.env.google.uploads, [])
        notes = [n for n in self.c.get("/api/notifications").json() if n["title"] == "A scheduled video was not posted yet"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(tick(self.env.platform)["posted"], 1)
        self.run_uploads()
        self.assertEqual(len(self.env.google.uploads), 1)
        self.assertEqual(tick(self.env.platform)["posted"], 0)   # never a second upload

    def test_manual_videos_are_never_auto_posted(self) -> None:
        from saas.scheduler import tick

        vid = self.env.ready_video(self.c, self.ch)
        self.assertIsNone(self.c.get(f"/api/videos/{vid}").json().get("autopostMessage"))
        tick(self.env.platform)
        self.run_uploads()
        self.assertEqual(self.env.google.uploads, [])

    def test_schedule_listing_toggle_and_delete(self) -> None:
        p = self.schedule(auto=False)
        self.produce()
        a = self.c.get("/api/automation").json()
        row = a["profiles"][0]
        self.assertFalse(row["autoPublish"])
        self.assertEqual(len(row["upcoming"]), 3)
        self.assertEqual(row["recent"][0]["status"], "queued")
        self.assertTrue(row["recent"][0]["videoId"])
        self.assertEqual(self.c.patch(f"/api/automation/{p['id']}", json={"autoPublish": True}).status_code, 409)
        self.assertTrue(self.c.patch(f"/api/automation/{p['id']}", json={"autoPublish": True, "acknowledgeAutoPublish": True}).json()["autoPublish"])
        self.assertEqual(self.c.delete(f"/api/automation/{p['id']}").status_code, 200)
        self.assertEqual(self.c.get("/api/automation").json()["profiles"], [])


if __name__ == "__main__":
    unittest.main()
