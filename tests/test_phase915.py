"""Phase 9.1.5: battery-acid PPE rule scoped for new writer modes, no forced safety section for automotive_diagnostic,
legacy behavior unchanged, duplicate human claims refused. No model calls, $0."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.checks import run_checks  # noqa: E402


class C:
    def __init__(self, cid, text, status="verified"):
        self.id, self.text, self.quote, self.status, self.source_id, self.notes = cid, text, text, status, "S1", []


class Pack:
    def __init__(self, claims):
        self.claims = claims

    def verified_claims(self):
        return [c for c in self.claims if c.status == "verified"]

    def claim(self, cid):
        return next((c for c in self.claims if c.id == cid), None)

    def source(self, sid):
        return None


def script(sentences, writer_mode=None, kinds=("hook", "cause", "ending"), domain="automotive"):
    secs = []
    for i, kind in enumerate(kinds):
        sents = sentences if i == 1 else [{"text": "Here is the idea.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]
        ids = sorted({c for s in sents for c in s["claim_ids"]})
        secs.append({"id": f"s{i + 1}", "kind": kind, "title": kind, "scenes": [{"narration": " ".join(s["text"] for s in sents), "claim_ids": ids, "sentences": sents,
                                                                               "captions": [s["text"] for s in sents], "key_points": [], "visual": {"type": "callout", "statement": "x"}}]})
    sc = {"sections": secs, "domain": domain}
    if writer_mode:
        sc["writer_mode"] = writer_mode
    return sc


HUB = [{"text": "Even minor corrosion at the hub joint can generate measurable runout.", "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]
PACK = Pack([C("C1", "Even minor corrosion at the hub joint can generate measurable runout."), C("C2", "Brake pads wear.")])


def kinds_of(flags):
    return [(f.kind, f.message) for f in flags]


class BatteryAcidRuleTests(unittest.TestCase):
    def test_hub_corrosion_does_not_trigger_battery_ppe_in_diagnostic_mode(self):
        flags = run_checks(script(HUB, "automotive_diagnostic"), PACK, ROOT)
        self.assertFalse([m for k, m in kinds_of(flags) if k == "missing_caution" and "Battery acid" in m])

    def test_real_battery_context_still_triggers_in_diagnostic_mode(self):
        txt = "Corrosion on the battery terminals should be cleaned off."
        pk = Pack([C("C1", txt)])
        sents = [{"text": txt, "type": "technical", "claim_ids": ["C1"], "procedure": "none"}]
        flags = run_checks(script(sents, "automotive_diagnostic"), pk, ROOT)
        self.assertTrue([m for k, m in kinds_of(flags) if k == "missing_caution" and "Battery acid" in m])

    def test_legacy_scripts_keep_the_original_trigger(self):
        for mode in (None, "legacy_battery", "legacy_automotive"):
            flags = run_checks(script(HUB, mode), PACK, ROOT)
            self.assertTrue([m for k, m in kinds_of(flags) if k == "missing_caution" and "Battery acid" in m], mode)


class SafetySectionTests(unittest.TestCase):
    def test_diagnostic_mode_does_not_require_a_safety_section(self):
        flags = run_checks(script(HUB, "automotive_diagnostic"), PACK, ROOT)
        self.assertNotIn(("structure", "no dedicated safety section"), kinds_of(flags))

    def test_diagnostic_mode_flags_unaddressed_verified_safety_evidence(self):
        pk = Pack(PACK.claims + [C("C3", "Never drive with brake fluid leaking from a caliper.")])
        flags = run_checks(script(HUB, "automotive_diagnostic"), pk, ROOT)
        self.assertTrue([m for k, m in kinds_of(flags) if k == "safety_evidence" and "C3" in m])

    def test_legacy_and_generic_keep_the_safety_section_rule(self):
        for mode in (None, "legacy_battery"):
            self.assertIn(("structure", "no dedicated safety section"), kinds_of(run_checks(script(HUB, mode), PACK, ROOT)), mode)


class DuplicateHumanClaimTests(unittest.TestCase):
    def test_same_claim_twice_is_refused(self):
        import argparse
        import shutil

        import factory
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import ApprovalError
        from tests.test_phase912 import make_project

        q = "Often when a customer has a problem with brake pedal pulsation, it is misdiagnosed as a warped rotor."
        p = make_project({"S1": ("https://www.wagnerbrake.com/t.html", q)})
        p.write("topic.json", {"question": "Why does my car shake when braking?"})
        for d in ("profiles", "data"):
            shutil.copytree(ROOT / d, p.root / d)
        try:
            args = argparse.Namespace(slug="x", source="S1", quote=q, text=q, question=None)
            self.assertEqual(factory.cmd_claim(Settings(root=p.root), args), 0)
            with self.assertRaises(ApprovalError):
                factory.cmd_claim(Settings(root=p.root), args)
            self.assertEqual(len(p.evidence().claims), 1)
        finally:
            shutil.rmtree(p.root, ignore_errors=True)


class DuplicateRetirementTests(unittest.TestCase):
    def test_duplicate_is_held_kept_for_audit_and_counted_once(self):
        from scripts.youtube_factory.phase5 import pack as P

        a, b = C("C155", "Pulsation is often misdiagnosed as a warped rotor."), C("C156", "Pulsation is often misdiagnosed as a warped rotor.")
        pk = Pack([a, b])
        ann = {"claims": {"C155": {"question_id": "misconceptions"}, "C156": {"question_id": "misconceptions", "duplicate_of": "C155"}}}
        self.assertEqual(P.apply_duplicates(pk, ann), ["C156"])
        self.assertEqual([c.id for c in pk.verified_claims()], ["C155"])
        self.assertIn("duplicate of C155", b.notes[-1])
        self.assertEqual(len(pk.claims), 2)  # kept for audit, id never reused
        P.apply_duplicates(pk, ann)
        self.assertEqual(sum(n.startswith("duplicate of") for n in b.notes), 1)  # idempotent

    def test_real_project_c156_retired(self):
        from scripts.youtube_factory.phase3.project import Project

        pr = Project(ROOT, "why_does_my_car_shake_when_braking")
        pk = pr.evidence()
        self.assertEqual((pk.claim("C155").status, pk.claim("C156").status), ("verified", "needs_review"))
        self.assertEqual([(r["a"], r["b"]) for r in pr.read("conflict_resolutions.json")["resolutions"]], [("C12", "C134"), ("C12", "C155")])


class BrakeScriptStateTests(unittest.TestCase):
    def test_brake_script_clean(self):
        import json
        import re

        from scripts.youtube_factory.phase3.project import Project

        pr = Project(ROOT, "why_does_my_car_shake_when_braking")
        sc = pr.read("script.json")
        text = " ".join(st["text"] for s in sc["sections"] for scn in s["scenes"] for st in scn["sentences"])
        self.assertNotIn("180", text)
        self.assertNotRegex(text, r"(?i)\bthe evidence\b|supported possibilities|the sources")
        self.assertNotRegex(text, r"^Record |\. Record ")
        cited = {c for s in sc["sections"] for scn in s["scenes"] for st in scn["sentences"] for c in st.get("claim_ids", [])}
        self.assertNotIn("C12", cited)
        self.assertNotIn("usually means", text)
        self.assertNotIn("180", json.dumps(pr.read("onscreen_cards_auto.json")))
        self.assertEqual([f.id for f in pr.flags() if f.severity == "block"], [])
        self.assertNotIn("C156", cited)
        self.assertTrue({"C85", "C59", "C139", "C140"} <= cited)
        self.assertNotRegex(text, r"\bSupported\b")
        self.assertTrue(re.search(r"often misdiagnosed as a warped rotor", text))


if __name__ == "__main__":
    unittest.main()
