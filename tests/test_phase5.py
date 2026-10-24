"""Phase 5 tests: source tiers, URL de-duplication, search cache, budget refusal, key safety, fetch failures,
exact-quote verification, vehicle-specific and conflicting claims, and reuse on a non-P0420 topic.

No network and no cost: the Responses API, the page fetcher and the extraction model are fakes.
"""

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
from scripts.youtube_factory.phase3.llm import BudgetExceeded, RunBudget  # noqa: E402
from scripts.youtube_factory.phase3.net import FetchError  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402
from scripts.youtube_factory.phase5 import web_search as WS  # noqa: E402
from scripts.youtube_factory.phase5.discover import candidates_from_results, select_sources  # noqa: E402
from scripts.youtube_factory.phase5.policy import classify_tier, load_policy, normalize_url  # noqa: E402
from scripts.youtube_factory.phase5.run import find_sources  # noqa: E402

SECRET = "sk-test-SECRET-123456"   # secret-scan: allow (deliberately fake test value)

EPA_URL = "https://www.epa.gov/obd/catalyst-monitor?utm_source=x"
BOSCH_URL = "https://www.boschautoparts.com/blog/oxygen-sensors-and-the-catalyst-monitor/"
WALKER_URL = "https://walkerexhaust.com/p0420-diagnosis"
REDDIT_URL = "https://www.reddit.com/r/MechanicAdvice/comments/abc/p0420/"
DEAD_URL = "https://www.ngksparkplugs.com/missing-page"
EPA_TEXT = (
    "The onboard diagnostic system monitors the catalyst by comparing the upstream oxygen sensor signal with the downstream oxygen sensor signal. "
    "A catalyst with good oxygen storage causes the downstream sensor signal to switch much less often than the upstream sensor. "
    "When the downstream signal begins to mirror the upstream signal the computer may set a catalyst efficiency code such as P0420. "
    "An exhaust leak upstream of the downstream sensor can let outside air reach the sensor and affect the test. "
    "Technicians should check for misfires and fuel trim problems before condemning the catalytic converter. " * 2
)
BOSCH_TEXT = (
    "A P0420 code does not by itself prove that the catalytic converter has failed and other faults must be ruled out first. "
    "A slow or contaminated oxygen sensor can make a good catalyst look inefficient to the monitor during the test. "
    "On some engines the rear sensor should stay near 0.45 volts during the catalyst monitor test. "
    "Inspect the oxygen sensor wiring and connectors for damage and check sensor response with a scan tool. "
    "Diagnose engine misfires first because unburned fuel can overheat and damage the catalytic converter. " * 2
)
WALKER_TEXT = (
    "A P0420 code always means the catalytic converter must be replaced and no further testing is needed for this code. "
    "Replacement converters must be installed correctly and the cause of the original failure must be diagnosed. "
    "Check the exhaust system for leaks and check the oxygen sensors and engine operation before installing a new converter. " * 2
)


def page(text, title):
    return f"<html><head><title>{title}</title></head><body><p>{text}</p></body></html>".encode()


def fake_fetch(url, **kw):
    if "missing-page" in url:
        raise FetchError("HTTP 404 for " + url)
    if "epa.gov" in url:
        return 200, {"content-type": "text/html"}, page(EPA_TEXT, "Catalyst monitor")
    if "boschautoparts" in url:
        return 200, {"content-type": "text/html"}, page(BOSCH_TEXT, "Oxygen sensors and the catalyst monitor")
    if "walkerexhaust" in url:
        return 200, {"content-type": "text/html"}, page(WALKER_TEXT, "P0420 diagnosis")
    raise FetchError("unexpected URL " + url)


def parsed(sources, triage_text=None):
    return WS.parse_response(search_response(sources, triage_text))


