"""Phase 9.1.2: claim salvage, multi-category coverage, manual-source registration, no leftover selection (no network, $0)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.evidence import load_policy as load_vpolicy  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402
from scripts.youtube_factory.phase5 import pack as P  # noqa: E402
from scripts.youtube_factory.phase5.coverage import category_level  # noqa: E402
from scripts.youtube_factory.phase5.grounded import salvage, salvage_sentences  # noqa: E402

QIDS = {q: {"id": q, "section": q} for q in ("what_is_it", "why_it_happens", "misconceptions", "not_conclude", "replacement_risks")}
FINANCE = ("Many people believe closing old cards raises a score. A high credit score does not necessarily mean low debt. "
           "In reality, utilization by itself is not the only factor in a credit score.")
BRAKE = ("Often when a customer has a problem with brake pedal pulsation, it is misdiagnosed as a warped rotor. "
         "In reality, runout by itself is not a direct or sole generator of pulsation. This is not true for those rotors. "
         "On the 2014 Chevrolet Corvette, rotor runout must be below 0.002 inches to prevent pulsation.")


def make_project(sources: dict[str, tuple[str, str]]) -> Project:
    tmp = Path(tempfile.mkdtemp())
    pdir = tmp / "projects" / "x"
    (pdir / "sources").mkdir(parents=True)
    ev = {"sources": [], "claims": []}
    for sid, (url, text) in sources.items():
        (pdir / "sources" / f"{sid}.txt").write_text(f"URL: {url}\nTITLE: t\n\n{text}", encoding="utf-8")
        ev["sources"].append({"id": sid, "url": url, "domain": url.split("/")[2], "tier": 2, "status": "ok", "title": "t", "fetched_at": "now",
                              "sha256": "x", "chars": len(text), "snapshot": f"sources/{sid}.txt", "error": ""})
    (pdir / "evidence.json").write_text(json.dumps(ev), encoding="utf-8")
    return Project(tmp, "x")


def rejected(sid, claim, quote, qid):
    return {"source_id": sid, "claim": claim, "quote": quote, "question_id": qid, "reason": "quote exists but does not support the claim: claim adds 4 terms"}


class SalvageTests(unittest.TestCase):
    def setUp(self):
        self.vpol = load_vpolicy(ROOT)

    def tearDown(self):
        shutil.rmtree(self.p.root, ignore_errors=True) if hasattr(self, "p") else None

    def run_salvage(self, text, proposals, url="https://www.example-brakes.com/a"):
        self.p = make_project({"S1": (url, text)})
        pack = self.p.evidence()
        ann = {"rejected_proposals": proposals, "subject_terms": ["braking", "shake"]}
        new = salvage(pack, self.p.dir, ann, QIDS, self.vpol, "topic")
        return pack, ann, new

    def test_overbroad_proposal_is_narrowed_to_the_quote(self):
        q = "In reality, runout by itself is not a direct or sole generator of pulsation."
        pack, ann, new = self.run_salvage(BRAKE, [rejected("S1", "Lateral runout alone is not a sole generator of brake pulsation; DTV must also be present.", q, "misconceptions")])
        self.assertEqual([r["salvaged_claim"] for r in new], ["Runout by itself is not a direct or sole generator of pulsation."])
        c = pack.claim(new[0]["claim_id"])
        self.assertEqual(c.quote, q)
        self.assertTrue(P.quote_support(c.text, c.quote, ["braking", "shake"])["ok"])
        self.assertEqual(ann["claims"][c.id]["salvaged_from"]["claim"][:20], "Lateral runout alone")
        again = salvage(pack, self.p.dir, ann, QIDS, self.vpol, "topic")  # idempotent
        self.assertEqual(again, [])

    def test_hedges_are_kept_never_universalized(self):
        q = "Often when a customer has a problem with brake pedal pulsation, it is misdiagnosed as a warped rotor."
        _, _, new = self.run_salvage(BRAKE, [rejected("S1", "Brake pedal pulsation in every customer car is always misdiagnosed as a warped rotor.", q, "misconceptions")])
        self.assertEqual(new[0]["salvaged_claim"], q)
        self.assertIn("Often", new[0]["salvaged_claim"])
        self.assertNotIn("never", new[0]["salvaged_claim"])

    def test_unsupported_narrowing_is_refused(self):
        for q in ("This is not true for those rotors.", "However, I've also witnessed cuts that sent the part out worse."):
            self.assertTrue(salvage_sentences(q)[0][2], q)
        pack, ann, new = self.run_salvage(BRAKE, [rejected("S1", "x", "Rotors never warp at all, according to every manufacturer.", "misconceptions")])
        self.assertEqual(new, [])  # the quote is not in the source: nothing is salvaged
        _, ann, new = self.run_salvage(BRAKE, [rejected("S1", "x", "This is not true for those rotors.", "misconceptions")])
        self.assertEqual(new, [])
        self.assertEqual(ann["salvage"][0]["result"], "refused")

    def test_instructions_fragments_and_unrelated_sentences_are_refused(self):
        self.assertIn("instruction", salvage_sentences("Connect the scope to the sensor signal circuit now.")[0][2])
        self.assertIn("list fragment", salvage_sentences("Inspected fluid for contaminants and levels 7.")[0][2])
        multi = salvage_sentences("Runout by itself is not a direct or sole generator of pulsation. Shops often stock many brands of brake pads.",
                                  "Runout alone is not a sole generator of brake pulsation.")
        self.assertEqual([w == "" for _, _, w in multi], [True, False])  # only the sentence the proposal was about

    def test_only_support_failures_are_salvaged(self):
        q = "In reality, runout by itself is not a direct or sole generator of pulsation."
        prop = rejected("S1", "x", q, "misconceptions")
        prop["reason"] = "quote not found verbatim in the fetched text"
        _, _, new = self.run_salvage(BRAKE, [prop])
        self.assertEqual(new, [])

    def test_vehicle_specific_salvage_stays_held(self):
        q = "On the 2014 Chevrolet Corvette, rotor runout must be below 0.002 inches to prevent pulsation."
        pack, ann, new = self.run_salvage(BRAKE, [rejected("S1", "Rotor runout must always be below 0.002 inches.", q, "why_it_happens")])
        self.assertEqual(len(new), 1)
        P.apply_vehicle_specific(pack, ann, {"S1": "B"})
        c = pack.claim(new[0]["claim_id"])
        self.assertTrue(ann["claims"][c.id].get("vehicle_specific"))
        cats = P.categorize(pack, ann, {"S1": {"tier": "B"}})
        self.assertNotIn(c.id, [x["claim_id"] for x in cats["verified"]])


class MultiCategoryTests(unittest.TestCase):
    def test_corrective_claim_supports_both_questions(self):
        self.assertEqual(P.cross_tags("Brake pedal pulsation is often misdiagnosed as a warped rotor.", ["misconceptions"])[0], ["not_conclude"])
        self.assertEqual(P.cross_tags("A high credit score does not necessarily mean low debt.", ["what_is_it"])[0], ["misconceptions", "not_conclude"])
        self.assertEqual(P.cross_tags("Runout will NOT cause pedal pulsation in most cases.", ["misconceptions"])[0], ["not_conclude"])

    def test_loose_overlap_never_cross_tags(self):
        for t in ("Brake roughness is a complicated and often misinterpreted and misdiagnosed problem.",
                  "Rust on the hub mating surface is a leading cause of runout.",
                  "Many people believe closing old cards raises a score."):
            self.assertEqual(P.cross_tags(t, ["what_is_it"])[0], [], t)
        self.assertEqual(P.cross_tags("Rust will not cause runout on new hubs.", ["why_it_happens"])[0], [])  # negated cause outside a corrective category

    def test_apply_keeps_primary_and_is_idempotent(self):
        C = type("C", (), {})
        c = C()
        c.id, c.text, c.source_id = "C1", "Pulsation is often misdiagnosed as a warped rotor.", "S1"
        pack = type("Pk", (), {"claims": [c]})()
        ann = {"claims": {"C1": {"question_id": "misconceptions", "question_ids": ["misconceptions"]}}}
        P.apply_cross_tags(pack, ann)
        P.apply_cross_tags(pack, ann)
        self.assertEqual(ann["claims"]["C1"]["question_ids"], ["misconceptions", "not_conclude"])
        self.assertEqual(ann["claims"]["C1"]["question_id"], "misconceptions")
        self.assertEqual(ann["claims"]["C1"]["cross_tags"][0]["question"], "not_conclude")

    def test_one_claim_counts_in_both_categories(self):
        rec = {"claim_id": "C1", "source_id": "S1", "source_tier": "B", "source_domain": "wagnerbrake.com", "question_ids": ["misconceptions", "not_conclude"]}
        cats = {"verified": [rec], "unverified": [], "conflicting": [], "vehicle_specific": [], "needs_human_review": []}
        for q in ("misconceptions", "not_conclude"):
            self.assertEqual(category_level({"id": q, "label": q, "questions": [q], "critical": True}, cats)["coverage"], "adequate")


class IndependenceTests(unittest.TestCase):
    def cats(self, *recs):
        return {"verified": list(recs), "unverified": [], "conflicting": [], "vehicle_specific": [], "needs_human_review": []}

    def rec(self, cid, sid, dom, tier="C"):
        return {"claim_id": cid, "source_id": sid, "source_tier": tier, "source_domain": dom, "question_ids": ["not_conclude"]}

    def test_same_domain_sources_are_not_independent(self):
        cat = {"id": "not_conclude", "label": "n", "questions": ["not_conclude"], "critical": True}
        same = self.cats(self.rec("C1", "S4", "underhoodservice.com"), self.rec("C2", "S6", "underhoodservice.com"))
        self.assertEqual(category_level(cat, same)["coverage"], "weak")
        two = self.cats(self.rec("C1", "S4", "underhoodservice.com"), self.rec("C2", "S7", "aa1car.com"))
        self.assertEqual(category_level(cat, two)["coverage"], "adequate")  # thresholds unchanged: Tier C needs 2 domains
        strong = self.cats(self.rec("C1", "S4", "underhoodservice.com"), self.rec("C2", "S38", "wagnerbrake.com", "B"))
        self.assertEqual(category_level(cat, strong)["coverage"], "strong")


class ManualSourceTests(unittest.TestCase):
    def test_manual_url_sources_are_registered_with_deterministic_tier(self):
        from scripts.youtube_factory.phase5.policy import classify_tier
        from scripts.youtube_factory.phase5.run import register_manual_sources

        from scripts.youtube_factory.phase5.policy import load_policy

        legacy = json.loads((ROOT / "data" / "research_policies" / "default.json").read_text(encoding="utf-8"))
        self.assertEqual(classify_tier("https://www.wagnerbrake.com/technical/x.html", legacy)[0], "D")  # frozen legacy policy unchanged
        tmp = Path(tempfile.mkdtemp())
        try:
            pol = load_policy(ROOT, {"domain": "automotive", "idea": "Why does my car shake when braking?", "question": "q"}, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(classify_tier("https://www.wagnerbrake.com/technical/x.html", pol)[0], "B")
        src = type("S", (), {"id": "S38", "status": "ok", "url": "https://www.wagnerbrake.com/technical/x.html"})()
        failed = type("S", (), {"id": "S39", "status": "failed", "url": "https://x.com"})()
        meta = {}
        self.assertEqual(register_manual_sources(type("Pk", (), {"sources": [src, failed]})(), meta, pol), ["S38"])
        self.assertEqual((meta["S38"]["tier"], meta["S38"]["tasks"]), ("B", ["manual_url"]))

    def test_manual_source_verifier_tier_is_aligned_only_for_deterministic_ab(self):
        from scripts.youtube_factory.phase5.gaps import align_manual_tiers

        p = make_project({"S38": ("https://www.wagnerbrake.com/t.html", "Text."), "S39": ("https://unknown-blog.net/x", "Text.")})
        try:
            pack = p.evidence()
            for s in pack.sources:
                s.tier = 3
            C = type("C", (), {})
            c1, c2 = C(), C()
            c1.source_id, c1.notes = "S38", ["source tier 3 requires human review", "claim contains numbers"]
            c2.source_id, c2.notes = "S39", ["source tier 3 requires human review"]
            pack.claims = [c1, c2]
            meta = {"S38": {"tier": "B", "tier_deterministic": True, "phase": "manual"}, "S39": {"tier": "D", "tier_deterministic": False, "phase": "manual"}}
            vpol = {"tiers": {"1": [], "2": []}, "min_tier_for_auto_support": 2}
            self.assertEqual(align_manual_tiers(p, pack, meta, vpol), ["S38"])
            self.assertEqual(pack.source("S38").tier, 2)
            self.assertEqual(c1.notes, ["claim contains numbers"])  # only the stale tier note is dropped
            self.assertEqual(c2.notes, ["source tier 3 requires human review"])  # unlisted domain stays held
            self.assertIn("wagnerbrake.com", p.read("source_policy_layer.json")["added"]["2"])
        finally:
            shutil.rmtree(p.root, ignore_errors=True)

    def test_negation_detects_contractions(self):
        self.assertTrue(P.NEG_RE.search("it doesn’t guarantee"))
        self.assertTrue(P.NEG_RE.search("it doesn't guarantee"))
        self.assertFalse(P.NEG_RE.search("the knot holds"))


class HumanClaimQuestionTests(unittest.TestCase):
    def setUp(self):
        text = "Often when a customer has a problem with brake pedal pulsation, it is misdiagnosed as a warped rotor. Lateral runout is side-to-side movement."
        self.p = make_project({"S1": ("https://www.wagnerbrake.com/t.html", text)})
        self.tmp = self.p.root
        for d in ("profiles", "data"):
            shutil.copytree(ROOT / d, self.tmp / d)
        self.p.write("topic.json", {"domain": "automotive", "idea": "Why does my car shake when braking?", "question": "Why does my car shake when braking?"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def claim(self, questions):
        import argparse

        import factory
        from scripts.youtube_factory.phase3.config import Settings

        q = "Often when a customer has a problem with brake pedal pulsation, it is misdiagnosed as a warped rotor."
        args = argparse.Namespace(slug="x", source="S1", quote=q, text=q, question=questions)
        return factory.cmd_claim(Settings(root=self.tmp), args)

    def test_question_tag_makes_the_human_claim_usable_by_coverage(self):
        self.assertEqual(self.claim(["misconceptions"]), 0)
        ann = self.p.read("claim_annotations.json")
        (cid, rec), = ann["claims"].items()
        self.assertEqual((rec["question_ids"], rec["method"]), (["misconceptions"], "human"))
        pack = self.p.evidence()
        P.apply_cross_tags(pack, ann)
        self.assertEqual(ann["claims"][cid]["question_ids"], ["misconceptions", "not_conclude"])

    def test_unknown_question_is_refused_before_anything_is_written(self):
        from scripts.youtube_factory.phase3.project import ApprovalError

        with self.assertRaises(ApprovalError):
            self.claim(["not_a_question"])
        self.assertEqual(self.p.evidence().claims, [])
        self.assertFalse(self.p.path("claim_annotations.json").exists())

    def test_without_question_behaviour_is_unchanged(self):
        self.assertEqual(self.claim(None), 0)
        self.assertFalse(self.p.path("claim_annotations.json").exists())


class ExclusionResolutionTests(unittest.TestCase):
    def test_excluded_claim_is_held_and_guidance_is_recorded(self):
        from scripts.youtube_factory.phase5.conflicts import apply_exclusions, resolved_pair, script_guidance

        text = "A pulsating brake pedal usually means a warped rotor or an out-of-round drum. Runout will NOT cause pedal pulsation in most cases."
        p = make_project({"S7": ("https://www.aa1car.com/a", text), "S6": ("https://www.underhoodservice.com/b", text)})
        try:
            from scripts.youtube_factory.phase3.evidence import add_claim

            pack = p.evidence()
            vpol = load_vpolicy(ROOT)
            c12 = add_claim(pack, p.dir, text="A pulsating brake pedal usually means a warped rotor or an out-of-round drum.", source_id="S7",
                            quote="A pulsating brake pedal usually means a warped rotor or an out-of-round drum.", method="t", policy=vpol, topic="t")
            c134 = add_claim(pack, p.dir, text="Runout will NOT cause pedal pulsation in most cases.", source_id="S6",
                             quote="Runout will NOT cause pedal pulsation in most cases.", method="t", policy=vpol, topic="t")
            self.assertEqual((c12.status, c134.status), ("verified", "verified"))
            p.write("conflict_resolutions.json", {"resolutions": [{"a": c12.id, "b": c134.id, "status": "resolved_excluded", "exclude": [c12.id],
                                                                   "reason": "conflicting_framing", "reviewer": "human", "decided_at": "now",
                                                                   "script_guidance": "Do not state that pulsation usually means a warped rotor."}]})
            self.assertEqual(apply_exclusions(pack, p.dir), [c12.id])
            self.assertEqual([c.id for c in pack.verified_claims()], [c134.id])  # the writer only ever sees verified claims
            self.assertEqual(c12.text, "A pulsating brake pedal usually means a warped rotor or an out-of-round drum.")  # never edited
            self.assertTrue(resolved_pair(p.dir, c134.id, c12.id))
            self.assertEqual(script_guidance(p.dir), ["Do not state that pulsation usually means a warped rotor."])
        finally:
            shutil.rmtree(p.root, ignore_errors=True)

    def test_no_resolutions_means_no_guidance(self):
        from scripts.youtube_factory.phase5.conflicts import script_guidance

        self.assertEqual(script_guidance(ROOT / "projects" / "code_p0420"), [])
        self.assertEqual(script_guidance(ROOT / "projects" / "why_does_wi_fi_get_slower_at_night"), [])


if __name__ == "__main__":
    unittest.main()
