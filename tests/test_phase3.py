"""Unit tests for Phase 3. Run: .\\.venv\\Scripts\\python.exe -m unittest discover -s tests -v

No network or AI provider is used: HTTP fetchers and the LLM are replaced with in-test fakes.
"""

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3 import checks, evidence, llm, metadata, project, schemas, scriptgen, storyboard, topics  # noqa: E402
from scripts.youtube_factory.phase3.config import load_settings  # noqa: E402

ARTICLE = (
    "A parasitic drain occurs when a vehicle continues drawing current from the battery after the engine is off. "
    "Let the vehicle sit for 10 to 45 minutes so modules can enter sleep mode. "
    "Fully-charged, most 12-volt lead-acid batteries should measure at least 12.6 volts. "
    "Do not crank the engine or operate high-current devices while the multimeter is in current mode. "
) * 3


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="ytf_test_"))
    (tmp / "data").mkdir()
    (tmp / "content").mkdir()
    (tmp / "logs").mkdir()
    for name in ("source_policy.json", "safety_rules.json", "curated_topics.json"):
        shutil.copy(ROOT / "data" / name, tmp / "data" / name)
    shutil.copy(ROOT / "content" / "video_001_v2.json", tmp / "content" / "video_001_v2.json")
    return tmp


def fake_fetcher(pages: dict[str, tuple[str, str]]):
    def fetch(url: str):
        if url not in pages:
            raise evidence.FetchError(f"HTTP 404 for {url}")
        ctype, body = pages[url]
        return 200, {"content-type": ctype}, body.encode("utf-8")
    return fetch


def evidence_project(root: Path):
    proj = project.Project(root, "t1")
    proj.write("topic.json", {"question": "Why does my battery die?", "fixture": True})
    pack = evidence.EvidencePack()
    policy = evidence.load_policy(root)
    html = f"<html><head><title>Drain</title></head><body><nav>menu</nav><p>{ARTICLE}</p></body></html>"
    evidence.fetch_sources(pack, ["https://www.fluke.com/a", "https://example-blog.com/b"], proj.dir / "sources", policy,
                           fetcher=fake_fetcher({"https://www.fluke.com/a": ("text/html", html), "https://example-blog.com/b": ("text/html", html)}))
    return proj, pack, policy


class TopicTests(unittest.TestCase):
    def test_near_duplicates_detected(self):
        self.assertGreaterEqual(topics.similarity("Why does my car battery keep dying?", "Why Your Car Battery Keeps Dying Overnight"), 0.62)
        self.assertLess(topics.similarity("Why does my car battery keep dying?", "Brakes squeal when stopping"), 0.3)

    def test_dedupe_keeps_best_scoring(self):
        a = topics.TopicCandidate("Car battery keeps dying", "curated", 0.9)
        b = topics.TopicCandidate("Why does my car battery keep dying?", "curated", 0.5)
        c = topics.TopicCandidate("Brakes squeal when stopping", "curated", 0.7)
        kept = topics.dedupe_candidates([b, c, a])
        self.assertEqual([k.question for k in kept], ["Car battery keeps dying", "Brakes squeal when stopping"])

    def test_curated_is_labeled_unmeasured(self):
        cands = topics.load_curated(ROOT / "data" / "curated_topics.json")
        self.assertTrue(cands)
        for c in cands:
            self.assertEqual(c.source, "curated")
            self.assertIn("not measured", c.evidence["demand"])
            self.assertNotIn("search_volume", json.dumps(c.to_json()))

    def test_youtube_scoring_uses_only_observed_fields(self):
        now = datetime(2026, 10, 1, tzinfo=timezone.utc)
        raw = {
            "query": "car battery keeps dying",
            "total_results_reported": 1000000,
            "videos": [
                {"id": "v1", "snippet": {"title": "Why your car battery keeps dying", "publishedAt": "2021-01-01T00:00:00Z", "channelId": "c1"}, "statistics": {"viewCount": "900000", "likeCount": "9000", "commentCount": "900"}},
                {"id": "v2", "snippet": {"title": "Battery drain test", "publishedAt": "2026-06-01T00:00:00Z", "channelId": "c2"}, "statistics": {"viewCount": "12000"}},
                {"id": "v3", "snippet": {"title": "hidden stats", "publishedAt": "2025-01-01T00:00:00Z", "channelId": "c2"}, "statistics": {}},
            ],
            "channels": {"c1": {"subscriberCount": "1500000"}, "c2": {"hiddenSubscriberCount": True}},
        }
        cand = topics.score_youtube_result("Why does my car battery keep dying?", raw, now=now)
        self.assertEqual(cand.evidence["observed_videos"], 2)  # video without public stats excluded
        self.assertEqual(cand.evidence["median_channel_subscribers"], 1500000)
        self.assertGreater(cand.score, 0)
        self.assertTrue(any("proxies" in n for n in cand.notes))
        self.assertNotIn("search_volume", json.dumps(cand.to_json()))

    def test_discover_with_fake_api_reports_quota(self):
        root = make_root()
        calls = []

        def fetch(url):
            calls.append(url)
            if "/search?" in url:
                return {"pageInfo": {"totalResults": 10}, "items": [{"id": {"videoId": "v1"}}]}
            if "/videos?" in url:
                return {"items": [{"id": "v1", "snippet": {"title": "t", "publishedAt": "2020-01-01T00:00:00Z", "channelId": "c"}, "statistics": {"viewCount": "100"}}]}
            return {"items": [{"id": "c", "statistics": {"subscriberCount": "10"}}]}

        result = topics.discover(root, api_key="TEST", seeds=["car clicks but won't start", "brakes squeal"], max_searches=2, fetch=fetch)
        self.assertEqual(result["mode"], "youtube_api")
        self.assertEqual(result["estimated_quota_units"], 204)
        self.assertEqual(len(calls), 6)


