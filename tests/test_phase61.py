"""Phase 6.1 tests: safety-consequence matching is word-start based (misfire is not 'fire'), still catches real
safety reasons, and the on-screen check still blocks unsupported damage/fire wording."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.checks import consequences, sentence_checks  # noqa: E402
from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack, Source  # noqa: E402


def run(scene_text_card: str, claim_text: str, quote: str) -> list[tuple[str, str]]:
    pack = EvidencePack([Source("S1", "u", "d", 1, "ok")], [Claim("C1", claim_text, "S1", quote, True, "verified", "m")])
    script = {"sections": [{"id": "s1", "scenes": [{"narration": "n", "claim_ids": ["C1"], "captions": [],
                                                    "sentences": [{"text": "n", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}],
                                                    "visual": {"type": "callout", "statement": scene_text_card}}]}]}
    out = []
    sentence_checks(script, pack, lambda sev, kind, where, msg: out.append((sev, kind)))
    return out


class ConsequenceTests(unittest.TestCase):
    def test_misfire_is_not_fire(self):
        self.assertNotIn("fire", consequences("An ignition misfire can send unburned fuel into the exhaust."))
        self.assertNotIn("burn", consequences("unburned fuel"))
        self.assertIn("fire", consequences("Gasoline vapors are a fire hazard."))
        self.assertIn("damag", consequences("Leaks can damage the converter."))
        self.assertIn("overheat", consequences("the converter can overheat"))

    def test_onscreen_misfire_card_not_flagged_as_fire(self):
        flags = run("Misfire can overheat the converter", "Misfiring can overheat the converter.", "Converters can overheat due to ignition misfiring.")
        self.assertNotIn(("block", "onscreen_safety_rationale"), flags)

    def test_onscreen_unsupported_damage_still_blocked(self):
        flags = run("Leaks can damage the exhaust", "Exhaust leaks can affect oxygen sensor readings.", "Leaks in the exhaust system can affect O2 sensor readings.")
        self.assertIn(("block", "onscreen_safety_rationale"), flags)

    def test_onscreen_unsupported_fire_still_blocked(self):
        flags = run("Fire risk from leaks", "Exhaust leaks can affect oxygen sensor readings.", "Leaks in the exhaust system can affect O2 sensor readings.")
        self.assertIn(("block", "onscreen_safety_rationale"), flags)

    def test_evidence_misfire_does_not_support_fire(self):
        flags = run("Fire risk", "Misfiring can overheat the converter.", "Converters can overheat due to ignition misfiring.")
        self.assertIn(("block", "onscreen_safety_rationale"), flags)  # stricter: 'misfiring' in evidence no longer covers 'fire'


class MetaNarrationTests(unittest.TestCase):
    def test_supported_checks_is_meta(self):
        from scripts.youtube_factory.phase3.checks import META
        self.assertTrue(META.search("If engine condition is in question, supported checks include cylinder balance."))
        self.assertTrue(META.search("Supported inspection areas include locations near exhaust hangers."))
        self.assertFalse(META.search("If engine condition is in question, checks include cylinder balance."))
        self.assertFalse(META.search("The engine is supported by motor mounts."))  # ordinary use of the word


if __name__ == "__main__":
    unittest.main()
