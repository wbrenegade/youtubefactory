"""Phase 8.3 tests: generic checklist wrap mode (word-wrapped titles, neutral-label fallback with the full grounded sentence
in the body), layout QC passes, automotive checklists unchanged, card generator opt-in. No network, no paid calls."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

S023 = "Three tempting conclusions can send the explanation in the wrong direction"
S025 = "Third, do not treat a brief burst-speed result as proof of long-term performance"
LONG = ("Household devices that stream video, download large game updates, back up photo libraries and join video calls at the same time "
        "all compete for the same shared wireless airtime during the evening")


def build(steps, wrap):
    """A one-scene spec rendered by the real renderer; returns (stage scene, layout QC errors)."""
    import json
    from scripts.youtube_factory.phase3.onscreen import caption_chunks
    from scripts.youtube_factory.qc import QCReport, check_layout
    from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer
    base = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    visual = {"type": "checklist", "steps": [{"title": s} for s in steps]}
    if wrap:
        visual["wrap"] = True
    spec = {"id": "t83", "title": "t", "series": "TECH EXPLAINED", "width": 1920, "height": 1080, "fps": 30, "style": {}, "tts": base["tts"], "thumbnail": {},
            "scenes": [{"id": "scene_001", "headline": "Three conclusions to avoid", "subhead": "Common mistakes", "kicker": "AVOID THIS", "visual_type": "checklist", "visual_instructions": "", "key_points": [],
                        "narration": " ".join(steps) + ".", "captions": [c for s in steps for c in caption_chunks(s + ".")], "visual": visual}]}
    n = len(steps)
    job = {"video_spec": spec, "fps": 30, "scenes": [{"id": "scene_001", "duration": 8.0, "sentences": [(k * 8.0 / n, (k + 1) * 8.0 / n, s) for k, s in enumerate(steps)]}]}
    r = VideoRenderer(job)
    rt = r.runtime(0)
    report = QCReport()
    check_layout(report, [rt], 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    stage = getattr(rt, "stage", None) or rt
    return stage, report.errors


class ChecklistWrapTests(unittest.TestCase):
    def test_scene_023_sentence_wraps_and_fits(self):
        stage, errors = build([S023, "First, do not automatically blame the ISP", "Performance can also be limited elsewhere on the internet"], wrap=True)
        self.assertEqual(errors, [])
        title, detail = stage.fits[0]
        self.assertTrue(title.fits)
        self.assertLessEqual(len(title.lines), 2)
        self.assertIsNone(detail)
        self.assertEqual(" ".join(title.lines), S023.upper())  # no truncation, no paraphrase

    def test_scene_025_sentence_wraps_and_fits(self):
        stage, errors = build([S025, "because burst speed is not equivalent to sustained speed", "A single slow moment cannot identify which component caused it"], wrap=True)
        self.assertEqual(errors, [])
        title, _ = stage.fits[0]
        self.assertTrue(title.fits)
        self.assertEqual(" ".join(title.lines), S025.upper())

    def test_long_sentence_moves_to_body_under_neutral_label(self):
        stage, errors = build([LONG, "Router placement also matters"], wrap=True)
        self.assertEqual(errors, [])
        self.assertEqual(stage.labels[0], "POINT 1")
        title, body = stage.fits[0]
        self.assertEqual(title.lines, ["POINT 1"])
        self.assertTrue(body.fits)
        self.assertEqual(" ".join(body.lines), LONG)  # the full grounded sentence stays visible, verbatim
        self.assertIsNone(stage.labels[1])  # short steps keep their own text as the title

    def test_single_step_uses_key_point_label(self):
        stage, errors = build([LONG], wrap=True)
        self.assertEqual(errors, [])
        self.assertEqual(stage.labels[0], "KEY POINT")

    def test_without_wrap_the_original_overflow_is_still_caught(self):
        _, errors = build([S023, "First, do not automatically blame the ISP"], wrap=False)
        self.assertTrue(any("extends outside" in e or "does not fit" in e or "overflow" in e.lower() for e in errors), errors)

    def test_neutral_labels_carry_no_factual_meaning(self):
        import re
        stage, _ = build([LONG, LONG + " again", LONG + " once more"], wrap=True)
        for label in stage.labels:
            self.assertRegex(label, re.compile(r"^(KEY POINT|POINT \d)$"))


class AutomotiveChecklistTests(unittest.TestCase):
    def test_automotive_checklists_keep_single_line_titles(self):
        stage, _ = build(["Measure resting voltage", "Check the alternator output"], wrap=False)
        self.assertFalse(stage.wrap)
        self.assertEqual(stage.labels, [None, None])
        for title, detail in stage.fits:
            self.assertEqual(len(title.lines), 1)
            self.assertIsNone(detail)

    def test_card_generator_opt_in(self):
        from scripts.youtube_factory.core.cards import auto_cards
        from scripts.youtube_factory.core.profiles import load_profile
        script = {"sections": [{"id": "s1", "kind": "mistakes", "title": "Avoid these", "scenes": [{"sentences": [
            {"text": "First, do not automatically blame the provider for the slowdown."}, {"text": "Second, do not assume every slowdown is interference."}]}]}]}
        types = ["callout", "bullet_list", "checklist", "flow", "comparison"]
        generic, _ = auto_cards(script, load_profile(ROOT, "technology"), types)
        auto, _ = auto_cards(script, load_profile(ROOT, "automotive"), types)
        self.assertEqual(generic["s1/scene1"]["type"], "checklist")
        self.assertTrue(generic["s1/scene1"].get("wrap"))
        self.assertNotIn("wrap", auto["s1/scene1"])


class TimeRangeSplitterTests(unittest.TestCase):
    """Phase 8.3: the generic clause splitter keeps clock times and time ranges together."""

    def cl(self, text):
        from scripts.youtube_factory.core.cards import clauses
        return clauses(text)

    def test_ranges_stay_intact(self):
        cases = {
            "In one FCC report, the busiest four-hour block was 7:00 p.m. to 11:00 p.m.": "7:00 p.m. to 11:00 p.m.",
            "Peak use usually runs 7 p.m. to 11 p.m. on weeknights.": "7 p.m. to 11 p.m.",
            "The provider window is 7:00 PM–11:00 PM for most homes.": "7:00 PM–11:00 PM",
            "Most traffic arrives 7–11 p.m. in many homes.": "7–11 p.m.",
            "The test ran from 9:30 a.m. through 10:45 a.m. each day.": "9:30 a.m. through 10:45 a.m.",
        }
        for text, span in cases.items():
            parts = self.cl(text)
            self.assertEqual(len(parts), 1, (text, parts))
            self.assertIn(span, parts[0])

    def test_sentence_ending_in_a_range_still_splits(self):
        parts = self.cl("The busiest block was 7:00 p.m. to 11:00 p.m. That finding should not be treated as a universal schedule.")
        self.assertEqual(parts, ["The busiest block was 7:00 p.m. to 11:00 p.m.", "That finding should not be treated as a universal schedule"])

    def test_ordinary_sentence_periods_still_split(self):
        self.assertEqual(self.cl("Devices compete for airtime. Interference adds delay; retries cut throughput."),
                         ["Devices compete for airtime", "Interference adds delay", "retries cut throughput"])
        self.assertEqual(self.cl("Results arrived at 7 p.m. and were checked later by staff."), ["Results arrived at 7 p.m. and were checked later by staff"])

    def test_wifi_card_keeps_the_range(self):
        import json
        path = ROOT / "projects" / "why_does_wi_fi_get_slower_at_night" / "onscreen_cards_auto.json"
        if not path.exists():
            self.skipTest("Wi-Fi project not present")
        nodes = [n["text"] for n in json.loads(path.read_text(encoding="utf-8"))["cards"]["s3/scene2"]["nodes"]]
        self.assertTrue(any("7:00 p.m. to 11:00 p.m." in n for n in nodes), nodes)
        self.assertFalse(any(n.strip().startswith("to 11:00") for n in nodes))

    def test_legacy_automotive_cards_do_not_use_the_splitter(self):
        import inspect
        from scripts.youtube_factory.phase3 import workflow
        src = inspect.getsource(workflow)
        self.assertEqual(src.count("auto_cards"), 2)  # imported and called only in the profile (idea project) branch
        self.assertIn("if profile is not None:", src)


if __name__ == "__main__":
    unittest.main()
