"""Phase 9.1.1: automotive symptom concept relevance, targeted gap round, corrective-vs-explanation conflict check (no network, no paid calls)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.phase5 import pack as P  # noqa: E402
from scripts.youtube_factory.phase5.gaps import plan_gap_tasks  # noqa: E402

CONCEPTS = load_profile(ROOT, "automotive")["symptom_concepts"]
DIAG = " Diagnose by measuring and inspecting; check and test the cause. "


def groups(idea):
    return [g["id"] for g in P.concept_groups(idea, CONCEPTS)]


class ConceptMappingTests(unittest.TestCase):
    def test_symptom_ideas_map_to_groups(self):
        self.assertEqual(groups("Why does my car shake when braking?"), ["vibration", "braking"])
        self.assertEqual(groups("Why does my steering wheel vibrate when stopping?"), ["vibration", "braking", "steering"])
        self.assertEqual(groups("Why does my brake pedal pulsate?"), ["vibration", "braking"])
        self.assertEqual(groups("What causes brake judder?"), ["vibration", "braking"])
        self.assertEqual(groups("Vibration under braking"), ["vibration", "braking"])
        self.assertEqual(groups("Why does my engine hesitate when accelerating?"), ["acceleration"])
        self.assertEqual(groups("Why does my car vibrate at highway speed?"), ["vibration", "speed"])

    def test_non_symptom_ideas_keep_legacy_keywords(self):
        self.assertEqual(groups("Why does my car battery keep dying?"), [])
        self.assertEqual(groups("What does code P0420 mean?"), [])

    def test_whole_words_only(self):
        g = P.concept_groups("Why does my car shake when braking?", CONCEPTS)
        a = P.assess_concepts("We discuss discounts and discard old disclaimers. " * 5 + "Shake shake shake." + DIAG * 2, g, 3)
        self.assertEqual(a["concept_hits"]["braking"], 0)


class RelevanceTests(unittest.TestCase):
    def setUp(self):
        self.g = P.concept_groups("Why does my car shake when braking?", CONCEPTS)

    def test_pulsation_article_now_relevant(self):
        text = "Brake pedal pulsation is caused by rotor thickness variation; judder through the steering wheel." + DIAG * 2
        a = P.assess_concepts(text, self.g, 3)
        self.assertTrue(a["usable"], a)
        self.assertFalse(P.assess_text(text, ["braking", "shake"], 3)["usable"])  # the old literal keywords missed it

    def test_one_generic_word_is_not_enough(self):
        brakes_only = "Brake fluid, brake lines, brake hoses and brake pads." + DIAG * 2
        vib_only = "Engine vibration and shaking at idle from motor mounts." + DIAG * 2
        self.assertFalse(P.assess_concepts(brakes_only, self.g, 3)["usable"])
        self.assertFalse(P.assess_concepts(vib_only, self.g, 3)["usable"])
        self.assertFalse(P.assess_concepts("Brake vibration." + DIAG * 2, self.g, 3)["usable"])  # 2 hits < 3

    def test_sales_and_diag_rules_unchanged(self):
        self.assertFalse(P.assess_concepts("Brake rotor vibration pulsation judder.", self.g, 3)["usable"])  # no diagnostic language

    def test_policy_wiring(self):
        import json
        import shutil
        import tempfile

        from scripts.youtube_factory.phase5.policy import load_policy
        from scripts.youtube_factory.phase5.run import assess_source

        tmp = Path(tempfile.mkdtemp())
        try:
            for d in ("profiles", "data"):
                shutil.copytree(ROOT / d, tmp / d)
            pdir = tmp / "p"
            pdir.mkdir()
            pol = load_policy(tmp, {"domain": "automotive", "idea": "Why does my car shake when braking?", "question": "Why does my car shake when braking?"}, pdir)
            self.assertEqual([g["id"] for g in pol["concept_groups"]], ["vibration", "braking"])
            self.assertIn("not_conclude", pol["gap_search_hints"])
            self.assertNotIn("pulsation", pol["keywords"])  # support-check subject terms are unchanged
            src = type("S", (), {"title": "", "url": "u"})()
            self.assertTrue(assess_source(pol, {}, "Rotor pulsation and judder." + DIAG * 2, src, {})["usable"])
            legacy = load_policy(tmp, {"domain": "automotive", "idea": "Why does my car battery keep dying?", "question": "Why does my car battery keep dying?"}, pdir)
            self.assertNotIn("concept_groups", legacy)
            self.assertNotIn("relevance_terms", legacy)
            json.dumps(pol)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TargetedRoundTests(unittest.TestCase):
    def test_targeted_plan_is_narrow_and_prefers_new_domains(self):
        pol = {"gap_search": {"max_tasks": 5}, "gap_search_hints": {"not_conclude": "symptom does not prove a part"}, "trusted_search_domains": ["a.gov"],
               "coverage_categories": [{"id": "not_conclude", "questions": ["not_conclude"]}]}
        rows = [{"id": "not_conclude", "critical": True}]
        tasks = plan_gap_tasks(pol, rows, ["old query"], prefer_other_than=["underhoodservice.com"])
        self.assertEqual([t["categories"] for t in tasks], [["not_conclude"], ["not_conclude"]])
        self.assertTrue(all("underhoodservice.com" in t["hint"] and "symptom does not prove" in t["hint"] for t in tasks))
        self.assertEqual(tasks[0]["avoid_queries"], ["old query"])


class ConflictGroupingTests(unittest.TestCase):
    def test_corrective_claims_are_checked_against_explanations(self):
        C = type("C", (), {"__eq__": lambda self, o: self is o, "__hash__": None})  # like the real Claim dataclass: unhashable

        def claim(cid, sid, text):
            c = C()
            c.id, c.source_id, c.text, c.status = cid, sid, text, "verified"
            return c

        claims = [claim("C12", "S7", "Pulsation usually means a warped rotor."), claim("C50", "S4", "Runout by itself is not a direct or sole generator of pulsation.")]
        pack = type("Pk", (), {"claims": claims})()
        ann = {"claims": {"C12": {"question_id": "what_is_it", "question_ids": ["what_is_it", "why_it_happens"]},
                          "C50": {"question_id": "not_conclude", "question_ids": ["not_conclude"]}}}
        seen = []

        class LLM:
            def generate_json(self, system, prompt, purpose, max_tokens):
                seen.append((purpose, prompt))
                if "C12" in prompt and "C50" in prompt:
                    return {"conflicts": [{"a": "C12", "b": "C50", "explanation": "one says pulsation means warping, the other that runout alone does not cause it"}]}
                return {"conflicts": []}

        found = P.semantic_conflicts(LLM(), pack, ann, {})
        self.assertEqual([(k["a"], k["b"]) for k in found], [("C12", "C50")])
        self.assertTrue(any("not_conclude~vs~explanations" in p for p, _ in seen))


class FailedPaidStageTests(unittest.TestCase):
    def test_spend_of_a_failed_paid_stage_is_recorded(self):
        import shutil
        import tempfile
        from unittest import mock

        from scripts.youtube_factory.core import budget as B
        from scripts.youtube_factory.core import pipeline as PL
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project

        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "projects" / "x").mkdir(parents=True)
            pr = Project(tmp, "x")
            B.set_budget(pr, 1.0)
            totals = iter([2.00, 2.04])

            def boom():
                raise TypeError("bug after paying")

            with mock.patch.object(PL, "_ledger_total", lambda s: next(totals)):
                with self.assertRaises(TypeError):
                    PL._paid_stage(Settings(root=tmp), pr, "research", boom)
            b = B.load(pr)
            self.assertAlmostEqual(b["spent"]["research"], 0.04)
            self.assertIn("FAILED", b["log"][-1]["note"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
