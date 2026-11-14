"""Phase 8.2 tests: domain-aware source relevance, generic specific_context holds, coverage wording, question wording,
local-extractor degradation, TLS safety, and automotive invariance. No network, no paid calls."""

from __future__ import annotations

import json
import ssl
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core.profiles import load_profile  # noqa: E402
from scripts.youtube_factory.core.questions import build_questions, parse_idea  # noqa: E402
from scripts.youtube_factory.phase5 import pack as P  # noqa: E402
from scripts.youtube_factory.phase5.relevance import assess_relevance  # noqa: E402

WIFI = "Why does Wi-Fi get slower at night?"
TECH = load_profile(ROOT, "technology")
QS = build_questions(WIFI, TECH)

CONGESTION_PAGE = """Troubleshoot wireless interference
Reduce Wi-Fi congestion in busy buildings
When many devices share the same wireless channel, each one has to wait for airtime. Congestion rises as more devices
stream video at the same time, and throughput for every client drops. Interference from neighboring networks on the
2.4 GHz band adds to the contention. Moving devices to 5 GHz or 6 GHz channels can increase available bandwidth and
reduce latency. Router placement also changes signal strength and data rate.
"""
UNRELATED_NETWORK_PAGE = """Install a network printer driver
Network printers are added from the Settings app. Select Network and choose the printer from the network list.
If the network printer is not listed, enter its network address. The driver package is downloaded from the network share.
Network administrators can deploy printer drivers with group policy. Restart the print spooler after installing the driver.
""" * 3


class RelevanceTests(unittest.TestCase):
    def test_wifi_congestion_page_qualifies_without_night_or_slower(self):
        self.assertNotIn("night", CONGESTION_PAGE.lower())
        self.assertNotIn("slower", CONGESTION_PAGE.lower())
        a = assess_relevance(CONGESTION_PAGE, title="Troubleshoot wireless interference", url="https://support.example.com/wifi-interference",
                             idea=WIFI, profile=TECH, questions=QS, tier="A")
        self.assertTrue(a["usable"], a["reasons"])
        self.assertIn("wi-fi", a["concepts_in_title"] + a["concepts_in_body"])
        self.assertIn("slow", a["concepts_in_body"])  # 'throughput', 'bandwidth', 'latency' belong to the speed concept
        self.assertIn("topic concepts", a["explanation"])

    def test_unrelated_network_page_does_not_qualify(self):
        a = assess_relevance(UNRELATED_NETWORK_PAGE, title="Install a network printer driver", url="https://learn.example.com/printers/network",
                             idea=WIFI, profile=TECH, questions=QS, tier="A", publisher_type="vendor_docs")
        self.assertFalse(a["usable"])
        self.assertTrue(any("topic concepts present" in r for r in a["reasons"]), a["reasons"])

    def test_no_raw_word_repetition_or_diagnostic_language_required(self):
        a = assess_relevance(CONGESTION_PAGE, title="", url="https://x.example/a", idea=WIFI, profile=TECH, questions=QS, tier="A")
        self.assertNotIn("diagnostic", " ".join(a["reasons"]))
        self.assertTrue(a["usable"])

    def test_real_wifi_sources_reassessed_read_only(self):
        pd = ROOT / "projects" / "why_does_wi_fi_get_slower_at_night"
        if not pd.exists():
            self.skipTest("Wi-Fi project not present")
        ev = json.loads((pd / "evidence.json").read_text(encoding="utf-8"))
        meta = json.loads((pd / "claim_annotations.json").read_text(encoding="utf-8"))["sources_meta"]
        decisions = {}
        for s in ev["sources"]:
            if s["status"] == "ok":
                text = (pd / "sources" / f"{s['id']}.txt").read_text(encoding="utf-8", errors="replace")
                decisions[s["id"]] = assess_relevance(text, title=s.get("title") or "", url=s["url"], idea=WIFI, profile=TECH, questions=QS,
                                                      tier=meta.get(s["id"], {}).get("tier", ""))["usable"]
        for sid in ("S1", "S5", "S6", "S7", "S15", "S20"):  # Google/Apple/IEEE/Netgear Wi-Fi pages the old rule skipped (except S6)
            self.assertTrue(decisions[sid], sid)
        self.assertFalse(decisions["S18"])  # Windows background-task controls: unrelated
        self.assertGreaterEqual(sum(decisions.values()), 15)

    def test_automotive_keeps_the_original_assessment(self):
        from scripts.youtube_factory.phase5.policy import load_policy
        from scripts.youtube_factory.phase5.run import assess_source, is_generic_policy
        pol = load_policy(ROOT, {"question": "Why does my car battery keep dying?"})
        self.assertFalse(is_generic_policy(pol))
        src = mock.Mock(title="Battery test", url="https://x.gov/b", id="S1")
        text = "battery battery dying test check measure voltage battery dying"
        self.assertEqual(assess_source(pol, {"question": "q"}, text, src, {"tier": "A"}),
                         P.assess_text(text, pol["keywords"], pol["extraction"]["min_keyword_hits"]))
        auto = load_policy(ROOT, {"question": "Why does my car battery die?", "domain": "automotive"})
        self.assertFalse(is_generic_policy(auto))
        tech = load_policy(ROOT, {"question": WIFI, "idea": WIFI, "domain": "technology"})
        self.assertTrue(is_generic_policy(tech))
        self.assertIn("throughput", tech["relevance_terms"])