class EvidenceTests(unittest.TestCase):
    def test_classify(self):
        policy = evidence.load_policy(ROOT)
        self.assertEqual(evidence.classify_url("https://www.nhtsa.gov/x", policy)[1], 1)
        self.assertEqual(evidence.classify_url("https://www.fluke.com/x", policy)[1], 2)
        self.assertEqual(evidence.classify_url("https://randomblog.net/x", policy)[1], 3)
        self.assertEqual(evidence.classify_url("https://cloud.binaryage.com/?p=46838", policy)[1], 0)
        self.assertEqual(evidence.classify_url("ftp://x", policy)[1], 0)

    def test_fetch_records_failures_without_inventing(self):
        root = make_root()
        pack = evidence.EvidencePack()
        policy = evidence.load_policy(root)
        added = evidence.fetch_sources(pack, ["https://www.fluke.com/missing", "https://www.fluke.com/pdf", "https://cloud.binaryage.com/?p=1"], root / "p" / "sources", policy,
                                       fetcher=fake_fetcher({"https://www.fluke.com/pdf": ("application/pdf", "%PDF")}))
        self.assertEqual([s.status for s in added], ["failed", "failed", "blocked"])
        self.assertTrue(all(not s.snapshot for s in added))

    def test_quote_verification(self):
        self.assertTrue(evidence.verify_quote("Let the vehicle sit for 10 to 45 minutes so modules", ARTICLE))
        self.assertFalse(evidence.verify_quote("Let the vehicle sit for 2 hours so modules can sleep", ARTICLE))
        self.assertFalse(evidence.verify_quote("parasitic drain occurs", ARTICLE))  # too short to count

    def test_claim_statuses(self):
        root = make_root()
        proj, pack, policy = evidence_project(root)
        ok = evidence.add_claim(pack, proj.dir, text="Modules need 10 to 45 minutes to sleep.", source_id="S1", quote="Let the vehicle sit for 10 to 45 minutes so modules can enter sleep mode", method="human", policy=policy)
        self.assertEqual(ok.status, "verified")
        tier3 = evidence.add_claim(pack, proj.dir, text="Modules need time to sleep.", source_id="S2", quote="Let the vehicle sit for 10 to 45 minutes so modules can enter sleep mode", method="human", policy=policy)
        self.assertEqual(tier3.status, "needs_review")
        fake = evidence.add_claim(pack, proj.dir, text="Draw over 20 mA is a fault.", source_id="S1", quote="Any draw over 20 milliamps always means a fault exists", method="llm_extracted", policy=policy)
        self.assertEqual(fake.status, "unsupported")
        number = evidence.add_claim(pack, proj.dir, text="A full battery reads 13.5 volts.", source_id="S1", quote="Fully-charged, most 12-volt lead-acid batteries should measure at least 12.6 volts", method="human", policy=policy)
        self.assertEqual(number.status, "needs_review")
        missing = evidence.add_claim(pack, proj.dir, text="x", source_id="S99", quote="y", method="human", policy=policy)
        self.assertEqual(missing.status, "unsupported")

    def test_conflicting_numbers_flagged(self):
        pack = evidence.EvidencePack(claims=[
            evidence.Claim("C1", "A fully charged battery measures 12.6 volts at rest", "S1", "q", True, "verified", "human"),
            evidence.Claim("C2", "A fully charged battery measures 12.8 volts at rest", "S2", "q", True, "verified", "human"),
        ])
        self.assertEqual(evidence.flag_conflicts(pack), [("C1", "C2")])
        self.assertEqual({c.status for c in pack.claims}, {"disputed"})

    def test_bounds_are_not_conflicts_and_recheck_clears_stale_marks(self):
        policy = evidence.load_policy(ROOT)
        pack = evidence.EvidencePack(
            sources=[evidence.Source("S1", "https://www.fluke.com/a", "fluke.com", 2, "ok")],
            claims=[
                evidence.Claim("C1", "Charge the battery to at least 12.6 volts before a load test", "S1", "q", True, "disputed", "human", notes=["possible conflict with C2 (V values differ); human review required"]),
                evidence.Claim("C2", "Below 12.4 volts sulfation begins to form in the battery before a load test", "S1", "q", True, "disputed", "human", notes=["possible conflict with C1 (V values differ); human review required"]),
            ],
        )
        self.assertEqual(evidence.recheck_conflicts(pack, policy), [])
        self.assertEqual([c.status for c in pack.claims], ["verified", "verified"])
        self.assertEqual([c.notes for c in pack.claims], [[], []])

    def test_product_claims_need_review(self):
        root = make_root()
        proj, pack, policy = evidence_project(root)
        claim = evidence.add_claim(pack, proj.dir, text="The Fluke 88V measures current draw.", source_id="S1", quote="A parasitic drain occurs when a vehicle continues drawing current from the battery", method="human", policy=policy)
        self.assertEqual(claim.status, "needs_review")
        self.assertIn("product", claim.notes[-1])

    def test_llm_extraction_discards_unverifiable_quotes(self):
        root = make_root()
        proj, pack, policy = evidence_project(root)

        class FakeLLM:
            label = "fake"

            def generate_json(self, system, prompt, purpose):
                return {"claims": [
                    {"claim": "Do not crank with the meter in current mode.", "quote": "Do not crank the engine or operate high-current devices while the multimeter is in current mode"},
                    {"claim": "Invented claim.", "quote": "This sentence does not appear anywhere in the article at all"},
                ]}

        stats = evidence.extract_claims_with_llm(FakeLLM(), pack, proj.dir, "battery", policy, max_chunks_per_source=1)
        self.assertEqual(stats["rejected_quote_not_found"], 2)  # one per source
        self.assertTrue(all("Invented" not in c.text for c in pack.claims))
        self.assertEqual(stats["verified"], 1)  # tier-2 source verified, tier-3 source needs review
        self.assertEqual(stats["needs_review"], 1)


