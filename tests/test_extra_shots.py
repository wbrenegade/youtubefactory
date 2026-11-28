"""2026-11-27: more detailed videos (several pictures per scene, pictures for scenes that had none) and varied looks per video."""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PIL import Image  # noqa: E402

from scripts.youtube_factory.visuals import shots as SH  # noqa: E402
from scripts.youtube_factory.visuals.models import Candidate  # noqa: E402


def noise(path: Path, seed: int, size=(640, 360)) -> Path:
    rnd = random.Random(seed)
    img = Image.new("RGB", (16, 9))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(16 * 9)])
    path.parent.mkdir(parents=True, exist_ok=True)
    img.resize(size, Image.NEAREST).save(path)
    return path


class ShotPickTests(unittest.TestCase):
    """A synthetic approved package: scene 1 (20 s) and 2 (6 s) in section A with a pick, scene 3 (13 s) in A without one, scene 4 in B."""

    def setUp(self) -> None:
        from test_phase10 import make_root

        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project

        self.root = make_root()
        self.settings = Settings(root=self.root)
        self.project = Project(self.root, "shots")
        self.project.dir.mkdir(parents=True, exist_ok=True)
        (self.project.dir / "storyboard.json").write_text('{"scenes": []}', encoding="utf-8")
        self.sha = hashlib.sha256((self.project.dir / "storyboard.json").read_bytes()).hexdigest()
        self.vdir = self.project.dir / "visuals"
        self.seed = 0
        self.review: dict[str, Any] = {"decisions": {}}
        plan = {"storyboard_sha256": self.sha, "scenes": [
            self.plan_scene("scene_001", "A", 20.0), self.plan_scene("scene_002", "A", 6.0),
            self.plan_scene("scene_003", "A", 13.0), self.plan_scene("scene_004", "B", 13.0)]}
        s1 = {"scene_id": "scene_001", "selected": self.primary("scene_001", 100),
              "candidates": [self.entry("scene_001", 101, 0.9), self.entry("scene_001", 102, 0.85), self.entry("scene_001", 103, 0.8),
                             self.entry("scene_001", 104, 0.95, flags=["PROMINENT_LOGO"]), self.entry("scene_001", 105, 0.5),
                             self.entry("scene_001", 106, 0.9, rights="human_review"), self.entry("scene_001", 107, 0.9, vision=False)]}
        s2 = {"scene_id": "scene_002", "selected": self.primary("scene_002", 200), "candidates": [self.entry("scene_002", 201, 0.9)]}
        s3 = {"scene_id": "scene_003", "selected": None, "fallback": "text fallback", "candidates": [self.entry("scene_003", 301, 0.4)]}
        s4 = {"scene_id": "scene_004", "selected": None, "fallback": "text fallback", "candidates": []}
        self.selection = {"storyboard_sha256": self.sha, "scenes": [s1, s2, s3, s4]}
        from scripts.youtube_factory.visuals.models import write_json

        write_json(self.vdir / "visual_plan.json", plan)
        write_json(self.vdir / "selection_report.json", self.selection)
        write_json(self.vdir / "visual_review.json", self.review)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def plan_scene(self, sid: str, section: str, duration: float) -> dict[str, Any]:
        return {"scene_id": sid, "section_id": section, "duration": duration, "purpose": "process", "narration": f"narration of {sid}",
                "allow_text_only": False, "preferred_media": ["image"], "existing_visual": {"media_class": "text"}, "subjects": ["gear"]}

    def file(self, sid: str, n: int) -> tuple[Path, dict[str, Any]]:
        from scripts.youtube_factory.visuals.downloader import perceptual_hashes, sha256_file

        p = noise(self.vdir / "candidates" / sid / f"pixabay_{n}.jpg", n)
        return p, {"path": str(p), "sha256": sha256_file(p), "phash": perceptual_hashes(p)}

    def cand(self, n: int) -> dict[str, Any]:
        return Candidate(provider="pixabay", provider_asset_id=str(n), media_type="image", title=f"gear photo {n}", creator=f"creator{n}",
                         license_name="Pixabay Content License", license_url="https://pixabay.com/service/license-summary/",
                         source_page_url=f"https://pixabay.com/photos/{n}/").to_json()

    def entry(self, sid: str, n: int, score: float, flags: list[str] | None = None, rights: str = "approved", vision: bool | None = None) -> dict[str, Any]:
        _, info = self.file(sid, n)
        e = {"key": f"pixabay:{n}", "provider": "pixabay", "rights": {"status": rights}, "asset": self.cand(n), "download": info,
             "final": {"score": score, "rejected": False, "flags": flags or [], "parts": {"action_match": 0.5}, "notes": []}}
        if vision is not None:
            e["vision"] = {"ok": vision}
        return e

    def primary(self, sid: str, n: int) -> dict[str, Any]:
        p, info = self.file(sid, n)
        rec = {**self.cand(n), "rights": {"status": "approved"}, "sha256": info["sha256"], "phash": info["phash"], "selected_path": str(p),
               "motion": "push_in", "score": 0.9}
        self.review["decisions"][f"pixabay:{n}"] = {"decision": "approved", "sha256": info["sha256"], "scene_id": sid}
        return rec

    def pick(self, verify=lambda s, c, info: {"ok": True}) -> dict[str, Any]:
        return SH.pick(self.settings, self.project, verify=verify, progress=lambda m: None)

    def test_shots_per_scene_follow_the_narration_length(self) -> None:
        self.assertEqual([SH.wanted(d) for d in (0, 4, 6, 7.5, 10, 15, 20, 25, 60)], [1, 1, 1, 1, 2, 2, 3, 4, 4])

    def test_extras_pass_the_gate_rules_and_a_positive_check(self) -> None:
        looked: list[str] = []

        def verify(s, c, info):
            looked.append(c.provider_asset_id)
            return {"ok": c.provider_asset_id != "103"}
        r = self.pick(verify)
        ids = [a["provider_asset_id"] for a in r["scenes"]["scene_001"]["shots"]]
        self.assertEqual(ids, ["101", "102"])   # 3 shots for 20 s: 103 failed the check; logo, low score, review-only rights, vision "no" never
        self.assertNotIn("104", looked)
        self.assertNotIn("scene_002", r["scenes"])   # 6 s: one picture is enough
        review = json.loads((self.vdir / "visual_review.json").read_text(encoding="utf-8"))
        self.assertEqual(review["decisions"]["pixabay:101"]["sha256"], r["scenes"]["scene_001"]["shots"][0]["sha256"])
        manifest = json.loads((self.vdir / "asset_manifest.json").read_text(encoding="utf-8"))
        self.assertTrue({"100", "101", "102"} <= {a["provider_asset_id"] for a in manifest["assets"]})
        self.assertIn("pixabay.com/photos/101", (self.vdir / "ATTRIBUTION.txt").read_text(encoding="utf-8"))

    def test_a_check_that_cannot_run_lets_no_extra_in(self) -> None:
        r = self.pick(lambda s, c, info: {"ok": None, "reason": "offline"})
        self.assertEqual(r["extras"], 0)

    def test_empty_scene_borrows_from_its_own_section_only(self) -> None:
        r = self.pick()
        self.assertIn("scene_003", r["filled"])   # section A neighbours had good unused pictures
        self.assertNotIn("scene_004", r["scenes"])   # section B has nothing to borrow
        used = [a["sha256"] for row in r["scenes"].values() for a in row["shots"]]
        self.assertEqual(len(used), len(set(used)))   # never the same picture twice in a video

    def test_attach_cuts_between_the_pick_and_its_extras(self) -> None:
        from scripts.youtube_factory.visuals import attach as A

        self.pick()
        content = {"scenes": [{"id": "scene_001"}, {"id": "scene_002"}, {"id": "scene_003"}, {"id": "scene_004"}]}
        import unittest.mock as m

        with m.patch.object(A, "compute", return_value={"errors": []}), m.patch("scripts.youtube_factory.visuals.ai_plan.package_approved", return_value=(True, "")):
            rep = A.attach_media(self.root, self.project, content)
        by = {s["id"]: s for s in content["scenes"]}
        self.assertEqual([x["sha256"][:8] for x in by["scene_001"]["media"]["shots"]][0], self.selection["scenes"][0]["selected"]["sha256"][:8])
        self.assertEqual(len(by["scene_001"]["media"]["shots"]), 3)
        self.assertNotIn("shots", by["scene_002"]["media"])
        self.assertIn("media", by["scene_003"])   # filled
        self.assertNotIn("media", by["scene_004"])
        self.assertIn("scene_003", rep["attached"])

    def test_a_changed_storyboard_drops_the_extras(self) -> None:
        self.pick()
        (self.project.dir / "storyboard.json").write_text('{"scenes": [1]}', encoding="utf-8")
        self.assertEqual(SH.load(self.project, {"storyboard_sha256": "other"}), {})