class SpecificContextTests(unittest.TestCase):
    SC = TECH["specific_context"]

    def reasons(self, claim, quote=None, model_flag=False):
        r, ignored = P.specific_context_reasons(claim, quote or claim, "A", "support.example.com", model_flag, [], self.SC)
        return [x["kind"] for x in r], ignored

    def test_required_examples(self):
        self.assertEqual(self.reasons("Wi-Fi performance can vary with distance and physical barriers.")[0], [])
        kinds = self.reasons("On Router Model ABC4 firmware 4.2, feature X behaves this way.")[0]
        self.assertIn("model-specific", kinds)
        self.assertIn("version-specific", kinds)
        self.assertEqual(self.reasons("Interference from nearby wireless networks can affect performance.")[0], [])
        self.assertIn("version-specific", self.reasons("Apple states that iOS 17 uses behavior Y.")[0])

    def test_device_frequency_and_technology_terms_do_not_hold(self):
        for t in ("Wi-Fi speed can vary depending on the device, distance, frequency, and physical barriers.",
                  "5 GHz usually has shorter range than 2.4 GHz.", "Devices connected on the 2.4 GHz channel may not achieve speeds as fast as the 5 GHz channel.",
                  "Keep your router firmware updated.", "Bluetooth and Wi-Fi can share the 2.4 GHz band."):
            self.assertEqual(self.reasons(t)[0], [], t)

    def test_model_tag_alone_never_holds_but_is_recorded(self):
        kinds, ignored = self.reasons("Wi-Fi speed can vary depending on the device, distance, frequency, and physical barriers.", model_flag=True)
        self.assertEqual(kinds, [])
        self.assertTrue(ignored)

    def test_study_restriction_holds_but_mentions_do_not(self):
        self.assertIn("study-specific", self.reasons("The report's test measured each whitebox once every hour.")[0])
        self.assertEqual(self.reasons("Congestion beyond an ISP's network, which was not measured in our study, can affect performance.")[0], [])

    def test_apply_marks_generic_claims_with_specific_context(self):
        from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack, Source
        pack = EvidencePack([Source("S1", "https://support.example.com/a", "support.example.com", 1, "ok")],
                            [Claim("C1", "Wi-Fi speed can vary depending on the device, distance, frequency, and physical barriers.", "S1",
                                   "Wi-Fi speed can vary depending on the device, distance, frequency, and physical barriers.", True, "verified", "paid_grounded_p51"),
                             Claim("C2", "Apple states that iOS 17 uses behavior Y in this mode.", "S1", "Apple states that iOS 17 uses behavior Y in this mode.",
                                   True, "verified", "paid_grounded_p51")])
        ann = {"specific_context": dict(self.SC), "sources_meta": {"S1": {"tier": "A"}},
               "claims": {"C1": {"model_vehicle_specific": True, "question_id": "what_is_it"}, "C2": {"model_vehicle_specific": False, "question_id": "what_is_it"}}}
        self.assertEqual(P.apply_vehicle_specific(pack, ann, {"S1": "A"}), 1)
        self.assertEqual(pack.claim("C1").status, "verified")
        self.assertEqual(pack.claim("C2").status, "needs_review")
        self.assertTrue(any(n.startswith("specific_context: version-specific") for n in pack.claim("C2").notes))
        self.assertFalse(any("vehicle" in n for c in pack.claims for n in c.notes))
        cats = P.categorize(pack, ann, ann["sources_meta"])
        self.assertIn("specific_context", cats)
        self.assertNotIn("vehicle_specific", cats)
        self.assertEqual([c["claim_id"] for c in cats["specific_context"]], ["C2"])

    def test_automotive_vehicle_rules_unchanged(self):
        r = P.vehicle_specific_reasons("The catalyst monitor runs after a drive cycle.", "B", "x.com", True, [], None)
        self.assertEqual(r, ["extraction model tagged it as vehicle-specific"])  # automotive still holds on the model tag
        r2 = P.vehicle_specific_reasons("On a 2015 Ford F-150 the code sets after 12.4 volts.", "B", "x.com", False, [], None)
        self.assertTrue(any("make/model/year" in x for x in r2))
        self.assertTrue(any("12.4 volts" in x for x in r2))