class NumberMatchTests(unittest.TestCase):
    def test_hyphenated_units_and_spelled_out_one(self):
        self.assertEqual(evidence._numbers("a 316.11-mph average"), {("316.11", "mph")})
        self.assertEqual(evidence._numbers("a 316.11-mph average"), evidence._numbers("316.11 mph"))
        self.assertEqual(evidence._numbers("within an hour", evidence=True), {("1", "h")})
        self.assertEqual(evidence._numbers("once a year"), set())   # narration side: no new number to cite
        self.assertEqual(evidence._numbers("10-20 volts"), {("20", "V")})   # a range keeps its old reading

    def test_cards_may_round_a_cited_value_only_slightly(self):
        self.assertEqual(checks._display_roundings({("316.11", "mph"), ("267.86", "mph")}), {("316", "mph"), ("267", "mph"), ("268", "mph")})
        self.assertEqual(checks._display_roundings({("12.6", "V"), ("0.5", "V"), ("300", "mph")}), set())   # 12.6 V never shows as 13 V


class RepairFindingTests(unittest.TestCase):
    def test_blocking_flags_map_to_draft_sentences(self):
        from scripts.youtube_factory.phase3.workflow import blocking_findings

        Flag = checks.Flag
        draft = {"sections": [
            {"id": "s1", "sentences": [{"text": "A reported average exceeds 300 mph, and the question seems settled."},
                                       {"text": "The SSC Tuatara claimed a record."}]},
            {"id": "s2", "sentences": [{"text": "But the available evidence does not establish one identical sequence."}]}]}
        flags = [
            Flag("F1", "block", "unverified_number", "s1/scene1", "states '300 mph' but no cited claim contains that value"),
            Flag("F2", "block", "unsupported_number", "s1/scene1/s1", "'300 mph' is not in this sentence's cited evidence: 'A reported average exceeds 300 mph, and the question'"),
            Flag("F3", "block", "meta_narration", "s2/scene1/s1", "narration talks about the evidence/sources instead of the topic (viewers would hear this): 'But the available evidence does not establish one identical sequence.'"),
            Flag("F4", "review", "repetition", "s1/scene1", "repeats wording from s1/scene1: 'the question seems settled'"),
            Flag("F5", "block", "layout", "s1", "renderer layout QC would fail: s1: too long"),
        ]
        found = blocking_findings(flags, draft)
        self.assertEqual([f["sentence"] for f in found], [draft["sections"][0]["sentences"][0]["text"], draft["sections"][1]["sentences"][0]["text"]])
        self.assertEqual(len(found[0]["explanation"].split("; ")), 2)   # both number flags on the one sentence
        self.assertEqual([f["id"] for f in found], ["A1", "A2"])


