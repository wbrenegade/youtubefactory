"""Phase 17: real SaaS publishing flow (PublishAttempt state machine) against the test Google fake.

Covers: upload metadata (made-for-kids, synthetic media, category, tags, thumbnail), channel identity re-check, ambiguous uploads
and RECONCILE UPLOAD, scheduled publishing validation, duplicate protection, cancellation, quota accounting, environment allow/block
lists and crash recovery during an upload. No network: the fake records what would have been sent to YouTube."""

from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.jobs import Worker
from saas.models import ApiUsage, AuditEvent, GenerationJob, Notification, PublishAttempt, Video

YT = "UCpubXXXXXXXXXXXXXXXXXXX"


class PublishingBase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("p@example.com", workspace="P")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, YT)
        self.video = self.env.ready_video(self.c, self.ch)

    def tearDown(self) -> None:
        self.env.close()

    def publish(self, rid: str, **extra):
        body = {"title": "Dripping faucet", "visibility": "private", "requestId": rid, **extra}
        return self.c.post(f"/api/videos/{self.video}/publish", json=body)

    def run_worker(self) -> None:
        Worker(self.env.platform, "w").run_once()

    def attempts(self) -> list[dict]:
        return self.c.get(f"/api/videos/{self.video}/publish-attempts").json()


