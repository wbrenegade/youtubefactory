"""2026-11-15: scripts stop restating the same point in new words, and visuals use real footage of the broader subject before AI.

- multipass.repetition_findings flags a sentence that only re-cites claims an earlier section used, or shares most of its content
  words with an earlier sentence; generic profiles run one extra rewrite pass on those (automotive prompts stay frozen).
- The visual director names a broader real-footage subject ("sports car" for "sports car launch"); stock footage of it scores
  relevance 0.5 instead of being rejected, so it wins over an AI image. It is the second search query (only 2 run per scene).
- A rate-limited stock provider sits out a few scenes and is tried again instead of being dropped for the whole video.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def sent(text: str, *claims: str) -> dict[str, Any]:
    return {"text": text, "claim_ids": list(claims)}


def script(*sections: tuple[str, list[dict[str, Any]]]) -> dict[str, Any]:
    return {"sections": [{"id": sid, "sentences": ss} for sid, ss in sections]}


class RepetitionTests(unittest.TestCase):
    def test_reworded_definition_in_a_later_section_is_flagged(self):
        from scripts.youtube_factory.phase3.multipass import REPETITION_CATEGORY, repetition_findings

        s = script(("s1", [sent("Quickest refers to acceleration from a standstill to sixty miles per hour.", "C1")]),
                   ("s2", [sent("The word quickest describes acceleration from standstill to sixty miles per hour.")]),
                   ("s3", [sent("Tires matter more than horsepower at launch.", "C2")]))
        out = repetition_findings(s, {"s1": "hook", "s2": "body", "s3": "body"})
        self.assertEqual([f["sentence"] for f in out], ["The word quickest describes acceleration from standstill to sixty miles per hour."])
        self.assertEqual(out[0]["category_name"], REPETITION_CATEGORY)
        self.assertIn("section s1", out[0]["explanation"])
        self.assertIn("Quickest refers", out[0]["explanation"])

    def test_recited_claim_is_flagged_but_new_claims_are_kept(self):
        from scripts.youtube_factory.phase3.multipass import repetition_findings

        s = script(("s1", [sent("The Plaid ran 2.1 seconds.", "C1")]),
                   ("s2", [sent("That 2.1 second run still stands.", "C1"), sent("It also weighs 4,800 pounds.", "C1", "C3")]))
        out = repetition_findings(s, {"s1": "body", "s2": "body"})
        self.assertEqual([f["sentence"] for f in out], ["That 2.1 second run still stands."])
        self.assertEqual(out[0]["claim_ids"], ["C1"])

    def test_same_section_and_short_ending_recap_are_allowed(self):
        from scripts.youtube_factory.phase3.multipass import repetition_findings

        a, b, c = ("Hybrids add electric torque at launch.", "C1"), ("Gasoline cars rely on traction control.", "C2"), ("Weather changes times.", "C3")
        s = script(("s1", [sent(*a), sent("Hybrids add electric torque right at launch.", "C1")]),
                   ("s2", [sent(*b), sent(*c)]),
                   ("end", [sent("Hybrids add electric torque at launch.", "C1"), sent("Gasoline cars rely on traction control.", "C2"),
                            sent("Weather changes times.", "C3")]))
        out = repetition_findings(s, {"s1": "body", "s2": "body", "end": "ending"})
        self.assertEqual([f["sentence"] for f in out], ["Weather changes times."])   # only the third recap sentence

    def test_writer_contexts(self):
        from scripts.youtube_factory.phase3.multipass import AUTOMOTIVE, STORY_RULES, context_for_profile

        self.assertFalse(AUTOMOTIVE.dedupe)   # frozen automotive prompts and passes
        self.assertIn("Say each fact, definition and number ONCE", STORY_RULES)
        from scripts.youtube_factory.core.profiles import load_profile

        self.assertTrue(context_for_profile(load_profile(ROOT, "science")).dedupe)
        self.assertFalse(context_for_profile(load_profile(ROOT, "automotive")).dedupe)


class DedupePassTests(unittest.TestCase):
    PLAN = {"sections": [{"id": "s1", "kind": "hook", "title": "a"}, {"id": "s2", "kind": "body", "title": "b"}]}
    REVIEWED = script(("s1", [sent("Quickest refers to acceleration from a standstill to sixty.", "C1")]),
                      ("s2", [sent("Quickest describes acceleration from a standstill to sixty.", "C1")]))
    FIXED = script(("s1", [sent("Quickest refers to acceleration from a standstill to sixty.", "C1")]),
                   ("s2", [sent("Launch traction decides most of the gap.", "C2")]))

    def run_mp(self, revise_results):
        from scripts.youtube_factory.phase3 import multipass as M

        ctx = SimpleNamespace(dedupe=True)
        pack = SimpleNamespace(verified_claims=lambda: list(range(5)))
        calls = []

        def revise(llm, topic, pack, plan, draft, review, targets, ctx):
            calls.append(review["findings"])
            r = revise_results[len(calls) - 1]
            if isinstance(r, Exception):
                raise r
            return json.loads(json.dumps(r))

        with mock.patch.object(M, "pass1_plan", return_value=json.loads(json.dumps(self.PLAN))), \
                mock.patch.object(M, "pass2_write", return_value=json.loads(json.dumps(self.REVIEWED))), \
                mock.patch.object(M, "pass3_review", return_value={"findings": []}), \
                mock.patch.object(M, "pass4_revise", side_effect=revise):
            return M.run_multipass(None, "t", pack, {}, progress=lambda m: None, ctx=ctx), calls

    def test_rewrite_is_kept_when_it_removes_repeats(self):
        out, calls = self.run_mp([self.FIXED])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(out["dedupe"]["findings"]), 1)
        self.assertEqual(out["revised"]["sections"][1]["sentences"][0]["text"], "Launch traction decides most of the gap.")
        self.assertEqual(out["dedupe"]["remaining"], [])

    def test_failed_or_useless_rewrite_keeps_the_reviewed_script(self):
        for result in (RuntimeError("model refused"), self.REVIEWED):
            out, _ = self.run_mp([result])
            self.assertEqual(out["revised"]["sections"][1]["sentences"][0]["text"], "Quickest describes acceleration from a standstill to sixty.")
            self.assertTrue(out["dedupe"].get("error") or out["dedupe"].get("kept_previous"))


class BroadFootageTests(unittest.TestCase):
    def cand(self, title, tags):
        from scripts.youtube_factory.visuals.models import Candidate

        return Candidate(provider="pixabay", provider_asset_id=title, media_type="video", title=title, tags=tags)

    def scene(self, **kw):
        return {"subjects": ["sports car launch"], "subject_aliases": {"sports car launch": ["sports car launch"]}, "_top_tags": 4, **kw}

    def test_broad_subject_scores_below_exact_and_above_nothing(self):
        from scripts.youtube_factory.visuals.selector import BROAD_RELEVANCE, relevance

        broad = self.scene(broad_subjects=["sports car"])
        exact = self.cand("sports car launch", ["sports car", "launch"])
        wide = self.cand("red sports car on a road", ["sports car", "road"])
        other = self.cand("mountain lake", ["lake", "mountain"])
        self.assertGreater(relevance(exact, broad), BROAD_RELEVANCE)
        self.assertEqual(relevance(wide, broad), BROAD_RELEVANCE)
        self.assertEqual(relevance(other, broad), 0.0)
        self.assertEqual(relevance(wide, self.scene()), 0.0)   # no broad subject (automotive repair, named scenes): unchanged

    def test_lone_generic_broad_word_matches_nothing(self):
        from scripts.youtube_factory.visuals.selector import relevance

        self.assertEqual(relevance(self.cand("blue car parked", ["car", "vehicle"]), self.scene(broad_subjects=["car"])), 0.0)

    def test_director_stores_broad_subject_as_second_query(self):
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.visuals.director import direct

        class LLM:
            def generate_json(self, system, prompt, *, purpose, max_tokens, validator):
                assert '"broad"' in prompt
                ans = {"scenes": [{"scene_id": "scene_001", "subject": "sports car launch", "queries": ["supercar launch", "drag race start"],
                                   "broad": "Sports Car", "image_idea": "A sports car launching."}]}
                assert not validator(ans)
                return ans

        plan = {"scenes": [{"scene_id": "scene_001", "narration": "The quickest cars launch hard.", "allow_text_only": False, "purpose": "process",
                            "subject_source": "narration word pairs (no profile vocabulary match)", "must_not_show": [], "evidence_sensitive": False,
                            "search_queries": ["quickest cars"]}]}
        tmp = Path(__import__("tempfile").mkdtemp())
        try:
            project = Project(tmp, "p")
            project.dir.mkdir(parents=True)
            project.write("topic.json", {"question": "What is the quickest car?"})
            direct(SimpleNamespace(root=tmp), project, plan, client=LLM())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        s = plan["scenes"][0]
        self.assertEqual(s["broad_subjects"], ["sports car"])
        self.assertEqual(s["search_queries"][:2], ["supercar launch", "sports car"])


class RateLimitRecoveryTests(unittest.TestCase):
    def setUp(self):
        import test_phase102 as T

        self.T = T
        self.env = mock.patch.dict(os.environ, {"PIXABAY_API_KEY": T.KEY})
        self.env.start()
        self.root = T.make_root()
        vp = self.root / "data" / "visual_policy.json"
        pol = json.loads(vp.read_text(encoding="utf-8"))
        pol["providers"]["pixabay"]["rate_limit"].update(requests=100000, cooldown_seconds_on_429=0)
        pol["providers"]["pixabay"]["download_interval_seconds"] = 0
        vp.write_text(json.dumps(pol), encoding="utf-8")
        self.s, self.p = T.Settings(root=self.root), T.Project(self.root, "x")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_one_rate_limit_rests_the_provider_instead_of_dropping_it(self):
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        class FailOnce(self.T.FakePixabay):
            failed = False

            def __call__(self, url, *a, **kw):
                if "cdn.pixabay.example" not in url and not FailOnce.failed:
                    FailOnce.failed = True
                    raise self_T.FetchError(f"request failed after 1 attempts: {url}: HTTP Error 429: Too Many Requests")
                return super().__call__(url, *a, **kw)

        self_T = self.T
        write_plan(self.root, self.p)
        net = FailOnce()
        r = gather(self.s, self.p, transport=net, progress=lambda m: None, pixabay=True, local=False)
        errs = r["selection"]["errors"]
        self.assertTrue(any("resting it for" in e for e in errs), errs)
        self.assertFalse(any("skipped for the rest of this run" in e for e in errs), errs)
        self.assertTrue(net.calls)   # searched again on later scenes
        n_scenes = len(r["selection"]["scenes"])
        if n_scenes > 3:   # scenes after the rest period still get real media
            self.assertTrue(any(s["selected"] for s in r["selection"]["scenes"][3:]))


if __name__ == "__main__":
    unittest.main()


class CarResearchHoldTests(unittest.TestCase):
    """2026-11-15: the 0-60 video found "911 Turbo S Lightweight ... 2.24 seconds" but held it, so it said no winner could be named."""

    def test_two_different_named_models_are_not_a_conflict(self):
        from scripts.youtube_factory.phase5.conflicts import classify_pair

        v = classify_pair("The 2021 Porsche 911 Turbo S Lightweight accelerates 0-60 mph in 2.24 seconds.",
                          "The Porsche Taycan Turbo S could accelerate to 60 mph in 2.4 seconds.", {"vehicle_rules": False})
        self.assertEqual(v["verdict"], "compatible", v)
        v = classify_pair("The Porsche Turbo S Lightweight runs 0-60 mph in 2.24 seconds.",
                          "The Porsche Turbo S runs 0-60 mph in 2.6 seconds.", {"vehicle_rules": False})
        self.assertNotEqual(v["verdict"], "compatible", v)   # one name inside the other may be the same car: still checked

    def pack(self):
        from scripts.youtube_factory.phase3.evidence import Claim, EvidencePack

        p = EvidencePack()
        p.claims = [Claim("C1", "MotorTrend's 0-60 figures include 1 foot of rollout.", "S1", "q", True, "needs_review", "m", "t",
                          ["product/brand-specific claim; confirm it is relevant to diagnosis and not promotional"]),
                    Claim("C2", "The Corvette ZR1X ran 2.0 s.", "S1", "q", True, "needs_review", "m", "t",
                          ["product/brand-specific claim; confirm it is relevant to diagnosis and not promotional",
                           "claim contains numbers that do not appear in the supporting quote"])]
        return p

    def test_product_profiles_lift_only_the_product_hold(self):
        from scripts.youtube_factory.phase5.pack import allow_product_claims

        p = self.pack()
        self.assertEqual(allow_product_claims(p, {"specific_context": {"vehicle_rules": False, "product_claims_ok": True}}), 2)
        self.assertEqual([c.status for c in p.claims], ["verified", "needs_review"])   # the unquoted number still holds C2
        q = self.pack()
        self.assertEqual(allow_product_claims(q, {"specific_context": {"vehicle_rules": False}}), 0)
        self.assertEqual(allow_product_claims(q, {"specific_context": None}), 0)   # automotive repair: unchanged
        self.assertEqual([c.status for c in q.claims], ["needs_review", "needs_review"])

    def test_only_the_cars_profile_opts_in(self):
        from scripts.youtube_factory.core.profiles import list_profiles, load_profile

        on = [p for p in list_profiles(ROOT) if (load_profile(ROOT, p).get("specific_context") or {}).get("product_claims_ok")]
        self.assertEqual(on, ["cars"])


class WikimediaContactTests(unittest.TestCase):
    def test_contact_is_the_public_https_site_unless_the_owner_sets_one(self):
        from scripts.youtube_factory.visuals.providers import wikimedia_contact

        with mock.patch.dict(os.environ, {"YTF_HTTP_CONTACT": "", "PUBLIC_BASE_URL": "https://facefree.studio/"}):
            self.assertEqual(wikimedia_contact(), "https://facefree.studio")
        with mock.patch.dict(os.environ, {"YTF_HTTP_CONTACT": "", "PUBLIC_BASE_URL": "http://127.0.0.1:18080"}):
            self.assertEqual(wikimedia_contact(), "")
        with mock.patch.dict(os.environ, {"YTF_HTTP_CONTACT": "ops@example.org", "PUBLIC_BASE_URL": "https://facefree.studio"}):
            self.assertEqual(wikimedia_contact(), "ops@example.org")


class FastestCarFailureTests(unittest.TestCase):
    """2026-11-15 production failure: 'What's the fastest production car?' saved under the General education default, two
    hedging sentences flagged as unbacked safety statements, and the repair's JSON fix-up refused by the $0.40 cap -> crash."""

    def test_car_topics_on_the_default_profile_use_the_car_profiles(self):
        from scripts.youtube_factory.core.classify import refine_domain

        for t in ("What’s the fastest production car?", "Which EV has the most horsepower?", "Bugatti Chiron vs Koenigsegg Jesko",
                  "What is the quickest 0-60 sedan?"):
            self.assertEqual(refine_domain("general_education", t), "cars", t)
        self.assertEqual(refine_domain("general_education", "Why won't my car start in the cold?"), "automotive")
        for t in ("How does a search engine work?", "Why is the sky blue?", "How do batteries store energy?", "Why do cats purr?"):
            self.assertEqual(refine_domain("general_education", t), "general_education", t)
        self.assertEqual(refine_domain("science", "What is the fastest car?"), "science")   # an explicit choice is kept

    def test_generic_safety_cue_ignores_ordinary_negation(self):
        from scripts.youtube_factory.phase3.checks import GENERIC_SAFETY_CUE, SAFETY_CUE

        hedges = ("These results do not establish one definitive current holder of the record.",
                  "The fastest number is only half the answer; the protocol decides what crown it can never claim.",
                  "The fastest number is only half the answer; the protocol decides what crown it can wear proudly.")
        for h in hedges:
            self.assertTrue(SAFETY_CUE.search(h))          # the strict (automotive/home repair) cue is unchanged
            self.assertFalse(GENERIC_SAFETY_CUE.search(h), h)
        for s in ("Never look directly at the sun.", "Do not mix bleach and ammonia.", "Wear gloves when handling it.", "Always wear safety glasses.", "Wear a bike helmet.",
                  "That is a fire hazard.", "Safety comes first."):
            self.assertTrue(GENERIC_SAFETY_CUE.search(s), s)

    def test_a_refused_repair_stops_cleanly_instead_of_crashing(self):
        from scripts.youtube_factory.phase3 import workflow as W
        from scripts.youtube_factory.phase3.llm import BudgetExceeded

        written: dict[str, Any] = {}
        data = {"multipass/plan.json": {"sections": [{"id": "s1"}]}, "multipass/revised.json": {"sections": [{"id": "s1", "sentences": []}]},
                "topic.json": {"question": "What's the fastest production car?"}, "script.json": {"targets": {"min": 1, "max": 2, "wpm": 150}}}
        project = SimpleNamespace(read=lambda k, d=None: data.get(k, d), flags=lambda: [], evidence=lambda: None, dir=Path(ROOT),
                                  write=lambda k, v: written.__setitem__(k, v), logger=lambda: mock.Mock())
        with mock.patch.object(W, "blocking_findings", return_value=[{"id": "A1", "sentence": "x"}]), \
                mock.patch("scripts.youtube_factory.phase3.writer_modes.writer_setup", return_value={"ctx": None, "mode": "generic_profile"}), \
                mock.patch.object(W, "LLMClient", return_value=SimpleNamespace(label="fake")), \
                mock.patch("scripts.youtube_factory.phase3.multipass.pass4_revise", side_effect=BudgetExceeded("Paid call refused before sending")):
            out = W.repair_blocking_flags(SimpleNamespace(root=ROOT), project, allow_paid=True, run_cap=0.75, progress=lambda *_: None)
        self.assertEqual(out["findings"], 0)
        self.assertIn("BudgetExceeded", out["reason"])
        self.assertIn("multipass/repair_cost.json", written)
        self.assertNotIn("multipass/revised.json", written)   # the saved draft is left as it was

    def test_repair_cap_fits_a_revision_and_its_fix_up(self):
        from saas.jobs import SAAS_SCRIPT_REPAIR_BUDGET

        self.assertGreaterEqual(SAAS_SCRIPT_REPAIR_BUDGET, 0.1184 + 0.359 + 0.1)

