"""Phase 3.2 tests: targeted repair validator, deterministic on-screen layer, grounding check."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_phase3 import make_root, make_script  # noqa: E402
from test_phase31 import T, pack_fixture, scene_with  # noqa: E402

from scripts.youtube_factory.phase3 import checks  # noqa: E402
from scripts.youtube_factory.phase3.onscreen import apply_cards, caption_chunks, headline_for  # noqa: E402
from scripts.youtube_factory.phase3.repair import apply_repair, build_prompt, validate_repair  # noqa: E402

ORDER = [{"before": "C2", "label_before": "wait", "after": "C1", "label_after": "connect", "source": "test"}]


def base_script():
    sc = scene_with([T("A parasitic drain is current drawn after the engine is off.", ["C1"], proc="key_off"), T("Let the car sit for 10 to 45 minutes so the modules can sleep.", ["C2"], proc="key_off")])
    s = make_script({"diagnosis": [sc], "ending": [scene_with([T("The supplied evidence does not establish a normal output.")])]})
    s["sections"][0]["id"], s["sections"][1]["id"] = "s1", "s2"
    return s


class RepairValidatorTests(unittest.TestCase):
    def setUp(self):
        self.pack = pack_fixture()
        self.script = base_script()

    def good(self):
        return {"sections": {"s1": [T("Let the car sit for 10 to 45 minutes so the modules can sleep.", ["C2"], proc="key_off"), T("A parasitic drain is current drawn after the engine is off.", ["C1"], proc="key_off")]},
                "sentence_edits": [{"id": "s2.1.1", "action": "delete"}]}

    def test_accepts_clean_repair_and_applies(self):
        self.assertEqual(validate_repair(self.good(), self.script, self.pack, ["s1"], ["s2.1.1"], ORDER, (1, 500), ("s1",)), [])
        out = apply_repair(self.script, self.good())
        self.assertEqual(out["sections"][1]["scenes"], [])  # meta sentence deleted
        self.assertEqual(out["sections"][0]["scenes"][0]["sentences"][0]["claim_ids"], ["C2"])

    def test_rejects_meta_threshold_order_and_numbers(self):
        bad = self.good()
        bad["sections"]["s1"] = [T("A parasitic drain is current drawn after the engine is off.", ["C1"], proc="key_off"),
                                 T("Let the car sit for 10 to 45 minutes so the modules can sleep.", ["C2"], proc="key_off"),
                                 T("Readings between 50 and 100 milliamps are borderline according to the evidence.", ["C1"], proc="key_off"),
                                 T("Wait 5 minutes more.", ["C2"], proc="key_off")]
        errors = " | ".join(validate_repair(bad, self.script, self.pack, ["s1"], ["s2.1.1"], ORDER, (1, 500), ("s1",)))
        for needle in ("evidence system", "between 50 and 100", "appears before", "numbers"):
            self.assertIn(needle, errors)

    def test_procedure_labels_follow_the_writer_mode(self):
        from scripts.youtube_factory.phase3.writer_modes import DIAG_PROCEDURES
        diag = self.good()
        diag["sections"]["s1"][0]["procedure"] = "professional_test"
        self.assertTrue(any("procedure must be one of" in e for e in validate_repair(diag, self.script, self.pack, ["s1"], ["s2.1.1"], ORDER, (1, 500), ("s1",))))
        self.assertEqual(validate_repair(diag, self.script, self.pack, ["s1"], ["s2.1.1"], ORDER, (1, 500), ("s1",), DIAG_PROCEDURES), [])
        prompt = build_prompt(self.script, self.pack, [], ["s1"], [], [], [], (1, 500), DIAG_PROCEDURES)
        self.assertIn("professional_test", prompt)

    def test_requires_exact_edit_coverage(self):
        bad = self.good()
        bad["sentence_edits"] = []
        self.assertTrue(any("sentence_edits must cover" in e for e in validate_repair(bad, self.script, self.pack, ["s1"], ["s2.1.1"], ORDER, (1, 500))))


class OnscreenTests(unittest.TestCase):
    def test_caption_chunks_are_verbatim(self):
        text = "Disconnect the negative battery cable, connect the red meter lead to the battery post, and connect the black lead to the removed cable so all current flows through the meter."
        chunks = caption_chunks(text)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(" ".join(chunks), text)
        self.assertTrue(all(len(c) <= 110 for c in chunks))

    def test_headlines_unique_and_short(self):
        heads = {headline_for("Cause One: Battery Condition", i, 3) for i in (1, 2, 3)}
        self.assertEqual(len(heads), 3)
        self.assertTrue(all(len(h) <= 32 for h in heads))

    def test_grounding_blocks_invented_words(self):
        root = make_root()
        pack = pack_fixture()
        s = make_script({"safety": [scene_with([T("Do not start the engine with the ammeter connected, or you can blow the ammeter.", ["C7"], proc="key_off")])]})
        apply_cards(s, {"safety/scene1": {"type": "safety_warning", "statement": "Do not start the engine with the ammeter connected", "detail": "Risk of personal injury"}})
        s["sections"][0]["id"] = "safety"
        kinds = {(f.severity, f.kind) for f in checks.run_checks(s, pack, root)}
        self.assertIn(("block", "onscreen_ungrounded"), kinds)
        apply_cards(s, {"safety/scene1": {"type": "safety_warning", "statement": "Do not start the engine with the ammeter connected", "detail": "You can blow the ammeter."}})
        kinds = {(f.severity, f.kind) for f in checks.run_checks(s, pack, root)}
        self.assertNotIn(("block", "onscreen_ungrounded"), kinds)


if __name__ == "__main__":
    unittest.main()
