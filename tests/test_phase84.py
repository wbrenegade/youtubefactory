"""Phase 8.4 tests: generic bullet-list safe inset, timing-independent layout probe, grammatical thumbnail headlines,
generic branding in the shared render/preflight content builder. Automotive unchanged. No network, no paid calls."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILING = "Broadband performance can vary significantly by technology and specific provider"
ITEMS = ["Nighttime slowdowns were not equally large across the FCC measurements", FAILING,
         "while peak-period performance can also vary by service tier"]


def bullet_qc(*, generic: bool, reveal_shift: float, probe: bool | None = None):
    """Scene_027-style bullet list through the real renderer + layout QC, with a chosen reveal timing."""
    from scripts.youtube_factory.phase3.onscreen import caption_chunks
    from scripts.youtube_factory.qc import QCReport, check_layout
    from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer
    base = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    scene = {"id": "scene_027", "headline": "Night slowdown is not · 1/4", "subhead": "What you notice", "kicker": "PART 8", "visual_type": "bullet_list",
             "visual_instructions": "", "key_points": [], "narration": " ".join(i + "." for i in ITEMS),
             "captions": [c for i in ITEMS for c in caption_chunks(i + ".")],
             "visual": {"type": "bullet_list", "items": [{"text": t, "icon": "warning"} for t in ITEMS], "tone": "info"}}
    spec = {"id": "t84", "title": "t", "series": "TECH EXPLAINED", "width": 1920, "height": 1080, "fps": 30, "style": {}, "tts": base["tts"], "thumbnail": {},
            "scenes": [scene]}
    if generic:
        scene["safe_text"] = True
    if probe if probe is not None else generic:
        spec["layout_probe"] = "all_states"
    spans, cursor = [], 0.3 + reveal_shift
    for t in ITEMS:
        spans.append((cursor, cursor + 3.1, t))
        cursor += 3.43
    r = VideoRenderer({"video_spec": spec, "fps": 30, "scenes": [{"id": "scene_027", "duration": cursor + 0.6, "sentences": spans}]})
    rt = r.runtime(0)
    rep = QCReport()
    check_layout(rep, [rt], 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    return rt, rep.errors


class BulletListSafeInsetTests(unittest.TestCase):
    SHIFTS = (0.0, 0.017, 0.033, 0.05, 0.067, 0.083)  # different reveal phases relative to the old 0.1 s probe grid

    def test_failing_text_passes_with_safe_inset_at_every_timing(self):
        for shift in self.SHIFTS:
            rt, errors = bullet_qc(generic=True, reveal_shift=shift)
            self.assertEqual(errors, [], shift)
            fit = rt.stage.fits[1]
            self.assertEqual(" ".join(fit.lines), FAILING)  # never truncated
            self.assertGreaterEqual(fit.size, 26)  # minimum readable size kept
            row = rt.stage.rows[1]
            worst = max(r.rect.x1 for r in rt.report.stage_text if r.text.startswith("Broadband performance"))
            self.assertLessEqual(worst, row.x1 - rt.stage.SAFE_INSET + 1, shift)  # inside the row in every reveal state

    def test_old_layout_is_caught_independent_of_timing(self):
        for shift in self.SHIFTS:
            _, errors = bullet_qc(generic=False, reveal_shift=shift, probe=True)
            self.assertTrue(any("Broadband performance" in e and "partially overlaps graphic 'row1'" in e for e in errors), (shift, errors))

    def test_old_grid_probe_could_miss_it(self):
        missed = [s for s in self.SHIFTS if not bullet_qc(generic=False, reveal_shift=s, probe=False)[1]]
        self.assertTrue(missed)  # documents the original timing-dependent blind spot

    def test_automotive_bullets_unchanged(self):
        rt, _ = bullet_qc(generic=False, reveal_shift=0.0, probe=False)
        from scripts.youtube_factory.layout import fit_text
        W = rt.stage.W
        for item, fit in zip(ITEMS, rt.stage.fits):
            ref = fit_text(item, family="display", max_width=W - 2 * 46 - 150, max_height=rt.stage.rows[0].h - 24, max_size=40, min_size=26, max_lines=2, variation="SemiBold")
            self.assertEqual((fit.lines, fit.size), (ref.lines, ref.size))
        self.assertEqual(rt._animation_samples(), [])  # legacy content: original 0.1 s probe only


class ThumbnailHeadlineTests(unittest.TestCase):
    def h(self, idea):
        from scripts.youtube_factory.core.metadata_generic import thumbnail_headline
        return thumbnail_headline(idea)

    def test_required_examples(self):
        self.assertEqual(self.h("Why does Wi-Fi get slower at night?"), "WHY WI-FI SLOWS AT NIGHT")
        self.assertEqual(self.h("Why is the sky blue?"), "WHY IS THE SKY BLUE?")
        self.assertEqual(self.h("How does credit utilization work?"), "HOW CREDIT UTILIZATION WORKS")
        self.assertEqual(self.h("Why did the Roman Empire fall?"), "WHY THE ROMAN EMPIRE FELL")
        self.assertEqual(self.h("What causes inflation?"), "WHAT CAUSES INFLATION")

    def test_long_title_becomes_its_key_words(self):
        # 2026-11-14: a whole 13-word title fails the thumbnail check (max 7 words) and stopped real videos; use the key words
        idea = "Why do some electric vehicle batteries lose range faster in extreme cold weather?"
        out = self.h(idea)
        self.assertEqual(out, "ELECTRIC VEHICLE BATTERIES LOSE RANGE?")

    def test_never_dangling_or_broken(self):
        from scripts.youtube_factory.core.metadata_generic import DANGLING
        for idea in ("Why does Wi-Fi get slower at night?", "Why do cats purr?", "Can cold weather drain a car battery?",
                     "Does charging overnight damage a phone battery?", "What is a credit score?", "How do vaccines train the immune system?",
                     "Why does my phone get hotter when charging?"):
            out = self.h(idea)
            self.assertNotIn(out.split()[-1].lower().rstrip("?"), DANGLING, out)
            self.assertNotEqual(out, "WHY WI-FI GET SLOWER AT?")
            self.assertNotRegex(out, r"^WHY [A-Z-]+ GET ")  # an auxiliary is never dropped without conjugating the verb

    def test_entities_preserved(self):
        self.assertIn("WI-FI", self.h("Why does Wi-Fi get slower at night?"))


class GenericBrandingTests(unittest.TestCase):
    def test_wifi_render_and_preflight_content_use_profile_brand(self):
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.phase3.workflow import render_content_for
        pr = Project(ROOT, "why_does_wi_fi_get_slower_at_night")
        if not pr.exists():
            self.skipTest("Wi-Fi project not present")
        c = render_content_for(load_settings(ROOT), pr, pr.read("storyboard.json"), video_id=pr.video_id)
        self.assertEqual(c["series"], "TECH EXPLAINED")
        self.assertNotIn("BEFORE YOU REPLACE IT", json.dumps(c, ensure_ascii=False).upper())
        self.assertEqual(c["layout_probe"], "all_states")
        self.assertTrue(all(s.get("safe_text") for s in c["scenes"]))

    def test_preflight_source_has_no_automotive_label_for_generic(self):
        import inspect
        from scripts.youtube_factory.phase3 import workflow
        src = inspect.getsource(workflow.layout_preflight)
        self.assertIn("render_content_for", src)  # generic projects preflight the renderer's exact content

    def test_legacy_automotive_keeps_channel_label(self):
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.phase3.workflow import render_content_for
        pr = Project(ROOT, "battery_keeps_dying_longform")
        if not pr.exists():
            self.skipTest("battery project not present")
        c = render_content_for(load_settings(ROOT), pr, pr.read("storyboard.json"), video_id="probe_only")
        self.assertEqual(c["series"], "BEFORE YOU REPLACE IT")
        self.assertNotIn("layout_probe", c)
        self.assertFalse(any("safe_text" in s for s in c["scenes"]))


if __name__ == "__main__":
    unittest.main()