def search_response(sources, triage_text=None, calls=1, in_tok=3000):
    triage = triage_text if triage_text is not None else json.dumps({"queries": ["p0420 catalyst monitor"], "sources": [
        {"url": u, "title": t, "publisher": "x", "publisher_type": "government", "question_ids": ["definition"], "why": "technical", "diagnostic_detail": True}
        for u, t in sources]})
    out = [{"type": "web_search_call", "status": "completed", "action": {"type": "search", "query": "p0420 catalyst monitor",
                                                                          "sources": [{"type": "url", "url": u} for u, _ in sources]}} for _ in range(calls)]
    out.append({"type": "message", "content": [{"type": "output_text", "text": triage, "annotations": []}]})
    return {"status": "completed", "output": out, "usage": {"input_tokens": in_tok, "output_tokens": 400, "input_tokens_details": {"cached_tokens": 0},
                                                            "output_tokens_details": {"reasoning_tokens": 100}}}


class FakeSearch:
    def __init__(self, sources, triage_text=None):
        self.sources, self.triage_text, self.calls = sources, triage_text, []

    def __call__(self, payload):
        self.calls.append(payload)
        return search_response(self.sources, self.triage_text)


class FakeExtractor:
    """Returns verbatim, paraphrased and vehicle-specific claims, and one conflict."""

    def __init__(self, conflict=True):
        self.conflict = conflict
        self.calls = []

    def generate_json(self, system, prompt, *, purpose, max_tokens=0, **kw):
        self.calls.append(purpose)
        if purpose.startswith("p5_conflicts"):
            if not self.conflict:
                return {"conflicts": []}
            ids = [line.split(" ")[0] for line in prompt.splitlines() if line.startswith("C") and "[" in line]
            texts = {line.split(" ")[0]: line for line in prompt.splitlines() if line.startswith("C")}
            a = next((i for i in ids if "always means" in texts[i]), None)
            b = next((i for i in ids if "does not prove" in texts[i]), None)
            return {"conflicts": [{"a": a, "b": b, "explanation": "one says P0420 always means replacement, the other says it is not proof"}]} if a and b else {"conflicts": []}
        if "Catalyst monitor" in prompt or "upstream oxygen sensor signal with the downstream" in prompt:
            return {"claims": [
                {"claim": "The catalyst monitor compares upstream and downstream oxygen sensor signals.", "quote": "monitors the catalyst by comparing the upstream oxygen sensor signal with the downstream oxygen sensor signal", "question_id": "o2_monitor"},
                {"claim": "Exhaust leaks never matter.", "quote": "exhaust leaks are irrelevant to every catalyst test ever performed", "question_id": "exhaust_leaks"},
            ]}
        if "rear sensor should stay near" in prompt:
            return {"claims": [
                {"claim": "A P0420 code alone does not prove the converter failed.", "quote": "A P0420 code does not by itself prove that the catalytic converter has failed", "question_id": "not_proof"},
                {"claim": "The rear sensor should stay near 0.45 volts during the monitor test.", "quote": "On some engines the rear sensor should stay near 0.45 volts during the catalyst monitor test", "question_id": "vehicle_specific"},
            ]}
        if "always means the catalytic converter" in prompt:
            return {"claims": [{"claim": "A P0420 code always means the converter must be replaced.", "quote": "A P0420 code always means the catalytic converter must be replaced", "question_id": "not_proof"}]}
        return {"claims": []}


def make_root(tmp: Path, topic_id="obd_p0420", slug="code_p0420", question="What does OBD2 code P0420 mean?", title="P0420 Code: What to Check"):
    (tmp / "data" / "research_policies").mkdir(parents=True)
    for name in ("source_policy.json", "model_prices.json"):
        shutil.copy(ROOT / "data" / name, tmp / "data" / name)
    for f in (ROOT / "data" / "research_policies").glob("*.json"):
        shutil.copy(f, tmp / "data" / "research_policies" / f.name)
    pdir = tmp / "projects" / slug
    pdir.mkdir(parents=True)
    (pdir / "topic.json").write_text(json.dumps({"question": question, "slug": slug, "working_title": title, "discovery_topic_id": topic_id}), encoding="utf-8")
    # project layer: two search tasks keeps the fixture small (also tests the project policy layer)
    (pdir / "research_policy.json").write_text(json.dumps({"search": {"tasks": 2, "trusted_tasks": 1}, "selection": {"min_sources": 1}}), encoding="utf-8")
    return tmp