class ShotRenderTests(unittest.TestCase):
    def test_timeline_fills_the_scene_and_never_stretches_a_clip(self) -> None:
        from scripts.youtube_factory.visuals.compositor import shot_timeline

        t = shot_timeline([{"kind": "image"}, {"kind": "video", "clip_duration": 3.0}, {"kind": "image"}], 18.0)
        self.assertAlmostEqual(sum(x[1] for x in t), 18.0)
        self.assertAlmostEqual(t[1][1], 3.0)
        self.assertAlmostEqual(t[0][1], 7.5)
        self.assertEqual(len(shot_timeline([{"kind": "image"}] * 4, 8.0)), 2)   # never faster than 3.5 s a shot

    def test_shots_play_in_order_with_a_crossfade(self) -> None:
        import tempfile

        from scripts.youtube_factory.visuals.compositor import FADE_SECONDS, ShotSequence

        with tempfile.TemporaryDirectory() as tmp:
            red, blue = Path(tmp) / "r.png", Path(tmp) / "b.png"
            Image.new("RGB", (320, 180), (255, 0, 0)).save(red)
            Image.new("RGB", (320, 180), (0, 0, 255)).save(blue)
            seq = ShotSequence([{"kind": "image", "path": str(red)}, {"kind": "image", "path": str(blue)}], 10.0, 160, 90, 30, None, "s")
            self.assertEqual(seq.frame(1.0, 10.0).getpixel((80, 45))[:3], (255, 0, 0))
            self.assertEqual(seq.frame(8.0, 10.0).getpixel((80, 45))[:3], (0, 0, 255))
            mid = seq.frame(5.0 - FADE_SECONDS / 2, 10.0).getpixel((80, 45))
            self.assertTrue(80 < mid[0] < 180 and 80 < mid[2] < 180, mid)
            cut = ShotSequence([{"kind": "image", "path": str(red)}, {"kind": "image", "path": str(blue)}], 10.0, 160, 90, 30, None, "s", transition="cut")
            self.assertEqual(cut.frame(5.0 - FADE_SECONDS / 2, 10.0).getpixel((80, 45))[:3], (255, 0, 0))


class LookTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("YTF_THEME_STYLE", None)

    def test_neutral_style_changes_nothing(self) -> None:
        from scripts.youtube_factory.visuals import motion
        from scripts.youtube_factory.visuals.compositor import grade

        os.environ.pop("YTF_THEME_STYLE", None)
        self.assertEqual(motion.window("push_in", 1.0), (motion.MAX_ZOOM, 0.0, 0.0))
        self.assertEqual(motion.window("detail_crop", 0.0), (1.04, 0.0, 0.0))
        img = Image.new("RGB", (8, 8), (10, 120, 200))
        self.assertIs(grade(img), img)

    def test_a_theme_style_grades_pictures_and_livens_motion(self) -> None:
        from scripts.youtube_factory.core.themes import apply_theme
        from scripts.youtube_factory.visuals import motion
        from scripts.youtube_factory.visuals.compositor import grade

        img = Image.new("RGB", (8, 8), (120, 120, 120))
        with apply_theme(ROOT, "sunset_boulevard"):
            self.assertGreater(motion.window("push_in", 1.0)[0], motion.MAX_ZOOM)
            r, g, b = grade(img).getpixel((0, 0))
            self.assertGreater(r, b)   # warm
        self.assertEqual(motion.window("push_in", 1.0)[0], motion.MAX_ZOOM)   # restored after the render

    def test_full_screen_looks_put_the_picture_behind_the_title_and_captions(self) -> None:
        import tempfile

        from scripts.youtube_factory.core.themes import apply_theme
        from scripts.youtube_factory.narration import SentenceSpan
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.phase3.workflow import render_content_for
        from scripts.youtube_factory.renderer_v2 import build_background
        from scripts.youtube_factory.scenes_v2 import SceneTiming
        from scripts.youtube_factory.visuals.compositor import media_runtime_class

        p = Project(ROOT, "why_does_my_car_shake_when_braking")
        content = render_content_for(Settings(root=ROOT), p, p.read("storyboard.json"), video_id="t")
        timing = SceneTiming(6.0, [SentenceSpan(0.0, 6.0, "One sentence here.")])
        with tempfile.TemporaryDirectory() as tmp:
            pic = Path(tmp) / "g.png"
            Image.new("RGB", (1920, 1080), (0, 220, 0)).save(pic)
            scene = dict(content["scenes"][5], media={"kind": "image", "path": str(pic), "motion": "push_in", "sha256": "x"})
            with apply_theme(ROOT, "forest_trail"):   # full-screen look
                frame = media_runtime_class()(content, scene, 5, len(content["scenes"]), timing).render(1.0, build_background())
                self.assertEqual(frame.size, (1920, 1080))
                self.assertGreater(frame.getpixel((30, 540))[1], 150)   # the picture reaches the left edge (outside the framed stage)
            with apply_theme(ROOT, "ocean_depths"):   # framed look
                frame = media_runtime_class()(content, scene, 5, len(content["scenes"]), timing).render(1.0, build_background())
                self.assertLess(frame.getpixel((30, 540))[1], 120)

    def test_rotation_avoids_the_recent_looks(self) -> None:
        from scripts.youtube_factory.core.themes import list_themes, rotate_theme

        themes = list_themes(ROOT)
        self.assertGreaterEqual(len(themes), 12)
        recent = themes[:5]
        picks = {rotate_theme(ROOT, seed=f"job-{i}", recent=recent) for i in range(60)}
        self.assertFalse(picks & set(recent))
        self.assertGreater(len(picks), 4)

    def test_every_theme_has_a_dark_background_and_readable_text(self) -> None:
        from scripts.youtube_factory.core.themes import list_themes, load_theme

        def lum(c):
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        for tid in list_themes(ROOT):
            p = load_theme(ROOT, tid)["palette"]
            self.assertLess(lum(p["BG_TOP"]), 40, tid)
            self.assertGreater(lum(p["INK"]) - lum(p["BG_BOTTOM"]), 150, tid)
            self.assertGreater(lum(p["BLUE"]) - lum(p["BG_TOP"]), 60, tid)