class CoverageWordingTests(unittest.TestCase):
    def _cats(self, key):
        rec = {"claim_id": "C1", "source_id": "S1", "question_id": "what_is_it", "question_ids": ["what_is_it"], "source_tier": "A", key: True}
        return {"verified": [], "unverified": [], "conflicting": [], key: [rec], "needs_human_review": []}

    def test_generic_reports_never_say_vehicle(self):
        from scripts.youtube_factory.phase5.coverage import coverage_matrix
        pol = {"questions": [], "coverage_categories": [{"id": "what_is_it", "label": "What is it?", "questions": ["what_is_it"], "critical": True}],
               "specific_context": {"label": "version/product-specific"}}
        m = coverage_matrix(pol, self._cats("specific_context"))
        self.assertEqual(m["rows"][0]["coverage"], "weak")  # held-only evidence stays WEAK: the bar is not lowered
        self.assertFalse(m["ready"])
        text = json.dumps(m)
        self.assertNotIn("vehicle", text.lower())
        self.assertIn("only context-specific evidence (version/product-specific); do not generalize", text)

    def test_automotive_wording_unchanged(self):
        from scripts.youtube_factory.phase5.coverage import coverage_matrix
        pol = {"questions": [], "coverage_categories": [{"id": "what_is_it", "label": "What is it?", "questions": ["what_is_it"], "critical": True}]}
        m = coverage_matrix(pol, self._cats("vehicle_specific"))
        self.assertIn("only vehicle-specific evidence; do not generalize", m["rows"][0]["remaining_concern"])

    def test_what_is_it_stays_critical(self):
        qs = {q["id"]: q for q in QS}
        self.assertEqual(qs["what_is_it"]["importance"], "critical")
        self.assertTrue(qs["what_is_it"]["required"])


