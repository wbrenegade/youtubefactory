"""Phase 10.3: visual curation (context anchors, brand/era/racing/condition penalties, repetition, scene-action match, refined search,
AI fallback candidates) and real video review (frame strips, local HTML). Offline only; fake transports."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402
from scripts.youtube_factory.visuals import licensing  # noqa: E402
from scripts.youtube_factory.visuals.models import Candidate, load_policy  # noqa: E402
from scripts.youtube_factory.visuals.planner import build_plan  # noqa: E402
from scripts.youtube_factory.visuals.selector import curation_flags, score  # noqa: E402
from test_phase10 import img_bytes, make_root  # noqa: E402
from test_phase102 import KEY, FakePixabay, img_hit, vid_hit  # noqa: E402

POLICY = load_policy(ROOT)
POLICY["providers"]["ai_image"]["enabled"] = False  # hermetic: never the live paid AI config
BRAKE_PLAN = build_plan(ROOT, Project(ROOT, "why_does_my_car_shake_when_braking"))
SC = {s["scene_id"]: s for s in BRAKE_PLAN["scenes"]}


def cand(title, tags, media="image", creator="anna", pid="1"):
    return Candidate(provider="pixabay", provider_asset_id=pid, media_type=media, source_page_url="https://pixabay.com/x", title=title, tags=tags,
                     width=1920, height=1080, duration=20.0 if media == "video" else 0.0, creator=creator, license_name="Pixabay Content License",
                     commercial_use_status="allowed", modification_status="allowed")


def rate(c, scene, history=None, info=None):
    return score(c, licensing.classify(c, POLICY), info, scene, policy=POLICY, trust=0.9, used={}, prev_hashes=[], history=history)


def scene_with(pattern):
    import re
    return next(s for s in BRAKE_PLAN["scenes"] if re.search(pattern, s["narration"], re.I))


class LiveFailureCaseTests(unittest.TestCase):
    """Tags of the off-topic clips chosen in the live Pixabay run must now be rejected (no car/brake context)."""

    def test_unrelated_single_word_matches_rejected(self):
        cases = [("windmill, wind, rotor blades, wind power", "scene_005"), ("ocean, city, ferris wheel, wheel", "scene_004"),
                 ("to ski, departure, brake, dust cloud, piste", "scene_002"), ("singer, guitar solo, pedal, sound", "scene_021"),
                 ("hub, music, retro, dj, audio", "scene_029"), ("drums, music, moving, hit", "scene_034"), ("frog, bullfrog, green, lily", "scene_024")]
        for tags, sid in cases:
            r = rate(cand(tags, [t.strip() for t in tags.split(",")], "video"), SC[sid])
            self.assertTrue(r["rejected"], (sid, tags))
            self.assertTrue(any("no topic context" in x or "none of the scene's subjects" in x for x in r["reasons"]), r["reasons"])

    def test_real_brake_footage_still_accepted(self):
        r = rate(cand("disc brake, brake rotor, car, wheel", ["disc brake", "brake rotor", "car", "wheel"], "video"), SC["scene_005"])
        self.assertFalse(r["rejected"], r["reasons"])


class TopTagsAndFloorTests(unittest.TestCase):
    def test_minor_tags_do_not_make_a_city_photo_a_brake_photo(self):
        c = cand("", ["ocean", "city", "bay", "ferris wheel", "ferris", "wheel", "boats", "roads", "cars"], "video")
        c.title = ", ".join(c.tags[:6])
        r = rate(c, dict(SC["scene_004"], _top_tags=4))
        self.assertTrue(r["rejected"], r["reasons"])

    def test_subject_confusers(self):
        hub_scene = scene_with(r"\bhub\b|mating")
        r = rate(cand("hub cap wheel trim plate plastic", ["hub cap", "wheel trim", "car", "wheel hub"]), hub_scene)
        self.assertNotIn("wheel hub", __import__("scripts.youtube_factory.visuals.selector", fromlist=["x"]).subject_hits(
            cand("hub cap wheel trim plate plastic", ["hub cap", "wheel trim", "car", "wheel hub"]), hub_scene))

    def test_selection_floor_in_policy(self):
        self.assertGreaterEqual(POLICY["curation"]["min_select_score"], 0.5)


class CurationPenaltyTests(unittest.TestCase):
    def setUp(self):
        self.s = SC["scene_013"]  # caliper / pad scene

    def test_brand_logo_showcar_rank_below_neutral(self):
        neutral = rate(cand("brake caliper brake pads car", ["brake caliper", "brake pads", "car"]), self.s)
        lambo = rate(cand("lamborghini wheel brake caliper sports car", ["lamborghini", "brake caliper", "sports car", "car"]), self.s)
        crest = rate(cand("porsche logo center cap brake caliper", ["porsche", "logo", "brake caliper", "car"]), self.s)
        for r in (lambo, crest):
            self.assertFalse(r["rejected"])  # not automatically rejected...
            self.assertLess(r["score"], neutral["score"])  # ...but neutral imagery wins
        self.assertIn("PROMINENT_BRAND", lambo["flags"])
        self.assertIn("PRODUCT_SHOWCAR", lambo["flags"])
        self.assertIn("PROMINENT_LOGO", crest["flags"])
        self.assertLess(crest["score"], lambo["score"] + 0.2)

    def test_era_and_modified_parts(self):
        pedal_scene = scene_with(r"\bpedal\b")
        self.assertIn("ERA_MISMATCH", curation_flags("steering wheel car old dashboard vintage", pedal_scene["narration"], POLICY))
        self.assertNotIn("ERA_MISMATCH", curation_flags("vintage car", "the vintage car shakes", POLICY))  # the narration calls for that era
        self.assertIn("MODIFIED_RACING_PART", curation_flags("pedal pads accelerator kit brake pedal racing", pedal_scene["narration"], POLICY))

    def test_condition_warnings_and_rust_colour_hint(self):
        f = curation_flags("used dirty brake caliper car", self.s["narration"], POLICY, {"rust_fraction": 0.3})
        self.assertIn("VISIBLE_EXTREME_WEAR", f)
        self.assertIn("POSSIBLE_RUST_COLOR", f)
        r = rate(cand("used dirty brake caliper car", ["brake caliper", "car", "used", "dirty"]), self.s)
        n = rate(cand("brake caliper brake pads car", ["brake caliper", "brake pads", "car"]), self.s)
        self.assertLess(r["score"], n["score"])

    def test_photo_family_overuse_across_the_video(self):
        fam = {"phash": None, "tags": ["auto repair shop", "workshop", "brake disc", "brake"], "creator": "NoName_13"}
        hist = [dict(fam, scene_id="scene_002"), {"scene_id": "x", "tags": ["pedal"], "creator": "z"}, {"scene_id": "y", "tags": ["rim"], "creator": "q"},
                {"scene_id": "w", "tags": ["hub"], "creator": "k"}, dict(fam, scene_id="scene_009")]
        r = rate(cand("auto repair shop workshop brake disc", ["auto repair shop", "workshop", "brake disc", "brake"], creator="NoName_13"), self.s, history=hist)
        self.assertIn("PHOTO_FAMILY_OVERUSED", r["flags"])

    def test_one_use_per_asset(self):
        self.assertEqual(POLICY["quality"]["max_reuse_per_asset"], 1)

    def test_repetition_flags(self):
        hist = [{"scene_id": "scene_012", "phash": {"dhash": "ffff0000ffff0000", "ahash": "0"}, "tags": ["brake caliper", "brake pads", "car"], "creator": "anna"}]
        r = rate(cand("brake caliper brake pads car", ["brake caliper", "brake pads", "car"]), self.s, history=hist,
                 info={"phash": {"dhash": "ffff0000ffff0001", "ahash": "0"}, "width": 1920, "height": 1080})
        for f in ("REPEATED_COMPOSITION", "SAME_PHOTO_FAMILY", "SAME_CREATOR_AS_PREVIOUS"):
            self.assertIn(f, r["flags"])


class ActionMatchTests(unittest.TestCase):
    def test_scene_actions_prefer_matching_imagery(self):
        cases = [(r"runout|dial indicator", "dial indicator measuring brake disc car", "brake disc car"),
                 (r"\bhub\b|mating", "wheel hub car brake disc removed", "brake disc car"),
                 (r"caliper|\bpads?\b", "brake caliper brake pads car", "brake disc car"),
                 (r"\bABS\b|sensor", "abs sensor car wheel hub", "brake disc car")]
        for pat, good, generic in cases:
            s = scene_with(pat)
            g = rate(cand(good, good.split(" ")), s)
            b = rate(cand(generic, generic.split(" ")), s)
            self.assertGreater(g["parts"]["action_match"], b["parts"]["action_match"], (pat, s["scene_id"]))

    def test_misconception_prefers_neutral_inspection(self):
        s = next(x for x in BRAKE_PLAN["scenes"] if x["purpose"] == "misconception")
        self.assertEqual(s["action_cues"][0], "inspection")
        self.assertTrue(s["visual_goal_query"])


class GatherCurationTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PIXABAY_API_KEY": KEY})
        self.env.start()
        self.root = make_root()
        vp = self.root / "data" / "visual_policy.json"
        pol = json.loads(vp.read_text(encoding="utf-8"))
        pol["providers"]["pixabay"]["rate_limit"].update(requests=100000)
        pol["providers"]["pixabay"]["download_interval_seconds"] = 0
        vp.write_text(json.dumps(pol), encoding="utf-8")
        self.s, self.p = Settings(root=self.root), Project(self.root, "x")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def gather(self, net, **kw):
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        if not (self.p.dir / "visuals" / "visual_plan.json").exists():
            write_plan(self.root, self.p)
        return gather(self.s, self.p, transport=net, progress=lambda m: None, pixabay=True, local=False, **kw)

    def test_refined_search_once_and_ai_candidates(self):
        junk = [img_hit(900 + i, "windmill", "windmill, rotor blades, wind") for i in range(3)]
        net = FakePixabay(images=junk, videos=[vid_hit(950, "id", "frog, pond, lily")])
        r = self.gather(net)
        sel = r["selection"]
        refined = [s for s in sel["scenes"] if s.get("refined_query")]
        self.assertTrue(refined)
        for s in refined:
            self.assertNotIn(s["refined_query"], s["queries"])  # a NEW, precise query from the visual goal
        n = len(net.calls)
        self.gather(net)
        self.assertEqual(len(net.calls), n)  # refined searches are cached too
        self.assertTrue(any(s["ai_fallback_candidate"] for s in sel["scenes"]))
        self.assertTrue(all(s["selected"] is None for s in sel["scenes"]))  # nothing off-topic was selected

    def test_review_materials_video_strip_and_local_html(self):
        clipdir = self.root / "clips"
        clipdir.mkdir()
        clip = clipdir / "c.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30", "-t", "6", "-c:v", "libx264", "-pix_fmt",
                        "yuv420p", str(clip)], check=True, capture_output=True)

        class Net(FakePixabay):
            def __call__(self, url, **kw):
                if url.endswith(".mp4"):
                    self.urls.append(url)
                    return 200, {"content-type": "video/mp4"}, clip.read_bytes()
                return super().__call__(url, **kw)

        r = self.gather(Net(videos=[vid_hit(201, "id", "brake rotor, disc brake, car, wheel", duration=6)]))
        from scripts.youtube_factory.visuals.visual_review import asset_report, contact_sheet

        sheet, rows = contact_sheet(self.p, r["selection"], POLICY)
        vids = [x for x in rows if x["media_type"] == "video"]
        self.assertTrue(vids)
        frames = list((self.p.dir / "visuals" / "review" / "frames").glob("*.jpg"))
        self.assertEqual(len(frames) % 3, 0)
        self.assertTrue(frames)
        self.assertEqual(len(rows), len(r["selection"]["scenes"]))  # every scene has a tile
        html_path = asset_report(self.p, r["selection"], POLICY)
        doc = html_path.read_text(encoding="utf-8")
        self.assertIn("<video", doc)
        self.assertIn("muted", doc)
        self.assertIn("controls", doc)
        self.assertNotIn("autoplay", doc)
        self.assertNotIn("<script", doc.lower())
        self.assertNotIn("http://", doc)
        self.assertIn("selected range", doc)
        self.assertNotIn(KEY, doc)

    def test_status_wording(self):
        from scripts.youtube_factory.visuals.manifest import status_text
        from scripts.youtube_factory.visuals.visual_qc import compute
        from scripts.youtube_factory.visuals.visual_review import load

        r = self.gather(FakePixabay())
        plan = json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8"))
        qc = compute(plan, r["selection"], POLICY, review=load(self.p))
        text = status_text(self.p, qc, r["manifest"])
        for s in ("License eligible:", "Human approved:", "Pending review:", "NOT a human approval", "AI fallback candidates:"):
            self.assertIn(s, text)
        self.assertNotIn("Approved:        ", text)


if __name__ == "__main__":
    unittest.main()