class ProduceVisualsTests(unittest.TestCase):
    def test_extra_shots_need_the_vision_check(self) -> None:
        import unittest.mock as m

        from saas import jobs as J

        msgs: list[str] = []
        with m.patch("scripts.youtube_factory.visuals.shots.pick") as pick:
            self.assertIsNone(J.add_extra_shots(None, None, None, msgs.append))
            pick.assert_not_called()

            class Checker:
                disabled = ""

                def summary(self):
                    return {"usd_this_run": 0.0, "calls_this_run": 0}
            pick.return_value = {"extras": 3}
            self.assertEqual(J.add_extra_shots(None, None, Checker(), msgs.append), {"extras": 3})
            self.assertIs(pick.call_args.kwargs["verify"].__class__, Checker)


class SaasStyleTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.c = self.env.signup("styles@example.com", workspace="Styles")

    def tearDown(self) -> None:
        self.env.close()

    def test_customers_can_pick_a_look_or_leave_it_automatic(self) -> None:
        styles = self.c.get("/api/styles").json()["styles"]
        ids = {s["id"] for s in styles}
        self.assertIn("neon_magenta", ids)
        self.assertTrue(all(s["colors"]["accent"].startswith("#") for s in styles))
        t = self.c.post("/api/topics", json={"title": "How do tides work around the world", "style": "ocean_depths"}).json()
        self.assertEqual(t["style"], "ocean_depths")
        self.assertEqual(self.c.post("/api/topics", json={"title": "How do volcanoes really form", "style": "nope"}).status_code, 422)
        self.assertIsNone(self.c.put(f"/api/topics/{t['id']}/style", json={"style": None}).json()["style"])
        self.assertEqual(self.c.put(f"/api/topics/{t['id']}/style", json={"style": "royal_plum"}).json()["style"], "royal_plum")


if __name__ == "__main__":
    unittest.main()