class QuestionTests(unittest.TestCase):
    def test_question_forms(self):
        cases = {
            "Why does Wi-Fi get slower at night?": "What is happening when Wi-Fi gets slower at night?",
            "Why is the sky blue?": "What makes the sky blue?",
            "How does credit utilization work?": "What is credit utilization, in plain terms?",
            "What is a credit score?": "What is a credit score, in plain terms?",
            "Can cold weather drain a car battery?": "What does it mean to say that cold weather can drain a car battery?",
            "Does charging overnight damage a phone battery?": "What would it mean if charging overnight damages a phone battery?",
            "Why do cats purr?": "What is happening when cats purr?",
            "Why did the Roman Empire fall?": "What happened when the Roman Empire fell?",
        }
        for idea, expected in cases.items():
            self.assertEqual(parse_idea(idea)["what_is_it"], expected, idea)

    def test_how_questions_keep_their_auxiliary(self):
        """2026-11-10: "How are paperclips made?" became "paperclips made", research searched nonsense and verified 0 claims."""
        cases = {
            "How are paperclips made?": "paperclips are made",
            "How is cheese made from milk?": "cheese is made from milk",
            "How was the Great Wall built?": "the Great Wall was built",
            "How is AI changing jobs?": "AI is changing jobs",
            "How can I save money on groceries?": "I can save money on groceries",
            "How does a fridge keep food cold?": "a fridge keeps food cold",
            "How did the Romans build roads?": "the Romans built roads",
            "How do vaccines train the immune system?": "vaccines train the immune system",
            "How do bees make honey?": "bees make honey",
        }
        for idea, expected in cases.items():
            self.assertEqual(parse_idea(idea)["clause"], expected, idea)
        self.assertEqual(parse_idea("How are paperclips made?")["what_is_it"], "What is involved when paperclips are made?")

    def test_open_and_closed_compounds_match(self):
        """2026-11-10: sources say "paper clip", the topic says "paperclips": no source looked relevant and every claim was rejected."""
        from scripts.youtube_factory.phase5 import relevance as R
        self.assertEqual(R._count(["paperclip"], "The paper clip, two paper-clips and Paperclips."), 3)
        self.assertIn("paper clip", R.relevance_terms("How are paperclips made?", {}))
        quote = "Paper clips are bent from steel wire by machines."
        self.assertTrue(P.quote_support("Paperclips are bent from steel wire by machines.", quote, ["paperclips"])["ok"])
        self.assertTrue(P.quote_support("Paper clips are bent from steel wire by machines.", "Paperclips are bent from steel wire by machines.", ["paperclips"])["ok"])
        self.assertFalse(P.quote_support("Paperclips are made of copper.", quote, ["paperclips"])["ok"])

    def test_long_stage_label_is_shortened_not_overflowing(self):
        """2026-11-10: a full sentence as a diagram label failed layout QC and blocked the whole paperclip video."""
        from scripts.youtube_factory.layout import fit_label, fit_text
        text = "The steel-wire forming sequence does not change much between manufacturers because the clip shape is standardized."
        kw = dict(family="body_semibold", max_width=206, max_height=67, max_size=28, min_size=16, max_lines=3, variation="Regular", leading=0.98)
        self.assertFalse(fit_text(text, **kw).fits)
        short = fit_label(text, **kw)
        self.assertTrue(short.fits)
        self.assertTrue(short.lines[-1].endswith("…"))
        self.assertEqual(fit_label("Steel wire", **kw).lines, ["Steel wire"])   # labels that fit are untouched

    def test_no_malformed_intents(self):
        for idea, pid in ((WIFI, "technology"), ("Why is the sky blue?", "science"), ("How does credit utilization work?", "personal_finance"),
                          ("Why did the Roman Empire fall?", "history"), ("Why do cats purr?", "general_education")):
            for q in build_questions(idea, load_profile(ROOT, pid)):
                intent = q["intent"]
                self.assertFalse(intent.lower().startswith(("what why", "why why", "what how")), intent)
                self.assertNotIn(" Why ", intent)
                self.assertNotIn("{", intent)
                self.assertTrue(intent[0].isupper() and intent.endswith("?"), intent)