class UploadTests(PublishingBase):
    def test_publish_now_sends_complete_metadata_and_records_the_attempt(self) -> None:
        self.c.patch(f"/api/channels/{self.ch}", json={"madeForKids": True})
        r = self.publish("pub-0001", visibility="unlisted", tags=["faucet", "plumbing<script>", "faucet"], categoryId="26",
                         description="How a cartridge wears out.", containsSyntheticMedia=True)
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(r.json()["publishAttempt"]["state"], "QUEUED")
        self.run_worker()
        up = self.env.google.uploads[0]["metadata"]
        self.assertEqual(up["snippet"]["title"], "Dripping faucet")
        self.assertEqual(up["snippet"]["categoryId"], "26")
        self.assertEqual(up["snippet"]["tags"], ["faucet", "plumbingscript"])       # cleaned + de-duplicated
        self.assertEqual(up["status"], {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": True, "containsSyntheticMedia": True})
        self.assertIn("fakeVid0001", self.env.google.thumbnails)                      # custom thumbnail set after the upload
        att = self.attempts()[0]
        self.assertEqual((att["state"], att["youtubeVideoId"]), ("PUBLISHED", "fakeVid0001"))
        self.assertIsNotNone(att["startedAt"])
        self.assertIsNotNone(att["finishedAt"])
        v = self.c.get(f"/api/videos/{self.video}").json()
        self.assertEqual((v["status"], v["youtubeVideoId"]), ("published", "fakeVid0001"))

    def test_synthetic_media_can_be_declared_false_but_is_always_explicit(self) -> None:
        self.publish("pub-0002", containsSyntheticMedia=False)
        self.run_worker()
        st = self.env.google.uploads[0]["metadata"]["status"]
        self.assertIs(st["containsSyntheticMedia"], False)
        self.assertIs(st["selfDeclaredMadeForKids"], False)

    def test_authenticated_channel_is_rechecked_before_every_upload(self) -> None:
        self.env.google.refresh_tokens[f"refresh-{YT}"] = {"channels": [{"id": "UCsomebodyElseXXXXXXXXXX"}]}
        self.assertEqual(self.publish("pub-0003").status_code, 202)
        self.run_worker()
        self.assertNotIn("upload", self.env.google.calls)                             # nothing was sent
        att = self.attempts()[0]
        self.assertEqual(att["state"], "FAILED")
        self.assertIn("not this channel", att["diagnostic"])
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "ready")
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(GenerationJob.state).where(GenerationJob.kind == "publish")), "NEEDS_ATTENTION")
            self.assertIsNotNone(s.scalar(select(AuditEvent.id).where(AuditEvent.action == "publish.channel_mismatch")))

    def test_quota_units_are_counted_per_method(self) -> None:
        self.publish("pub-0004")
        self.run_worker()
        with self.env.platform.db.session() as s:
            rows = {r.method: (r.calls, r.units) for r in s.scalars(select(ApiUsage))}
        self.assertEqual(rows["videos.insert"], (1, 1))      # 2026 model: its own Video Uploads bucket, 1 per call
        self.assertEqual(rows["thumbnails.set"], (1, 50))
        self.assertEqual(rows["channels.list"], (1, 1))
        self.assertEqual(rows["videos.list"], (1, 1))
        admin = self.env.admin()
        q = admin.get("/api/admin/quota").json()
        self.assertEqual(q["buckets"]["video_uploads"]["used"], 1)
        self.assertEqual(q["buckets"]["general"]["used"], 52)   # channels.list + thumbnails.set + videos.list, never mixed with uploads
        self.assertEqual(q["buckets"]["search"]["used"], 0)
        self.assertEqual(q["buckets"]["general"]["reserved"], 0)   # the reservation was settled when the upload finished
        self.assertIn("ESTIMATE", q["label"])
        self.assertEqual(q["warnings"], [])

    def test_quota_exhaustion_blocks_new_uploads_and_warns_admins(self) -> None:
        self.env.settings.youtube_quota_uploads_per_day = 1     # the Video Uploads bucket allows one upload today
        self.publish("pub-0005")
        self.run_worker()
        r = self.c.post(f"/api/videos/{self.env.ready_video(self.c, self.ch, title='Why does my sink gurgle after draining?')}/publish",
                        json={"title": "Gurgling sink", "requestId": "pub-0006"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "CHECKLIST")
        self.assertEqual(r.json()["detail"]["items"][0]["key"], "quota")
        q = self.env.admin().get("/api/admin/quota").json()
        self.assertTrue(q["warnings"])

    def test_upload_rejected_before_any_byte_is_a_clean_failure(self) -> None:
        from saas.youtube import UploadRejected

        self.env.google.upload_error = UploadRejected("403 forbidden at session start")
        self.publish("pub-0007")
        self.run_worker()
        self.assertEqual(self.attempts()[0]["state"], "FAILED")
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "ready")
        self.env.google.upload_error = None
        self.env.clock.advance(minutes=1)
        self.assertEqual(self.publish("pub-0008").status_code, 202)                   # a clean failure may be tried again
        self.run_worker()
        self.assertEqual(self.attempts()[0]["state"], "PUBLISHED")

    def test_missing_thumbnail_permission_does_not_fail_the_upload(self) -> None:
        self.env.google.thumbnail_error = RuntimeError("thumbnail not set (403 forbidden)")
        self.publish("pub-0009")
        self.run_worker()
        att = self.attempts()[0]
        self.assertEqual(att["state"], "PUBLISHED")
        self.assertIn("thumbnail", att["diagnostic"])


class ScheduleTests(PublishingBase):
    def test_scheduled_upload_is_private_until_publish_at(self) -> None:
        # clock: Mon 2026-11-02 15:00 UTC. 09:00 Los Angeles on Nov 3 (PST, after DST ended) = 17:00 UTC.
        r = self.publish("sch-0001", visibility="public", publishAt="2026-11-03T09:00", timezone="America/Los_Angeles")
        self.assertEqual(r.status_code, 202, r.text)
        self.run_worker()
        st = self.env.google.uploads[0]["metadata"]["status"]
        self.assertEqual((st["privacyStatus"], st["publishAt"]), ("private", "2026-11-03T17:00:00Z"))
        att = self.attempts()[0]
        self.assertEqual(att["state"], "SCHEDULED")
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(Notification.kind).where(Notification.kind == "scheduled_publish")), "scheduled_publish")

    def test_schedule_must_be_in_the_future(self) -> None:
        for when in ("2026-11-01T09:00", "2026-11-02T15:05"):       # past; 5 minutes ahead (minimum is 15)
            r = self.publish("sch-" + when[-5:].replace(":", "") + when[8:10], publishAt=when, timezone="UTC")
            self.assertEqual(r.status_code, 409, when)
            self.assertEqual(r.json()["detail"]["items"][0]["key"], "schedule")
        self.assertEqual(self.publish("sch-bad-tz1", publishAt="2026-11-05T09:00", timezone="Mars/Olympus").status_code, 422)
        self.assertEqual(self.publish("sch-bad-dt1", publishAt="tomorrow", timezone="UTC").status_code, 422)
        self.assertEqual(self.env.google.uploads, [])

    def test_worker_refuses_a_schedule_that_passed_while_queued(self) -> None:
        self.assertEqual(self.publish("sch-0002", publishAt="2026-11-02T16:00", timezone="UTC").status_code, 202)
        self.env.clock.advance(hours=2)
        self.run_worker()
        self.assertEqual(self.attempts()[0]["state"], "FAILED")
        self.assertEqual(self.env.google.uploads, [])


