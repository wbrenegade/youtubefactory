"""Phase 7 tests: domain profiles, classification + fallback, idea intake/queue/duplicates, state machine + resume,
budgets, themes, generic coverage, specific-context handling, generic writer context, auto-cards, publish gating,
and automotive regression against the frozen pre-Phase-7 baseline. No network, no paid calls, no rendering."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.core import budget as B  # noqa: E402
from scripts.youtube_factory.core import state as S  # noqa: E402
from scripts.youtube_factory.core.classify import classify  # noqa: E402
from scripts.youtube_factory.core.ideas import IdeaQueue, new_idea, next_idea  # noqa: E402
from scripts.youtube_factory.core.pipeline import publish, resume, run_pipeline  # noqa: E402
from scripts.youtube_factory.core.profiles import FALLBACK, list_profiles, load_profile, validate_profile  # noqa: E402
from scripts.youtube_factory.core.themes import apply_theme, list_themes, load_theme, select_theme  # noqa: E402
from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp())
    for d in ("profiles", "themes"):
        shutil.copytree(ROOT / d, tmp / d)
    (tmp / "data").mkdir()
    shutil.copytree(ROOT / "data" / "research_policies", tmp / "data" / "research_policies")
    for f in ("source_policy.json", "model_prices.json", "safety_rules.json"):
        shutil.copy(ROOT / "data" / f, tmp / "data" / f)
    (tmp / "projects").mkdir()
    return tmp


class ProfileTests(unittest.TestCase):
    def test_all_profiles_load_and_validate(self):
        ids = list_profiles(ROOT)
        for required in ("automotive", "technology", "science", "history", "home_repair", "personal_finance", "general_education"):
            self.assertIn(required, ids)
        for pid in ids:
            p = load_profile(ROOT, pid)
            self.assertEqual(validate_profile(p), [], pid)
            self.assertIn(p["default_theme"], list_themes(ROOT))

    def test_automotive_profile_keeps_original_policy(self):
        from scripts.youtube_factory.core.profiles import research_policy
        auto = research_policy(ROOT, load_profile(ROOT, "automotive"))
        self.assertEqual(auto, json.loads((ROOT / "data" / "research_policies" / "default.json").read_text(encoding="utf-8")))
        tech = research_policy(ROOT, load_profile(ROOT, "technology"))
        self.assertIn("ietf.org", tech["tiers"]["A"]["domains"])
        self.assertNotIn("ford.com", tech["tiers"]["A"]["domains"])  # automotive OEMs are not technology Tier A


class ClassificationTests(unittest.TestCase):
    def test_domains(self):
        cases = {"Why does Wi-Fi slow down at night?": "technology", "What actually happens when ABS activates": "automotive",
                 "Why does my car battery keep dying?": "automotive", "Why did the Roman Empire fall?": "history",
                 "How does a credit score actually work?": "personal_finance", "Why does my toilet keep running?": "home_repair",
                 "Why is the sky blue?": "science", "How do noise-cancelling headphones work?": "technology"}
        for idea, dom in cases.items():
            c = classify(ROOT, idea)
            self.assertEqual(c.domain, dom, (idea, c.reason))
            self.assertGreater(c.confidence, 0.5)

    def test_fallback_is_not_forced(self):
        c = classify(ROOT, "Why do people enjoy sad songs?")
        self.assertEqual(c.domain, FALLBACK)
        self.assertTrue(c.reason.startswith("fallback"))


class IdeaTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_idea_project_creation(self):
        p = new_idea(self.root, "Why does Wi-Fi slow down at night?")
        self.assertEqual(p.slug, "why_does_wi_fi_slow_down_at_night")
        topic, plan = p.read("topic.json"), p.read("research_plan.json")
        self.assertEqual((topic["domain"], topic["theme"]), ("technology", "dark_tech"))
        ids = [q["id"] for q in plan["questions"]]
        for generic in ("what_is_it", "why_it_happens", "misconceptions", "evidence", "exceptions", "varies_by_context", "official_guidance", "not_conclude"):
            self.assertIn(generic, ids)
        self.assertIn("version_specific", ids)  # technology adds its own
        nc = next(c for c in plan["coverage_categories"] if c["id"] == "not_conclude")
        self.assertFalse(nc["critical"])   # trivia/explainer profiles: an unsourced "what not to conclude" is left out, not a blocker
        self.assertEqual(S.current(p), "classified")
        self.assertFalse(p.path("evidence.json").exists())  # stopped before paid research

    def test_duplicate_idea_detection(self):
        new_idea(self.root, "Why does Wi-Fi slow down at night?")
        with self.assertRaises(ApprovalError):
            new_idea(self.root, "Why does WiFi slow down at night")
        q = IdeaQueue(self.root)
        with self.assertRaises(ApprovalError):
            q.add("why does wi-fi slow down at night?")
        q.add("Why does wi-fi slow down at night (mesh networks)?", allow_duplicate="different angle: mesh")

    def test_idea_queue(self):
        q = IdeaQueue(self.root)
        q.add("Why planes leave white trails")
        q.add("What actually happens when ABS activates")
        q.save()
        rec, project = next_idea(self.root)  # its own queue entry is not treated as a duplicate
        self.assertEqual(rec["status"], "project_created")
        self.assertEqual(project.read("topic.json")["domain"], "science")
        self.assertEqual(IdeaQueue(self.root).next_pending()["idea"], "What actually happens when ABS activates")


class StateAndBudgetTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.p = new_idea(self.root, "Why is the sky blue?")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_state_transitions(self):
        S.advance(self.p, "researching")
        with self.assertRaises(S.StateError):
            S.advance(self.p, "scripted")  # no skipping
        with self.assertRaises(S.StateError):
            S.advance(self.p, "classified")  # no going backwards
        S.fail(self.p, "research", "network down")
        self.assertEqual(S.current(self.p), "failed")
        self.assertEqual(S.resume_point(self.p), "researching")

    def test_budget_enforcement(self):
        B.set_budget(self.p, 1.50)
        self.assertAlmostEqual(B.stage_cap(self.p, "research"), 0.60)
        B.record(self.p, "research", 0.598)
        with self.assertRaises(B.ProjectBudgetExceeded):
            B.require(self.p, "research")
        self.assertAlmostEqual(B.stage_cap(self.p, "script"), 0.90)
        B.record(self.p, "script", 0.90)
        self.assertEqual(B.stage_cap(self.p, "script"), 0.0)
        with self.assertRaises(ValueError):
            B.set_budget(self.p, 1.0, research=0.8, script=0.5)


class FakeStages:
    """Duck-typed stand-in for pipeline.Stages (a plain class: no real research/script/render code can run)."""

    def __init__(self, ready_after: int = 1, fail_research: bool = False):
        self.calls, self.ready_after, self.fail_research = [], ready_after, fail_research

    def research(self, settings, project, cap, progress):  # noqa: D401
        self.calls.append(("research", round(cap, 4)))
        if self.fail_research:
            raise RuntimeError("search API down")
        project.write("coverage_matrix.json", {"ready": len([c for c in self.calls if c[0] == "research"]) >= self.ready_after, "blockers": ["A is WEAK"]})
        return 0.05

    def coverage_ready(self, project):
        m = project.read("coverage_matrix.json", {}) or {}
        return bool(m.get("ready")), m.get("blockers", [])

    def script(self, settings, project, cap, progress):
        self.calls.append(("script", round(cap, 4)))
        project.write("script.json", {"sections": []})
        return 0.30

    def checks(self, settings, project, progress):
        self.calls.append(("checks",))
        return {"blocking": 0}

    def render(self, settings, project, progress):
        raise AssertionError("render must not run before approval")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.s = Settings(root=self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_stops_before_paid_work_without_allow_paid(self):
        p = new_idea(self.root, "Why is the sky blue?")
        st = FakeStages()
        r = run_pipeline(self.s, p, allow_paid=False, stages=st)
        self.assertEqual(r.state, "classified")
        self.assertIn("--allow-paid", r.stopped)
        self.assertEqual(st.calls, [])

    def test_full_paid_run_stops_at_approval_gate(self):
        p = new_idea(self.root, "Why is the sky blue?")
        B.set_budget(p, 1.50)
        st = FakeStages()
        r = run_pipeline(self.s, p, allow_paid=True, stages=st)
        self.assertEqual(r.state, "review")
        self.assertIn("HUMAN GATE", r.stopped)
        self.assertEqual([c[0] for c in st.calls], ["research", "script", "checks"])
        self.assertEqual(B.load(p)["spent"], {"research": 0.05, "script": 0.30})

    def test_resume_after_failure_retries_failed_stage(self):
        p = new_idea(self.root, "Why is the sky blue?")
        B.set_budget(p, 1.0)
        r = run_pipeline(self.s, p, allow_paid=True, stages=FakeStages(fail_research=True))
        self.assertEqual(r.state, "failed")
        self.assertEqual(p.read("status.json")["pipeline"]["failed"]["stage"], "research")
        st = FakeStages()
        r2 = resume(self.s, p.slug, allow_paid=True, stages=st)
        self.assertEqual(st.calls[0][0], "research")  # resumed at the failed stage, not from scratch
        self.assertEqual(r2.state, "review")

    def test_coverage_gate_blocks_script(self):
        p = new_idea(self.root, "Why is the sky blue?")
        B.set_budget(p, 1.0)
        st = FakeStages(ready_after=99)
        r = run_pipeline(self.s, p, allow_paid=True, stages=st)
        self.assertEqual(r.state, "researching")
        self.assertIn("coverage gate", r.stopped)
        self.assertNotIn("script", [c[0] for c in st.calls])

    def test_budget_exhaustion_stops(self):
        p = new_idea(self.root, "Why is the sky blue?")
        B.set_budget(p, 0.004)
        r = run_pipeline(self.s, p, allow_paid=True, stages=FakeStages())
        self.assertIn("budget", r.stopped)

    def test_legacy_project_is_read_only(self):
        legacy = self.root / "projects" / "old_project"
        legacy.mkdir()
        (legacy / "topic.json").write_text(json.dumps({"question": "q"}), encoding="utf-8")
        status = {"stages": {"created": {}, "script": {}, "checked": {}}}
        (legacy / "status.json").write_text(json.dumps(status), encoding="utf-8")
        before = (legacy / "status.json").read_text(encoding="utf-8")
        r = resume(self.s, "old_project", allow_paid=True, stages=FakeStages())
        self.assertEqual(r.state, "review")
        self.assertEqual((legacy / "status.json").read_text(encoding="utf-8"), before)

    def _credentials(self, channel="UCx", title="Chan"):
        (self.root / "secrets").mkdir(exist_ok=True)
        for f in ("client.json", "token.json"):
            (self.root / "secrets" / f).write_text("{}", encoding="utf-8")  # dummy files: only their presence is checked
        (self.root / "data" / "publishing").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "publishing" / "credentials_profiles.json").write_text(json.dumps({"profiles": {"default": {
            "client_secrets": "secrets/client.json", "token": "secrets/token.json", "authenticated_channel_id": channel, "authenticated_channel_title": title}}}), encoding="utf-8")
        prof = json.loads((self.root / "profiles" / "automotive.json").read_text(encoding="utf-8"))
        prof["publishing"].update({"youtube_channel_id": channel, "youtube_channel_title": title})
        (self.root / "profiles" / "automotive.json").write_text(json.dumps(prof), encoding="utf-8")
        (self.root / "youtube_publish.json").write_text(json.dumps({"expected_channel_id": channel, "expected_channel_title": title}), encoding="utf-8")

    def test_publish_gating_and_dry_run(self):
        # Phase 8.1: publishing follows the project's profile; an automotive project uses the automotive channel/credentials.
        p = new_idea(self.root, "Why does my car battery keep dying overnight?", domain="automotive")
        self._credentials()
        with self.assertRaises(ApprovalError):
            publish(self.s, p.slug, confirm=True)  # not ready_to_upload yet
        for st in ("researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload"):
            S.advance(p, st, skip_ok=True)
        Project.check_render_allowed, orig = (lambda self: {}), Project.check_render_allowed  # approval is mocked here; the real check hashes approved files
        try:
            r = publish(self.s, p.slug, confirm=False)
            self.assertFalse(r["uploaded"])
            cfg = json.loads(Path(r["config"]).read_text(encoding="utf-8"))
            self.assertEqual((cfg["privacy"], cfg["expected_channel_id"], cfg["category_id"]), ("private", "UCx", "2"))
            calls = []

            class Proc:
                returncode, stdout, stderr = 0, "Upload complete. Video ID: abc123XYZ_-", ""

            r2 = publish(self.s, p.slug, confirm=True, runner=lambda *a, **k: calls.append(a) or Proc())
            self.assertTrue(r2["uploaded"])
            self.assertEqual(calls[0][0][1:], [str(self.root / "publish_youtube.py"), "--config", r["config"], "--yes"])  # default credentials: same command as before
            self.assertEqual(S.current(p), "uploaded")
        finally:
            Project.check_render_allowed = orig

    def test_publish_metadata_overrides_stay_out_of_project_metadata_and_schedule_private(self):
        p = new_idea(self.root, "Why does my car battery keep dying overnight?", domain="automotive")
        self._credentials()
        for st in ("researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload"):
            S.advance(p, st, skip_ok=True)
        before = p.read("metadata.json", {}) or {}
        Project.check_render_allowed, orig = (lambda self: {}), Project.check_render_allowed
        try:
            result = publish(self.s, p.slug, confirm=False, metadata_overrides={
                "title": "UI reviewed title", "description": "UI reviewed description", "visibility": "public",
                "publish_at": "2035-01-01T12:00:00Z",
            })
            config = json.loads(Path(result["config"]).read_text(encoding="utf-8"))
            self.assertEqual(config["title"], "UI reviewed title")
            self.assertEqual(config["description"], "UI reviewed description")
            self.assertEqual(config["privacy"], "private")
            self.assertEqual(config["publish_at"], "2035-01-01T12:00:00Z")
            self.assertEqual(config["expected_channel_id"], "UCx")
            self.assertEqual(p.read("metadata.json", {}) or {}, before)
            self.assertFalse(result["uploaded"])
        finally:
            Project.check_render_allowed = orig

    def test_non_automotive_publish_is_blocked_even_with_confirm(self):
        self._credentials()
        p = new_idea(self.root, "Why is the sky blue?")
        for st in ("researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload"):
            S.advance(p, st, skip_ok=True)
        calls = []
        with self.assertRaises(ApprovalError) as ctx:
            publish(self.s, p.slug, confirm=True, runner=lambda *a, **k: calls.append(a))
        self.assertIn("not production_ready", str(ctx.exception))
        self.assertEqual(calls, [])
        self.assertFalse(p.path("youtube_publish.json").exists())


class MetadataTests(unittest.TestCase):
    def test_non_automotive_idea_gets_deterministic_metadata(self):
        from scripts.youtube_factory.core.pipeline import ensure_metadata
        root = make_root()
        try:
            p = new_idea(root, "How does a credit score actually work?")
            p.write("script.json", {"sections": [{"id": "s1", "title": "Hook", "scenes": [{"sentences": [{"text": "Your credit score is a number lenders use."}]}]}]})
            meta = ensure_metadata(Settings(root=root), p)
            self.assertEqual(meta["generated_by"], "deterministic generic metadata (no model)")
            self.assertIn("not financial", meta["description"])  # the profile's disclaimer is included
            self.assertNotIn("automotive", json.dumps(meta).lower())
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ThemeTests(unittest.TestCase):
    def test_selection_precedence(self):
        prof = load_profile(ROOT, "science")
        self.assertEqual(select_theme(ROOT, {"theme": "dark_tech"}, prof), "dark_tech")
        self.assertEqual(select_theme(ROOT, {}, prof), "clean_documentary")
        self.assertEqual(select_theme(ROOT, {}, None), "automotive_dark")
        self.assertEqual(select_theme(ROOT, {"theme": "nope"}, None), "automotive_dark")

    def test_automotive_theme_is_the_original_palette_and_apply_restores(self):
        from scripts.youtube_factory import gfx, scenes_generic
        pal = load_theme(ROOT, "automotive_dark")["palette"]
        for k, v in pal.items():
            self.assertEqual(tuple(v), getattr(gfx, k), k)
        before = (scenes_generic.INK, dict(scenes_generic.TONES))
        with apply_theme(ROOT, "dark_tech") as palette:
            self.assertEqual(scenes_generic.INK, palette["INK"])
            self.assertEqual(scenes_generic.TONES["neutral"], palette["BLUE"])
        self.assertEqual((scenes_generic.INK, dict(scenes_generic.TONES)), before)


class CoverageAndContextTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_generic_coverage_gate(self):
        from scripts.youtube_factory.phase5.coverage import coverage_matrix
        from scripts.youtube_factory.phase5.policy import load_policy
        p = new_idea(self.root, "Why is the sky blue?")
        pol = load_policy(self.root, p.read("topic.json"), p.dir)
        self.assertEqual(pol["profile"], "science")
        self.assertIn("nasa.gov", pol["tiers"]["A"]["domains"])

        def claim(cid, q, tier="A", dom=None):
            return {"claim_id": cid, "source_id": "S" + cid, "source_tier": tier, "question_ids": [q], "source_domain": dom or f"d{cid}.gov", "vehicle_specific": False}

        cats = {"verified": [], "vehicle_specific": [], "needs_human_review": [], "conflicting": [], "unverified": []}
        m = coverage_matrix(pol, cats)
        self.assertFalse(m["ready"])
        row = m["rows"][0]
        for key in ("question", "importance", "coverage", "best_claim_ids", "source_quality", "remaining_risk"):
            self.assertIn(key, row)
        crit = [r["id"] for r in m["rows"] if r["critical"]]
        cats["verified"] = [claim(str(i), q) for i, q in enumerate(crit) if q != "varies_by_context"]
        cats["vehicle_specific"] = [{**claim("99", "varies_by_context"), "vehicle_specific": True}]
        self.assertTrue(coverage_matrix(pol, cats)["ready"])
        cats["verified"] = [{**c, "source_tier": "C", "source_domain": "same.com"} for c in cats["verified"]]
        m2 = coverage_matrix(pol, cats)
        self.assertFalse(any(r["coverage"] == "strong" for r in m2["rows"]))  # Tier C only can never be strong

    def test_research_gate_needs_enough_claims_for_the_writer(self):
        from scripts.youtube_factory.core.pipeline import _coverage_ready
        p = new_idea(self.root, "Why is the sky blue?")
        p.write("coverage_matrix.json", {"ready": True, "blockers": [], "verified_claims": 4})
        ready, blockers = _coverage_ready(p)
        self.assertFalse(ready)
        self.assertIn("needs at least 5", blockers[0])
        p.write("coverage_matrix.json", {"ready": True, "blockers": [], "verified_claims": 5})
        self.assertEqual(_coverage_ready(p), (True, []))
        p.write("coverage_matrix.json", {"ready": True, "blockers": []})   # matrices written before the count was recorded
        self.assertTrue(_coverage_ready(p)[0])

    def test_specific_context_by_profile(self):
        from scripts.youtube_factory.phase5.pack import vehicle_specific_reasons
        tech = load_profile(ROOT, "technology")["specific_context"]
        sci = load_profile(ROOT, "science")["specific_context"]
        self.assertTrue(vehicle_specific_reasons("On iOS 17 the Wi-Fi setting moved.", "A", "support.apple.com", False, None, tech))
        self.assertFalse(vehicle_specific_reasons("Routers share airtime between devices.", "A", "ieee.org", False, None, tech))
        self.assertFalse(vehicle_specific_reasons("Air is about 78 percent nitrogen.", "A", "noaa.gov", False, None, sci))  # numbers not context in science
        self.assertTrue(vehicle_specific_reasons("In mice, the treatment reduced inflammation.", "A", "nih.gov", False, None, sci))
        self.assertTrue(vehicle_specific_reasons("The 2015 Ford F-150 uses a different sensor.", "C", "x.com", False, None, None))  # automotive unchanged


class WriterContextTests(unittest.TestCase):
    def test_generic_context_has_no_automotive_assumptions(self):
        import make_p7_fixtures as F
        from scripts.youtube_factory.phase3.multipass import context_for_profile, validate_plan
        ctx = context_for_profile(load_profile(ROOT, "science"))
        calls = F.capture_prompts(ctx)
        topic = "why does my car battery keep dying?"  # the fixture's topic question is input, not instructions
        text = " ".join(c["system"] + c["prompt"] for c in calls).lower().replace(topic, "")
        for word in ("battery", "key_off", "engine_running", "automotive", "ase master", "parasitic"):
            self.assertNotIn(word, text)
        plan = {"sections": [{"id": f"s{i}", "kind": k, "title": "T", "claim_ids": ["C1"], "target_words": 160} for i, k in
                             enumerate(["hook", "explanation", "explanation", "caveat", "misconception", "ending"], start=1)]}
        targets = {"wpm": 134.0, "min": 937, "max": 1205, "target": 1071, "minutes": [7.0, 9.0]}
        self.assertEqual(validate_plan(plan, {"C1"}, targets, ctx), [])
        self.assertIs(context_for_profile(load_profile(ROOT, "automotive")), context_for_profile(None))


class AutoCardTests(unittest.TestCase):
    def test_auto_cards_are_grounded_and_typed(self):
        from scripts.youtube_factory.core.cards import auto_cards
        from scripts.youtube_factory.phase3.checks import onscreen_grounding
        from scripts.youtube_factory.phase3.evidence import EvidencePack
        from scripts.youtube_factory.phase3.onscreen import apply_cards
        from scripts.youtube_factory.scenes_v2 import supported_visual_types
        sents = [{"text": t, "type": "nontechnical", "claim_ids": [], "procedure": "none"} for t in (
            "The first transatlantic flight landed in 1919, and regular jet service began in 1958.",
            "Contrails form when hot, humid exhaust meets cold air, and the water vapor condenses into ice crystals.")]
        script = {"domain": "history", "sections": [{"id": "s1", "kind": "explanation", "title": "A Very Long Section Title About Planes And Trails",
                                                     "scenes": [{"narration": " ".join(s["text"] for s in sents), "claim_ids": [], "sentences": sents}]}]}
        cards, heads = auto_cards(script, load_profile(ROOT, "history"), supported_visual_types())
        self.assertEqual(cards["s1/scene1"]["type"], "timeline")
        self.assertEqual(heads["s1/scene1"], "A Very Long Section Title About Planes And Trails")  # Phase 8.6: generic titles are never cut mid-phrase
        apply_cards(script, cards, heads, limit=72)  # the factory passes the generic headline limit
        flags = []
        onscreen_grounding(script, EvidencePack(), lambda *a: flags.append(a))
        self.assertEqual(flags, [])

    def test_new_scene_types_registered(self):
        from scripts.youtube_factory.scenes_domain import DOMAIN_TYPES
        from scripts.youtube_factory.scenes_v2 import scene_class, supported_visual_types
        for t in ("timeline", "quote_card", "statistic_card", "icon_grid", "simple_chart", "fullscreen_headline", "hierarchy", "labeled_diagram",
                  "map_callout", "concept_illustration", "image_placeholder", "process_flow", "cause_effect", "sequence", "before_after", "checklist", "comparison"):
            self.assertIn(t, supported_visual_types())
        self.assertIs(scene_class("timeline"), DOMAIN_TYPES["timeline"])

    def test_onscreen_numbers_and_placeholders_are_checked(self):
        from scripts.youtube_factory.phase3.checks import onscreen_grounding, sentence_checks
        from scripts.youtube_factory.phase3.evidence import EvidencePack
        sents = [{"text": "Jet service began in 1958.", "type": "nontechnical", "claim_ids": [], "procedure": "none"}]
        scene = {"narration": "Jet service began in 1958.", "claim_ids": [], "sentences": sents, "captions": [],
                 "visual": {"type": "timeline", "events": [{"label": "1957", "text": "Jet service began"}]}}
        flags = []
        onscreen_grounding({"sections": [{"id": "s1", "scenes": [scene]}]}, EvidencePack(), lambda sev, kind, *a: flags.append(kind))
        self.assertIn("onscreen_number", flags)
        scene["visual"] = {"type": "image_placeholder", "description": "Jet service began"}
        flags = []
        sentence_checks({"sections": [{"id": "s1", "scenes": [scene]}]}, EvidencePack(), lambda sev, kind, *a: flags.append(kind))
        self.assertIn("placeholder_visual", flags)


class AutomotiveRegressionTests(unittest.TestCase):
    """The frozen baseline (tests/fixtures/p7_automotive_baseline.json) was captured before any Phase 7 change."""

    @classmethod
    def setUpClass(cls):
        cls.base = json.loads((ROOT / "tests" / "fixtures" / "p7_automotive_baseline.json").read_text(encoding="utf-8"))

    def test_multipass_prompts_unchanged(self):
        import make_p7_fixtures as F
        self.assertEqual(F.capture_prompts(), self.base["multipass_prompts"])

    def test_p0420_research_policy_unchanged(self):
        from scripts.youtube_factory.phase5.policy import load_policy
        p = Project(ROOT, "code_p0420")
        pol = load_policy(ROOT, p.read("topic.json"), p.dir)
        pol.pop("layers", None)
        self.assertEqual(hashlib.sha256(json.dumps(pol, sort_keys=True).encode()).hexdigest(), self.base["p0420_policy_sha"])

    def test_battery_and_p0420_checks_unchanged(self):
        import make_p7_fixtures as F
        for slug in ("battery_keeps_dying_longform", "code_p0420"):
            self.assertEqual(F.check_summary(slug), self.base["checks"][slug], slug)

    def test_legacy_projects_report_without_changes(self):
        for slug in ("battery_keeps_dying_longform", "code_p0420"):
            p = Project(ROOT, slug)
            before = p.path("status.json").read_bytes()
            r = run_pipeline(Settings(root=ROOT), p, allow_paid=False, stages=FakeStages())
            self.assertIn("legacy project", r.stopped)
            self.assertEqual(p.path("status.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
