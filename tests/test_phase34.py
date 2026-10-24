"""Phase 3.4 tests: render-only visual plans never add unapproved words or alter approved scene text."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.errors import PipelineError  # noqa: E402
from scripts.youtube_factory.phase3.visual_plan import apply_plan, fingerprint, validate_plan  # noqa: E402


def content():
    scene = {
        "id": "scene_001", "kicker": "CAUSE · 1/1", "headline": "Find a Key-Off Drain", "subhead": "Key-off drain test",
        "narration": "Disconnect the negative battery cable, connect the red meter lead to the battery post.",
        "captions": ["Disconnect the negative battery cable,", "connect the red meter lead to the battery post."],
        "key_points": [], "visual_type": "checklist", "chapter": {"index": 0},
        "visual": {"type": "checklist", "steps": [{"title": "Disconnect negative cable", "detail": "Red lead to post"}]},
    }
    return {"thumbnail": {"line_1": "A", "line_2": "B"}, "scenes": [scene, {**copy.deepcopy(scene), "id": "scene_002"}]}


def plan(**p34):
    return {"suffix": "t", "scenes": {"scene_001": {"composition": "E", "type": "p34_meter", "p34": p34}, "scene_002": {"composition": "CARD"}}}


class VisualPlanTests(unittest.TestCase):
    def test_verbatim_labels_and_cues_pass(self):
        self.assertEqual(validate_plan(plan(labels={"post": "BATTERY POST", "red": "red meter lead"}, cues={"red": "red meter lead"}), content()), [])

    def test_invented_label_is_rejected(self):
        errors = validate_plan(plan(labels={"post": "NEGATIVE POST (-)"}), content())
        self.assertTrue(any("not a verbatim phrase" in e for e in errors), errors)

    def test_invented_number_is_rejected(self):
        errors = validate_plan(plan(labels={"x": "50 mA"}), content())
        self.assertTrue(errors)

    def test_cue_must_be_in_narration(self):
        errors = validate_plan(plan(cues={"red": "Red lead to post"}), content())  # card text, not narration
        self.assertTrue(any("does not occur" in e for e in errors), errors)

    def test_card_scene_cannot_change_type(self):
        p = plan()
        p["scenes"]["scene_002"] = {"composition": "CARD", "type": "p34_minimal"}
        self.assertTrue(validate_plan(p, content()))

    def test_unknown_p34_key_rejected(self):
        self.assertTrue(validate_plan(plan(statement="New claim"), content()))

    def test_apply_keeps_approved_text(self):
        c = content()
        before = [fingerprint(s) for s in c["scenes"]]
        summary = apply_plan(c, plan(labels={"post": "battery post"}))
        self.assertEqual(before, [fingerprint(s) for s in c["scenes"]])
        self.assertEqual(c["scenes"][0]["visual_type"], "p34_meter")
        self.assertEqual(c["scenes"][1]["visual_type"], "checklist")
        self.assertEqual(summary["scenes_changed"], 1)
        self.assertEqual(summary["distribution"], {"CARD": 1, "E": 1})

    def test_apply_rejects_bad_plan(self):
        with self.assertRaises(ValueError):
            apply_plan(content(), plan(labels={"x": "Replace the alternator"}))


class ReuseNarrationTests(unittest.TestCase):
    def test_refuses_changed_text(self):
        import numpy as np

        from scripts.youtube_factory.narration import reuse_narration, write_wav_mono

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            wav = tmp / "src.wav"
            write_wav_mono(wav, np.full(24000, 0.2, dtype=np.float32), 24000)
            manifest = {"video_id": "src", "narration_engine": "kokoro", "scenes": [{"id": "scene_001", "audio_path": str(wav), "duration_seconds": 1.0, "sentences": [{"start": 0.1, "end": 0.9, "text": "One sentence."}]}]}
            (tmp / "m.json").write_text(json.dumps(manifest), encoding="utf-8")
            ok = reuse_narration(manifest_path=tmp / "m.json", video_spec={"scenes": [{"id": "scene_001", "narration": "One sentence."}]}, audio_dir=tmp / "a", text_dir=tmp / "t", log=lambda *_: None)
            self.assertEqual(ok[0].wav_path.read_bytes(), wav.read_bytes())
            with self.assertRaises(PipelineError):
                reuse_narration(manifest_path=tmp / "m.json", video_spec={"scenes": [{"id": "scene_001", "narration": "Changed sentence."}]}, audio_dir=tmp / "b", text_dir=tmp / "t", log=lambda *_: None)


if __name__ == "__main__":
    unittest.main()
