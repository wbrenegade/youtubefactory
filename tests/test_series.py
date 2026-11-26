"""Series (2026-11-26): a whole run of videos on one theme, made and posted on a schedule (saas/series.py)."""

from __future__ import annotations

import io
import json
import unittest
from datetime import datetime, timezone

from PIL import Image
from sqlalchemy import select

from tests.saas_helpers import SaasEnv


def image_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1920, 1080), (30, 90, 200)).save(buf, "PNG")
    return buf.getvalue()


class FakePlanner:
    """Plans 'Episode idea N' in turn; `queue` overrides the next answers (to test repeats); `fail` raises."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.queue: list[str] = []
        self.n = 0
        self.fail = False

    def __call__(self, *, workspace_id: str, prompt: str) -> tuple[str, float]:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("no model configured")
        if self.queue:
            return self.queue.pop(0), 0.001
        self.n += 1
        ideas = ["How were the Egyptian pyramids built?", "Why did Roman concrete last so long?", "How did the Inca build without mortar?",
                 "What powered the Antikythera mechanism?", "How was the Great Wall of China supplied?", "Why do Greek temples have curved floors?",
                 "How did Persian qanats carry water uphill?", "What made Damascus steel so strong?", "How did Polynesians navigate the Pacific?",
                 "How was Stonehenge raised?", "What kept Angkor Wat from flooding?", "How did Maya astronomers track Venus?"]
        return ideas[(self.n - 1) % len(ideas)], 0.001


class SeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.planner = FakePlanner()
        self.env.platform.episode_planner = self.planner
        self.c = self.env.signup("series@example.com", workspace="Series")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws)

    def tearDown(self) -> None:
        self.env.close()

    # clock: Monday 2026-11-02 15:00 UTC
    def create(self, **kw) -> dict:
        body = {"channelId": self.ch, "name": "Ancient engineering", "theme": "How ancient civilisations built things", "count": 3,
                "schedule": {"frequency": "daily", "publishTimes": ["09:00"], "timezone": "UTC"}, "start": True, **kw}
        r = self.c.post("/api/series", json=body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def run_all(self) -> None:
        from saas.jobs import Worker

        w = Worker(self.env.platform, "w1")
        while w.run_once():
            pass
        self.assertEqual(self.c.get("/api/series").status_code, 200)   # also keeps the login alive while the test clock jumps ahead

    def tick(self) -> dict:
        from saas.scheduler import tick

        return tick(self.env.platform)

    def series(self, sid: str) -> dict:
        return next(x for x in self.c.get("/api/series").json()["series"] if x["id"] == sid)

    # ------------------------------------------------------------ creating
    def test_validation(self) -> None:
        bad = [({"count": 0}, 422), ({"schedule": {"frequency": "daily", "publishTimes": ["25:00"]}}, 422),
               ({"schedule": {"frequency": "daily", "publishTimes": ["01:00", "02:00", "03:00", "04:00", "05:00"]}}, 422),
               ({"schedule": {"frequency": "weekdays", "weekdays": [], "publishTimes": ["09:00"]}}, 422),
               ({"autoTitle": False, "titleTemplate": "Same title every time"}, 422),
               ({"autoDescription": False, "description": "  "}, 422),
               ({"autoThumbnail": False}, 422),
               ({"autoPublish": True}, 409)]
        for extra, code in bad:
            body = {"channelId": self.ch, "name": "S", "theme": "Volcanoes", **extra}
            body["name"] = "Series"
            self.assertEqual(self.c.post("/api/series", json=body).status_code, code, extra)

    def test_only_creator_and_pro_can_make_a_series(self) -> None:
        for plan, code in (("free_trial", 403), ("starter", 403), ("creator", 201), ("pro", 201)):
            self.env.set_plan(self.ws, plan)
            r = self.c.post("/api/series", json={"channelId": self.ch, "name": f"Series {plan}", "theme": "Volcanoes"})
            self.assertEqual(r.status_code, code, plan)
        self.env.set_plan(self.ws, "starter")
        allowed = self.c.get("/api/series").json()["allowed"]
        self.assertEqual((allowed["ok"], allowed["code"]), (False, "PLAN"))

    def test_series_is_listed_apart_from_schedules(self) -> None:
        s = self.create(start=False)
        self.assertFalse(s["enabled"])
        self.assertEqual((s["count"], s["made"], s["remaining"]), (3, 0, 3))
        self.assertEqual(self.c.get("/api/automation").json()["profiles"], [])
        self.assertEqual(len(self.c.get("/api/series").json()["series"]), 1)

    # ------------------------------------------------------------ making episodes
    def test_episodes_are_planned_by_the_worker_and_never_repeat(self) -> None:
        from saas.models import Topic, Video

        s = self.create()
        self.assertEqual(self.tick()["created"], 1)          # Tuesday 09:00 is due (24 h lead)
        self.assertEqual(self.c.get("/api/topics").json(), [])   # episodes stay out of the topic list
        self.run_all()
        self.env.clock.advance(days=1)
        self.tick()
        self.run_all()
        with self.env.platform.db.session() as db:
            topics = db.scalars(select(Topic).where(Topic.series_id == s["id"]).order_by(Topic.episode)).all()
            self.assertEqual([t.episode for t in topics], [1, 2])
            self.assertTrue(all(t.source == "series" for t in topics))
            titles = [t.title for t in topics]
            self.assertEqual(len(set(titles)), 2)
            self.assertEqual(sorted(db.scalars(select(Video.title)).all()), sorted(titles))
        self.assertIn("How ancient civilisations built things", self.planner.prompts[0])
        self.assertIn(titles[0], self.planner.prompts[1])       # the second episode is planned knowing the first
        got = self.series(s["id"])
        self.assertEqual((got["made"], got["remaining"]), (2, 1))
        self.assertEqual([e["episode"] for e in got["episodes"]], [2, 1])
        self.assertTrue(all(e["videoStatus"] == "ready" for e in got["episodes"]))

    def test_a_repeated_idea_is_asked_for_again(self) -> None:
        from saas.models import Topic

        self.c.post("/api/topics", json={"title": "Why do volcanoes erupt?"})
        self.create()
        self.planner.queue = ["Why do volcanoes erupt?"]
        self.tick()
        self.run_all()
        self.assertIn("Why do volcanoes erupt?", self.planner.prompts[1])
        with self.env.platform.db.session() as db:
            self.assertNotEqual(db.scalar(select(Topic.title).where(Topic.episode == 1)), "Why do volcanoes erupt?")

    def test_planning_failure_returns_the_credit_and_try_again_works(self) -> None:
        from saas.models import GenerationJob, Topic

        self.create()
        self.planner.fail = True
        self.tick()
        self.run_all()
        with self.env.platform.db.session() as db:
            job = db.scalar(select(GenerationJob))
            self.assertEqual(job.state, "NEEDS_ATTENTION")
            self.assertIn(job.credit_state, ("none", "released"))
            job_id = job.id
        self.planner.fail = False
        self.assertEqual(self.c.post(f"/api/jobs/{job_id}/retry").status_code, 200)
        self.run_all()
        with self.env.platform.db.session() as db:
            self.assertEqual(db.get(GenerationJob, job_id).state, "READY")
            self.assertEqual(db.scalar(select(Topic.source)), "series")

    # ------------------------------------------------------------ length
    def test_a_numbered_series_stops_by_itself(self) -> None:
        s = self.create(count=2, schedule={"frequency": "daily", "publishTimes": ["09:00", "18:00"], "timezone": "UTC"})
        self.assertEqual(s["schedule"]["production_lead_hours"], 8)   # several posts a day: each starts closer to its post
        for _ in range(4):
            self.tick()
            self.run_all()
            self.env.clock.advance(hours=12)
        got = self.series(s["id"])
        self.assertEqual(got["made"], 2)
        self.assertFalse(got["enabled"])
        self.assertIn("Series finished", got["statusReason"])
        self.assertTrue(any(n["title"] == "Your series is finished" for n in self.c.get("/api/notifications").json()))
        r = self.c.post(f"/api/automation/{s['id']}/enabled", json={"enabled": True})
        self.assertEqual(r.status_code, 409)
        # more videos: raise the number, switch it on again
        self.assertEqual(self.c.patch(f"/api/series/{s['id']}", json={"count": 3}).json()["remaining"], 1)
        self.assertEqual(self.c.post(f"/api/automation/{s['id']}/enabled", json={"enabled": True}).status_code, 200)
        self.assertIsNone(self.series(s["id"])["statusReason"])

    def test_keep_going_runs_until_stopped(self) -> None:
        s = self.create(count=None, schedule={"frequency": "daily", "publishTimes": ["09:00", "21:00"], "timezone": "UTC"})
        self.assertIsNone(s["remaining"])
        for _ in range(6):
            self.tick()
            self.run_all()
            self.env.clock.advance(hours=12)
        self.assertGreaterEqual(self.series(s["id"])["made"], 5)
        self.assertTrue(self.series(s["id"])["enabled"])
        self.c.post(f"/api/automation/{s['id']}/enabled", json={"enabled": False})
        made = self.series(s["id"])["made"]
        for _ in range(4):
            self.env.clock.advance(hours=12)
            self.assertEqual(self.tick()["created"], 0)
            self.run_all()
        self.assertEqual(self.series(s["id"])["made"], made)

    def test_switching_on_never_reports_earlier_posts_as_missed(self) -> None:
        from saas.models import AutomationSlot

        self.create(schedule={"frequency": "daily", "publishTimes": ["06:00", "10:00", "14:00"], "timezone": "UTC"})
        self.tick()
        with self.env.platform.db.session() as db:
            self.assertEqual(db.scalars(select(AutomationSlot.status).where(AutomationSlot.status == "missed")).all(), [])

    def test_weekly_and_every_n_days_slots(self) -> None:
        from saas.series import compute_slots

        now = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
        weekly = {"id": "p", "schedule": {"frequency_type": "weekdays", "weekdays": ["SAT"], "publish_time": "10:00", "publish_times": ["10:00"],
                                         "timezone": "UTC", "production_lead_hours": 24}}
        got = [x["scheduled_publish_utc"] for x in compute_slots(weekly, now_utc=now, max_slots=2)]
        self.assertEqual(got, ["2026-11-07T10:00:00Z", "2026-11-14T10:00:00Z"])
        twice = {"id": "p", "schedule": {"frequency_type": "daily", "weekdays": [], "publish_time": "09:00", "publish_times": ["09:00", "18:00"],
                                        "timezone": "UTC", "production_lead_hours": 8}}
        got = [x["scheduled_publish_utc"] for x in compute_slots(twice, now_utc=now, max_slots=3)]
        self.assertEqual(got, ["2026-11-02T18:00:00Z", "2026-11-03T09:00:00Z", "2026-11-03T18:00:00Z"])
        r = self.c.post("/api/series", json={"channelId": self.ch, "name": "Every other day", "theme": "Rivers",
                                              "schedule": {"frequency": "every_n_days", "everyNDays": 2, "publishTimes": ["09:00"], "timezone": "UTC"}})
        self.assertEqual(r.json()["schedule"]["start_date"], "2026-11-02")

    # ------------------------------------------------------------ the customer's own title, description and cover
    def test_own_title_description_and_cover(self) -> None:
        from saas.models import Asset, Video

        up = self.c.post("/api/uploads?kind=image", content=image_bytes(), headers={"x-file-name": "cover.png"}).json()["id"]
        s = self.create(autoTitle=False, titleTemplate="{series} #{n}: {topic}", autoDescription=False,
                        description="Episode {n} of {series}. Subscribe for more!", autoThumbnail=False, coverUploadId=up)
        self.assertTrue(s["coverUrl"])
        self.tick()
        self.run_all()
        with self.env.platform.db.session() as db:
            v = db.scalar(select(Video))
            self.assertTrue(v.title.startswith("Ancient engineering #1: How were the Egyptian pyramids built?"))
            thumb = db.get(Asset, v.thumbnail_asset_id)
            self.assertEqual(thumb.original_name, "custom-thumbnail")
            from saas.autopost import upload_fields

            title, description, _ = upload_fields(self.env.platform, db, v)
            vid = v.id
        self.assertEqual(title, self.c.get(f"/api/videos/{vid}").json()["title"])
        self.assertEqual(description, "Episode 1 of Ancient engineering. Subscribe for more!")
        # Reset on the video page brings back the thumbnail FaceFree made
        self.assertEqual(self.c.delete(f"/api/videos/{vid}/thumbnail").status_code, 200)

    def test_auto_options_keep_factory_metadata(self) -> None:
        from saas.models import Asset, Video

        self.create()
        self.tick()
        self.run_all()
        with self.env.platform.db.session() as db:
            v = db.scalar(select(Video))
            self.assertIsNone(db.get(Asset, v.thumbnail_asset_id).original_name)
            from saas.autopost import upload_fields

            self.assertTrue(upload_fields(self.env.platform, db, v)[1].startswith("About "))

    def test_auto_post_series_uploads_on_schedule(self) -> None:
        self.create(autoPublish=True, acknowledgeAutoPublish=True)
        self.tick()
        self.run_all()
        self.assertEqual(len(self.env.google.uploads), 1)
        self.assertTrue(self.env.google.uploads[0]["metadata"]["status"]["publishAt"].endswith("T09:00:00Z"))

    def test_delete_removes_unmade_episodes_and_other_workspaces_are_refused(self) -> None:
        from saas.models import Topic

        s = self.create()
        other = self.env.signup("other@example.com", workspace="Other")
        self.assertEqual(other.patch(f"/api/series/{s['id']}", json={"count": 5}).status_code, 404)
        self.tick()   # episode 1 placeholder, job queued
        self.assertEqual(self.c.delete(f"/api/automation/{s['id']}").status_code, 200)
        self.run_all()   # the queued job: its series is gone
        with self.env.platform.db.session() as db:
            self.assertEqual(len(db.scalars(select(Topic)).all()), 1)   # in production when deleted: kept with its video

    def test_plan_prompt_mentions_the_length(self) -> None:
        from saas.series import plan_prompt

        self.assertIn("episode 3 of 10", plan_prompt(series_name="S", theme="T", episode=3, total=10, previous=["a", "b"], avoid=[]))
        self.assertIn("keeps going", plan_prompt(series_name="S", theme="T", episode=3, total=None, previous=[], avoid=["x"]))


if __name__ == "__main__":
    unittest.main()