class LocalExtractorTests(unittest.TestCase):
    def setUp(self):
        from scripts.youtube_factory.phase5 import local_extractor as L
        L.reset()
        self.L = L

    def test_unavailable_is_one_warning_and_not_retried(self):
        from scripts.youtube_factory.phase3.llm import LLMUnavailable
        calls, msgs = [], []

        def factory(settings, audit_dir=None):
            calls.append(1)
            raise LLMUnavailable("Ollama is not reachable at http://localhost:11434 (connection refused).\nsetup help")

        settings = mock.Mock(llm_provider="ollama", ollama_url="http://localhost:11434", llm_model="qwen", is_paid_provider=False)
        c1, st1 = self.L.local_extractor(settings, None, msgs.append, factory=factory)
        c2, st2 = self.L.local_extractor(settings, None, msgs.append, factory=factory)
        self.assertIsNone(c1)
        self.assertIsNone(c2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(msgs), 1)
        self.assertFalse(st1["available"])
        self.assertTrue(st2.get("reused"))
        self.assertIn("not fatal", msgs[0])
        self.assertIn("close-gaps", st1["fallback"])

    def test_available_client_is_returned(self):
        settings = mock.Mock(llm_provider="ollama", ollama_url="u", llm_model="m", is_paid_provider=False)
        client, st = self.L.local_extractor(settings, None, lambda m: None, factory=lambda s, audit_dir=None: "CLIENT")
        self.assertEqual(client, "CLIENT")
        self.assertTrue(st["available"])

    def test_pipeline_research_stage_still_reaches_close_gaps(self):
        import inspect
        from scripts.youtube_factory.core import pipeline
        src = inspect.getsource(pipeline._research)
        self.assertIn("close_gaps", src)  # paid grounded extraction remains the fallback, within the stage cap
        self.assertNotIn("set_budget", src)  # the budget is never raised automatically


class TLSTests(unittest.TestCase):
    def test_certificate_failure_is_safe_and_not_retried(self):
        from scripts.youtube_factory.phase3 import net
        err = urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate in certificate chain"))
        with mock.patch.object(net.urllib.request, "urlopen", side_effect=err) as op, mock.patch.object(net.time, "sleep") as sl:
            with self.assertRaises(net.CertificateError) as ctx:
                net.http_request("https://www.cisco.com/doc", retries=3)
        self.assertEqual(op.call_count, 1)
        sl.assert_not_called()
        self.assertIn("www.cisco.com", str(ctx.exception))
        self.assertIn("never disabled", str(ctx.exception))
        self.assertTrue(issubclass(net.CertificateError, net.FetchError))  # callers record it as a failed source

    def test_verification_is_never_disabled(self):
        import re
        bad = re.compile(r"CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context|verify\s*=\s*False|PYTHONHTTPSVERIFY")
        files = list((ROOT / "scripts").rglob("*.py")) + [ROOT / "factory.py", ROOT / "publish_youtube.py"]
        offenders = [str(f) for f in files if "__pycache__" not in str(f) and bad.search(f.read_text(encoding="utf-8", errors="replace"))]
        self.assertEqual(offenders, [])
        self.assertEqual(ssl.create_default_context().verify_mode, ssl.CERT_REQUIRED)

    def test_failed_source_is_never_evidence(self):
        from scripts.youtube_factory.phase3.evidence import EvidencePack, Source
        from scripts.youtube_factory.phase5.run import source_decision
        s = Source("S19", "https://www.cisco.com/doc", "cisco.com", 2, "failed", error="TLS certificate verification failed for www.cisco.com")
        self.assertTrue(source_decision(s, {}, set()).startswith("failed to fetch"))
        pack = EvidencePack([s], [])
        self.assertEqual(P.categorize(pack, {"specific_context": TECH["specific_context"]}, {})["verified"], [])


if __name__ == "__main__":
    unittest.main()