class MislabelledSentenceTests(unittest.TestCase):
    """Job 7e130d2c: the paid fix-up rewrite was thrown away because one sentence citing claims was labelled nontechnical."""

    def _script(self) -> dict[str, Any]:
        return {"sections": [{"id": "s1", "sentences": [
            {"text": "The Nevera R reached sixty in under two seconds.", "type": "nontechnical", "claim_ids": ["C1"], "procedure": "none"},
            {"text": "That is quick.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]}]}

    def test_generic_writer_promotes_a_cited_nontechnical_sentence(self):
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase3.multipass import context_for_profile, validate_script

        ctx = context_for_profile(load_profile(ROOT, "cars"))
        s = self._script()
        errors = validate_script(s, {"sections": [{"id": "s1"}]}, {"C1"}, None, check_length=False, ctx=ctx)
        self.assertFalse([e for e in errors if "nontechnical" in e], errors)
        self.assertEqual([x["type"] for x in s["sections"][0]["sentences"]], ["technical", "nontechnical"])

    def test_unverified_ids_are_still_rejected_and_automotive_is_unchanged(self):
        from scripts.youtube_factory.core.profiles import load_profile
        from scripts.youtube_factory.phase3.multipass import AUTOMOTIVE, context_for_profile, validate_script

        s = self._script()
        errors = validate_script(s, {"sections": [{"id": "s1"}]}, set(), None, check_length=False, ctx=context_for_profile(load_profile(ROOT, "cars")))
        self.assertTrue(any("non-verified" in e for e in errors), errors)
        s = self._script()
        errors = validate_script(s, {"sections": [{"id": "s1"}]}, {"C1"}, None, check_length=False, ctx=AUTOMOTIVE)
        self.assertTrue(any("nontechnical but cites claims" in e for e in errors), errors)


class DropFlaggedSentenceTests(unittest.TestCase):
    """Last resort after a failed repair: the flagged sentences are cut (no model) unless that would gut the script."""

    def _run(self, n_sentences: int, flagged: list[int], domain: str | None = "cars", min_words: int = 10):
        from scripts.youtube_factory.phase3 import workflow as W

        sents = [{"text": f"Sentence number {i} says one clear thing about fast cars.", "type": "nontechnical", "claim_ids": []} for i in range(n_sentences)]
        data = {"multipass/plan.json": {"sections": [{"id": "s1"}]}, "multipass/revised.json": {"sections": [{"id": "s1", "sentences": sents}]},
                "topic.json": {"question": "Fastest car?", **({"domain": domain} if domain else {})},
                "script.json": {"targets": {"min": min_words, "max": 900, "wpm": 150}, "generated_by": "gpt"}}
        written: dict[str, Any] = {}
        project = SimpleNamespace(read=lambda k, d=None: data.get(k, d), flags=lambda: [], evidence=lambda: None,
                                  write=lambda k, v: written.__setitem__(k, v), logger=lambda: mock.Mock())
        findings = [{"id": f"A{i}", "sentence": sents[i]["text"]} for i in flagged]
        with mock.patch.object(W, "blocking_findings", return_value=findings), mock.patch.object(W, "_save_multipass_script") as save, \
                mock.patch("scripts.youtube_factory.core.profiles.load_profile", return_value={"id": "cars"}):
            out = W.drop_blocking_sentences(SimpleNamespace(root=ROOT), project, progress=lambda *_: None)
        return out, written, save

    def test_flagged_sentence_is_removed_and_the_script_rebuilt(self):
        out, written, save = self._run(8, [3])
        self.assertEqual(out["dropped"], 1)
        kept = [s["text"] for s in written["multipass/revised.json"]["sections"][0]["sentences"]]
        self.assertEqual(len(kept), 7)
        self.assertNotIn("Sentence number 3 says one clear thing about fast cars.", kept)
        save.assert_called_once()
        self.assertEqual(save.call_args.kwargs["budget"].spent_usd, 0)   # no model, no spend

    def test_a_large_cut_or_too_few_words_or_automotive_stops_instead(self):
        self.assertEqual(self._run(8, [0, 1, 2])[0]["dropped"], 0)                 # 3 of 8 > a quarter
        self.assertEqual(self._run(8, [0], min_words=200)[0]["dropped"], 0)        # 70 words < 60% of 200
        self.assertEqual(self._run(8, [0], domain=None)[0]["dropped"], 0)          # legacy automotive projects keep the human gate
        out, written, save = self._run(8, [1, 2], min_words=200)
        self.assertFalse(written)
        save.assert_not_called()


class NamedModelFootageTests(unittest.TestCase):
    """2026-11-15: an S550 Mustang video showed a different red sports car (a broad "sports car" match)."""

    def cand(self, title, tags):
        from scripts.youtube_factory.visuals.models import Candidate

        return Candidate(provider="pixabay", provider_asset_id=title, media_type="image", title=title, tags=tags)

    def test_stock_media_must_name_the_model_the_video_is_about(self):
        from scripts.youtube_factory.visuals.selector import BROAD_RELEVANCE, relevance

        scene = {"subjects": ["mustang rear suspension"], "subject_aliases": {"mustang rear suspension": ["mustang rear suspension"]},
                 "broad_subjects": ["sports car"], "named_subject": "ford mustang", "_top_tags": 4}
        self.assertEqual(relevance(self.cand("red classic sports car", ["sports car", "classic", "red"]), scene), 0.0)
        self.assertEqual(relevance(self.cand("ford mustang gt", ["ford", "mustang", "sports car"]), scene), BROAD_RELEVANCE)
        self.assertEqual(relevance(self.cand("red classic sports car", ["sports car"]), {**scene, "named_subject": ""}), BROAD_RELEVANCE)

    def _direct(self, question: str, named: str, broad: str, domain: str = "cars") -> dict[str, Any]:
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.visuals.director import direct

        class LLM:
            def generate_json(self, system, prompt, *, purpose, max_tokens, validator):
                assert '"named_subject"' in prompt
                return {"named_subject": named, "scenes": [{"scene_id": "scene_001", "subject": "independent rear suspension",
                                                            "queries": ["rear suspension"], "broad": broad, "image_idea": "A car's rear suspension."}]}

        plan = {"scenes": [{"scene_id": "scene_001", "narration": "It moved to an independent rear suspension.", "allow_text_only": False,
                            "purpose": "process", "subject_source": "narration word pairs (no profile vocabulary match)", "must_not_show": [],
                            "evidence_sensitive": False, "search_queries": ["rear suspension"]},
                           {"scene_id": "scene_002", "narration": "Intro.", "subject_source": "profile vocabulary", "subjects": ["engine"]}]}
        tmp = Path(__import__("tempfile").mkdtemp())
        try:
            project = Project(tmp, "p")
            project.dir.mkdir(parents=True)
            project.write("topic.json", {"question": question, "domain": domain})
            with mock.patch("scripts.youtube_factory.visuals.director.needs_direction", side_effect=lambda s, t="": s["scene_id"] == "scene_001"):
                direct(SimpleNamespace(root=ROOT), project, plan, client=LLM())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return plan

    def test_director_ties_every_scene_to_the_named_model_in_car_videos(self):
        plan = self._direct("Why did the S550 Mustang switch to independent rear suspension?", "S550 Mustang", "sports car")
        self.assertEqual([s.get("named_subject") for s in plan["scenes"]], ["mustang", "mustang"])
        self.assertEqual(plan["scenes"][0]["broad_subjects"], ["mustang"])   # not "sports car"

    def test_guessed_names_and_other_profiles_are_ignored(self):
        plan = self._direct("What is the quickest car?", "rimac nevera", "sports car")   # not named in the topic
        self.assertNotIn("named_subject", plan["scenes"][0])
        self.assertEqual(plan["scenes"][0]["broad_subjects"], ["sports car"])
        plan = self._direct("Why did the S550 Mustang switch?", "mustang", "sports car", domain="technology")   # profile does not opt in
        self.assertNotIn("named_subject", plan["scenes"][0])
