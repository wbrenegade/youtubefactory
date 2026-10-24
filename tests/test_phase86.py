"""Phase 8.6 tests: complete section titles (never word-truncated), deterministic callout variants B-D with verbatim text,
icon variety, truncated-title QC, automotive unchanged. No network, no paid calls."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TITLES = {  # stored (truncated) headline -> section title
    "Why night changes the · 1/3": "Why night changes the network",
    "Peak-hour internet · 1/3": "Peak-hour internet congestion",
    "Your household shares · 4/4": "Your household shares capacity",
    "Neighbors compete for · 4/4": "Neighbors compete for airtime",
    "Signal and band still · 3/4": "Signal and band still matter",
    "Night slowdown is not · 4/4": "Night slowdown is not universal",
}


class SectionTitleTests(unittest.TestCase):
    def test_truncated_headlines_are_restored(self):
        from scripts.youtube_factory.phase3.storyboard import full_section_headline
        for stored, title in TITLES.items():
            out = full_section_headline(stored, title)
            self.assertEqual(out, f"{title} · {stored.split('· ')[1]}")

    def test_complete_or_custom_headlines_untouched(self):
        from scripts.youtube_factory.phase3.storyboard import full_section_headline
        self.assertEqual(full_section_headline("Three conclusions to avoid · 2/3", "Three conclusions to avoid"), "Three conclusions to avoid · 2/3")
        self.assertEqual(full_section_headline("Fast Morning, Slow Night", "The evening slowdown"), "Fast Morning, Slow Night")
        self.assertEqual(full_section_headline("Why ni · 1/3", "Why night changes the network"), "Why ni · 1/3")  # not a word prefix: left as is

    def test_generator_keeps_full_title_for_generic(self):
        from scripts.youtube_factory.core.cards import headline
        self.assertEqual(headline("Night slowdown is not universal", 4, 4, truncate=False), "Night slowdown is not universal · 4/4")
        self.assertEqual(headline("Night slowdown is not universal", 4, 4), "Night slowdown is not · 4/4")  # automotive default unchanged

    def test_qc_flags_truncated_titles(self):
        from scripts.youtube_factory.core.visual_qc import truncated_titles
        bad = {"scenes": [{"id": "s1", "headline": "Night slowdown is not · 4/4", "chapter": {"title": "Night slowdown is not universal"}}]}
        good = {"scenes": [{"id": "s1", "headline": "Night slowdown is not universal · 4/4", "chapter": {"title": "Night slowdown is not universal"}}]}
        self.assertTrue(truncated_titles(bad))
        self.assertEqual(truncated_titles(good), [])

    def test_existing_fixture_outputs_have_no_truncated_titles(self):
        from scripts.youtube_factory.core.visual_qc import truncated_titles
        for p in (ROOT / "fixtures" / "domain_render" / "output").glob("*/render_content.json"):
            self.assertEqual(truncated_titles(json.loads(p.read_text(encoding="utf-8"))), [], p)


def render_callout(visual: dict):
    from scripts.youtube_factory.phase3.onscreen import caption_chunks
    from scripts.youtube_factory.qc import QCReport, check_layout
    from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer
    base = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    text = visual["statement"]
    scene = {"id": "scene_001", "headline": "Your household shares capacity · 3/4", "subhead": "Why it happens", "kicker": "CAUSE", "visual_type": "callout",
             "visual_instructions": "", "key_points": [], "narration": text, "captions": caption_chunks(text), "visual": visual, "safe_text": True}
    spec = {"id": "t86", "title": "t", "series": "TECH EXPLAINED", "width": 1920, "height": 1080, "fps": 30, "style": {}, "tts": base["tts"], "thumbnail": {},
            "scenes": [scene], "layout_probe": "all_states"}
    r = VideoRenderer({"video_spec": spec, "fps": 30, "scenes": [{"id": "scene_001", "duration": 9.0, "sentences": [(0.3, 8.5, text)]}]})
    rt = r.runtime(0)
    rep = QCReport()
    check_layout(rep, [rt], 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    return rt.stage, rep.errors


class CalloutVariantTests(unittest.TestCase):
    SHORT = "Crowded networks slow the movement of data"
    LONG = "An evening slowdown may therefore reflect what everyone in the household is doing at once, rather than a change to the subscribed service itself."

    def test_each_variant_renders_verbatim_and_passes_qc(self):
        for v in "ABCD":
            for text in (self.SHORT, self.LONG):
                stage, errors = render_callout({"type": "callout", "statement": text, "detail": "", "icon": "bulb", "tone": "info", "variant": v, "wrap": True})
                self.assertEqual(errors, [], (v, text[:30]))
                self.assertEqual(stage.variant, v)
                shown = " ".join(stage.statement.lines) if stage.label is None else " ".join(stage.detail.lines)
                self.assertEqual(shown, text)  # never truncated or paraphrased

    def test_neutral_labels_only(self):
        from scripts.youtube_factory.scenes_generic import Callout
        self.assertEqual(set(Callout.VARIANT_LABEL.values()), {"KEY POINT", "MAIN IDEA"})

    def test_selection_is_deterministic_and_never_repeats_consecutively(self):
        from scripts.youtube_factory.phase3.storyboard import apply_presentation
        def scenes():
            return [{"id": f"s{i}", "headline": "h", "chapter": {"title": "h"}, "visual": {"type": "callout", "statement": "x y z", "icon": "magnifier"}}
                    for i in range(9)] + [{"id": "w", "headline": "h", "chapter": {"title": "h"}, "visual": {"type": "callout", "statement": "x", "icon": "warning"}}]
        a, b = scenes(), scenes()
        apply_presentation(a)
        apply_presentation(b)
        self.assertEqual([s["visual"]["variant"] for s in a], [s["visual"]["variant"] for s in b])
        vs = [s["visual"]["variant"] for s in a]
        self.assertTrue(all(x != y for x, y in zip(vs, vs[1:])))
        self.assertEqual(a[-1]["visual"]["icon"], "warning")  # semantic icons are kept
        self.assertLessEqual(sum(1 for s in a if s["visual"]["icon"] == "magnifier"), 5)

    def test_wifi_render_content(self):
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.phase3.workflow import render_content_for
        from scripts.youtube_factory.core.visual_qc import truncated_titles
        pr = Project(ROOT, "why_does_wi_fi_get_slower_at_night")
        if not pr.exists():
            self.skipTest("Wi-Fi project not present")
        c = render_content_for(load_settings(ROOT), pr, pr.read("storyboard.json"), video_id=pr.video_id)
        calls = [s["visual"]["variant"] for s in c["scenes"] if s["visual"]["type"] == "callout"]
        self.assertEqual(sorted(set(calls)), ["A", "B", "C", "D"])
        self.assertTrue(all(x != y for x, y in zip(calls, calls[1:])))
        self.assertEqual(truncated_titles(c), [])
        self.assertEqual(json.loads(pr.path("storyboard.json").read_text(encoding="utf-8"))["scenes"][0]["headline"], "Why night changes the · 1/3")  # approved file untouched


class AutomotiveUnchangedTests(unittest.TestCase):
    def test_legacy_content_has_no_presentation_changes(self):
        from scripts.youtube_factory.phase3.storyboard import to_render_content
        board = {"topic": "t", "scenes": [{"id": "s1", "narration": "x y z.", "captions": ["x"], "headline": "Why the battery · 1/3", "chapter": {"title": "Why the battery dies"},
                                           "visual": {"type": "callout", "statement": "a b c", "icon": "magnifier"}}]}
        c = to_render_content(board, video_id="v", title="t", thumbnail={}, series="BEFORE YOU REPLACE IT", root=ROOT)
        self.assertEqual(c["scenes"][0]["headline"], "Why the battery · 1/3")
        self.assertNotIn("variant", c["scenes"][0]["visual"])


if __name__ == "__main__":
    unittest.main()
