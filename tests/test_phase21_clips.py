"""Phase 21: AI video clips (Kling or Seedance on fal.ai) animated from approved AI stills, with a monthly clip allowance on Creator/Pro."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from tests.saas_helpers import SaasEnv

DECLARED = {"license_name": "fal.ai generated output", "license_url": "https://fal.ai/terms", "commercial_use_status": "allowed"}


def png(path: Path, color: str = "teal") -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 64), color).save(path, format="PNG")
    return path


class FakeFal:
    """fal queue stand-in: submit returns status/response urls; `fail` scene ids error out while polling."""

    def __init__(self, *, fail: tuple[str, ...] = (), submit_error: str | None = None, never_done: bool = False) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.fail, self.submit_error, self.never_done = fail, submit_error, never_done

    def submit(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.submit_error:
            raise RuntimeError(self.submit_error)
        n = len(self.submitted)
        self.submitted.append({"endpoint": endpoint, "payload": payload})
        return {"request_id": f"r{n}", "status_url": f"s{n}", "response_url": f"o{n}"}

    def _scene(self, req: dict[str, Any]) -> str:
        return self.submitted[int(req["request_id"][1:])]["payload"]["prompt"]

    def status(self, req: dict[str, Any]) -> dict[str, Any]:
        if self.never_done:
            return {"status": "IN_PROGRESS"}
        if any(f in self._scene(req) for f in self.fail):
            return {"status": "COMPLETED", "error": "content policy"}
        return {"status": "COMPLETED"}

    def result(self, req: dict[str, Any]) -> dict[str, Any]:
        return {"video": {"url": f"https://v3.fal.media/files/{req['request_id']}.mp4"}}

    def download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\x00" * 2048)


class AnimateTests(unittest.TestCase):
    def _project(self, tmp: str, n: int = 5, *, declared: bool = True) -> Any:
        from scripts.youtube_factory.phase3.project import Project

        root = Path(tmp)
        pol = json.loads(Path("data/visual_policy.json").read_text(encoding="utf-8"))
        pol["providers"]["ai_video"]["license_declaration"] = DECLARED if declared else None
        pol.setdefault("review", {})["require_visual_review"] = False
        (root / "data").mkdir(parents=True, exist_ok=True)
        (root / "data" / "visual_policy.json").write_text(json.dumps(pol), encoding="utf-8")
        p = Project(root, "p")
        scenes = []
        for i in range(1, n + 1):
            sid = f"scene_{i:03d}"
            still = png(p.dir / "visuals" / "selected" / sid / f"{sid}.png")
            scenes.append({"scene_id": sid, "selected": {"origin": "ai_generated", "media_type": "image", "selected_path": str(still), "sha256": f"h{i}",
                                                         "provider": "ai_image", "provider_asset_id": sid, "ai_prompt": f"prompt for {sid}"}})
        scenes.append({"scene_id": "scene_web", "selected": {"origin": "web", "media_type": "image", "selected_path": str(still), "sha256": "w"}})
        (p.dir / "visuals" / "selection_report.json").write_text(json.dumps({"scenes": scenes}), encoding="utf-8")
        return p

    def _approve_all(self) -> Any:
        return patch("scripts.youtube_factory.visual_review_status", create=True), \
            patch("scripts.youtube_factory.visuals.visual_review.status_for", return_value="approved")

    def _animate(self, project: Any, client: Any, **kw: Any) -> dict[str, Any]:
        from scripts.youtube_factory.visuals.ai_clips import animate

        with patch("scripts.youtube_factory.visuals.visual_review.status_for", return_value="approved"), \
                patch("scripts.youtube_factory.visuals.manifest.write_manifest"):
            return animate(SimpleNamespace(root=project.root), project, client=client, progress=lambda m: None, sleep=lambda s: None, **kw)

    def test_kling_clips_spread_through_the_video_and_are_recorded_before_polling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=5)
            fal = FakeFal()
            r = self._animate(project, fal, model="kling", max_clips=3, budget=5.0)
            self.assertEqual(sorted(r["clips"]), ["scene_001", "scene_003", "scene_005"])   # the hook first, then spread evenly
            self.assertEqual((r["units"], r["spent"]), (3, 1.68))                  # 3 x 5 s x $0.112
            body = fal.submitted[0]["payload"]
            self.assertEqual(fal.submitted[0]["endpoint"], "fal-ai/kling-video/v3/pro/image-to-video")
            self.assertTrue(body["start_image_url"].startswith("data:image/jpeg;base64,"))
            self.assertFalse(body["generate_audio"])
            sel = {s["scene_id"]: s for s in json.loads((project.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))["scenes"]}
            anim = sel["scene_001"]["selected"]["animation"]
            self.assertEqual((anim["model"], anim["duration"], anim["source_image_sha256"]), ("kling", 5.0, "h1"))
            self.assertNotIn("animation", sel["scene_002"]["selected"])
            self.assertNotIn("animation", sel["scene_web"]["selected"])          # stock images are never animated
            spend = json.loads((project.dir / "visuals" / "ai_clip_spend.json").read_text(encoding="utf-8"))
            self.assertEqual((spend["total_usd"], spend["units"]), (1.68, 3))

    def test_seedance_uses_its_own_endpoint_and_four_units_per_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=2)
            fal = FakeFal()
            r = self._animate(project, fal, model="seedance", max_clips=2, budget=10.0)
            self.assertEqual(r["units"], 8)
            self.assertEqual(fal.submitted[0]["endpoint"], "bytedance/seedance-2.5/us/image-to-video")
            self.assertIn("image_url", fal.submitted[0]["payload"])
            self.assertEqual(fal.submitted[0]["payload"]["resolution"], "720p")

    def test_budget_limits_the_number_of_clips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=5)
            r = self._animate(project, FakeFal(), model="kling", max_clips=12, budget=1.5)
            self.assertEqual(len(r["clips"]), 2)    # $0.56 each

    def test_a_failed_clip_keeps_its_still_and_still_counts_as_charged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=2)
            r = self._animate(project, FakeFal(fail=("scene_002",)), model="kling", max_clips=2, budget=5.0)
            self.assertEqual(r["clips"], ["scene_001"])
            self.assertEqual(r["units"], 2)
            sel = json.loads((project.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))["scenes"]
            self.assertNotIn("animation", sel[1]["selected"])

    def test_clips_still_running_at_the_deadline_are_left_out(self) -> None:
        from scripts.youtube_factory.visuals.ai_clips import animate

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=1)
            ticks = iter([0.0, 0.0, 10_000.0, 10_000.0])
            with patch("scripts.youtube_factory.visuals.visual_review.status_for", return_value="approved"), \
                    patch("scripts.youtube_factory.visuals.manifest.write_manifest"):
                r = animate(SimpleNamespace(root=project.root), project, model="kling", max_clips=1, budget=5.0, client=FakeFal(never_done=True),
                            progress=lambda m: None, sleep=lambda s: None, clock=lambda: next(ticks))
            self.assertEqual((r["clips"], r["units"]), ([], 1))
            spend = json.loads((project.dir / "visuals" / "ai_clip_spend.json").read_text(encoding="utf-8"))
            self.assertEqual(spend["clips"][0]["status"], "timed_out")

    def test_a_refused_submit_is_not_charged_and_stops_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=3)
            locked = 'HTTP 403 for x: {"detail":"User is locked. Reason: Exhausted balance."}'   # production: an unfunded fal account
            with self.assertLogs("ytf.visuals.ai_clips", "INFO") as logs:
                r = self._animate(project, FakeFal(submit_error=locked), model="kling", max_clips=3, budget=5.0)
            self.assertEqual((r["units"], r["spent"], len(r["failed"])), (0, 0.0, 1))
            spend = json.loads((project.dir / "visuals" / "ai_clip_spend.json").read_text(encoding="utf-8"))
            self.assertIn("Exhausted balance", spend["refused"]["reason"])
            self.assertTrue(any("Exhausted balance" in line for line in logs.output))

    def test_a_balance_lock_while_clips_run_waits_for_them_and_tries_again(self) -> None:
        """Production: a funded fal account ($17.76 left) locked as "Exhausted balance" with clips queued; 8 of 12 scenes lost their clip."""
        locked = 'HTTP 403 for x: {"detail":"User is locked. Reason: Exhausted balance."}'

        class LockOnce(FakeFal):
            def __init__(self) -> None:
                super().__init__()
                self.locks, self.max_open, self.open = 1, 0, 0

            def submit(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
                if self.locks and self.submitted:
                    self.locks -= 1
                    raise RuntimeError(locked)
                self.open += 1
                self.max_open = max(self.max_open, self.open)
                return super().submit(endpoint, payload)

            def result(self, req: dict[str, Any]) -> dict[str, Any]:
                self.open -= 1
                return super().result(req)

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=5)
            fal = LockOnce()
            r = self._animate(project, fal, model="kling", max_clips=5, budget=5.0)
            self.assertEqual(sorted(r["clips"]), [f"scene_{i:03d}" for i in range(1, 6)])
            self.assertEqual((r["units"], r["failed"]), (5, []))
            self.assertLessEqual(fal.max_open, 2)                       # never more than max_in_flight queued at fal
            order = [s["payload"]["prompt"].split(".")[0][-9:] for s in fal.submitted]
            self.assertEqual(order[:3], ["scene_001", "scene_005", "scene_003"])   # a cut-short batch is still spread out

    def test_a_balance_lock_with_nothing_running_stops_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=3)
            fal = FakeFal(submit_error='HTTP 403 for x: {"detail":"User is locked. Reason: Exhausted balance."}')
            r = self._animate(project, fal, model="kling", max_clips=3, budget=5.0)
            self.assertEqual((r["clips"], r["units"], len(r["failed"])), ([], 0, 1))

    def test_one_refused_image_does_not_stop_the_others(self) -> None:
        class RefuseFirst(FakeFal):
            def submit(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
                if "scene_001" in payload["prompt"]:
                    raise RuntimeError("HTTP 422 for x: content policy")
                return super().submit(endpoint, payload)

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=3)
            r = self._animate(project, RefuseFirst(), model="kling", max_clips=3, budget=5.0)
            self.assertEqual(sorted(r["clips"]), ["scene_002", "scene_003"])

    def test_no_clips_until_the_owner_records_the_output_terms(self) -> None:
        from scripts.youtube_factory.visuals.ai_clips import ClipsRefused

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp, n=1, declared=False)
            with self.assertRaises(ClipsRefused):
                self._animate(project, FakeFal(), model="kling", max_clips=1, budget=5.0)

    def test_the_fal_key_is_never_sent_to_the_download_host(self) -> None:
        from scripts.youtube_factory.visuals.ai_clips import FalClient

        seen: list[dict[str, str]] = []

        def http(url: str, *, data: Any = None, headers: dict[str, str], timeout: float, retries: int) -> tuple[int, dict[str, str], bytes]:
            seen.append({"url": url, **headers})
            return 200, {}, b"\x00" * 4096 if url.endswith(".mp4") else json.dumps({"request_id": "x", "status_url": "u", "response_url": "v"}).encode()

        with tempfile.TemporaryDirectory() as tmp:
            fal = FalClient("secret-key", transport=http)
            fal.submit("fal-ai/kling-video/v3/pro/image-to-video", {"prompt": "p"})
            fal.download("https://v3.fal.media/files/a.mp4", Path(tmp) / "a.mp4")
        self.assertEqual(seen[0]["url"], "https://queue.fal.run/fal-ai/kling-video/v3/pro/image-to-video")
        self.assertEqual(seen[0]["Authorization"], "Key secret-key")
        self.assertNotIn("Authorization", seen[1])


class RenderTests(unittest.TestCase):
    def test_attach_plays_the_clip_and_holds_the_last_frame(self) -> None:
        from scripts.youtube_factory.visuals.compositor import MediaSource

        with tempfile.TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            for i, c in enumerate(("red", "green", "blue")):
                png(frames / f"f_{i + 1:05d}.jpg", c)
            media = {"kind": "video", "path": "x.mp4", "duration": 10.0, "clip_duration": 0.1, "loop": False, "hold": "push_in", "frames_dir": str(frames)}
            src = MediaSource(media, 96, 64, fps=30)
            self.assertEqual(src.frame(0.0, 10.0).getpixel((48, 32))[0] > 200, True)            # first clip frame (red)
            held = src.frame(5.0, 10.0)
            self.assertGreater(held.getpixel((48, 32))[2], 200)                                  # after the clip: its last frame (blue)
            self.assertEqual(held.size, (96, 64))

    def test_attach_media_uses_the_animation(self) -> None:
        from scripts.youtube_factory.visuals import attach

        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "c.mp4"
            clip.write_bytes(b"x")
            sel = {"media_type": "image", "selected_path": str(png(Path(tmp) / "s.png")), "sha256": "s1", "provider": "ai_image", "origin": "ai_generated",
                   "rights": {"status": "approved"}, "animation": {"path": str(clip), "sha256": "c1", "duration": 5.0, "model": "kling"}}
            project = SimpleNamespace(path=lambda n: Path(tmp) / n, dir=Path(tmp))
            plan = {"storyboard_sha256": None, "scenes": [{"scene_id": "s1", "duration": 12}]}
            selection = {"storyboard_sha256": None, "scenes": [{"scene_id": "s1", "selected": sel}]}
            reads = {"visual_plan.json": plan, "selection_report.json": selection}
            with patch.object(attach, "read_json", side_effect=lambda p, *a: reads.get(Path(p).name)), \
                    patch.object(attach, "visuals_dir", return_value=Path(tmp)), patch.object(attach, "compute", return_value={"errors": [], "rows": []}), \
                    patch.object(attach, "load_policy", return_value={}), \
                    patch("scripts.youtube_factory.visuals.visual_review.status_for", return_value="approved"):
                content = {"scenes": [{"id": "s1"}]}
                attach.attach_media(Path(tmp), project, content)
            m = content["scenes"][0]["media"]
            self.assertEqual((m["kind"], m["path"], m["clip_duration"], m["hold"], m["animated_from"]), ("video", str(clip), 5.0, "push_in", "s1"))


class ClipBillingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv(flags={"ai_clips": True})
        self.env.platform.settings.platform_max_ai_clip_spend_per_day_usd = 50.0
        self.c = self.env.signup("clips@example.com")
        self.ws = self.env.workspace_id(self.c)
        self.policy = json.loads(Path("data/visual_policy.json").read_text(encoding="utf-8"))

    def tearDown(self) -> None:
        self.env.close()

    def _run(self, clip_model: str | None = None) -> Any:
        from saas.jobs import JobRun

        run = SimpleNamespace(platform=self.env.platform, workspace_id=self.ws, clip_model=clip_model)
        return run, (lambda: JobRun.clip_plan(run, self.policy))

    def _use(self, units: int, usd: float, key: str) -> None:
        from saas import billing as BL

        with self.env.platform.db.session() as s:
            BL.ledger(s, self.env.platform, workspace_id=self.ws, event_type="AI_CLIP_UNITS", unit="clip", quantity=units, idempotency_key=key)
            BL.ledger(s, self.env.platform, workspace_id=self.ws, event_type="PLATFORM_COST", unit="usd", quantity=usd, cost_usd=usd, idempotency_key="c" + key)

    def test_plans(self) -> None:
        plans = {p["key"]: p for p in json.loads(Path("saas/plans.json").read_text(encoding="utf-8"))["plans"]}
        self.assertEqual({k for k, p in plans.items() if p["features"]["ai_clips"]}, {"creator", "pro"})
        self.assertEqual((plans["creator"]["limits"]["ai_clip_units_per_month"], plans["pro"]["limits"]["ai_clip_units_per_month"]), (12, 30))

    def test_starter_gets_no_clips(self) -> None:
        self.env.set_plan(self.ws, "starter")
        _run, plan = self._run()
        self.assertIn("Creator and Pro", plan()["skip"])
        self.assertFalse(self.c.get("/api/clips").json()["allowed"])
        r = self.c.post("/api/topics", json={"title": "How do bees make honey?", "clipModel": "kling"})
        self.assertEqual(r.status_code, 403)

    def test_flag_off_means_no_clips(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.env.platform.settings.flags["ai_clips"] = False
        self.assertIn("available yet", self._run()[1]()["skip"])

    def test_pro_gets_twelve_kling_clips_and_the_allowance_shrinks(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.assertEqual(self._run()[1](), {"model": "kling", "max_clips": 12, "budget": 6.72, "units_per_clip": 1})
        self._use(25, 0.0, "a")
        self.assertEqual(self._run()[1]()["max_clips"], 5)
        body = self.c.get("/api/clips").json()
        self.assertEqual(body["allowance"], {"limit": 30, "used": 25, "remaining": 5})
        self._use(5, 0.0, "b")
        self.assertIn("no AI clips left", self._run()[1]()["skip"])

    def test_seedance_takes_four_units_per_clip(self) -> None:
        self.env.set_plan(self.ws, "creator")
        self.assertEqual(self._run("seedance")[1]()["max_clips"], 3)   # 12 units / 4

    def test_a_topic_can_turn_clips_off(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.assertIn("turned off", self._run("none")[1]()["skip"])

    def test_daily_clip_cap_bounds_the_budget(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.env.platform.settings.platform_max_ai_clip_spend_per_day_usd = 0.0
        self.assertIn("daily", self._run()[1]()["skip"])
        self.env.platform.settings.platform_max_ai_clip_spend_per_day_usd = 1.5
        self.assertEqual(self._run()[1]()["max_clips"], 2)

    def test_topic_api_saves_the_model_choice(self) -> None:
        self.env.set_plan(self.ws, "pro")
        r = self.c.post("/api/topics", json={"title": "How do bees make honey?", "clipModel": "seedance"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["clipModel"], "seedance")
        self.assertEqual(self.c.post("/api/topics", json={"title": "How do ants find food?", "clipModel": "sora"}).status_code, 422)
        tid = r.json()["id"]
        self.assertIsNone(self.c.put(f"/api/topics/{tid}/clips", json={"clipModel": None}).json()["clipModel"])

    def test_record_clips_counts_units_and_cost_once_per_attempt(self) -> None:
        from sqlalchemy import select

        from saas import billing as BL
        from saas.jobs import JobRun
        from saas.models import GenerationJob, UsageLedger

        self.env.set_plan(self.ws, "pro")
        with self.env.platform.db.session() as s:
            job = GenerationJob(workspace_id=self.ws, idempotency_key="k", attempt_id="a1")
            s.add(job)
            s.flush()
            jid = job.id
        run = SimpleNamespace(platform=self.env.platform, attempt_id="a1", _job=lambda s: s.get(GenerationJob, jid))
        JobRun.record_clips(run, "kling", 12, 8.4)
        JobRun.record_clips(run, "kling", 12, 8.4)
        with self.env.platform.db.session() as s:
            self.assertEqual(BL.clip_units_used(s, self.env.platform, self.ws), 12)
            cost = s.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == f"clipcost:{jid}:a1"))
            self.assertEqual((cost.cost_usd, cost.cost_breakdown), (8.4, {"ai_clip": 8.4}))
            self.assertEqual(BL.ai_clip_spend(s, self.env.platform, None), 8.4)


class ProduceVisualsClipTests(unittest.TestCase):
    def test_clips_run_after_approval_and_a_clip_error_never_stops_the_video(self) -> None:
        from saas import jobs as J
        from scripts.youtube_factory.phase3.project import Project

        with tempfile.TemporaryDirectory() as tmp:
            project = Project(Path(tmp), "p")
            (project.dir / "visuals").mkdir(parents=True)
            recorded: list[Any] = []
            with patch("scripts.youtube_factory.visuals.search.gather"), patch("scripts.youtube_factory.visuals.planner.write_plan", return_value={"scenes": []}), \
                    patch("scripts.youtube_factory.visuals.director.direct", return_value={"directed": [], "usd": 0.0}), \
                    patch("scripts.youtube_factory.visuals.models.load_policy", return_value={}), \
                    patch("scripts.youtube_factory.visuals.ai_clips.animate", return_value={"model": "kling", "units": 3, "spent": 2.1, "clips": [], "failed": []}) as anim:
                r = J.produce_visuals(SimpleNamespace(root=Path(tmp)), project, {}, None, ai_budget=0.0, approve=lambda *a, **k: {"approved": True},
                                      progress=lambda m: None, clips=lambda pol: {"model": "kling", "max_clips": 3, "budget": 2.1},
                                      on_clips=lambda *a: recorded.append(a))
                self.assertEqual(r["approved"], True)
                self.assertEqual(anim.call_args.kwargs["max_clips"], 3)
                self.assertEqual(recorded, [("kling", 3, 2.1)])
                anim.side_effect = RuntimeError("fal down")
                r = J.produce_visuals(SimpleNamespace(root=Path(tmp)), project, {}, None, ai_budget=0.0, approve=lambda *a, **k: {"approved": True},
                                      progress=lambda m: None, clips=lambda pol: {"model": "kling", "max_clips": 3, "budget": 2.1},
                                      on_clips=lambda *a: recorded.append(a))
                self.assertEqual(r["approved"], True)
                self.assertEqual(len(recorded), 1)


if __name__ == "__main__":
    unittest.main()
