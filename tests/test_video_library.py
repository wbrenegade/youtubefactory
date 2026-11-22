"""Video library: archive, folders and delete for queued, to-review and finished videos."""

from __future__ import annotations

import unittest

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.jobs import NeedsAttention, Worker
from saas.models import Asset, GenerationJob, Topic, Video


class LibraryBase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("owner@example.com", workspace="W")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.n = 0

    def tearDown(self) -> None:
        self.env.close()

    def queue(self) -> dict:
        self.n += 1
        t = self.c.post("/api/topics", json={"title": f"Why do onions make people cry? #{self.n}"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": t, "requestId": f"lib-{self.n:08d}"})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def credits_left(self) -> int:
        return self.c.get("/api/workspace").json()["usage"]["videoCreditsRemaining"]


class OrganizeTests(LibraryBase):
    def test_archive_and_unarchive(self) -> None:
        vid = self.env.ready_video(self.c, None, approve=False)
        r = self.c.patch(f"/api/videos/{vid}", json={"archived": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["archived"])
        self.assertTrue(self.c.get("/api/videos").json()[0]["archived"])
        self.assertEqual(self.c.get(f"/api/videos/{vid}").json()["status"], "ready")   # archiving changes nothing else
        self.assertFalse(self.c.patch(f"/api/videos/{vid}", json={"archived": False}).json()["archived"])

    def test_folder_set_cleaned_listed_and_cleared(self) -> None:
        a = self.env.ready_video(self.c, None, title="Why is the sky blue at noon?", approve=False)
        b = self.env.ready_video(self.c, None, title="Why do cats purr when happy?", approve=False)
        self.assertEqual(self.c.patch(f"/api/videos/{a}", json={"folder": "  Car   stuff "}).json()["folder"], "Car stuff")
        self.c.patch(f"/api/videos/{b}", json={"folder": "animals"})
        self.assertEqual(self.c.get("/api/video-folders").json(), ["animals", "Car stuff"])
        # sending only archived leaves the folder alone
        self.assertEqual(self.c.patch(f"/api/videos/{a}", json={"archived": True}).json()["folder"], "Car stuff")
        self.assertIsNone(self.c.patch(f"/api/videos/{a}", json={"folder": "   "}).json()["folder"])
        self.assertIsNone(self.c.patch(f"/api/videos/{b}", json={"folder": None}).json()["folder"])
        self.assertEqual(self.c.get("/api/video-folders").json(), [])

    def test_folder_name_is_capped(self) -> None:
        vid = self.env.ready_video(self.c, None, approve=False)
        self.assertEqual(len(self.c.patch(f"/api/videos/{vid}", json={"folder": "x" * 150}).json()["folder"]), 60)

    def test_queued_video_can_be_organized(self) -> None:
        job = self.queue()
        r = self.c.patch(f"/api/videos/{job['videoId']}", json={"folder": "Next week", "archived": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "generating")

    def test_other_workspace_cannot_touch_it(self) -> None:
        vid = self.env.ready_video(self.c, None, approve=False)
        other = self.env.signup("other@example.com", workspace="O")
        self.assertEqual(other.patch(f"/api/videos/{vid}", json={"archived": True}).status_code, 404)
        self.assertEqual(other.delete(f"/api/videos/{vid}").status_code, 404)
        self.assertEqual(other.get("/api/video-folders").json(), [])
        self.assertEqual(self.c.get(f"/api/videos/{vid}").status_code, 200)


class DeleteTests(LibraryBase):
    def test_delete_finished_video_removes_files(self) -> None:
        vid = self.env.ready_video(self.c, None)
        with self.env.platform.db.session() as s:
            keys = [a.storage_key for a in s.scalars(select(Asset).where(Asset.video_id == vid))]
            v = s.get(Video, vid)
            keys += [s.get(Asset, x).storage_key for x in (v.video_asset_id, v.thumbnail_asset_id) if x]
        self.assertTrue(keys)
        self.assertTrue(any(self.env.platform.storage.exists(k) for k in keys))
        left = self.credits_left()
        r = self.c.delete(f"/api/videos/{vid}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["canceled"])
        self.assertEqual(self.c.get(f"/api/videos/{vid}").status_code, 404)
        self.assertEqual(self.c.get("/api/videos").json(), [])
        self.assertFalse(any(self.env.platform.storage.exists(k) for k in keys))
        self.assertEqual(self.credits_left(), left)   # a finished video's credit was spent; deleting it does not refund

    def test_delete_to_review_video(self) -> None:
        vid = self.env.ready_video(self.c, None, approve=False)
        self.assertEqual(self.c.delete(f"/api/videos/{vid}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/videos/{vid}").status_code, 404)

    def test_delete_queued_video_cancels_job_and_frees_topic(self) -> None:
        before = self.credits_left()
        job = self.queue()
        r = self.c.delete(f"/api/videos/{job['videoId']}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["canceled"])
        with self.env.platform.db.session() as s:
            j = s.get(GenerationJob, job["id"])
            self.assertEqual(j.state, "CANCELED")
            self.assertEqual(s.get(Topic, j.topic_id).status, "ready")
        self.assertEqual(self.credits_left(), before)
        self.assertIsNone(Worker(self.env.platform, "w-lib").run_once())   # nothing left to make

    def test_delete_stopped_video_drops_it(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "SCRIPTING", NeedsAttention("Script problem", "The script needs a look.")
        job = self.queue()
        Worker(self.env.platform, "w-lib").run_once()
        self.assertIn(self.c.get(f"/api/jobs/{job['id']}").json()["state"], ("FAILED", "NEEDS_ATTENTION"))
        r = self.c.delete(f"/api/videos/{job['videoId']}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get(f"/api/jobs/{job['id']}").json()["state"], "CANCELED")

    def test_cannot_delete_while_being_made(self) -> None:
        job = self.queue()
        with self.env.platform.db.session() as s:
            s.get(GenerationJob, job["id"]).state = "RENDERING"
        r = self.c.delete(f"/api/videos/{job['videoId']}")
        self.assertEqual(r.status_code, 409)
        self.assertIn("Cancel it first", r.json()["detail"] if isinstance(r.json().get("detail"), str) else r.text)
        self.assertEqual(self.c.get(f"/api/videos/{job['videoId']}").status_code, 200)

    def test_cannot_delete_while_uploading(self) -> None:
        vid = self.env.ready_video(self.c, None)
        with self.env.platform.db.session() as s:
            s.get(Video, vid).status = "publishing"
        self.assertEqual(self.c.delete(f"/api/videos/{vid}").status_code, 409)


class BulkTests(LibraryBase):
    def test_bulk_archive_and_unarchive(self) -> None:
        a = self.env.ready_video(self.c, None, title="Why is the sky blue at noon?", approve=False)
        b = self.env.ready_video(self.c, None, title="Why do cats purr when happy?")
        r = self.c.post("/api/videos/bulk", json={"ids": [a, b, a], "action": "archive"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sorted(r.json()["done"]), sorted([a, b]))
        self.assertTrue(all(v["archived"] for v in self.c.get("/api/videos").json()))
        self.c.post("/api/videos/bulk", json={"ids": [a, b], "action": "unarchive"})
        self.assertFalse(any(v["archived"] for v in self.c.get("/api/videos").json()))

    def test_bulk_delete_skips_what_cannot_go_and_keeps_the_rest(self) -> None:
        done = self.env.ready_video(self.c, None)
        queued = self.queue()
        making = self.queue()
        with self.env.platform.db.session() as s:
            s.get(GenerationJob, making["id"]).state = "RENDERING"
        r = self.c.post("/api/videos/bulk", json={"ids": [done, queued["videoId"], making["videoId"], "nope"], "action": "delete"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(sorted(body["done"]), sorted([done, queued["videoId"]]))
        self.assertEqual(sorted(f["id"] for f in body["failed"]), sorted([making["videoId"], "nope"]))
        self.assertIn("Cancel it first", [f["message"] for f in body["failed"] if f["id"] == making["videoId"]][0])
        self.assertEqual([v["id"] for v in self.c.get("/api/videos").json()], [making["videoId"]])
        self.assertEqual(self.c.get(f"/api/jobs/{queued['id']}").json()["state"], "CANCELED")

    def test_bulk_never_touches_another_workspace(self) -> None:
        vid = self.env.ready_video(self.c, None)
        other = self.env.signup("other@example.com", workspace="O")
        r = other.post("/api/videos/bulk", json={"ids": [vid], "action": "delete"})
        self.assertEqual(r.json()["done"], [])
        self.assertEqual(self.c.get(f"/api/videos/{vid}").status_code, 200)

    def test_bulk_rejects_unknown_action(self) -> None:
        vid = self.env.ready_video(self.c, None)
        self.assertEqual(self.c.post("/api/videos/bulk", json={"ids": [vid], "action": "publish"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