def settings(root: Path, cap=5.0) -> Settings:
    return Settings(root=root, max_spend_usd=cap, openai_api_key=SECRET)


class TierTests(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})

    def test_tier_classification(self):
        self.assertEqual(classify_tier("https://www.epa.gov/obd", self.policy)[0], "A")
        self.assertEqual(classify_tier("https://ww2.arb.ca.gov/our-work/programs/obd", self.policy)[0], "A")
        self.assertEqual(classify_tier("https://www.sae.org/standards/content/j2012", self.policy)[0], "A")
        self.assertEqual(classify_tier(BOSCH_URL, self.policy)[0], "B")  # a /blog/ path on a listed manufacturer stays B
        self.assertEqual(classify_tier("https://mech.someuniversity.edu/catalyst.pdf", self.policy)[0], "B")
        self.assertEqual(classify_tier("https://www.underhoodservice.com/p0420", self.policy)[0], "C")

    def test_tier_d_and_unknown_domains(self):
        self.assertEqual(classify_tier(REDDIT_URL, self.policy)[0], "D")
        self.assertEqual(classify_tier("https://forum.ford-trucks.com/threads/p0420.1/", self.policy)[0], "D")
        self.assertEqual(classify_tier("https://randomcarsite.com/blog/p0420", self.policy)[0], "D")
        letter, _, det = classify_tier("https://unknown-oem-portal.com/doc", self.policy, "oem")
        self.assertEqual((letter, det), ("C", False))  # a model's description can never promote above C
        self.assertEqual(classify_tier("https://unknown.com/x", self.policy, "blog")[0], "D")
        self.assertEqual(classify_tier("https://www.amazon.com/catalytic-converter-guide", self.policy)[0], "D")
        self.assertEqual(classify_tier("https://parts.example.com/products/cat-123", self.policy)[0], "X")


class DedupeTests(unittest.TestCase):
    def test_duplicate_url_handling(self):
        self.assertEqual(normalize_url("http://www.epa.gov/obd/?utm_source=a#top"), normalize_url("https://epa.gov/obd"))
        policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})
        res = parsed([(EPA_URL, "Catalyst monitor"), ("https://epa.gov/obd/catalyst-monitor/", "Catalyst monitor")])
        task = {"id": "T1", "question_ids": ["definition"]}
        cands, _ = candidates_from_results([(task, res), (dict(task, id="T2"), res)], policy)
        self.assertEqual(len(cands), 1)
        self.assertEqual(sorted(cands[0]["tasks"]), ["T1", "T2"])

    def test_scraped_copy_rejected(self):
        policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})
        res = parsed([(EPA_URL, "How the Catalyst Monitor Works"), ("https://www.underhoodservice.com/copy", "How the Catalyst Monitor Works")])
        cands, _ = candidates_from_results([({"id": "T1", "question_ids": []}, res)], policy)
        selected, rejected = select_sources(cands, policy)
        self.assertEqual([s["domain"] for s in selected], ["epa.gov"])
        self.assertTrue(any("duplicate" in r["reason"] for r in rejected))

    def test_results_without_usable_urls(self):
        policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})
        cands, rej = candidates_from_results([({"id": "T1", "question_ids": []}, parsed([], triage_text="Sorry, I found nothing useful."))], policy)
        self.assertEqual((cands, rej), ([], []))
        hallucinated = json.dumps({"sources": [{"url": "https://www.epa.gov/made-up", "publisher_type": "government"}]})
        cands, rej = candidates_from_results([({"id": "T1", "question_ids": []}, parsed([], triage_text=hallucinated))], policy)
        self.assertEqual(cands, [])
        self.assertIn("not returned by web search", rej[0]["reason"])


class WebSearchClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make_root(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def payload(self):
        return {"model": "gpt-5.6-luna", "input": "x", "tools": [{"type": "web_search"}], "max_tool_calls": 2, "max_output_tokens": 3000}

    def test_search_caching(self):
        t = FakeSearch([(EPA_URL, "Catalyst monitor")])
        c1 = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=True, transport=t)
        r1 = c1.create(self.payload(), purpose="t")
        self.assertFalse(r1["from_cache"])
        self.assertAlmostEqual(r1["cost_usd"], 3000 * 0.2e-6 + 400 * 1.2e-6 + 0.01, places=8)
        c2 = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=False, transport=t)
        r2 = c2.create(self.payload(), purpose="t")  # cached: works even without --allow-paid
        self.assertTrue(r2["from_cache"])
        self.assertEqual(len(t.calls), 1)
        c3 = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=True, transport=t, refresh=True)
        self.assertFalse(c3.create(self.payload(), purpose="t")["from_cache"])
        self.assertEqual(len(t.calls), 2)

    def test_cache_expiry(self):
        from datetime import datetime, timedelta, timezone
        t = FakeSearch([(EPA_URL, "x")])
        now = datetime(2026, 10, 6, tzinfo=timezone.utc)
        WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=True, transport=t, now=lambda: now).create(self.payload(), purpose="t")
        later = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=True, transport=t, now=lambda: now + timedelta(days=31))
        self.assertFalse(later.create(self.payload(), purpose="t")["from_cache"])

    def test_budget_refusal(self):
        t = FakeSearch([(EPA_URL, "x")])
        budget = RunBudget(0.001)
        c = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=budget, allow_paid=True, transport=t)
        with self.assertRaises(BudgetExceeded):
            c.create(self.payload(), purpose="t")
        self.assertEqual(t.calls, [])
        self.assertTrue(budget.calls[0]["refused"])
        lifetime = WS.WebSearchClient(settings(self.tmp, cap=0.0001), "gpt-5.6-luna", run_budget=RunBudget(1.0), allow_paid=True, transport=t)
        with self.assertRaises(BudgetExceeded):
            lifetime.create(self.payload(), purpose="t")
        no_paid = WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(1.0), allow_paid=False, transport=t)
        with self.assertRaises(BudgetExceeded):
            no_paid.create(self.payload(), purpose="t")
        self.assertEqual(t.calls, [])

    def test_no_api_key_leakage(self):
        captured = {}

        def fake_post(url, payload, headers=None, **kw):
            captured.update(url=url, headers=headers, payload=json.dumps(payload))
            raise FetchError(f"HTTP 401 for {url}: invalid key {SECRET}")

        orig = WS.post_json
        WS.post_json = fake_post
        try:
            call = WS.http_transport(settings(self.tmp))
            with self.assertRaises(FetchError) as ctx:
                call({"model": "m"})
        finally:
            WS.post_json = orig
        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertNotIn(SECRET, captured["url"] + captured["payload"])
        self.assertEqual(captured["headers"]["Authorization"], f"Bearer {SECRET}")
        t = FakeSearch([(EPA_URL, "x")])
        WS.WebSearchClient(settings(self.tmp), "gpt-5.6-luna", run_budget=RunBudget(0.3), allow_paid=True, transport=t,
                           audit_path=self.tmp / "logs" / "audit.jsonl").create(self.payload(), purpose="t")
        for f in list((self.tmp / "data").rglob("*.json")) + list((self.tmp / "logs").rglob("*")):
            if f.is_file():
                self.assertNotIn(SECRET, f.read_text(encoding="utf-8"), f)


class FindSourcesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make_root(self.tmp)
        self.s = settings(self.tmp)
        self.project = Project(self.tmp, "code_p0420")
        self.search = FakeSearch([(EPA_URL, "Catalyst monitor"), (BOSCH_URL, "Oxygen sensors"), (WALKER_URL, "P0420 diagnosis"),
                                  (REDDIT_URL, "my p0420"), (DEAD_URL, "NGK page")])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_fs(self, **kw):
        args = dict(allow_paid=True, run_cap=0.30, search_transport=self.search, extractor=FakeExtractor(), fetcher=fake_fetch, progress=lambda *_: None)
        args.update(kw)
        return find_sources(self.s, self.project, **args)

    def test_end_to_end(self):
        r = self.run_fs()
        pdir = self.project.dir
        for name in ("sources.json", "claims.json", "research_report.md", "research_gaps.md", "source_discovery.json", "evidence.json"):
            self.assertTrue((pdir / name).exists(), name)
        claims = json.loads((pdir / "claims.json").read_text(encoding="utf-8"))
        # exact quote verification: verbatim quote verified, invented quote rejected
        self.assertTrue(any(c["question_id"] == "o2_monitor" for c in claims["verified"]))
        self.assertTrue(any(c["verification_status"] == "rejected_quote_not_found" for c in claims["unverified"]))
        for c in claims["verified"]:
            for key in ("claim_id", "claim", "quote", "source_id", "source_url", "source_title", "source_tier", "retrieved_at", "verification_status", "intended_section"):
                self.assertIn(key, c)
        # vehicle-specific: the 0.45 V claim is held, not verified
        vs = claims["vehicle_specific"]
        self.assertTrue(any("0.45" in c["claim"] for c in vs))
        self.assertFalse(any("0.45" in c["claim"] for c in claims["verified"]))
        # conflict: Walker (C... B tier) "always means" vs Bosch "does not by itself"
        self.assertEqual(len(claims["conflicting"]), 2)
        self.assertIn("Conflicts", (pdir / "research_report.md").read_text(encoding="utf-8"))
        # Tier D never fetched; dead link recorded as a failed source
        sources = json.loads((pdir / "sources.json").read_text(encoding="utf-8"))
        self.assertFalse(any("reddit" in s["url"] for s in sources["sources"]))
        self.assertTrue(any("reddit" in x["url"] and "Tier D" in x["reason"] for x in sources["rejected_candidates"]))
        dead = next(s for s in sources["sources"] if "missing-page" in s["url"])
        self.assertEqual(dead["status"], "failed")
        self.assertEqual(dead["claim_counts"], {})
        self.assertEqual(r["web_search_calls"], 2)
        self.assertGreater(r["cost"]["cost_usd"], 0)
        gaps = (pdir / "research_gaps.md").read_text(encoding="utf-8")
        self.assertIn("D. Exhaust leaks", gaps)  # only an invented quote was offered -> still a gap

    def test_rerun_uses_cache_and_does_not_reextract(self):
        self.run_fs()
        n_calls = len(self.search.calls)
        extractor = FakeExtractor()
        r = self.run_fs(allow_paid=False, extractor=extractor)
        self.assertEqual(len(self.search.calls), n_calls)
        self.assertEqual(r["cost"]["cost_usd"], 0)
        self.assertEqual(extractor.calls, [])
        claims = json.loads((self.project.dir / "claims.json").read_text(encoding="utf-8"))
        self.assertEqual(len(claims["conflicting"]), 2)  # conflicts survive the research recheck

    def test_rerun_reuses_saved_plan_even_when_coverage_changes(self):
        self.run_fs()
        ann_path = self.project.path("claim_annotations.json")
        ann = json.loads(ann_path.read_text(encoding="utf-8"))
        for i in range(5):  # pretend earlier claims answered "definition" well: a fresh plan would differ
            ann["claims"][f"X{i}"] = {"question_id": "definition"}
        ann_path.write_text(json.dumps(ann), encoding="utf-8")
        n = len(self.search.calls)
        r = self.run_fs(allow_paid=False)  # must not need paid search
        self.assertEqual(len(self.search.calls), n)
        self.assertEqual(r["cost"]["cost_usd"], 0)

    def test_uncached_without_allow_paid_is_refused(self):
        with self.assertRaises(ApprovalError):
            self.run_fs(allow_paid=False)
        self.assertEqual(self.search.calls, [])

    def test_budget_refusal_end_to_end(self):
        r = self.run_fs(run_cap=0.0005)
        self.assertEqual(self.search.calls, [])
        self.assertEqual(len(r["refused"]), 2)
        self.assertEqual(r["selected"], 0)

    def test_no_script_or_approval_created(self):
        self.run_fs()
        for name in ("script.json", "approval.json", "storyboard.json", "render_report.json"):
            self.assertFalse((self.project.dir / name).exists(), name)