class CarTopicRoutingTests(unittest.TestCase):
    """2026-11-13: "What the fastest 0 to 60 production gasoline vehicle?" picked as Automotive was researched with the repair
    profile ("which diagnostic checks before replacing parts") and stopped with too few facts. It must never happen again."""

    def test_only_repair_questions_keep_the_repair_profile(self):
        from scripts.youtube_factory.core.classify import refine_domain

        for t in ("What the fastest 0 to 60 production gasoline vehicle?", "Whats the fastest production car", "How does a turbocharger work?",
                  "History of the Ford Mustang", "How does a hybrid car save gas?", "Bugatti Chiron vs Koenigsegg Jesko", "How do brakes work?"):
            self.assertEqual(refine_domain("automotive", t), "cars", t)
        for t in ("Why do my brakes squeal?", "Car won't start in cold weather", "What does P0420 mean?", "Why is my check engine light on?",
                  "Why does my car battery keep dying overnight?", "How often should I change my oil?", "Why do brake rotors warp?"):
            self.assertEqual(refine_domain("automotive", t), "automotive", t)
        self.assertEqual(refine_domain("science", "What is the fastest animal?"), "science")

    def test_cars_profile_has_no_repair_questions_and_uses_car_press(self):
        from scripts.youtube_factory.core.profiles import load_profile, validate_profile
        from scripts.youtube_factory.core.questions import build_questions

        p = load_profile(ROOT, "cars")
        self.assertEqual(validate_profile(p), [])
        self.assertIn("caranddriver.com", p["source_policy"]["trusted_search_domains"])
        qs = build_questions("What the fastest 0 to 60 production gasoline vehicle?", p)
        text = " ".join(q["intent"] for q in qs)
        self.assertNotIn("replacing parts", text)
        self.assertNotIn("What is What", text)
        self.assertEqual([q["id"] for q in qs if q["required"]], ["what_is_it", "why_it_happens"])

    def test_record_questions_without_a_verb_are_understood(self):
        from scripts.youtube_factory.core.questions import parse_idea

        for t in ("What the fastest 0 to 60 production gasoline vehicle?", "Whats the fastest production car", "What's the tallest building?",
                  "What is the fastest production car?", "Which is the oldest university?"):
            p = parse_idea(t)
            self.assertEqual(p["form"], "record", t)
            self.assertTrue(p["what_is_it"].startswith("Which is the "), p["what_is_it"])
        self.assertEqual(parse_idea("What is credit utilization?")["form"], "what")
        self.assertEqual(parse_idea("What causes rust?")["what_is_it"], "What causes rust?")


class ThumbnailHeadlineCapTests(unittest.TestCase):
    """2026-11-14: the 0-60 video stopped at the thumbnail check because the headline was the whole 9-word question.
    Every topic must now get a headline of at most 5 words, and a headline the font can't fit is shortened, not fatal."""

    LONG = ["What the fastest 0 to 60 production gasoline vehicle?",
            "What is the most expensive car ever sold at auction in the United States?",
            "How did the Ford Model T change the way ordinary American families travelled?",
            "Explain the complete history of the internal combustion engine from 1860 to today",
            "Which is the largest animal that has ever lived on planet earth?"]

    def test_every_headline_is_five_words_or_fewer(self):
        from scripts.youtube_factory.core.metadata_generic import thumbnail_headline

        for idea in self.LONG:
            h = thumbnail_headline(idea)
            self.assertLessEqual(len(h.split()), 5, (idea, h))
            self.assertGreaterEqual(len(h.split()), 2, (idea, h))

    def test_record_questions_keep_their_meaning(self):
        from scripts.youtube_factory.core.metadata_generic import thumbnail_headline

        self.assertEqual(thumbnail_headline("What the fastest 0 to 60 production gasoline vehicle?"), "FASTEST 0-60 PRODUCTION GASOLINE VEHICLE?")
        self.assertEqual(thumbnail_headline("What is the most expensive car ever sold at auction in the United States?"), "MOST EXPENSIVE CAR?")

    def test_shorter_fallbacks_shrink(self):
        from scripts.youtube_factory.core.metadata_generic import shorter_headlines

        out = shorter_headlines("WHAT THE FASTEST 0 TO 60 PRODUCTION GASOLINE VEHICLE")
        self.assertTrue(out)
        self.assertTrue(all(len(h.split()) <= 4 for h in out), out)

    def test_long_headline_thumbnail_passes(self):
        import tempfile

        from scripts.youtube_factory.core.metadata_generic import thumbnail_input
        from scripts.youtube_factory.thumbnail_generic import render_thumbnail_generic

        for idea in self.LONG:
            cfg = thumbnail_input(idea, load_profile(ROOT, "cars"))
            with tempfile.TemporaryDirectory() as d:
                r = render_thumbnail_generic({"thumbnail": cfg}, Path(d) / "t.png")
            self.assertEqual(r["errors"], [], (idea, cfg["headline"]))
