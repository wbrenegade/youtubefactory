"""Phase 8.5 tests: generic callouts are never empty (generator + render-time repair), Callout wrap/KEY POINT fallback,
the content-card invariant, production visual QC (errors block, diversity/duration warn), and invalidate-render.
No network, no paid calls."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WIFI_SCENES = {  # the real sentences behind the four empty cards in the first production render
    "scene_014": ["That means simultaneous uploading and downloading are both part of the demand placed on the shared wireless medium.",
                  "Household bandwidth sharing can even affect the quality of services such as voice over internet protocol during some periods."],
    "scene_015": ["An evening slowdown may therefore reflect what everyone in the household is doing at once, rather than a change to the subscribed service itself."],
    "scene_029": ["Another set of FCC tests found that most tested ISPs delivered actual peak-period speeds that were generally 80 percent or better than advertised rates.",
                  "DSL results in one report were similar during busy and non-busy hours, making congestion less likely as the explanation in that specific comparison."],
    "scene_033": ["The real answer is found by identifying which component is limiting performance and whether congestion is involved."],
}
KINDS = {"scene_014": "cause", "scene_015": "cause", "scene_029": "caveat", "scene_033": "ending"}
ALLOWED = ["process_flow", "comparison", "labeled_diagram", "cause_effect", "simple_chart", "checklist", "icon_grid", "callout", "bullet_list", "flow"]


def render_callout(statement: str, wrap: bool = True):
    from scripts.youtube_factory.phase3.onscreen import caption_chunks
    from scripts.youtube_factory.qc import QCReport, check_layout
    from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer
    base = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    visual = {"type": "callout", "statement": statement, "detail": "", "icon": "magnifier", "tone": "info"}
    if wrap:
        visual["wrap"] = True
    scene = {"id": "scene_001", "headline": "Your household shares · 3/4", "subhead": "Why it happens", "kicker": "CAUSE", "visual_type": "callout",
             "visual_instructions": "", "key_points": [], "narration": statement, "captions": caption_chunks(statement), "visual": visual, "safe_text": True}
    spec = {"id": "t85", "title": "t", "series": "TECH EXPLAINED", "width": 1920, "height": 1080, "fps": 30, "style": {}, "tts": base["tts"], "thumbnail": {},
            "scenes": [scene], "layout_probe": "all_states"}
    r = VideoRenderer({"video_spec": spec, "fps": 30, "scenes": [{"id": "scene_001", "duration": 12.0, "sentences": [(0.3, 11.0, statement)]}]})
    rt = r.runtime(0)
    rep = QCReport()
    check_layout(rep, [rt], 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    return rt.stage, rep.errors


class GeneratorTests(unittest.TestCase):
    def test_old_fallback_was_empty_new_is_grounded(self):
        from scripts.youtube_factory.core.cards import choose_visual
        for sid, sents in WIFI_SCENES.items():
            old = choose_visual(KINDS[sid], sents, ALLOWED, wrap=False)  # the pre-8.5 / automotive behaviour
            self.assertEqual((old["type"], old["statement"]), ("callout", ""), sid)
            new = choose_visual(KINDS[sid], sents, ALLOWED, wrap=True)
            self.assertEqual(new["type"], "callout")
            self.assertEqual(new["statement"], sents[0])  # complete approved sentence, verbatim
            self.assertTrue(new["wrap"])

    def test_more_shapes_never_empty(self):
        from scripts.youtube_factory.core.cards import choose_visual
        cases = [
            ["Devices that negotiate lower physical-layer rates occupy the shared radio channel for longer, which reduces capacity available to every other client on that network."],
            ["Interference—from microwaves, baby monitors, or neighboring access points—raises retry rates; retries, in turn, consume airtime that other transmissions needed."],
            ["Multipath fading, shadowing, and co-channel contention from overlapping basic service sets can each lower the achievable modulation and coding scheme index."],
        ]
        for sents in cases:
            self.assertGreater(len(sents[0]), 100)
            from scripts.youtube_factory.core.visual_qc import payload_problems, visual_strings
            v = choose_visual("cause", sents, ["callout"], wrap=True)
            self.assertEqual(payload_problems({"scenes": [{"id": "s", "visual": v}]}), [], v)  # whatever card type is chosen, it has content
            for text in visual_strings(v):  # and every visible string is verbatim narration
                self.assertIn(text.rstrip("."), sents[0])

    def test_automotive_fallback_unchanged(self):
        from scripts.youtube_factory.core.cards import choose_visual
        v = choose_visual("cause", WIFI_SCENES["scene_015"], ALLOWED, wrap=False)
        self.assertEqual(v, {"type": "callout", "statement": "", "detail": "", "icon": "magnifier", "tone": "info"})


class CalloutWrapTests(unittest.TestCase):
    def test_four_wifi_sentences_render_inside_the_card(self):
        for sid, sents in WIFI_SCENES.items():
            stage, errors = render_callout(sents[0])
            self.assertEqual(errors, [], sid)
            self.assertTrue(stage.statement.fits, sid)
            shown = " ".join(stage.statement.lines) if stage.label is None else " ".join(stage.detail.lines)
            self.assertEqual(shown, sents[0])  # nothing truncated or paraphrased

    def test_too_long_sentence_uses_key_point_label_and_full_body(self):
        long = ("Because every station shares the same channel, a single slow or distant device that transmits at a low data rate holds the medium "
                "for longer on each frame, and during busy evening hours when many devices are active this extra airtime adds up and reduces the "
                "throughput that remains for all of the other phones, laptops and televisions connected to that access point.")
        stage, errors = render_callout(long)
        self.assertEqual(errors, [])
        self.assertEqual(stage.label, "KEY POINT")
        self.assertEqual(stage.statement.lines, ["KEY POINT"])
        self.assertEqual(" ".join(stage.detail.lines), long)
        self.assertTrue(stage.detail.fits)


class InvariantTests(unittest.TestCase):
    def problems(self, visual):
        from scripts.youtube_factory.core.visual_qc import payload_problems
        return payload_problems({"scenes": [{"id": "s1", "visual": visual}]})

    def test_empty_cards_are_errors(self):
        self.assertTrue(self.problems({"type": "callout", "statement": "", "icon": "magnifier"}))  # icon alone
        self.assertTrue(self.problems({"type": "callout", "statement": "KEY POINT", "detail": ""}))  # structural label alone
        self.assertTrue(self.problems({"type": "bullet_list", "items": [{"text": "", "icon": "check"}]}))
        self.assertTrue(self.problems({"type": "checklist", "steps": [{"title": ""}]}))
        self.assertTrue(self.problems({"type": "process_flow", "nodes": [{"text": "  "}]}))

    def test_real_content_passes(self):
        self.assertEqual(self.problems({"type": "callout", "statement": "Crowded channels slow data"}), [])
        self.assertEqual(self.problems({"type": "callout", "statement": "KEY POINT", "detail": "Crowded channels slow data down."}), [])
        self.assertEqual(self.problems({"type": "bullet_list", "items": [{"text": "Neighbors compete for airtime"}]}), [])
        self.assertEqual(self.problems({"type": "checklist", "steps": [{"title": "Check the band"}]}), [])
        self.assertEqual(self.problems({"type": "process_flow", "nodes": [{"text": "Demand rises"}]}), [])


class ProductionVisualQCTests(unittest.TestCase):
    def spec(self, statement="Crowded channels slow data", n_callouts=1, n_other=1):
        scenes = [{"id": f"c{i}", "headline": "h", "captions": ["c"], "visual": {"type": "callout", "statement": statement}} for i in range(n_callouts)]
        scenes += [{"id": f"f{i}", "headline": "h", "captions": ["c"], "visual": {"type": "process_flow", "nodes": [{"text": "Demand rises"}]}} for i in range(n_other)]
        return {"series": "TECH EXPLAINED", "title": "t", "thumbnail": {"engine": "generic"}, "scenes": scenes}

    def run_qc(self, spec, duration=None):
        from scripts.youtube_factory.core.visual_qc import production_visual_qc
        return production_visual_qc(spec, {"checks": {"thumbnail": {"engine": "generic"}}}, root=ROOT, profile_id="technology", brand_label="TECH EXPLAINED",
                                    target_minutes=[7.0, 9.0], duration_seconds=duration)

    def test_empty_card_blocks(self):
        out = self.run_qc(self.spec(statement=""))
        self.assertFalse(out["passed"])
        self.assertTrue(any("render empty" in e for e in out["errors"]))

    def test_diversity_and_duration_are_warnings_only(self):
        out = self.run_qc(self.spec(n_callouts=3, n_other=1), duration=556.8)
        self.assertTrue(out["passed"])
        self.assertTrue(any("layout overuse" in w for w in out["warnings"]))
        self.assertTrue(any("duration 556.8s" in w and "+16.8s" in w for w in out["warnings"]))

    def test_brand_leak_blocks(self):
        spec = self.spec()
        spec["series"] = "BEFORE YOU REPLACE IT"
        self.assertFalse(self.run_qc(spec)["passed"])

    def test_render_runs_visual_qc_before_frames(self):
        import inspect
        from scripts.youtube_factory.phase3 import workflow
        src = inspect.getsource(workflow.render)
        self.assertLess(src.index("production_visual_qc(content"), src.index("run_pipeline_v2("))
        self.assertIn('qc["passed"] = bool(qc.get("passed")) and post["passed"]', src)


class RenderTimeRepairTests(unittest.TestCase):
    def test_generic_render_content_fills_empty_callouts(self):
        from scripts.youtube_factory.core.narration_config import render_audio_settings
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase3.storyboard import to_render_content
        board = {"topic": "t", "scenes": [{"id": "scene_015", "narration": WIFI_SCENES["scene_015"][0], "captions": ["x"],
                                           "sentences": [{"text": WIFI_SCENES["scene_015"][0]}], "visual": {"type": "callout", "statement": "", "detail": "", "icon": "magnifier"}}]}
        c = to_render_content(board, video_id="v", title="t", thumbnail={}, series="TECH EXPLAINED", root=ROOT,
                              audio_settings=render_audio_settings(ROOT, load_profile(ROOT, "technology")))
        self.assertEqual(c["scenes"][0]["visual"]["statement"], WIFI_SCENES["scene_015"][0])
        self.assertTrue(c["scenes"][0]["visual"]["wrap"])
        self.assertEqual(board["scenes"][0]["visual"]["statement"], "")  # the approved storyboard object is not modified

    def test_legacy_render_content_untouched(self):
        from scripts.youtube_factory.phase3.storyboard import to_render_content
        board = {"topic": "t", "scenes": [{"id": "s1", "narration": "x y z.", "captions": ["x"], "visual": {"type": "callout", "statement": ""}}]}
        c = to_render_content(board, video_id="v", title="t", thumbnail={}, series="BEFORE YOU REPLACE IT", root=ROOT)
        self.assertEqual(c["scenes"][0]["visual"], {"type": "callout", "statement": ""})


class InvalidateRenderTests(unittest.TestCase):
    def test_invalidate_keeps_history_and_archives(self):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.core.pipeline import invalidate_render
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project
        root = Path(tempfile.mkdtemp())
        try:
            (root / "projects" / "p").mkdir(parents=True)
            (root / "logs").mkdir()
            p = Project(root, "p")
            p.write("topic.json", {"question": "q"})
            S.init(p, "idea")
            for st in ("classified", "researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload"):
                S.advance(p, st)
            p.path("ready_for_review").mkdir()
            (p.path("ready_for_review") / "video.mp4").write_bytes(b"x")
            p.write("render_report.json", {"video": "v"})
            with mock.patch.object(Project, "check_render_allowed", lambda self: {}):
                out = invalidate_render(Settings(root=root), "p", reason="empty cards", affected=["scene_014"], reviewer="Tyler")
            self.assertEqual(out["state"], "approved")
            self.assertFalse(p.path("ready_for_review").exists())
            arch = Path(out["archive"])
            self.assertTrue((arch / "ready_for_review" / "video.mp4").exists())
            self.assertTrue((arch / "REJECTED.json").exists())
            pipe = S.pipeline(p)
            self.assertTrue(any(h.get("state") == "ready_to_upload" for h in pipe["history"]))
            self.assertEqual(pipe["render_rejections"][0]["affected_scenes"], ["scene_014"])
            self.assertEqual(S.resume_point(p), "approved")
            with self.assertRaises(S.StateError):
                S.invalidate_render(p, reason="again")  # not rendered any more
        finally:
            shutil.rmtree(root, ignore_errors=True)


class InvalidateRenderGuardTests(unittest.TestCase):
    """invalidate-render must never pull the state out from under a render in progress."""

    def _project(self, final_state):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.phase3.project import Project
        root = Path(tempfile.mkdtemp())
        (root / "projects" / "p").mkdir(parents=True)
        (root / "logs").mkdir()
        p = Project(root, "p")
        p.write("topic.json", {"question": "q"})
        S.init(p, "idea")
        for st in ("classified", "researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload"):
            S.advance(p, st)
            if st == final_state:
                break
        p.path("ready_for_review").mkdir()
        (p.path("ready_for_review") / "video.mp4").write_bytes(b"x")
        return root, p

    def test_refused_while_rendering_and_nothing_moved(self):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.core.pipeline import invalidate_render
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import ApprovalError, Project
        root, p = self._project("rendering")
        try:
            with mock.patch.object(Project, "check_render_allowed", lambda self: {}):
                with self.assertRaises(ApprovalError) as ctx:
                    invalidate_render(Settings(root=root), "p", reason="x")
            self.assertIn("render is in progress", str(ctx.exception))
            self.assertEqual(S.current(p), "rendering")
            self.assertTrue((p.path("ready_for_review") / "video.mp4").exists())  # nothing archived
            self.assertFalse(p.path("render_archive").exists())
            with self.assertRaises(S.StateError):
                S.invalidate_render(p, reason="x")  # the state-level backstop refuses too
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_force_allowed_and_recorded(self):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.core.pipeline import invalidate_render
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project
        root, p = self._project("rendering")
        try:
            with mock.patch.object(Project, "check_render_allowed", lambda self: {}):
                invalidate_render(Settings(root=root), "p", reason="crashed render left state stuck", force=True)
            self.assertEqual(S.current(p), "approved")
            self.assertTrue(S.pipeline(p)["render_rejections"][-1]["forced_while_rendering"])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_finished_render_still_invalidates_normally(self):
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.core.pipeline import invalidate_render
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project
        root, p = self._project("ready_to_upload")
        try:
            with mock.patch.object(Project, "check_render_allowed", lambda self: {}):
                out = invalidate_render(Settings(root=root), "p", reason="visual defect")
            self.assertEqual(out["state"], "approved")
            self.assertNotIn("forced_while_rendering", S.pipeline(p)["render_rejections"][-1])
        finally:
            shutil.rmtree(root, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
