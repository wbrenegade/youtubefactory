"""Phase 9.1.4: writer modes. Legacy battery/P0420 prompts byte-identical; non-battery automotive ideas get the evidence-driven
automotive_diagnostic context (no battery systems, no mandatory key-off/engine-running labels). No model calls, $0."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.phase3 import multipass as M  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402
from scripts.youtube_factory.phase3.workflow import word_targets  # noqa: E402
from scripts.youtube_factory.phase3.writer_modes import automotive_diagnostic_context, writer_mode, writer_setup  # noqa: E402

BASE = json.loads((ROOT / "tests" / "fixtures_writer_legacy_baseline.json").read_text(encoding="utf-8"))
AUTO = load_profile(ROOT, "automotive")
BRAKE = "why_does_my_car_shake_when_braking"
BATTERY_ONLY = ("battery condition", "parasitic draw", "parasitic-draw", "charging system", "charging output", "discharged battery",
                "modules asleep", "meter in series", "key-off test")
BRAKE_CAUSES = ("rotor", "runout", "caliper", "disc thickness", "lug", "hub", "warped", "brake pad", "dtv")


def idea_mode(idea):
    return writer_mode({"domain": "automotive", "idea": idea, "question": idea}, AUTO)


class Cap:
    def generate_json(self, system, prompt, **kw):
        self.system, self.prompt = system, prompt
        raise RuntimeError("captured; no model call")


class ModeSelectionTests(unittest.TestCase):
    def test_battery_family_selects_legacy_battery(self):
        for idea in ("Why does my car battery keep dying?", "Why does my battery drain overnight?", "Why won't my car battery stay charged?",
                     "What causes parasitic draw on a car battery?"):
            self.assertEqual(idea_mode(idea), "legacy_battery", idea)

    def test_other_automotive_topics_select_automotive_diagnostic(self):
        for idea in ("Why does my car shake when braking?", "Why does my steering wheel vibrate at highway speed?", "Why does my engine hesitate when accelerating?",
                     "Why does my brake pedal pulsate?", "Why does my car pull to one side while braking?", "What does code P0420 mean?",
                     "Why does my check engine light flash?"):
            self.assertEqual(idea_mode(idea), "automotive_diagnostic", idea)

    def test_real_projects(self):
        self.assertEqual(writer_setup(ROOT, Project(ROOT, "battery_keeps_dying_longform"))["mode"], "legacy_battery")
        self.assertEqual(writer_setup(ROOT, Project(ROOT, "code_p0420"))["mode"], "legacy_automotive")
        self.assertEqual(writer_setup(ROOT, Project(ROOT, BRAKE))["mode"], "automotive_diagnostic")
        self.assertEqual(writer_setup(ROOT, Project(ROOT, "why_does_wi_fi_get_slower_at_night"))["mode"], "generic_profile")

    def test_saas_projects_forbid_meta_narration_in_every_mode(self):
        p = Project(ROOT, BRAKE)
        topic = p.read("topic.json")
        self.assertFalse(writer_setup(ROOT, p, topic)["ctx"].no_meta)   # local automotive run: unchanged
        saas = writer_setup(ROOT, p, {**topic, "no_meta_narration": True})
        self.assertEqual(saas["mode"], "automotive_diagnostic")
        self.assertTrue(saas["ctx"].no_meta)


class LegacyByteIdentityTests(unittest.TestCase):
    def test_battery_and_p0420_writer_context_and_plan_prompt_unchanged(self):
        for slug in ("battery_keeps_dying_longform", "code_p0420"):
            p = Project(ROOT, slug)
            setup = writer_setup(ROOT, p)
            ctx = setup["ctx"]
            fields = {k: v for k, v in dataclasses.asdict(ctx).items() if k in BASE["_ctx_fields"]}
            self.assertEqual(hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest(), BASE[slug]["ctx_sha"], slug)
            cap = Cap()
            with self.assertRaises(RuntimeError):
                M.pass1_plan(cap, p.read("topic.json")["question"], p.evidence(), BASE["_targets"], ctx)  # frozen: measured wpm follows the latest render
            self.assertEqual(hashlib.sha256(cap.system.encode()).hexdigest(), BASE[slug]["plan_system_sha"], slug)
            self.assertEqual(hashlib.sha256(cap.prompt.encode()).hexdigest(), BASE[slug]["plan_prompt_sha"], slug)
            self.assertIs(M.context_for_profile(None), M.AUTOMOTIVE)


class DiagnosticContextTests(unittest.TestCase):
    def setUp(self):
        self.setup = writer_setup(ROOT, Project(ROOT, BRAKE))
        self.ctx = self.setup["ctx"]
        self.text = " ".join([self.ctx.system, self.ctx.review_system, self.ctx.plan_rules, self.ctx.write_procedure_rule, *self.ctx.review_categories.values()]).lower()

    def test_no_battery_only_instructions(self):
        generic = automotive_diagnostic_context(AUTO)
        g = " ".join([generic.system, generic.plan_rules, generic.write_procedure_rule]).lower()
        for phrase in BATTERY_ONLY:
            self.assertNotIn(phrase, g, phrase)
        self.assertNotIn("battery", g)

    def test_key_off_engine_running_not_injected_globally(self):
        self.assertIn("ONLY if the cited evidence states that condition", self.ctx.write_procedure_rule)
        self.assertNotIn("key_off", self.ctx.plan_rules)
        self.assertNotIn("key-off", self.ctx.system.lower())
        self.assertFalse(self.setup["legacy_battery_prompt"])

    def test_generic_writer_has_no_fixed_brake_causes(self):
        generic = automotive_diagnostic_context(AUTO)
        g = " ".join([generic.system, generic.review_system, generic.plan_rules, *generic.review_categories.values()]).lower()
        for word in BRAKE_CAUSES:
            self.assertNotIn(word, g, word)

    def test_editorial_rule_comes_from_resolution_records(self):
        self.assertEqual(len(self.setup["guidance"]), 1)
        self.assertIn("often misdiagnosed as a warped rotor", self.ctx.system)
        self.assertIn("often misdiagnosed as a warped rotor", self.ctx.review_system)
        self.assertNotIn("warped", automotive_diagnostic_context(AUTO).system)  # not a global rule

    def test_plan_prompt_has_questions_evidence_and_framework(self):
        p = Project(ROOT, BRAKE)
        prompt = M.plan_prompt(p.read("topic.json")["question"], p.evidence(), word_targets(ROOT), self.ctx)
        for needle in ("RESEARCH QUESTIONS", "not_conclude", "diagnostic_sequence", "What should a viewer NOT conclude", "C155", "C134", "C123",
                       "diagnostic sequence before replacing", "should NOT automatically conclude"):
            self.assertIn(needle, prompt, needle)
        self.assertNotIn("C12 [", prompt)  # excluded claim never reaches the writer
        self.assertNotIn("C156 [", prompt)  # retired duplicate never reaches the writer
        for phrase in ("battery condition / discharge", "parasitic draw", "charging system and connections", "key-off parasitic-draw"):
            self.assertNotIn(phrase, prompt)

    def test_excluded_c12_absent_but_supported_causes_available(self):
        verified = {c.id for c in Project(ROOT, BRAKE).evidence().verified_claims()}
        self.assertNotIn("C12", verified)
        self.assertTrue({"C123", "C134", "C155"} <= verified)
        self.assertNotIn("C156", verified)  # retired as an exact duplicate of C155

    def test_reviewer_generalized(self):
        cats = " ".join(self.ctx.review_categories.values())
        self.assertIn("editorial rule", cats)
        self.assertIn("excluded", cats)
        self.assertNotIn("discharged battery described as failed", cats)
        self.assertNotIn("parasitic-draw testing confused", cats)

    def test_validators_accept_new_kinds_and_labels(self):
        verified = {"C1", "C2", "C3"}
        targets = {"min": 100, "max": 200}
        secs = [{"id": f"s{i}", "kind": k, "title": "T", "purpose": "p", "procedure_context": pc, "claim_ids": ids, "target_words": 25}
                for i, (k, pc, ids) in enumerate([("hook", "none", []), ("answer", "none", ["C1"]), ("mechanism", "none", ["C1"]), ("cause", "inspection", ["C2"]),
                                                  ("diagnosis", "measurement", ["C3"]), ("ending", "none", [])], start=1)]
        self.assertEqual(M.validate_plan({"sections": secs, "must_include": []}, verified, targets, self.ctx), [])
        self.assertTrue(M.validate_plan({"sections": secs, "must_include": []}, verified, targets, M.AUTOMOTIVE))  # legacy kinds unchanged


class ChecksGateTests(unittest.TestCase):
    def test_battery_cause_check_only_in_battery_modes(self):
        from scripts.youtube_factory.phase3.checks import sentence_checks

        claims = [type("C", (), {"id": f"C{i}", "text": t, "quote": t, "status": "verified"})() for i, t in enumerate(["Parasitic draw drains a battery.", "A fuse draw test.", "Rotor runout."], 1)]
        pack = type("Pk", (), {"claims": claims, "verified_claims": lambda self: claims})()
        script = {"sections": [{"id": "s1", "scenes": [{"sentences": [{"text": "Runout matters.", "type": "technical", "claim_ids": ["C3"], "procedure": "none"}]}]}]}
        for battery_causes, expect in ((True, True), (False, False)):
            flags = []
            sentence_checks(script, pack, lambda sev, code, where, msg: flags.append(code), automotive=True, battery_causes=battery_causes)
            self.assertEqual("missing_cause" in flags, expect)


class NoPaidCallsTests(unittest.TestCase):
    def test_preview_makes_no_model_call(self):
        import contextlib
        import io
        from argparse import Namespace
        from unittest import mock

        import factory
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3 import llm

        with mock.patch.object(llm.LLMClient, "__init__", side_effect=AssertionError("no client may be created")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(factory.cmd_writer_context(Settings(root=ROOT), Namespace(slug=BRAKE, show_prompt=True)), 0)
        out = buf.getvalue()
        self.assertIn("writer_mode: automotive_diagnostic", out)
        self.assertIn("excluded claims: C12", out)


if __name__ == "__main__":
    unittest.main()
