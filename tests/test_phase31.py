"""Phase 3.1 tests: spending control, multi-pass validators/orchestration, PASS 5 checks.

No network and no paid calls: HTTP is monkeypatched and the model is a scripted fake.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_phase3 import make_root, make_script  # noqa: E402

from scripts.youtube_factory.phase3 import checks, evidence, llm, multipass, workflow  # noqa: E402
from scripts.youtube_factory.phase3.config import load_settings  # noqa: E402

FAKE_KEY = "sk-test-DO-NOT-LOG-1234567890"


def paid_settings(root, **extra):
    env = {"YTF_LLM_PROVIDER": "ollama", "YTF_LLM_MODEL": "qwen2.5:7b", "YTF_SCRIPT_PROVIDER": "openai_compatible", "YTF_SCRIPT_MODEL": "gpt-5.4",
           "OPENAI_API_KEY": FAKE_KEY, "YTF_MAX_SPEND_USD": "5"}
    env.update(extra)
    shutil_copy_prices(root)
    return load_settings(root, env=env)


def shutil_copy_prices(root):
    target = root / "data" / "model_prices.json"
    if not target.exists():
        target.write_text((ROOT / "data" / "model_prices.json").read_text(encoding="utf-8"), encoding="utf-8")


class SpendingTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.calls = []
        self._orig = llm.post_json

        def fake_post(url, payload, headers=None, **kw):
            self.calls.append((url, payload, headers))
            return {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "prompt_tokens_details": {"cached_tokens": 200}, "completion_tokens_details": {"reasoning_tokens": 300}}}

        llm.post_json = fake_post

    def tearDown(self):
        llm.post_json = self._orig

    def test_paid_disabled_unless_command_allows(self):
        s = paid_settings(self.root)
        with self.assertRaises(llm.LLMUnavailable):
            llm.LLMClient(s, role="script")
        client = llm.LLMClient(s, role="script", allow_paid=True)
        self.assertEqual(client.label, "openai_compatible:gpt-5.4")
        self.assertEqual((client.s.price_input_per_mtok, client.s.price_output_per_mtok), (2.5, 15.0))

    def test_unknown_model_price_refused(self):
        s = paid_settings(self.root, YTF_SCRIPT_MODEL="gpt-9-unknown")
        with self.assertRaises(llm.LLMUnavailable) as ctx:
            llm.LLMClient(s, role="script", allow_paid=True)
        self.assertIn("No price known", str(ctx.exception))

    def test_run_cap_refuses_before_sending_and_logs(self):
        budget = llm.RunBudget(cap_usd=0.05)
        client = llm.LLMClient(paid_settings(self.root), role="script", allow_paid=True, run_budget=budget)
        with self.assertRaises(llm.BudgetExceeded):
            client.generate("s", "p" * 4000, purpose="test", max_tokens=8000)  # worst case 8000*15/1e6 = $0.12 > $0.05
        self.assertEqual(self.calls, [])  # nothing sent
        self.assertEqual(budget.summary()["refused_calls"], 1)
        ledger = (self.root / "logs" / "llm_spend.json").read_text(encoding="utf-8")
        self.assertIn('"refused": true', ledger)
        self.assertNotIn(FAKE_KEY, ledger)

    def test_lifetime_cap_enforced(self):
        client = llm.LLMClient(paid_settings(self.root, YTF_MAX_SPEND_USD="0.01"), role="script", allow_paid=True, run_budget=llm.RunBudget(1.0))
        with self.assertRaises(llm.BudgetExceeded) as ctx:
            client.generate("s", "p", purpose="test", max_tokens=2000)
        self.assertIn("YTF_MAX_SPEND_USD", str(ctx.exception))

    def test_cost_accounting_and_payload(self):
        budget = llm.RunBudget(cap_usd=1.0)
        audit = self.root / "audit"
        client = llm.LLMClient(paid_settings(self.root), audit_dir=audit, role="script", allow_paid=True, run_budget=budget)
        client.generate("system", "prompt", purpose="test", max_tokens=1000)
        url, payload, headers = self.calls[0]
        self.assertIn("max_completion_tokens", payload)
        self.assertNotIn("temperature", payload)
        self.assertEqual(payload["reasoning_effort"], "medium")
        self.assertEqual(headers["Authorization"], "Bearer " + FAKE_KEY)
        expected = 800 / 1e6 * 2.5 + 200 / 1e6 * 0.25 + 500 / 1e6 * 15.0
        self.assertAlmostEqual(budget.spent_usd, expected, places=9)
        call = budget.calls[0]
        self.assertEqual((call["input_tokens"], call["output_tokens"], call["cached_input_tokens"], call["reasoning_tokens"]), (1000, 500, 200, 300))
        for path in (self.root / "logs" / "llm_spend.json", audit / "llm_calls.jsonl"):
            self.assertNotIn(FAKE_KEY, path.read_text(encoding="utf-8"))

    def test_truncated_output_not_retried(self):
        def truncated(url, payload, headers=None, **kw):
            self.calls.append(1)
            return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}], "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}

        llm.post_json = truncated
        client = llm.LLMClient(paid_settings(self.root), role="script", allow_paid=True, run_budget=llm.RunBudget(1.0))
        with self.assertRaises(llm.TruncatedOutput):
            client.generate("s", "p", purpose="test", max_tokens=1000)
        self.assertEqual(len(self.calls), 1)


def pack_fixture():
    src = [evidence.Source("S1", "https://www.fluke.com/a", "fluke.com", 2, "ok"), evidence.Source("S2", "https://www.underhoodservice.com/b", "underhoodservice.com", 2, "ok")]
    claims = [
        evidence.Claim("C1", "A parasitic drain is current drawn from the battery after the engine is off.", "S1", "A parasitic drain occurs when a vehicle continues drawing current from the battery after the engine is off.", True, "verified", "human"),
        evidence.Claim("C2", "Let the vehicle sit for 10 to 45 minutes so the modules can enter sleep mode.", "S1", "Let the vehicle sit for 10–45 minutes so modules can enter sleep mode.", True, "verified", "human"),
        evidence.Claim("C3", "Do not crank the engine while the multimeter is in current mode.", "S1", "Do not crank the engine or operate high-current devices while the multimeter is in current mode.", True, "verified", "human"),
        evidence.Claim("C4", "Voltage drop checks across connections are done with the engine running.", "S2", "using your voltmeter to run voltage drop checks across the connections when the engine is running.", True, "verified", "human"),
        evidence.Claim("C5", "Low charging voltage does not automatically mean the alternator is bad.", "S2", "don't automatically assume the starter or alternator is bad and needs to be replaced", True, "verified", "human"),
        evidence.Claim("C6", "A battery may be replaced even when it is only discharged.", "S1", "they'll probably sell you a new one, even if your current battery is only discharged", True, "verified", "human"),
        evidence.Claim("C7", "With an ammeter in series, do not start the engine or you can blow the ammeter.", "S1", "DO NOT start the engine or turn on the headlights or you will blow your ammeter.", True, "verified", "human"),
    ]
    return evidence.EvidencePack(src, claims)


TARGETS = {"wpm": 140.0, "wpm_source": "test", "min": 40, "max": 200, "target": 120, "minutes": [7.0, 9.0]}


def plan_fixture():
    return {
        "sections": [
            {"id": "s1", "kind": "hook", "title": "Dead Again?", "purpose": "hook", "procedure_context": "none", "claim_ids": [], "target_words": 20},
            {"id": "s2", "kind": "cause", "title": "Parasitic Drain", "purpose": "explain", "procedure_context": "key_off", "claim_ids": ["C1", "C2", "C7"], "target_words": 30},
            {"id": "s3", "kind": "cause", "title": "Charging System", "purpose": "explain", "procedure_context": "engine_running", "claim_ids": ["C4", "C5"], "target_words": 30},
            {"id": "s4", "kind": "safety", "title": "Safety", "purpose": "warn", "procedure_context": "key_off", "claim_ids": ["C3"], "target_words": 15},
            {"id": "s5", "kind": "mistakes", "title": "Mistakes", "purpose": "warn", "procedure_context": "none", "claim_ids": ["C6"], "target_words": 15},
            {"id": "s6", "kind": "ending", "title": "Answer", "purpose": "answer", "procedure_context": "none", "claim_ids": [], "target_words": 15},
        ],
        "safety_warnings": [{"warning": "Do not crank in current mode", "claim_ids": ["C3"]}],
        "uncertainties": [], "must_include": ["C1", "C4"], "excluded_claims": [], "missing_evidence": [],
    }


def T(text, ids=(), typ=None, proc="none"):
    return {"text": text, "type": typ or ("technical" if ids else "nontechnical"), "claim_ids": list(ids), "procedure": proc}


def draft_fixture(bad=False):
    return {"sections": [
        {"id": "s1", "sentences": [T("Your car started fine yesterday, and this morning it is completely silent."), T("Let's find out why, before you buy anything.")]},
        {"id": "s2", "sentences": [T("A parasitic drain is current that keeps flowing after the engine is off.", ["C1"], proc="key_off"),
                                   T("Let the car sit for 10 to 45 minutes so the modules can fall asleep before you read the draw.", ["C2"], proc="key_off")]},
        {"id": "s3", "sentences": [T("Low charging voltage does not automatically mean the alternator is bad.", ["C5"], proc="engine_running"),
                                   T("Voltage drop checks across the connections are done with the engine running.", ["C4"], proc="engine_running")]},
        {"id": "s4", "sentences": [T("Never crank the engine while the multimeter is in current mode, because it can create dangerous electrical surges." if bad else "Do not crank the engine while the multimeter is in current mode.", ["C3"], proc="key_off")]},
        {"id": "s5", "sentences": [T("A battery is sometimes replaced when it was only discharged.", ["C6"])]},
        {"id": "s6", "sentences": [T("So test first, and replace only the part that actually failed.")]},
    ]}


class FakeWriter:
    """Scripted stand-in for the production model (test double; makes no calls)."""

    label = "fake:writer"

    def __init__(self, responses):
        self.responses = list(responses)
        self.purposes = []

    def generate_json(self, system, prompt, purpose, max_tokens=0, validator=None, repairs=1, temperature=0):
        self.purposes.append(purpose)
        data = self.responses.pop(0)
        errors = validator(data) if validator else []
        if errors:
            raise ValueError("; ".join(errors))
        return data


class MultipassTests(unittest.TestCase):
    def setUp(self):
        self.pack = pack_fixture()
        self.verified = {c.id for c in self.pack.verified_claims()}

    def test_plan_validation(self):
        self.assertEqual(multipass.validate_plan(plan_fixture(), self.verified, TARGETS), [])
        bad = plan_fixture()
        bad["sections"][1]["claim_ids"] = ["C99"]
        bad["sections"][2]["kind"] = "diagnosis"
        errors = multipass.validate_plan(bad, self.verified, TARGETS)
        self.assertTrue(any("not verified" in e for e in errors))
        self.assertTrue(any("'cause' section" in e for e in errors))

    def test_script_validation(self):
        self.assertEqual(multipass.validate_script(draft_fixture(), plan_fixture(), self.verified, TARGETS), [])
        bad = draft_fixture()
        bad["sections"][1]["sentences"][0]["claim_ids"] = []
        bad["sections"][0]["sentences"][0]["text"] += " [C1]"
        errors = multipass.validate_script(bad, plan_fixture(), self.verified, TARGETS)
        self.assertTrue(any("technical but cites no claim" in e for e in errors))
        self.assertTrue(any("must not contain claim ids" in e for e in errors))

    def test_script_validation_rejects_meta_narration(self):
        bad = draft_fixture()
        bad["sections"][1]["sentences"][0]["text"] = "The evidence does not provide a universal formula for writing an optimal prompt."
        from scripts.youtube_factory.core.profiles import load_profile
        generic = multipass.context_for_profile(load_profile(ROOT, "general_education"))
        self.assertTrue(generic.no_meta)
        errors = multipass.validate_script(bad, plan_fixture(), self.verified, TARGETS, check_length=False, ctx=generic)
        self.assertTrue(any("talks about the evidence" in e for e in errors))
        errors = multipass.validate_script(bad, plan_fixture(), self.verified, TARGETS, check_length=False)  # automotive baseline is frozen
        self.assertFalse(any("talks about the evidence" in e for e in errors))

    def test_card_provenance_note_is_not_onscreen_text(self):
        from scripts.youtube_factory.phase3.checks import visual_strings
        vis = {"type": "callout", "statement": "Shown.", "filled_from": "complete approved narration sentence (Phase 8.5 empty-callout fallback, no model)"}
        self.assertEqual(visual_strings(vis), ["Shown."])

    def test_review_and_revision_validation(self):
        draft = draft_fixture(bad=True)
        surge = draft["sections"][3]["sentences"][0]["text"]
        review = {"findings": [{"id": "R1", "severity": "blocking", "category": 5, "sentence": surge, "explanation": "surges not in evidence", "claim_ids": ["C3", "C7"], "correction": "Use C7: you can blow the meter."}]}
        self.assertEqual(multipass.validate_review(review, draft), [])
        self.assertTrue(multipass.validate_review({"findings": [dict(review["findings"][0], sentence="paraphrased sentence")]}, draft))
        unchanged = dict(draft, resolutions=[{"finding_id": "R1", "action": "fixed", "note": "x"}])
        errors = multipass.validate_revision(unchanged, plan_fixture(), self.verified, TARGETS, review["findings"])
        self.assertTrue(any("still in the script verbatim" in e for e in errors))
        unresolved = dict(draft_fixture(), resolutions=[])
        self.assertTrue(any("no resolution" in e for e in multipass.validate_revision(unresolved, plan_fixture(), self.verified, TARGETS, review["findings"])))

    def test_run_multipass_end_to_end_with_fake(self):
        draft = draft_fixture(bad=True)
        surge = draft["sections"][3]["sentences"][0]["text"]
        review = {"findings": [{"severity": "blocking", "category": 5, "sentence": surge, "explanation": "surges unsupported", "claim_ids": ["C3"], "correction": "remove the surge reason"}], "summary": "one issue"}
        revised = dict(draft_fixture(), resolutions=[{"finding_id": "R1", "action": "fixed", "note": "now only the sourced instruction (C3)"}])
        fake = FakeWriter([plan_fixture(), draft, review, revised])
        result = multipass.run_multipass(fake, "Why does my battery die?", self.pack, TARGETS, progress=lambda *_: None)
        self.assertEqual(fake.purposes, ["p31:plan", "p31:write", "p31:review", "p31:revise"])
        self.assertEqual(result["review"]["findings"][0]["id"], "R1")
        self.assertEqual(result["revised"]["sections"][2]["procedure_context"], "engine_running")

    def test_scene_split_never_mixes_procedures(self):
        sents = draft_fixture()["sections"][1]["sentences"] + draft_fixture()["sections"][2]["sentences"]
        for scene in workflow.split_sentence_scenes(sents, lo=5, hi=200):
            procs = {s["procedure"] for s in scene["sentences"]} - {"none"}
            self.assertLessEqual(len(procs), 1, scene)


def scene_with(sentences):
    return {"narration": " ".join(s["text"] for s in sentences), "claim_ids": sorted({c for s in sentences for c in s["claim_ids"]}), "sentences": sentences,
            "headline": "H", "subhead": "S", "captions": ["c"], "key_points": [], "visual": {"type": "callout", "statement": "x"}}


class Pass5Tests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.pack = pack_fixture()

    def flags_for(self, sentences):
        script = make_script({"hook": [scene_with(sentences)], "safety": [scene_with([T("Do not crank the engine while the multimeter is in current mode.", ["C3"])])]})
        return {(f.severity, f.kind) for f in checks.run_checks(script, self.pack, self.root)}

    def test_clean(self):
        kinds = self.flags_for(draft_fixture()["sections"][1]["sentences"])
        self.assertFalse({k for k in kinds if k[0] == "block"}, kinds)

    def test_surges_rationale_blocked(self):
        kinds = self.flags_for([T("Never crank the engine while the multimeter is in current mode, because it can create dangerous electrical surges.", ["C3"])])
        self.assertIn(("block", "unsupported_safety_rationale"), kinds)

    def test_supported_rationale_allowed(self):
        kinds = self.flags_for([T("Do not start the engine with the ammeter connected, or you can blow the ammeter.", ["C7"], proc="key_off")])
        self.assertNotIn(("block", "unsupported_safety_rationale"), kinds)

    def test_invented_wait_and_numbers(self):
        kinds = self.flags_for([T("Modules usually fall asleep in about 5 to 10 minutes.", ["C1"])])
        self.assertIn(("block", "unsupported_number"), kinds)

    def test_procedure_mix(self):
        kinds = self.flags_for([T("Measure the parasitic draw with the engine running.", ["C1"], proc="key_off")])
        self.assertIn(("block", "procedure_mix"), kinds)
        scene_mix = self.flags_for([T("A parasitic drain flows after the engine is off.", ["C1"], proc="key_off"), T("Voltage drop checks are done with the engine running.", ["C4"], proc="engine_running")])
        self.assertIn(("block", "procedure_mix"), scene_mix)

    def test_invented_procedure_and_unmapped(self):
        kinds = self.flags_for([T("Disconnect the alternator plug and tap the regulator.", ["C5"]), T("Batteries hate heat.", typ="technical")])
        self.assertIn(("block", "invented_procedure"), kinds)
        self.assertIn(("block", "unmapped_technical"), kinds)

    def test_discharged_as_failed(self):
        self.assertIn(("block", "discharged_as_failed"), self.flags_for([T("If the voltage drops below 11.99 volts, the battery is failing.", ["C6"])]))
        self.assertNotIn(("block", "discharged_as_failed"), self.flags_for([T("A discharged battery does not automatically need to be replaced.", ["C6"])]))

    def test_spoken_ids_and_hidden_facts(self):
        kinds = self.flags_for([T("A parasitic drain flows after the engine is off (C1).", ["C1"]), T("The alternator and the voltage regulator matter.")])
        self.assertIn(("block", "spoken_citation"), kinds)
        self.assertIn(("review", "possible_hidden_fact"), kinds)

    def test_missing_cause_review(self):
        self.pack.claims.append(evidence.Claim("C8", "Poor ground connections cause low charging output.", "S2", "q", True, "verified", "human"))
        kinds = self.flags_for([T("A parasitic drain is current drawn after the engine is off.", ["C1"], proc="key_off")])
        self.assertIn(("review", "missing_cause"), kinds)

    def test_false_positive_regressions(self):
        self.assertNotIn(("block", "unsupported_safety"), self.flags_for([T("There are three replacement mistakes to avoid here.")]))
        self.assertNotIn(("block", "unsafe"), self.flags_for([T("Never start the engine with the multimeter still connected in series.", ["C7"], proc="key_off")]))
        self.assertNotIn(("block", "procedure_mix"), self.flags_for([T("Do not confuse these running voltage drop checks with the key-off parasitic test.", ["C4"], proc="engine_running")]))
        self.assertIn(("block", "unsafe"), self.flags_for([T("Start the engine with the multimeter still connected in series to see the draw.", ["C1"])]))

    def test_sequence_words_still_flag_mixed_summary(self):
        kinds = self.flags_for([T("Measure the parasitic draw after the modules sleep; afterward, check voltage drop with the engine running.", ["C2", "C4"])])
        self.assertIn(("block", "procedure_mix"), kinds)

    def test_meta_narration_blocked(self):
        kinds = self.flags_for([T("The supplied evidence does not establish a normal output specification.")])
        self.assertIn(("block", "meta_narration"), kinds)

    def test_onscreen_text_checked(self):
        sc = scene_with([T("Do not start the engine with the ammeter connected, or you can blow the ammeter.", ["C7"], proc="key_off")])
        sc["visual"] = {"type": "safety_warning", "statement": "Do not start engine with meter connected", "detail": "Risk of damage or injury"}
        sc["captions"] = ["Start engine without meter connected", "Wait 30 minutes first"]
        script = make_script({"safety": [sc]})
        kinds = {(f.severity, f.kind) for f in checks.run_checks(script, self.pack, self.root)}
        self.assertIn(("block", "onscreen_safety_rationale"), kinds)  # "injur" is not in C7
        self.assertIn(("block", "onscreen_number"), kinds)  # 30 minutes not in C7
        self.assertNotIn(("block", "unsafe"), kinds)  # "without" caption is not an unsafe instruction

    def test_offline_draft_blocked(self):
        script = make_script({"hook": [scene_with([T("Hello there, let's begin today.")])]})
        script["offline_draft"] = True
        self.assertIn(("block", "offline_draft"), {(f.severity, f.kind) for f in checks.run_checks(script, self.pack, self.root)})


if __name__ == "__main__":
    unittest.main()