class DuplicateAndCancelTests(PublishingBase):
    def test_same_request_twice_creates_one_upload(self) -> None:
        a, b = self.publish("dup-0001").json(), self.publish("dup-0001").json()
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(self.publish("dup-0002").status_code, 409)                  # already being posted
        self.run_worker()
        self.run_worker()
        self.assertEqual(self.env.google.calls.count("upload"), 1)
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual(self.publish("dup-0003").status_code, 409)                  # already posted

    def test_queued_upload_can_be_canceled_and_started_again(self) -> None:
        att = self.publish("can-0001").json()["publishAttempt"]
        r = self.c.post(f"/api/publish-attempts/{att['id']}/cancel")
        self.assertEqual(r.json()["state"], "CANCELED")
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "ready")
        self.run_worker()
        self.assertEqual(self.env.google.uploads, [])
        self.env.clock.advance(minutes=1)
        self.assertEqual(self.publish("can-0002").status_code, 202)
        self.run_worker()
        self.assertEqual(self.attempts()[0]["state"], "PUBLISHED")
        self.assertEqual(self.c.post(f"/api/publish-attempts/{self.attempts()[0]['id']}/cancel").status_code, 409)

    def test_disconnecting_the_channel_cancels_queued_uploads_only(self) -> None:
        self.publish("dis-0001")
        self.c.post(f"/api/channels/{self.ch}/disconnect")
        self.assertEqual(self.attempts()[0]["state"], "CANCELED")
        self.run_worker()
        self.assertEqual(self.env.google.uploads, [])

    def test_environment_allow_and_block_lists(self) -> None:
        self.env.settings.youtube_blocked_channel_ids = [YT]
        r = self.publish("env-0001")
        self.assertEqual((r.status_code, r.json()["detail"]["items"][0]["key"]), (409, "channel_allowed"))
        self.env.settings.youtube_blocked_channel_ids = []
        self.env.settings.youtube_mode = "real_test"          # REAL TEST YOUTUBE: only allow-listed test channels
        self.assertEqual(self.publish("env-0002").json()["detail"]["items"][0]["key"], "channel_allowed")
        self.env.settings.youtube_real_test_channel_ids = [YT]
        self.assertEqual(self.publish("env-0003").status_code, 202)

    def test_publishing_disabled_by_enforcement(self) -> None:
        admin = self.env.admin()
        admin.post(f"/api/admin/workspaces/{self.ws}/enforcement", json={"publishingDisabled": True, "reason": "policy review"})
        r = self.publish("enf-0001")
        self.assertEqual((r.status_code, r.json()["detail"]["items"][0]["key"]), (409, "publishing_enabled"))


