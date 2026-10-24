"""Phase 5.1 tests: grounded paid extraction (support check, caching, budget), vehicle-specific safety,
coverage-gate readiness rules, PDF alternates. No network, no cost."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.evidence import EvidencePack, Source  # noqa: E402
from scripts.youtube_factory.phase3.llm import RunBudget  # noqa: E402
from scripts.youtube_factory.phase5 import pack as P  # noqa: E402
from scripts.youtube_factory.phase5.coverage import coverage_matrix  # noqa: E402
from scripts.youtube_factory.phase5.grounded import paid_extract, pdf_alternates, review_held  # noqa: E402
from scripts.youtube_factory.phase5.policy import load_policy  # noqa: E402
from scripts.youtube_factory.phase5.web_search import WebSearchClient  # noqa: E402

GENERAL_TEXT = ("The OBD II system monitors catalyst efficiency by comparing the switching activity of the upstream and downstream oxygen sensors. "
                "A catalyst efficiency code does not by itself prove that the catalytic converter has failed. "
                "Inspect the exhaust system for leaks ahead of the downstream oxygen sensor before replacing the converter. ") * 3
TSB_TEXT = ("Bulletin No.: PIP5110 Subject: SES Lamp P0420 Models: 2011-2013 Chevrolet Silverado HD. "
            "While completing your diagnostics for a DTC P0420, check for a possible leak in the exhaust system behind the bank 1 sensor 2 O2 sensor. ") * 3


def response(claims, in_tok=2000, out_tok=500):
    return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({"claims": claims}), "annotations": []}]}],
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 100}}}


class FakeModel:
    def __init__(self, claims):
        self.claims, self.calls = claims, []

    def __call__(self, payload):
        self.calls.append(payload)
        return response(self.claims)


def make_project(tmp: Path, text: str, domain: str, tier: int = 1):
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "data" / "model_prices.json", tmp / "data" / "model_prices.json")
    pdir = tmp / "projects" / "p"
    (pdir / "sources").mkdir(parents=True)
    (pdir / "sources" / "S1.txt").write_text(f"URL: u\nTITLE: t\n\n{text}", encoding="utf-8")
    pack = EvidencePack([Source("S1", f"https://{domain}/doc", domain, tier, "ok", "Doc", snapshot="sources/S1.txt")])
    return pdir, pack


def policy():
    return load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})


def vpolicy():
    return json.loads((ROOT / "data" / "source_policy.json").read_text(encoding="utf-8"))


class GroundedExtractionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_extract(self, pack, pdir, model, cap=0.25, allow_paid=True, ann=None, letter="A"):
        s = Settings(root=self.tmp, max_spend_usd=5.0, openai_api_key="sk-test")
        client = WebSearchClient(s, "gpt-5.6-luna", run_budget=RunBudget(cap), allow_paid=allow_paid, transport=model)
        ann = ann if ann is not None else {"sources_meta": {"S1": {"tier": letter, "vehicle_scope": []}}}
        st = paid_extract(client, pack, pdir, src=pack.sources[0], policy=policy(), vpolicy=vpolicy(), annotations=ann, topic="p0420", model="gpt-5.6-luna", progress=lambda *_: None)
        return st, ann, client

    def test_quote_exists_but_does_not_support_claim(self):
        pdir, pack = make_project(self.tmp, GENERAL_TEXT, "epa.gov")
        model = FakeModel([{"claim": "Replacing the catalytic converter always fixes the code permanently.",
                            "quote": "A catalyst efficiency code does not by itself prove that the catalytic converter has failed", "question_ids": ["misdiagnosis"], "scope": "general"}])
        st, ann, _ = self.run_extract(pack, pdir, model)
        self.assertEqual(st["rejected_support"], 1)
        self.assertEqual(pack.claims, [])
        self.assertIn("does not support", ann["rejected_proposals"][0]["reason"])

    def test_valid_quote_supports_claim(self):
        pdir, pack = make_project(self.tmp, GENERAL_TEXT, "epa.gov")
        model = FakeModel([{"claim": "A catalyst efficiency code does not by itself prove the catalytic converter has failed.",
                            "quote": "A catalyst efficiency code does not by itself prove that the catalytic converter has failed", "question_ids": ["not_proof"], "scope": "general"},
                           {"claim": "The code proves nothing.", "quote": "this sentence is not in the source text at all anywhere", "question_ids": ["not_proof"], "scope": "general"}])
        st, ann, _ = self.run_extract(pack, pdir, model)
        self.assertEqual((st["verified_general"], st["rejected_quote"]), (1, 1))
        self.assertEqual(pack.claims[0].status, "verified")
        self.assertEqual(ann["claims"][pack.claims[0].id]["question_ids"], ["not_proof"])

    def test_cached_paid_extraction(self):
        pdir, pack = make_project(self.tmp, GENERAL_TEXT, "epa.gov")
        model = FakeModel([])
        self.run_extract(pack, pdir, model)
        n = len(model.calls)
        self.assertGreater(n, 0)
        st, _, client = self.run_extract(pack, pdir, model, allow_paid=False, ann={"sources_meta": {}})  # fresh annotations: windows not marked done
        self.assertEqual(len(model.calls), n)
        self.assertEqual(client.paid_requests, 0)
        self.assertGreater(st["cached"], 0)

    def test_budget_refusal(self):
        pdir, pack = make_project(self.tmp, GENERAL_TEXT, "epa.gov")
        model = FakeModel([])
        st, _, client = self.run_extract(pack, pdir, model, cap=0.0001)
        self.assertEqual(model.calls, [])
        self.assertEqual(st["refused"], 1)
        self.assertTrue(client.budget.calls[0]["refused"])

    def test_vehicle_specific_cannot_silently_become_general(self):
        pdir, pack = make_project(self.tmp, TSB_TEXT, "static.nhtsa.gov")
        model = FakeModel([{"claim": "Check for a possible leak in the exhaust system behind the bank 1 sensor 2 O2 sensor.",
                            "quote": "check for a possible leak in the exhaust system behind the bank 1 sensor 2 O2 sensor", "question_ids": ["exhaust_leaks"], "scope": "general"}])
        pol = policy()
        scope = P.source_vehicle_scope("temp.xml", TSB_TEXT, "A", "static.nhtsa.gov", pol)
        self.assertTrue(scope)
        st, ann, _ = self.run_extract(pack, pdir, model, ann={"sources_meta": {"S1": {"tier": "A", "vehicle_scope": scope}}})
        self.assertEqual(st["verified_general"], 1)  # verifier alone would accept it...
        P.reset_p5_marks(pack, ann)
        P.apply_vehicle_specific(pack, ann, {"S1": "A"})
        P.apply_support_check(pack, ann)
        cats = P.categorize(pack, ann, {"S1": {"tier": "A"}})
        self.assertEqual(cats["verified"], [])  # ...but the source scope keeps it vehicle-specific
        self.assertEqual(len(cats["vehicle_specific"]), 1)
        held = review_held(pack, pdir, cats)
        self.assertEqual(held[0]["C_class"], "vehicle_specific")


def claim(cid, sid, tier, qids, domain=None, vs=False):
    return {"claim_id": cid, "source_id": sid, "source_tier": tier, "question_ids": qids, "source_domain": domain or f"{sid}.example", "vehicle_specific": vs}


def cats(verified=(), vehicle=(), review=(), conflicting=()):
    return {"verified": list(verified), "vehicle_specific": list(vehicle), "needs_human_review": list(review), "conflicting": list(conflicting), "unverified": []}


class CoverageTests(unittest.TestCase):
    def rows(self, m):
        return {r["id"]: r for r in m["rows"]}

    def test_ready_when_critical_categories_adequate(self):
        c = cats(verified=[claim("C1", "S1", "A", ["definition"]), claim("C2", "S1", "A", ["not_proof"]), claim("C3", "S2", "B", ["checks"])],
                 vehicle=[claim("C9", "S5", "A", ["checks"], vs=True)])
        m = coverage_matrix(policy(), c)
        self.assertTrue(m["ready"], m["blockers"])
        r = self.rows(m)
        self.assertEqual(r["A"]["coverage"], "adequate")  # one authoritative primary source is enough
        self.assertEqual(r["I"]["coverage"], "adequate")
        self.assertIn("D", m["excluded_missing"])  # optional missing points are never used

    def test_critical_missing_category_blocks_script(self):
        c = cats(verified=[claim("C1", "S1", "A", ["definition"]), claim("C3", "S2", "B", ["checks"])], vehicle=[claim("C9", "S5", "A", ["checks"], vs=True)])
        m = coverage_matrix(policy(), c)
        self.assertFalse(m["ready"])
        self.assertTrue(any(b.startswith("B ") for b in m["blockers"]))

    def test_tier_c_only_cannot_be_strong(self):
        c = cats(verified=[claim("C1", "S1", "C", ["definition"], "aa1car.com"), claim("C2", "S2", "C", ["definition"], "underhoodservice.com"),
                           claim("C3", "S3", "C", ["definition"], "searchautoparts.com")])
        r = self.rows(coverage_matrix(policy(), c))["A"]
        self.assertEqual(r["coverage"], "adequate")
        self.assertEqual(r["source_quality"], "Tier C only")
        single = self.rows(coverage_matrix(policy(), cats(verified=[claim("C1", "S1", "C", ["definition"], "aa1car.com"), claim("C2", "S1", "C", ["definition"], "aa1car.com")])))["A"]
        self.assertEqual(single["coverage"], "weak")  # two claims from one Tier C domain are not independent

    def test_strong_needs_tier_ab_plus_corroboration(self):
        r = self.rows(coverage_matrix(policy(), cats(verified=[claim("C1", "S1", "A", ["definition"], "epa.gov"), claim("C2", "S2", "C", ["definition"], "aa1car.com")])))["A"]
        self.assertEqual(r["coverage"], "strong")

    def test_conflict_in_critical_category_blocks(self):
        c = cats(verified=[claim("C1", "S1", "A", ["definition"]), claim("C2", "S1", "A", ["not_proof"]), claim("C3", "S2", "B", ["checks"])],
                 vehicle=[claim("C9", "S5", "A", ["checks"], vs=True)], conflicting=[claim("C7", "S3", "C", ["not_proof"])])
        self.assertFalse(coverage_matrix(policy(), c)["ready"])

    def test_vehicle_specific_leak_is_weak(self):
        c = cats(verified=[claim("C1", "S1", "A", ["definition"], vs=True)])
        self.assertEqual(self.rows(coverage_matrix(policy(), c))["I"]["coverage"], "weak")


class PdfAlternateTests(unittest.TestCase):
    def test_sibling_host_alternate(self):
        pack = EvidencePack([Source("S2", "https://gsi.ext.gm.com/a.pdf", "gsi.ext.gm.com", 1, "ok"),
                             Source("S8", "https://gsitlc.ext.gm.com/b.pdf", "gsitlc.ext.gm.com", 1, "failed", error="page text too short (320 chars)")])

        def fetch(url, **kw):
            if url.startswith("https://gsi.ext.gm.com/b.pdf"):
                return 200, {"content-type": "text/html"}, ("<p>" + "P0420 catalyst monitor text " * 40 + "</p>").encode()
            return 200, {"content-type": "text/html"}, b"<p>login</p>"

        rep = pdf_alternates(pack, fetch)
        self.assertEqual(rep[0]["alternate_found"], "https://gsi.ext.gm.com/b.pdf")

    def test_no_alternate_becomes_gap(self):
        pack = EvidencePack([Source("S8", "https://x.example.com/b.pdf", "x.example.com", 3, "failed", error="page text too short")])
        rep = pdf_alternates(pack, lambda url, **kw: (200, {}, b""))
        self.assertIsNone(rep[0]["alternate_found"])
        self.assertIn("research gap", rep[0]["status"])


class AuditRegressionTests(unittest.TestCase):
    """Found auditing the first live 5.1 run."""

    def test_claim_may_not_introduce_a_code_the_quote_lacks(self):
        bad = P.quote_support("P0420 is a catalyst system efficiency below threshold code.",
                              "Catalyst system efficiency below threshold codes are usually caused by a failed catalytic converter.")
        self.assertFalse(bad["ok"])
        self.assertIn("P0420", "; ".join(bad["reasons"]))
        good = P.quote_support("A P0420 code is a generic fault code set when the catalyst monitor detects a drop in converter efficiency.",
                               "A P0420 diagnostic trouble code is a generic fault code that is set when the OBD II catalyst monitor detects a drop in converter efficiency")
        self.assertTrue(good["ok"])

    def test_claim_may_not_add_content_beyond_its_quote(self):
        overreach = P.quote_support("Cylinder imbalance can affect converter efficiency and may be caused by injector problems, leaks, weak spark, or mechanical issues.",
                                    "Besides fuel control, there are other factors that can significantly affect converter efficiency such as cylinder imbalance which can be caused by:")
        self.assertFalse(overreach["ok"])
        paraphrase = P.quote_support("For a manufacturer-paid emissions warranty repair, the vehicle must be taken to a facility authorized by the vehicle manufacturer.",
                                     "If you plan to have the manufacturer pay for a repair under either of the emissions warranties, you must take the vehicle to a facility authorized by the vehicle manufacturer for repair")
        self.assertTrue(paraphrase["ok"], paraphrase)
        abbrev = P.quote_support("A false diagnostic trouble code can occur even when the converter is working properly.",
                                 "Any condition that increases emissions or affects sensor readings could cause a false DTC, even if the converter is in proper working order.")
        self.assertTrue(abbrev["ok"], abbrev)

    def test_claim_may_not_add_topic_subject_terms(self):
        kw = policy()["keywords"]
        r = P.quote_support("Specified major emission control components, including catalytic converters, are covered for the first 8 years or 80,000 miles.",
                            "Specified major emission control components are covered for the first 8 years or 80,000 miles (whichever first occurs).", kw)
        self.assertFalse(r["ok"])
        self.assertIn("subject", "; ".join(r["reasons"]))
        o2 = P.quote_support("O2 sensor operation should be verified before replacing oxygen sensors.",
                             "Many diagnostic tools exist to accurately test O2 sensors. Verify operation before replacing any sensors.", kw)
        self.assertTrue(o2["ok"], o2)  # 'O2' in the quote counts as 'oxygen'

    def test_focus_windows_center_on_topic_code(self):
        from scripts.youtube_factory.phase5.grounded import focus_windows
        text = ("x " * 20000) + "retest after an OBD failure involving catalytic converter DTCs P0420 through P0439" + (" y" * 20000)
        wins = focus_windows(text, ["P0420"], size=1000)
        self.assertEqual(len(wins), 1)
        self.assertIn("P0420 through P0439", wins[0][1])

    def test_generic_code_definition_override_is_narrow(self):
        from scripts.youtube_factory.phase5.pack import generic_code_definition
        self.assertTrue(generic_code_definition("P0420 means catalyst system efficiency below threshold for Bank 1.", "P0420 Catalyst system efficiency below threshold (Bank 1)"))
        self.assertTrue(generic_code_definition("P0420 means catalyst efficiency below threshold.", "P0420 Catalyst system efficiency below threshold (Bank 1)"))
        self.assertFalse(generic_code_definition("P1133 means O2 sensor switching.", "P1133 HO2S insufficient switching (Bank 1 sensor 1)"))  # manufacturer code
        self.assertFalse(generic_code_definition("A retest after P0420 can be rejected.", "presented for retesting after an OBD failure involving catalytic converter DTCs P0420 through P0439"))

    def test_model_tag_override_requires_general_source(self):
        from scripts.youtube_factory.phase3.evidence import Claim
        pk = EvidencePack([Source("S1", "https://walkerexhaust.com/x", "walkerexhaust.com", 2, "ok"), Source("S2", "https://static.nhtsa.gov/x.pdf", "static.nhtsa.gov", 1, "ok")])
        pk.claims = [Claim("C1", "P0420 means catalyst system efficiency below threshold for Bank 1.", "S1", "P0420 Catalyst system efficiency below threshold (Bank 1)", True, "verified", "m"),
                     Claim("C2", "P0420 means catalyst system efficiency below threshold for Bank 1.", "S2", "P0420 Catalyst system efficiency below threshold (Bank 1)", True, "verified", "m")]
        ann = {"sources_meta": {"S1": {"tier": "B", "vehicle_scope": []}, "S2": {"tier": "A", "vehicle_scope": ["manufacturer communication"]}},
               "claims": {"C1": {"model_vehicle_specific": True}, "C2": {"model_vehicle_specific": True}}}
        P.apply_vehicle_specific(pk, ann, {"S1": "B", "S2": "A"})
        self.assertEqual(pk.claim("C1").status, "verified")
        self.assertIn("overridden", ann["claims"]["C1"]["vehicle_specific_override"])
        self.assertEqual(pk.claim("C2").status, "needs_review")  # same line from a manufacturer document stays vehicle-specific

    def test_agreement_is_not_a_conflict(self):
        pk = EvidencePack([], [])
        from scripts.youtube_factory.phase3.evidence import Claim
        pk.claims = [Claim("C1", "Poor quality fuel may cause P0420.", "S1", "q", True, "verified", "m"),
                     Claim("C2", "A lean or rich abnormality may cause P0420.", "S2", "q", True, "verified", "m"),
                     Claim("C3", "A P0420 code always means the converter must be replaced.", "S3", "q", True, "verified", "m"),
                     Claim("C4", "A P0420 code does not prove the converter failed.", "S4", "q", True, "verified", "m")]
        kept, dismissed = P.screen_conflicts(pk, [
            {"a": "C1", "b": "C2", "question_id": "x", "explanation": "Both claims mention P0420, but C1 attributes it to fuel while C2 states mixture."},
            {"a": "C3", "b": "C4", "question_id": "x", "explanation": "One says it always means replacement, the other says it is not proof."}])
        self.assertEqual([k["a"] for k in kept], ["C3"])
        self.assertEqual([d["a"] for d in dismissed], ["C1"])


class SharedCacheTests(unittest.TestCase):
    def test_search_and_extraction_entries_both_survive(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "data").mkdir()
            shutil.copy(ROOT / "data" / "model_prices.json", tmp / "data" / "model_prices.json")
            s = Settings(root=tmp, max_spend_usd=5.0, openai_api_key="sk-test")
            b = RunBudget(1.0)
            t = FakeModel([])
            a = WebSearchClient(s, "gpt-5.6-luna", run_budget=b, allow_paid=True, transport=t)
            z = WebSearchClient(s, "gpt-5.6-luna", run_budget=b, allow_paid=True, transport=t)
            z.cache = a.cache
            z.create({"model": "m", "input": "search"}, purpose="s")
            a.create({"model": "m", "input": "extract"}, purpose="e")
            fresh = WebSearchClient(s, "gpt-5.6-luna", run_budget=b, allow_paid=False, transport=t)
            self.assertIsNotNone(fresh.cached({"model": "m", "input": "search"}))
            self.assertIsNotNone(fresh.cached({"model": "m", "input": "extract"}))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ModelGuardTests(unittest.TestCase):
    def test_sol_refused(self):
        from scripts.youtube_factory.phase3.project import ApprovalError, Project
        from scripts.youtube_factory.phase5.gaps import close_gaps
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "projects" / "p").mkdir(parents=True)
            with self.assertRaises(ApprovalError):
                close_gaps(Settings(root=tmp), Project(tmp, "p"), allow_paid=True, run_cap=0.25, model="gpt-5.6-sol")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