class SafeguardTests(unittest.TestCase):
    """Found in the first live run: quotes that exist in the source but do not say what the claim says,
    manufacturer bulletins treated as general, superseded duplicate bulletins, and zero-yield extraction."""

    def test_quote_must_support_claim(self):
        from scripts.youtube_factory.phase5.pack import quote_support
        good = quote_support("The OBD II system monitors catalyst efficiency by comparing upstream and downstream oxygen sensors.",
                             "The OBD II system monitors catalyst efficiency by comparing the switching activity of the upstream and downstream oxygen sensors")
        self.assertTrue(good["ok"])
        bad = quote_support("Replacing the catalytic converter without proper diagnosis can be a misdiagnosis.",
                            "But one thing is for sure, they aren't going away as long as vehicles are powered by fossil fuels.")
        self.assertFalse(bad["ok"])
        flipped = quote_support("A P0420 code does not mean the converter failed.", "A P0420 code means the converter failed and must be replaced.")
        self.assertFalse(flipped["ok"])

    def test_bulletin_and_oem_sources_are_vehicle_specific(self):
        from scripts.youtube_factory.phase5.pack import source_vehicle_scope
        policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})
        tsb = "Bulletin No.: PIP5110 Subject: SES Lamp P0420 Models: 2011-2013 Chevrolet Silverado HD. Check for a leak behind the sensor."
        self.assertTrue(source_vehicle_scope("temp.xml", tsb, "A", "static.nhtsa.gov", policy))
        self.assertTrue(source_vehicle_scope("Engine diagnostics", "table", "A", "gsi.ext.gm.com", policy))
        self.assertFalse(source_vehicle_scope("OBD regulations Q&A", "The OBD system must monitor catalyst efficiency.", "A", "nepis.epa.gov", policy))
        self.assertFalse(source_vehicle_scope("Diagnose P0420", "The catalyst monitor compares sensors.", "C", "aa1car.com", policy))
        self.assertFalse(source_vehicle_scope("OBD Regulations and Requirements: Questions and Answers (EPA420-F-03-042, December 2003)", "text", "A", "nepis.epa.gov", policy))
        self.assertFalse(source_vehicle_scope("What causes a P0420 code?", "Models: many. On a 2005 Ford the TSB says...", "C", "underhoodservice.com", policy))
        self.assertTrue(source_vehicle_scope("Toyota Venza: Catalyst System Efficiency", "text", "C", "tovenza.com", policy))

    def test_superseded_duplicate_detected(self):
        from scripts.youtube_factory.phase5.pack import content_duplicates
        base = "While completing your diagnostics for a DTC P0420 check for a possible leak in the exhaust system behind the sensor and repair it " * 5
        self.assertEqual(content_duplicates({"S3": base, "S10": "This PI was superseded. " + base, "S4": EPA_TEXT}), {"S10": "S3"})

    def test_zero_yield_source_is_retried_with_smaller_chunks(self):
        from scripts.youtube_factory.phase3.evidence import EvidencePack, Source
        from scripts.youtube_factory.phase5 import pack as P
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "sources").mkdir()
            text = EPA_TEXT * 4
            (tmp / "sources" / "S1.txt").write_text(f"URL: u\nTITLE: t\n\n{text}", encoding="utf-8")
            pk = EvidencePack([Source("S1", "https://www.epa.gov/x", "epa.gov", 1, "ok", "t", snapshot="sources/S1.txt")])

            class Ext:
                def __init__(self):
                    self.purposes = []

                def generate_json(self, system, prompt, *, purpose, max_tokens=0, **kw):
                    self.purposes.append(purpose)
                    if not purpose.endswith(":retry"):
                        return {}
                    return {"claims": [{"claim": "The monitor compares upstream and downstream oxygen sensor signals.", "quote": "monitors the catalyst by comparing the upstream oxygen sensor signal with the downstream oxygen sensor signal", "question_id": "o2_monitor"}]}

            policy = load_policy(ROOT, {"discovery_topic_id": "obd_p0420", "question": "p0420"})
            policy["extraction"]["chunk_chars"] = 800
            ext, ann = Ext(), {}
            vpol = json.loads((ROOT / "data" / "source_policy.json").read_text(encoding="utf-8"))
            stats = P.extract(ext, pk, tmp, topic="p0420", sources=[pk.sources[0]], policy=policy, tier_letters={"S1": "A"}, verifier_policy=vpol, annotations=ann, progress=lambda *_: None)
            self.assertTrue(any(p.endswith(":retry") for p in ext.purposes))
            self.assertEqual(stats["verified"], 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReuseTests(unittest.TestCase):
    def test_non_p0420_topic(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            make_root(tmp, topic_id="cranks_no_start", slug="engine_cranks_fixture", question="Why does an engine crank but not start?", title="Engine Cranks But Won't Start?")
            project = Project(tmp, "engine_cranks_fixture")
            policy = load_policy(tmp, project.read("topic.json"), project.dir)
            ids = [q["id"] for q in policy["questions"]]
            self.assertIn("misdiagnosis", ids)
            self.assertNotIn("o2_monitor", ids)
            self.assertFalse(any("P0420" in q["intent"] for q in policy["questions"]))
            search = FakeSearch([("https://www.boschautoparts.com/crank-no-start", "Crank no start diagnosis")])
            text = ("When an engine cranks but will not start check for spark fuel pressure and crankshaft sensor signal with a scan tool before replacing parts. " * 6)

            def fetch(url, **kw):
                return 200, {"content-type": "text/html"}, page(text, "Crank no start")

            class Ext:
                def generate_json(self, system, prompt, *, purpose, max_tokens=0, **kw):
                    if purpose.startswith("p5_extract"):
                        return {"claims": [{"claim": "Check spark, fuel pressure and the crankshaft sensor signal before replacing parts.", "quote": "check for spark fuel pressure and crankshaft sensor signal with a scan tool before replacing parts", "question_id": "checks"}]}
                    return {"conflicts": []}

            r = find_sources(settings(tmp), project, allow_paid=True, run_cap=0.3, search_transport=search, extractor=Ext(), fetcher=fetch, progress=lambda *_: None)
            self.assertEqual(r["selected"], 1)
            self.assertEqual(len(r["claims"]["verified"]), 1)
            self.assertIn("crank", search.calls[0]["input"].lower())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class QueueFixTests(unittest.TestCase):
    """Phase 5 fix: next-topic must not create a second project while one is active, and reuses a queued topic's project."""

    def test_next_topic_guard_and_reuse(self):
        from tests.test_phase4 import NOW, FakeTransport, fixture_world, make_root as p4_root
        from scripts.youtube_factory.phase4.discovery import run_discovery
        from scripts.youtube_factory.phase4.topic_queue import QueueError, TopicQueue, next_topic

        tmp = Path(tempfile.mkdtemp())
        try:
            root = p4_root(tmp)
            run_discovery(root, transport=FakeTransport(*fixture_world()), now=lambda: NOW, progress=lambda *_: None)
            s = Settings(root=root)
            first = next_topic(s)
            with self.assertRaises(QueueError):
                next_topic(s)  # one project is active
            q = TopicQueue(root)
            q.set_status(first["candidate"]["topic_id"], "queued", note="paused")
            q.save()
            again = next_topic(s)
            self.assertTrue(again["reused_project"])
            self.assertEqual(again["slug"], first["slug"])
            self.assertEqual(len([p for p in (root / "projects").iterdir()]), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