class LLMTests(unittest.TestCase):
    def test_extract_json(self):
        self.assertEqual(llm.extract_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(llm.extract_json('Sure! {"a": [1, 2]} done'), {"a": [1, 2]})
        with self.assertRaises(ValueError):
            llm.extract_json("no json here")

    def test_no_provider_explains_setup(self):
        settings = load_settings(make_root(), env={})
        with self.assertRaises(llm.LLMUnavailable) as ctx:
            llm.LLMClient(settings)
        self.assertIn("ollama pull", str(ctx.exception))
        self.assertIn("Nothing will be faked", str(ctx.exception))

    def test_paid_disabled_by_default(self):
        settings = load_settings(make_root(), env={"YTF_LLM_PROVIDER": "anthropic", "YTF_LLM_MODEL": "m", "ANTHROPIC_API_KEY": "k"})
        self.assertFalse(settings.paid_api_enabled)
        with self.assertRaises(llm.LLMUnavailable) as ctx:
            llm.LLMClient(settings)
        self.assertIn("disabled", str(ctx.exception))

    def test_budget_guard(self):
        root = make_root()
        settings = load_settings(root, env={"YTF_LLM_PROVIDER": "openai_compatible", "YTF_LLM_MODEL": "m", "OPENAI_API_KEY": "k", "YTF_PAID_API_ENABLED": "true",
                                            "YTF_MAX_SPEND_USD": "0.01", "YTF_PRICE_INPUT_PER_MTOK": "3", "YTF_PRICE_OUTPUT_PER_MTOK": "15"})
        client = llm.LLMClient(settings)
        client.ledger.record("openai_compatible", "m", "earlier", 1000, 100, 0.009)
        with self.assertRaises(llm.BudgetExceeded):
            client.generate("s", "p" * 400, purpose="test", max_tokens=1000)  # refused before any network call

    def test_secrets_not_in_describe(self):
        settings = load_settings(make_root(), env={"OPENAI_API_KEY": "sk-secret", "YOUTUBE_API_KEY": "yt-secret"})
        self.assertNotIn("secret", json.dumps(settings.describe()))


GOOD_SCENE = {
    "narration": "A parasitic drain is current that keeps flowing after the engine is off. Left alone, it can flatten a battery overnight.",
    "claim_ids": ["C1"],
    "headline": "What a Parasitic Drain Is",
    "subhead": "Current that keeps flowing after you lock the car",
    "captions": ["Current keeps flowing with the engine off."],
    "key_points": [{"text": "Flows with the engine off", "cue": "engine is off"}],
    "visual": {"type": "bullet_list", "items": [{"text": "Engine off", "icon": "key", "cue": "engine is off"}, {"text": "Battery drains overnight", "icon": "battery", "cue": "overnight"}]},
}


class SchemaTests(unittest.TestCase):
    def test_good_section(self):
        self.assertEqual(schemas.validate_section({"scenes": [GOOD_SCENE]}, False, {"C1"}), [])

    def test_bad_section(self):
        bad = copy.deepcopy(GOOD_SCENE)
        bad["claim_ids"] = ["C9"]
        bad["headline"] = "x" * 40
        bad["visual"] = {"type": "stock_footage"}
        errors = schemas.validate_section({"scenes": [bad]}, False, {"C1"})
        self.assertTrue(any("unknown claims" in e for e in errors))
        self.assertTrue(any("headline" in e for e in errors))
        self.assertTrue(any("visual.type" in e for e in errors))

    def test_battery_diagrams_only_for_battery_topics(self):
        scene = dict(GOOD_SCENE, visual={"type": "weak_battery"})
        self.assertEqual(schemas.validate_section({"scenes": [scene]}, True, {"C1"}), [])
        self.assertTrue(schemas.validate_section({"scenes": [scene]}, False, {"C1"}))

    def test_outline_structure(self):
        secs = [{"kind": k, "title": k, "goal": "g", "claim_ids": []} for k in ("hook", "symptoms", "cause", "cause", "safety", "mistakes", "ending")]
        self.assertEqual(schemas.validate_outline({"sections": secs}, set()), [])
        errors = schemas.validate_outline({"sections": secs[1:]}, set())
        self.assertTrue(any("hook" in e for e in errors))

    def test_metadata_rules(self):
        meta = {"titles": ["a", "b", "c"], "thumbnail_headlines": [{"line_1": "A", "line_2": "B", "tagline": "C"}] * 3, "description": "d" * 250, "affiliate_categories": ["digital multimeter"]}
        self.assertEqual(schemas.validate_metadata(meta), [])
        bad = dict(meta, description="see https://example.com " + "d" * 250, affiliate_categories=["https://amzn.to/x"], titles=["a"])
        self.assertEqual(len(schemas.validate_metadata(bad)), 3)
        self.assertTrue(metadata.clickbait_issues("SHOCKING Battery SECRET Mechanics HATE!!!"))
        self.assertFalse(metadata.clickbait_issues("Why your car battery keeps dying (and how to test it)"))


def make_script(scenes_by_kind: dict[str, list[dict]]) -> dict:
    return {"topic": "Why does my battery die?", "generated_by": "test", "targets": {"min": 1, "max": 100000, "wpm": 160},
            "sections": [{"id": f"s{i}", "kind": k, "title": k.title(), "goal": "g", "scenes": v} for i, (k, v) in enumerate(scenes_by_kind.items(), start=1)]}


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.proj, self.pack, self.policy = evidence_project(self.root)
        evidence.add_claim(self.pack, self.proj.dir, text="Parasitic drain is current drawn after the engine is off.", source_id="S1", quote="A parasitic drain occurs when a vehicle continues drawing current from the battery", method="human", policy=self.policy)

    def kinds(self, flags):
        return {(f.severity, f.kind) for f in flags}

    def test_clean_script(self):
        script = make_script({"hook": [GOOD_SCENE], "safety": [GOOD_SCENE | {"narration": "Wear eye protection and never crank the engine while a meter is connected in current mode during a drain test."}]})
        flags = checks.run_checks(script, self.pack, self.root)
        self.assertNotIn("block", {f.severity for f in flags}, flags)

    def test_unverified_number_blocks(self):
        scene = GOOD_SCENE | {"narration": "A healthy car should draw less than 20 milliamps once every module is asleep, according to most experts."}
        flags = checks.run_checks(make_script({"hook": [scene], "safety": [GOOD_SCENE]}), self.pack, self.root)
        self.assertIn(("block", "unverified_number"), self.kinds(flags))

    def test_unsafe_instruction_blocks(self):
        scene = GOOD_SCENE | {"narration": "If the fuse keeps blowing, just install a higher amp fuse and drive on to see whether the problem returns."}
        flags = checks.run_checks(make_script({"hook": [scene], "safety": [GOOD_SCENE]}), self.pack, self.root)
        self.assertIn(("block", "unsafe"), self.kinds(flags))

    def test_missing_caution_and_uncited(self):
        scene = GOOD_SCENE | {"claim_ids": [], "narration": "Put the ammeter in series with the negative cable and watch the relay and module current as the car sleeps."}
        flags = checks.run_checks(make_script({"hook": [scene]}), self.pack, self.root)
        self.assertIn(("review", "missing_caution"), self.kinds(flags))
        self.assertIn(("review", "uncited_technical"), self.kinds(flags))
        self.assertIn(("review", "structure"), self.kinds(flags))

    def test_unused_evidence_flagged(self):
        for i in range(4):
            self.pack.claims.append(evidence.Claim(f"C{len(self.pack.claims) + 1}", f"Distinct verified fact number {i}", "S1", "q", True, "verified", "human"))
        flags = checks.run_checks(make_script({"hook": [GOOD_SCENE], "safety": [GOOD_SCENE]}), self.pack, self.root)
        self.assertIn(("review", "coverage"), self.kinds(flags))

    def test_repetition_flagged(self):
        flags = checks.run_checks(make_script({"hook": [GOOD_SCENE, copy.deepcopy(GOOD_SCENE)], "safety": [GOOD_SCENE | {"narration": "Wear eye protection when testing."}]}), self.pack, self.root)
        self.assertIn(("review", "repetition"), self.kinds(flags))


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.proj, pack, policy = evidence_project(self.root)
        pack.save(self.proj.path("evidence.json"))
        scene = GOOD_SCENE | {"claim_ids": [], "narration": "Put the ammeter in series with the negative cable and watch the module current while the relay and modules sleep."}
        script = make_script({"hook": [scene], "safety": [GOOD_SCENE | {"claim_ids": []}]})
        self.proj.write("script.json", script)
        flags = checks.run_checks(script, pack, self.root)
        checks.save_flags(self.proj.path("flags.json"), flags)
        self.proj.write("storyboard.json", storyboard.build_storyboard(script, 160))
        project.write_review(self.proj)

    def test_cannot_approve_with_open_flags(self):
        with self.assertRaises(project.ApprovalError):
            self.proj.approve("Tyler", confirm_reviewed=True)
        with self.assertRaises(project.ApprovalError):
            self.proj.check_render_allowed()

    def test_requires_confirmation(self):
        with self.assertRaises(project.ApprovalError):
            self.proj.approve("Tyler", confirm_reviewed=False)

    def test_resolve_then_approve_then_tamper(self):
        for f in self.proj.unresolved():
            self.proj.resolve(f.id, "Tyler", "Checked against the Fluke procedure; wording is fine.")
        approval = self.proj.approve("Tyler", confirm_reviewed=True)
        self.assertEqual(approval["reviewer"], "Tyler")
        self.proj.check_render_allowed()
        script = self.proj.read("script.json")
        script["sections"][0]["scenes"][0]["narration"] += " Edited after approval."
        self.proj.write("script.json", script)
        with self.assertRaises(project.ApprovalError) as ctx:
            self.proj.check_render_allowed()
        self.assertIn("stale", str(ctx.exception))

    def test_block_flags_cannot_be_waived(self):
        self.proj.write("flags.json", [{"id": "F1", "severity": "block", "kind": "unsafe", "where": "s1", "message": "unsafe"}])
        with self.assertRaises(project.ApprovalError):
            self.proj.resolve("F1", "Tyler", "I promise it's fine really.")

    def test_short_notes_rejected(self):
        flag = self.proj.unresolved()[0]
        with self.assertRaises(project.ApprovalError):
            self.proj.resolve(flag.id, "Tyler", "ok")

    def test_protected_ids(self):
        self.assertTrue(project.Project(self.root, "x").video_id.startswith("p3_"))
        self.assertFalse(project.Project(self.root, "video_001").video_id in project.PROTECTED_VIDEO_IDS)


class StoryboardTests(unittest.TestCase):
    def test_unsupported_split_and_chapters(self):
        long = GOOD_SCENE | {"narration": " ".join(["This is a sentence about drains that keeps going for a while."] * 7), "footage_suggestion": "close-up of a multimeter"}
        odd = GOOD_SCENE | {"visual": {"type": "3d_engine_flythrough"}}
        board = storyboard.build_storyboard(make_script({"hook": [long], "ending": [odd]}), 160)
        self.assertEqual(board["scene_count"], 3)  # long scene split in two
        self.assertEqual(len(board["unsupported_visuals"]), 2)
        self.assertEqual(board["scenes"][2]["visual_type"], "callout")
        self.assertEqual(board["scenes"][0]["chapter"]["start"], 0.0)
        self.assertEqual(board["scenes"][1]["chapter"]["end"], 1.0)
        self.assertEqual(board["scenes"][2]["chapter"]["index"], 1)

    def test_render_content_is_valid_phase2_spec(self):
        from scripts.youtube_factory.content import load_video_spec

        board = storyboard.build_storyboard(make_script({"hook": [GOOD_SCENE]}), 160)
        content = storyboard.to_render_content(board, video_id="p3_test", title="T", thumbnail={"line_1": "A", "line_2": "B", "tagline": "C"}, series="S", root=ROOT)
        tmp = Path(tempfile.mkdtemp()) / "c.json"
        tmp.write_text(json.dumps(content), encoding="utf-8")
        spec = load_video_spec(tmp)
        self.assertEqual(spec["scenes"][0]["visual"]["type"], "bullet_list")

    def test_chapters_from_real_timings(self):
        board = {"scenes": [{"id": f"scene_00{i}", "chapter": {"index": c, "title": t}} for i, (c, t) in enumerate([(0, "Hook"), (0, "Hook"), (1, "Tiny"), (2, "Causes"), (3, "End")], start=1)]}
        manifest = {"duration_seconds": 100.0, "scenes": [{"id": f"scene_00{i}", "start_seconds": s} for i, s in enumerate([0.4, 8, 15, 21, 95], start=1)]}
        chapters = metadata.chapters_from_manifest(manifest, board)
        self.assertEqual([c["timestamp"] for c in chapters], ["0:00", "0:15"])  # "Causes" starts <10s after "Tiny" and "End" <10s before the finish, so both merge away
        self.assertEqual(chapters[0]["title"], "Hook")


class ScriptgenTests(unittest.TestCase):
    def test_word_targets_from_manifest(self):
        root = make_root()
        manifest = {"narration_engine": "kokoro", "duration_seconds": 60.0, "scenes": [{"sentences": [{"text": " ".join(["word"] * 160)}]}]}
        (root / "logs" / "x_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        t = scriptgen.word_targets(root)
        self.assertEqual((t["wpm"], t["min"], t["max"]), (160.0, 1120, 1440))

    def test_split_scenes_bounds(self):
        sents = [(f"This is sentence number {i} about battery drain testing today.", ["C1"] if i % 2 else []) for i in range(9)]
        scenes = scriptgen.split_scenes(sents)
        self.assertGreater(len(scenes), 1)
        for sc in scenes:
            self.assertGreaterEqual(len(sc["narration"].split()), 12)
            self.assertLessEqual(len(sc["narration"].split()), 60)
        self.assertEqual(" ".join(s["narration"] for s in scenes), " ".join(s for s, _ in sents))

    def test_section_generation_with_fake_llm(self):
        """Prose citations are parsed, unknown ids are reported, invalid designs fall back with a flag."""
        pack = evidence.EvidencePack(claims=[evidence.Claim("C1", "A parasitic drain is current drawn after the engine is off.", "S1", "q", True, "verified", "human")])
        outline = {"sections": [{"id": "s1", "kind": "cause", "title": "Parasitic Drain", "goal": "explain", "target_words": 40, "claim_ids": ["C1"]}]}

        class FakeLLM:  # test double, not an AI provider
            label = "fake"

            def generate(self, system, prompt, purpose, json_mode=True, max_tokens=0, temperature=0):
                return ("A parasitic drain is current drawn after the engine is off. [C1] It can flatten the battery while the car sits overnight. [C7] "
                        "That is why a dead battery is a clue, not a diagnosis, and why testing comes before buying parts.")

            def generate_json(self, system, prompt, purpose, max_tokens=0, validator=None, repairs=1, temperature=0):
                raise ValueError("model output failed validation: headline too long")

        scenes, problems = scriptgen.generate_section(FakeLLM(), "battery", pack, outline, 0, "", True)
        self.assertEqual(scenes[0]["claim_ids"], ["C1"])
        self.assertTrue(any("C7" in p for p in problems))
        self.assertTrue(all(sc.get("visual_fallback") for sc in scenes))
        script = make_script({"cause": scenes})
        script["sections"][0]["generation_problems"] = problems
        root = make_root()
        flags = checks.run_checks(script, pack, root)
        kinds = {f.kind for f in flags}
        self.assertIn("visual_fallback", kinds)
        self.assertIn("generation", kinds)

    def test_refuses_without_verified_claims(self):
        with self.assertRaises(ValueError):
            scriptgen.generate_script(object(), "topic", evidence.EvidencePack(), make_root())


class GenericSceneLayoutTests(unittest.TestCase):
    """Every new data-driven scene type must pass the same layout QC as Phase 2 scenes."""

    def test_layout_qc(self):
        from scripts.youtube_factory.narration import SentenceSpan
        from scripts.youtube_factory.qc import QCReport, check_layout
        from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, SceneRuntime
        from scripts.youtube_factory.scenes_v2 import SceneTiming

        visuals = [
            {"type": "bullet_list", "items": [{"text": "Battery is more than five years old", "icon": "calendar"}, {"text": "Short trips only", "icon": "clock"}, {"text": "Cold mornings", "icon": "snowflake"}, {"text": "Lights left on", "icon": "bulb"}]},
            {"type": "comparison", "left": {"title": "Guessing", "tone": "bad", "items": ["New battery first", "New alternator next"]}, "right": {"title": "Testing", "tone": "good", "items": ["Charge and load test", "Measure key-off draw", "Check charging voltage"]}},
            {"type": "checklist", "steps": [{"title": "State of charge", "detail": "Voltmeter, engine off"}, {"title": "Load test", "detail": "Load or conductance tester"}, {"title": "Key-off draw", "detail": "Ammeter in series"}, {"title": "Charging system", "detail": "Voltage and voltage drop"}]},
            {"type": "flow", "nodes": [{"text": "Module stays awake"}, {"text": "Current keeps flowing"}, {"text": "Battery flat by morning"}]},
            {"type": "callout", "statement": "A dead battery is a symptom, not a diagnosis.", "detail": "Find out why it went flat before buying anything.", "icon": "magnifier"},
            {"type": "safety_warning", "statement": "Never crank with a meter in series", "detail": "Starter current can destroy the meter and cause burns."},
        ]
        spec = json.loads((ROOT / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
        runtimes = []
        for i, vis in enumerate(visuals):
            scene = {"id": f"scene_{i + 1:03d}", "kicker": "CAUSE · 2/8", "headline": "Parasitic Draw", "subhead": "Current flowing while the car is off.", "visual_type": vis["type"], "visual": vis,
                     "narration": "x", "captions": ["A light, relay, or awake module can drain the battery."], "key_points": [{"text": "Measured with the key off", "cue": ""}],
                     "chapter": {"index": i, "count": 8, "title": "Parasitic draw", "start": 0.0, "end": 1.0}}
            spec_i = dict(spec, scenes=[scene])
            timing = SceneTiming(12.0, [SentenceSpan(0.3, 5.0, "First sentence."), SentenceSpan(5.3, 11.0, "Second sentence.")])
            runtimes.append(SceneRuntime(spec_i, scene, 0, 1, timing))
        report = QCReport()
        check_layout(report, runtimes, 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
        self.assertEqual(report.errors, [])


if __name__ == "__main__":
    unittest.main()