class AmbiguityTests(PublishingBase):
    def ambiguous(self, *, lands: bool) -> dict:
        self.env.google.upload_error = TimeoutError("connection reset after the last chunk")
        self.env.google.upload_lands_anyway = lands
        job = self.publish("amb-0001").json()
        self.run_worker()
        self.env.google.upload_error = None
        att = self.attempts()[0]
        self.assertEqual(att["state"], "AMBIGUOUS")
        self.assertTrue(att["canReconcile"])
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "publish_unknown")
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 409)     # never retried automatically or by "retry"
        self.assertEqual(self.publish("amb-0002").status_code, 409)
        Worker(self.env.platform, "w2").run_once()
        self.assertEqual(self.env.google.calls.count("upload"), 1)
        return att

    def test_reconcile_finds_the_upload_on_the_channel(self) -> None:
        att = self.ambiguous(lands=True)
        r = self.c.post(f"/api/publish-attempts/{att['id']}/reconcile", json={"action": "check"}).json()
        self.assertEqual(r["result"], "linked")
        self.assertEqual((r["attempt"]["state"], r["attempt"]["youtubeVideoId"]), ("PUBLISHED", "fakeVid0001"))
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["youtubeVideoId"], "fakeVid0001")
        self.assertEqual(self.publish("amb-0003").status_code, 409)                         # it IS on YouTube: no second upload

    def test_reconcile_not_found_then_customer_confirms_not_uploaded(self) -> None:
        att = self.ambiguous(lands=False)
        r = self.c.post(f"/api/publish-attempts/{att['id']}/reconcile", json={"action": "check"}).json()
        self.assertEqual(r["result"], "not_found")
        r = self.c.post(f"/api/publish-attempts/{att['id']}/reconcile", json={"action": "not_uploaded"}).json()
        self.assertEqual(r["attempt"]["state"], "FAILED")
        self.assertIn("not on YouTube", r["attempt"]["reconciliation"])
        self.env.clock.advance(minutes=1)
        self.assertEqual(self.publish("amb-0004").status_code, 202)                         # only now may a new attempt start
        self.run_worker()
        self.assertEqual(self.attempts()[0]["state"], "PUBLISHED")

    def test_link_requires_a_video_verified_on_this_channel(self) -> None:
        att = self.ambiguous(lands=False)
        url = f"/api/publish-attempts/{att['id']}/reconcile"
        self.assertEqual(self.c.post(url, json={"action": "link", "youtubeVideoId": "fakeVid9999"}).status_code, 409)
        self.assertEqual(self.c.post(url, json={"action": "link", "youtubeVideoId": "bad id!"}).status_code, 422)
        self.assertEqual(self.c.post(url, json={"action": "explode"}).status_code, 422)

    def test_other_tenants_cannot_see_or_reconcile(self) -> None:
        att = self.ambiguous(lands=True)
        other = self.env.signup("o@example.com", workspace="O")
        for path in (f"/api/publish-attempts/{att['id']}/reconcile", f"/api/publish-attempts/{att['id']}/cancel"):
            self.assertEqual(other.post(path, json={"action": "check"}).status_code, 404)
        self.assertEqual(other.get(f"/api/videos/{self.video}/publish-attempts").status_code, 404)

    def test_reconcile_only_for_uncertain_attempts(self) -> None:
        self.publish("okay-0001")
        self.run_worker()
        aid = self.attempts()[0]["id"]
        self.assertEqual(self.c.post(f"/api/publish-attempts/{aid}/reconcile", json={"action": "not_uploaded"}).status_code, 409)

    def test_worker_crash_during_upload_marks_the_attempt_ambiguous(self) -> None:
        self.publish("crash-001")
        with self.env.platform.db.session() as s:   # simulate: the worker committed UPLOADING, sent bytes, then died
            job = s.scalar(select(GenerationJob).where(GenerationJob.kind == "publish"))
            job.state, job.paid_stage_in_flight, job.lease_owner = "PUBLISHING", "UPLOAD", "dead-worker"
            job.lease_expires_at = self.env.clock() - timedelta(minutes=1)
            s.scalar(select(PublishAttempt)).state = "UPLOADING"
        Worker(self.env.platform, "w").recover_stale()
        self.assertEqual(self.attempts()[0]["state"], "AMBIGUOUS")
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(Video.status)), "publish_unknown")


if __name__ == "__main__":
    unittest.main()
