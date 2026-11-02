"""Phase 10.4: selective AI visual fill + final visual package. Mocked AI calls only; no network, no spend."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402
from scripts.youtube_factory.visuals import ai_plan  # noqa: E402
from scripts.youtube_factory.visuals.ai_fallback import AIGenerationRefused  # noqa: E402
from scripts.youtube_factory.visuals.models import load_policy  # noqa: E402
from test_phase10 import img_bytes, make_root  # noqa: E402

DECL = {"license_name": "test provider output terms", "license_url": "https://example.test/terms", "commercial_use_status": "allowed",
        "modification_status": "allowed", "attribution_required": False}


def long_scenes(root: Path) -> None:
    """Make the fixture storyboard realistic: long technical scenes, one short callout, one closing question."""
    sb_path = root / "projects" / "x" / "storyboard.json"
    sb = json.loads(sb_path.read_text(encoding="utf-8"))
    extra = [
        {"id": "scene_005", "narration": "Measure rotor runout with a dial indicator against the rotor face.", "claim_ids": ["C4"],
         "chapter": {"index": 2, "title": "Diagnose It in Order", "kind": "diagnosis"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 18.0},
        {"id": "scene_006", "narration": "Rust on the hub mating surface can generate runout at the rotor.", "claim_ids": ["C5"],
         "chapter": {"index": 2, "title": "Diagnose It in Order", "kind": "diagnosis"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 16.0},
        {"id": "scene_007", "narration": "Check the caliper.", "claim_ids": ["C6"],
         "chapter": {"index": 2, "title": "Diagnose It in Order", "kind": "diagnosis"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 3.0},
    ]
    sb["scenes"] = sb["scenes"][:3] + extra + sb["scenes"][3:]
    sb_path.write_text(json.dumps(sb), encoding="utf-8")


class Base(unittest.TestCase):
    price = 0.2

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-dummy"})
        self.env.start()
        self.root = make_root()
        long_scenes(self.root)
        vp = self.root / "data" / "visual_policy.json"
        pol = json.loads(vp.read_text(encoding="utf-8"))
        pol["providers"]["ai_image"].update(enabled=True, model="test-image-model", estimated_cost_per_image=self.price, license_declaration=DECL,
                                            quality="medium", size="1536x1024", max_images_per_project=10)
        vp.write_text(json.dumps(pol), encoding="utf-8")
        self.s = Settings(root=self.root, max_spend_usd=5.0)
        self.p = Project(self.root, "x")
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        gather(self.s, self.p, web=False, local=False, progress=lambda m: None)  # no providers: every scene uncovered
        self.calls = []

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def fake(self, url, data=None, headers=None, **kw):
        self.calls.append(json.loads(data.decode("utf-8")))
        return 200, {}, json.dumps({"data": [{"b64_json": base64.b64encode(img_bytes(len(self.calls) + 40, (1536, 1024), "PNG")).decode()}]}).encode()

    def generate(self, budget=0.75, allow=True):
        with mock.patch("scripts.youtube_factory.visuals.ai_fallback.AIImageProvider.__init__", _init_with(self.fake)):
            return ai_plan.generate(self.s, self.p, budget=budget, allow_paid=allow, progress=lambda m: None)


def _init_with(transport):
    from scripts.youtube_factory.visuals.ai_fallback import AIImageProvider

    orig = AIImageProvider.__init__

    def init(self, cfg, *, settings=None, transport_=None, **kw):
        orig(self, cfg, settings=settings, transport=transport)
    return init


class PlanTests(Base):
    def test_ranking_value_and_exclusions(self):
        p = ai_plan.plan_for(self.s, self.p)
        ids = [r["scene_id"] for r in p["ranked"]]
        self.assertEqual(ids[0], "scene_005")  # long physical-concept scene (runout measurement) first
        ex = {e["scene_id"]: e["why"] for e in p["excluded"]}
        self.assertIn("scene_004", ex)  # closing question/transition: text card is fine
        self.assertIn("low value", ex["scene_004"])
        self.assertIn("scene_007", ex)  # short callout
        self.assertIn("scene_003", ex)  # existing flow graphic communicates the point
        self.assertNotIn("scene_004", ids)

    def test_prompt_rules(self):
        p = ai_plan.plan_for(self.s, self.p)
        pr = {r["scene_id"]: r["prompt"] for r in p["ranked"]}
        self.assertIn("no brand logos", pr["scene_005"])
        self.assertIn("no rust", pr["scene_005"])
        self.assertIn("no numbers", pr["scene_005"])
        self.assertNotIn("no rust", pr["scene_006"])  # this scene's narration is about rust on the hub
        self.assertIn("do not invent a failed or damaged part", pr["scene_006"])

    def test_target_stop_and_budget(self):
        r = ai_plan.rank(json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8")),
                         json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8")), load_policy(self.root))
        c = ai_plan.choose(r, load_policy(self.root), price=0.3, budget=0.75)
        self.assertLessEqual(len(c["chosen"]) * 0.3, 0.75)  # at most 2 images at $0.30
        c2 = ai_plan.choose(r, load_policy(self.root), price=0.01, budget=0.75)
        self.assertGreater(c2["predicted_nontext_share"], r["nontext_share"])

    def test_planner_stops_at_65_percent_projected_good_coverage(self):
        rows = [{"scene_id": f"s{i}", "duration": 10, "visual_goal": f"g{i}", "value": 1 - i / 100} for i in range(8)]
        r = {"total_seconds": 100.0, "covered_seconds": 30.0, "ranked": rows}
        c = ai_plan.choose(r, load_policy(self.root), price=0.01, budget=0.75)
        self.assertEqual(len(c["chosen"]), 4)  # 30% + 4 x 10% = 70% would overshoot? no: stops as soon as >= 65% (after 4 images: 70%)
        self.assertGreaterEqual(c["predicted_nontext_share"], 0.65)
        self.assertIn("target 65%", c["stop_reason"])

    def test_replacements_planned_before_unrelated_scenes(self):
        rows = [{"scene_id": "other", "duration": 20, "visual_goal": "g1", "value": 1.0, "replacement": False},
                {"scene_id": "repl", "duration": 10, "visual_goal": "g2", "value": 0.5, "replacement": True}]
        r = {"total_seconds": 100.0, "covered_seconds": 60.0, "ranked": rows}
        c = ai_plan.choose(r, load_policy(self.root), price=0.01, budget=0.75)
        self.assertEqual([x["scene_id"] for x in c["chosen"]], ["repl"])  # 60% + 10% replacement = 70% >= 65%: the unrelated scene is not planned

    def test_image_cap_is_reported_never_raised(self):
        rows = [{"scene_id": "repl", "duration": 10, "visual_goal": "g2", "value": 0.5, "replacement": True}]
        r = {"total_seconds": 100.0, "covered_seconds": 50.0, "ranked": rows}
        pol = load_policy(self.root)
        cap = pol["providers"]["ai_image"]["max_images_per_project"]
        c = ai_plan.choose(r, pol, price=0.01, budget=0.75, already_images=cap)
        self.assertEqual(c["chosen"], [])
        self.assertIn("image limit", c["stop_reason"])
        self.assertEqual((c["wanted"], c["image_cap_needed"], c["projected_if_cap_allows"]), (["repl"], cap + 1, 0.6))
        self.assertEqual(load_policy(self.root)["providers"]["ai_image"]["max_images_per_project"], cap)

    def test_distinct_visual_goals_first(self):
        r = {"total_seconds": 100.0, "covered_seconds": 0.0, "ranked": [
            {"scene_id": "a", "duration": 20, "visual_goal": "g1", "value": 1.0}, {"scene_id": "b", "duration": 20, "visual_goal": "g1", "value": 0.9},
            {"scene_id": "c", "duration": 20, "visual_goal": "g2", "value": 0.8}]}
        c = ai_plan.choose(r, load_policy(self.root), price=0.01, budget=0.75)
        self.assertEqual([x["scene_id"] for x in c["chosen"]][:2], ["a", "c"])

    def test_real_media_outranks_ai(self):
        sel_path = self.p.dir / "visuals" / "selection_report.json"
        sel = json.loads(sel_path.read_text(encoding="utf-8"))
        next(s for s in sel["scenes"] if s["scene_id"] == "scene_005")["selected"] = {"media_type": "image", "origin": "web"}
        sel_path.write_text(json.dumps(sel), encoding="utf-8")
        p = ai_plan.plan_for(self.s, self.p)
        self.assertNotIn("scene_005", [r["scene_id"] for r in p["ranked"]])

    def test_preview_is_free(self):
        self.assertEqual(self.calls, [])
        ai_plan.plan_for(self.s, self.p)
        self.assertEqual(self.calls, [])

    def test_effective_image_cap_is_13_and_allows_7_plus_5_replacements(self):
        pol = load_policy(ROOT)
        self.assertEqual(pol["providers"]["ai_image"]["max_images_per_project"], 13)
        self.assertEqual(pol["ai_visual_plan"]["max_images"], 13)
        rows = [{"scene_id": f"r{i}", "duration": 10.0, "visual_goal": f"g{i}", "value": 0.9 - i * 0.01,
                 "replacement": True, "prompt_override": True} for i in range(5)]
        r = {"total_seconds": 500.0, "covered_seconds": 248.0, "ranked": rows}
        c = ai_plan.choose(r, pol, price=0.105, budget=0.75, already_spent=0.076185, already_images=7)
        self.assertEqual(c["image_cap"], 13)
        self.assertEqual(c["images_already_generated"], 7)
        self.assertEqual(len(c["chosen"]), 5)
        self.assertIsNone(c["image_cap_needed"])

    def test_replacement_rows_stop_at_65_percent_coverage_target(self):
        pol = load_policy(ROOT)
        rows = [
            {"scene_id": "scene_008", "duration": 19.7, "visual_goal": "g1", "value": 0.996, "replacement": True, "prompt_override": True},
            {"scene_id": "scene_016", "duration": 21.1, "visual_goal": "g2", "value": 0.925, "replacement": True, "prompt_override": True},
            {"scene_id": "scene_012", "duration": 19.7, "visual_goal": "g3", "value": 0.920, "replacement": True, "prompt_override": True},
            {"scene_id": "scene_020", "duration": 19.7, "visual_goal": "g4", "value": 0.895, "replacement": True, "prompt_override": True},
            {"scene_id": "scene_007", "duration": 13.1, "visual_goal": "g1", "value": 0.897, "replacement": True, "prompt_override": True},
            {"scene_id": "scene_004", "duration": 8.5, "visual_goal": "g3", "value": 0.828, "replacement": True, "prompt_override": False},
        ]
        r = {"total_seconds": 501.3, "covered_seconds": 248.1, "ranked": rows}
        c = ai_plan.choose(r, pol, price=0.105, budget=0.75, already_spent=0.076185, already_images=7)
        self.assertEqual([x["scene_id"] for x in c["chosen"]], ["scene_008", "scene_016", "scene_012", "scene_020", "scene_007"])
        self.assertNotIn("scene_004", [x["scene_id"] for x in c["chosen"]])
        self.assertTrue(all(x["prompt_override"] for x in c["chosen"]))
        self.assertAlmostEqual(c["predicted_nontext_share"], 0.681, places=3)
        self.assertIn("target 65%", c["stop_reason"])
        # Plain replacement rows without prompt_override also do not bypass the >=65% target-stop rule
        plain_rows = [{"scene_id": f"rep_{i}", "duration": 10.0, "visual_goal": f"vg_{i}", "value": 0.9 - i * 0.05, "replacement": True} for i in range(4)]
        c_plain = ai_plan.choose({"total_seconds": 100.0, "covered_seconds": 50.0, "ranked": plain_rows}, pol, price=0.01, budget=0.75)
        self.assertEqual([x["scene_id"] for x in c_plain["chosen"]], ["rep_0", "rep_1"])  # 50% + 20% = 70% >= 65%; rep_2 and rep_3 stopped
        self.assertIn("target 65%", c_plain["stop_reason"])

    def test_brake_project_five_replacements_plan_skips_scene_004_free(self):
        from scripts.youtube_factory.core.profiles import load_profile

        bdir = ROOT / "projects" / "why_does_my_car_shake_when_braking" / "visuals"
        plan = json.loads((bdir / "visual_plan.json").read_text(encoding="utf-8"))
        sel = json.loads((bdir / "selection_report.json").read_text(encoding="utf-8"))
        rev = json.loads((bdir / "visual_review.json").read_text(encoding="utf-8"))
        ov = json.loads((bdir / "ai_prompt_overrides.json").read_text(encoding="utf-8"))["scenes"]
        spend = json.loads((bdir / "ai_spend.json").read_text(encoding="utf-8"))
        target_five = ["scene_008", "scene_016", "scene_012", "scene_020", "scene_007"]
        # Normalize to the pre-10.4.2-generation state (7 initial AI images, 5 target replacements vacated) so the test holds before and after generation
        initial_images = spend["images"][:7]
        hist: dict[str, list[str]] = {}
        repl_attempts: dict[str, int] = {}
        for img in initial_images:
            hist.setdefault(img["scene_id"], []).append(img.get("content_sha256") or img.get("sha256") or "")
            if img.get("replacement"):
                repl_attempts[img["scene_id"]] = repl_attempts.get(img["scene_id"], 0) + 1
        for sc in sel["scenes"]:
            if sc["scene_id"] in target_five:
                sc["selected"] = None
                sc["state"] = "NEEDS_REPLACEMENT"
        pol = load_policy(ROOT)
        prof = load_profile(ROOT, "automotive")
        with mock.patch("scripts.youtube_factory.phase3.net.http_request", side_effect=AssertionError("no network calls allowed")):
            r = ai_plan.rank(plan, sel, pol, prof, review=rev, ai_images=hist, overrides=ov, replacement_attempts=repl_attempts)
            c = ai_plan.choose(r, pol, price=0.105, budget=0.75, already_spent=0.076185, already_images=len(initial_images))
        chosen_ids = [x["scene_id"] for x in c["chosen"]]
        self.assertEqual(chosen_ids, target_five)
        self.assertNotIn("scene_004", chosen_ids)
        self.assertIn("scene_004", [x["scene_id"] for x in r["ranked"]])  # preserved in audit/ranking, simply not chosen
        self.assertTrue(all(x["prompt_override"] for x in c["chosen"]))
        self.assertEqual(c["image_cap"], 13)
        self.assertGreaterEqual(c["predicted_nontext_share"], 0.65)
        self.assertAlmostEqual(c["max_cost"], 0.525, places=4)
        s007_prompt = next(x["prompt"] for x in c["chosen"] if x["scene_id"] == "scene_007").lower()
        for phrase in ("modern passenger-car", "wheel removed", "dial indicator", "magnetic base", "friction surface",
                       "no readable numbers", "no brand logos", "no rust", "no warped"):
            self.assertIn(phrase, s007_prompt)


class GenerateTests(Base):
    def test_guards(self):
        with self.assertRaises(AIGenerationRefused):
            self.generate(budget=1.00)  # above the $0.75 hard budget
        with self.assertRaises(AIGenerationRefused):
            self.generate(allow=False)  # explicit paid permission required
        vp = self.root / "data" / "visual_policy.json"
        pol = json.loads(vp.read_text(encoding="utf-8"))
        pol["providers"]["ai_image"]["license_declaration"] = None
        vp.write_text(json.dumps(pol), encoding="utf-8")
        with self.assertRaises(AIGenerationRefused):
            self.generate()
        self.assertEqual(self.calls, [])

    def test_lifetime_cap(self):
        self.s = Settings(root=self.root, max_spend_usd=0.1)
        with self.assertRaises(AIGenerationRefused):
            self.generate()
        self.assertEqual(self.calls, [])

    def test_one_batch_pending_checklist_spend_and_no_regeneration(self):
        before = {f: hashlib.sha256((self.p.dir / f).read_bytes()).hexdigest() for f in ("script.json", "storyboard.json", "topic.json")}
        r = self.generate()
        n = len(self.calls)
        self.assertTrue(r["generated"])
        self.assertLessEqual(r["spent"], 0.75)
        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        ai = [s["selected"] for s in sel["scenes"] if (s.get("selected") or {}).get("origin") == "ai_generated"]
        self.assertEqual(len(ai), n)
        for a in ai:
            self.assertEqual(a["visual_review"], "pending")
            self.assertIn("AI_TECHNICAL_REVIEW_REQUIRED", a["flags"])
            self.assertTrue(a["review_checklist"])
            self.assertEqual(a["rights"]["status"], "approved")
        budget = json.loads((self.p.dir / "budget.json").read_text(encoding="utf-8")) if (self.p.dir / "budget.json").exists() else {}
        self.assertAlmostEqual(budget.get("spent", {}).get("visual_ai", 0.0), r["spent"], places=6)
        self.generate()
        self.assertEqual(len(self.calls), n)  # never regenerated automatically
        after = {f: hashlib.sha256((self.p.dir / f).read_bytes()).hexdigest() for f in before}
        self.assertEqual(before, after)  # no script/storyboard mutation
        self.assertFalse((self.p.dir / "render_report.json").exists())  # no render

    def test_scenes_ai_left_uncovered_say_why_not_ai_disabled(self):
        sp = self.p.dir / "visuals" / "selection_report.json"
        sel = json.loads(sp.read_text(encoding="utf-8"))
        stale = "text fallback (no usable licensed asset found; AI disabled)"
        for s in sel["scenes"]:
            if not s.get("selected"):
                s["fallback"] = stale   # what gather() writes when its own AI fallback is off (SaaS runs AI afterwards)
        sp.write_text(json.dumps(sel), encoding="utf-8")
        r = self.generate(budget=0.25)  # room for one $0.20 image
        self.assertEqual(len(r["generated"]), 1)
        sel = json.loads(sp.read_text(encoding="utf-8"))
        left = [s["fallback"] for s in sel["scenes"] if not s.get("selected")]
        self.assertTrue(left)
        self.assertNotIn(stale, left)
        self.assertTrue(any("no AI image: budget" in f for f in left), left)

    def test_review_coverage_and_package_approval(self):
        from scripts.youtube_factory.visuals.visual_qc import compute
        from scripts.youtube_factory.visuals.visual_review import decide, load

        self.generate()
        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        plan = json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8"))
        pol = load_policy(self.root)
        qc = compute(plan, sel, pol, review=load(self.p))
        self.assertGreater(qc["nontext_share"], 0)
        self.assertEqual(qc["approved_nontext_share"], 0)  # pending media never counts as production coverage
        with self.assertRaises(ApprovalError):
            ai_plan.approve_package(self.s, self.p, "Tyler")  # pending assets remain
        ids = [s["scene_id"] for s in sel["scenes"] if s.get("selected")]
        rejected_scene = next(s for s in sel["scenes"] if s["scene_id"] == ids[0])
        rejected_asset = dict(rejected_scene["selected"])
        decide(self.p, sel, approve=ids[1:], reject=ids[:1], reviewer="Tyler")
        self.assertIsNone(rejected_scene["selected"])  # the rejection vacated the scene
        self.assertEqual(rejected_scene["state"], "NEEDS_REPLACEMENT")
        from scripts.youtube_factory.visuals.models import write_json as wj

        rejected_scene["selected"] = rejected_asset  # legacy data: a rejected asset still selected blocks the package
        wj(self.p.dir / "visuals" / "selection_report.json", sel)
        with self.assertRaises(ApprovalError):
            ai_plan.approve_package(self.s, self.p, "Tyler")
        rejected_scene["selected"] = None
        wj(self.p.dir / "visuals" / "selection_report.json", sel)
        rec = ai_plan.approve_package(self.s, self.p, "Tyler")
        self.assertGreater(rec["approved_nontext_share"], 0)
        ok, _ = ai_plan.package_approved(self.p, sel)
        self.assertTrue(ok)
        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        first = next(s for s in sel["scenes"] if s.get("selected"))["selected"]
        Path(first["selected_path"]).write_bytes(img_bytes(999, (1536, 1024), "PNG"))
        with self.assertRaises(ApprovalError):
            ai_plan.approve_package(self.s, self.p, "Tyler")  # hash changed after approval


class RejectionTests(Base):
    """Phase 10.4.1: rejected selections count for nothing, vacate their scene, never return, and are replaced in priority order."""

    price = 0.05  # room in the $0.75 budget for an explicit replacement after the first batch

    def gen_and_sel(self):
        self.generate()
        return json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))

    def qc(self, sel):
        from scripts.youtube_factory.visuals.visual_qc import compute
        from scripts.youtube_factory.visuals.visual_review import load

        plan = json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8"))
        return compute(plan, sel, load_policy(self.root), review=load(self.p))

    def test_rejected_contributes_zero_coverage_and_vacates(self):
        from scripts.youtube_factory.visuals.visual_review import decide

        sel = self.gen_and_sel()
        ids = [s["scene_id"] for s in sel["scenes"] if s.get("selected")]
        decide(self.p, sel, approve=ids[1:], reject=ids[:1], reviewer="Tyler")
        q = self.qc(sel)
        legacy = json.loads(json.dumps(sel))  # a rejected asset still sitting in 'selected' (pre-10.4.1 data) must count for nothing too
        sc = next(s for s in legacy["scenes"] if s["scene_id"] == ids[0])
        sc["selected"] = sc["rejected_history"][-1]
        q2 = self.qc(legacy)
        for qq in (q, q2):
            self.assertAlmostEqual(qq["active_nontext_share"], q["approved_nontext_share"], places=3)  # rest approved, nothing pending
            self.assertIn(ids[0], qq["needs_replacement"])
        self.assertEqual(q2["approved_nontext_share"], q["approved_nontext_share"])
        self.assertEqual(q2["active_nontext_share"], q["active_nontext_share"])
        on_disk = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        s0 = next(s for s in on_disk["scenes"] if s["scene_id"] == ids[0])
        self.assertIsNone(s0["selected"])
        self.assertEqual(s0["state"], "NEEDS_REPLACEMENT")
        self.assertTrue(s0["rejected_history"][0]["sha256"])  # audit history preserved

    def test_rejected_hash_blocked_under_any_key(self):
        from scripts.youtube_factory.visuals.visual_review import decide, load, status_for

        sel = self.gen_and_sel()
        sid = next(s["scene_id"] for s in sel["scenes"] if s.get("selected"))
        a = dict(next(s for s in sel["scenes"] if s["scene_id"] == sid)["selected"])
        decide(self.p, sel, approve=[], reject=[sid], reviewer="Tyler")
        self.assertEqual(status_for(dict(a, provider="pixabay", provider_asset_id="999"), load(self.p), load_policy(self.root)), "rejected")

    def test_human_rejected_ai_permits_one_explicit_new_candidate_no_auto_retry(self):
        from scripts.youtube_factory.visuals.visual_review import decide

        sel = self.gen_and_sel()
        n = len(self.calls)
        ai_scenes = [s["scene_id"] for s in sel["scenes"] if (s.get("selected") or {}).get("origin") == "ai_generated"]
        p = ai_plan.plan_for(self.s, self.p)
        self.assertFalse(set(ai_scenes) & {r["scene_id"] for r in p["ranked"]})  # no automatic retry of any generated scene
        self.generate()
        self.assertEqual(len(self.calls), n)
        decide(self.p, sel, approve=ai_scenes[1:], reject=ai_scenes[:1], reviewer="Tyler")
        p = ai_plan.plan_for(self.s, self.p)
        row = next(r for r in p["ranked"] if r["scene_id"] == ai_scenes[0])
        self.assertTrue(row["replacement"] and row["after_human_rejection"])
        self.assertEqual(p["chosen"][0]["scene_id"], ai_scenes[0])  # the replacement is planned first
        old = next(s for s in json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))["scenes"]
                   if s["scene_id"] == ai_scenes[0])["rejected_history"][0]
        self.generate()
        sel2 = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        new = next(s for s in sel2["scenes"] if s["scene_id"] == ai_scenes[0])["selected"]
        self.assertNotEqual(new["sha256"], old["sha256"])
        self.assertTrue(Path(old["candidate_path"] if old.get("candidate_path") else old["local_path"]).exists())  # rejected file kept, not overwritten
        self.assertIn("REPLACEMENT_FOR_REJECTED", new["flags"])
        self.assertEqual(new["replacement_for"], [old["sha256"]])
        self.assertIn("duplicated composition from nearby scenes", new["review_checklist"])  # Phase 10.4.2 replacement review checks
        self.assertEqual(ai_plan.replacement_attempts(self.p), {ai_scenes[0]: 1})
        spend = json.loads((self.p.dir / "visuals" / "ai_spend.json").read_text(encoding="utf-8"))
        self.assertEqual(spend["images"][-1]["replaces_rejected_sha256"], [old["sha256"]])
        decide(self.p, sel2, approve=[], reject=[ai_scenes[0]], reviewer="Tyler")
        p = ai_plan.plan_for(self.s, self.p)  # a second human rejection: no third attempt
        self.assertNotIn(ai_scenes[0], [r["scene_id"] for r in p["ranked"]])

    def test_real_rejected_scene_gets_one_replacement_attempt_only(self):
        plan = json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8"))
        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        sc = next(s for s in sel["scenes"] if s["scene_id"] == "scene_005")
        sc["state"], sc["rejected_history"] = "NEEDS_REPLACEMENT", [{"sha256": "a" * 64, "title": "rejected stock photo"}]
        pol = load_policy(self.root)
        ids = lambda **kw: {r["scene_id"]: r for r in ai_plan.rank(plan, sel, pol, review={"decisions": {}}, **kw)["ranked"]}  # noqa: E731
        self.assertTrue(ids()["scene_005"]["replacement"])
        self.assertNotIn("scene_005", ids(replacement_attempts={"scene_005": 1}))  # a second attempt in a later phase is not planned

    def test_prompt_override_used(self):
        (self.p.dir / "visuals" / "ai_prompt_overrides.json").write_text(json.dumps({"scenes": {"scene_005": {
            "subject": "normal brake rotor with a dial indicator", "details": ["probe touching the friction surface"], "constraints": ["no numerical reading"]}}}),
            encoding="utf-8")
        p = ai_plan.plan_for(self.s, self.p)
        pr = next(r for r in p["ranked"] if r["scene_id"] == "scene_005")["prompt"]
        self.assertIn("dial indicator", pr)
        self.assertIn("probe touching the friction surface", pr)
        self.assertIn("no numerical reading", pr)
        self.assertIn("no brand logos", pr)  # base constraints still apply


class ReplacementTests(unittest.TestCase):
    """Cached alternate replaces a rejected real asset; the rejected file is never reselected. No network."""

    def setUp(self):
        from test_phase102 import FakePixabay

        self.root = make_root()
        self.s = Settings(root=self.root, max_spend_usd=5.0)
        self.p = Project(self.root, "x")
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}):
            self.sel = gather(self.s, self.p, web=False, local=False, pixabay=True, transport=FakePixabay(), progress=lambda m: None)["selection"]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_cached_alternate_replaces_rejected_asset(self):
        from scripts.youtube_factory.visuals import replace
        from scripts.youtube_factory.visuals.models import write_json
        from scripts.youtube_factory.visuals.visual_review import decide

        sc = next(s for s in self.sel["scenes"] if s.get("selected"))
        sid, old = sc["scene_id"], dict(sc["selected"])
        decide(self.p, self.sel, approve=[], reject=[sid], reviewer="Tyler")
        path = self.p.dir / "visuals" / "selection_report.json"
        sel = json.loads(path.read_text(encoding="utf-8"))
        for s in sel["scenes"]:  # free the other fixture selections so cached alternates are not "already used"
            if s["scene_id"] != sid:
                s["selected"] = None
        write_json(path, sel)
        real = replace.disqualify

        def rules_without_content_flags(e, scene, ps, **kw):  # the fake fixture metadata has no action cues: keep only the identity rules
            w = real(e, scene, ps, **kw)
            return w if w and any(t in w for t in ("rejected", "already used", "not downloaded", "file missing")) else None

        with mock.patch.object(replace, "disqualify", side_effect=rules_without_content_flags):
            r = replace.replace_rejected(self.s, self.p, progress=lambda m: None)
        sel = json.loads(path.read_text(encoding="utf-8"))
        new = next(s for s in sel["scenes"] if s["scene_id"] == sid)
        row = next(x for x in r["scenes"] if x["scene_id"] == sid)
        self.assertTrue(row["strategy"].startswith("real replacement (cached)"))
        self.assertNotEqual(new["selected"]["sha256"], old["sha256"])  # never the rejected file
        self.assertNotEqual(new["selected"]["provider_asset_id"], old["provider_asset_id"])
        self.assertEqual(new["selected"]["visual_review"], "pending")
        self.assertIn("REPLACEMENT_FOR_REJECTED", new["selected"]["flags"])
        self.assertEqual(new["state"], "REPLACEMENT_PENDING_REVIEW")
        self.assertEqual(new["rejected_history"][0]["sha256"], old["sha256"])

    def test_disqualify_rules(self):
        from scripts.youtube_factory.visuals.replace import disqualify

        cur = load_policy(self.root)["curation"]
        tmp = self.root / "f.jpg"
        tmp.write_bytes(b"x")
        base = {"key": "pixabay:1", "creator": "a", "title": "brake disc caliper", "rights": {"status": "approved"},
                "download": {"path": str(tmp), "sha256": "h1", "rust_fraction": 0.0},
                "final": {"score": 0.9, "rejected": False, "flags": [], "parts": {"action_match": 1.0}}}
        ps = {"narration": "Inspect the brake caliper.", "visual_goal": "mechanic inspecting a disc brake"}
        kw = dict(rejected_keys=set(), rejected_hashes=set(), used_keys=set(), used_hashes=set(), curation=cur)
        self.assertIsNone(disqualify(base, {}, ps, **kw))
        self.assertIn("rejected", disqualify(base, {}, ps, **dict(kw, rejected_hashes={"h1"})))
        self.assertIn("already used", disqualify(base, {}, ps, **dict(kw, used_keys={"pixabay:1"})))
        self.assertIn("MODIFIED_RACING_PART", disqualify(dict(base, final=dict(base["final"], flags=["MODIFIED_RACING_PART"])), {}, ps, **kw))
        self.assertIn("PROMINENT_BRAND", disqualify(dict(base, final=dict(base["final"], flags=["PROMINENT_BRAND"])), {}, ps, **kw))
        self.assertIn("rust", disqualify(dict(base, title="rust brake disc"), {}, ps, **kw))
        self.assertIn("wheel-only", disqualify(dict(base, title="rim automobile metal car tire"), {}, ps, **kw))
        self.assertIn("action", disqualify(dict(base, final=dict(base["final"], parts={"action_match": 0.0})), {}, ps, **kw))
        self.assertIn("same photo series", disqualify(base, {"rejected_history": [{"creator": "a", "title": "Brake disc caliper"}]}, ps, **kw))


class StatusWordingTests(unittest.TestCase):
    def test_provider_status_wording(self):
        from scripts.youtube_factory.visuals.ai_fallback import generation_status

        cfg = {"enabled": True, "provider": "openai", "model": "m", "quality": "medium", "size": "1536x1024", "estimated_cost_per_image": 0.105}
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-dummy"}):
            txt = "\n".join(generation_status(cfg))
        self.assertIn("openai m configured: yes", txt)
        self.assertIn("Automatic gather fallback: disabled", txt)
        self.assertIn("Manual planned generation: enabled", txt)
        self.assertNotIn("AI image fallback disabled", txt)
        txt = "\n".join(generation_status(dict(cfg, enabled=False)))
        self.assertIn("configured: no", txt)
        self.assertIn("Manual planned generation: not available", txt)


RATES = {"text_input": 5.0, "image_input": 8.0, "image_output": 30.0}


class ProviderTests(unittest.TestCase):
    """Usage-based reconciliation, no retries, failures recorded as possibly charged. Fake transport only."""

    def setUp(self):
        import tempfile

        from scripts.youtube_factory.visuals.ai_fallback import AIImageProvider

        self.env = mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-dummy"})
        self.env.start()
        self.tmp = Path(tempfile.mkdtemp())
        self.ledger_root = self.tmp
        self.s = Settings(root=self.tmp, max_spend_usd=5.0)
        self.cfg = {"enabled": True, "provider": "openai", "model": "test-image-model", "quality": "medium", "size": "1536x1024",
                    "estimated_cost_per_image": 0.105, "max_images_per_project": 7, "max_cost_per_project": 0.75,
                    "pricing_per_million_tokens": RATES, "license_declaration": DECL}
        self.calls = []
        self.P = AIImageProvider
        self.proj = type("P", (), {"slug": "x"})()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, usage=None, *, fail=None, cfg=None):
        def t(url, data=None, headers=None, **kw):
            self.calls.append({"payload": json.loads(data.decode("utf-8")), "retries": kw.get("retries")})
            if fail:
                raise fail
            body = {"data": [{"b64_json": base64.b64encode(img_bytes(len(self.calls) + 60, (1536, 1024), "PNG")).decode()}]}
            if usage is not None:
                body["usage"] = usage
            return 200, {}, json.dumps(body).encode()
        return self.P(dict(cfg or self.cfg), settings=self.s, transport=t)

    def gen(self, ai, n=0, used=0.0):
        return ai.generate_image("p", project=self.proj, scene_id=f"s{n}", dest=self.tmp / f"{n}.png", used_images=n, used_cost=used, run_budget=0.75)

    def test_usage_cost_and_provenance(self):
        usage = {"input_tokens": 100, "output_tokens": 1500, "input_tokens_details": {"text_tokens": 100, "image_tokens": 0}}
        ai = self.make(usage)
        c = self.gen(ai)
        md = c.raw_metadata
        self.assertAlmostEqual(md["cost_usd"], (100 * 5 + 1500 * 30) / 1e6, places=6)
        self.assertEqual(md["cost_basis"], "usage")
        for k in ("model", "prompt", "size", "quality", "generated_at", "usage", "cost_usd", "scene", "sha256"):
            self.assertIn(k, md)
        self.assertEqual((self.calls[0]["payload"]["quality"], self.calls[0]["payload"]["size"]), ("medium", "1536x1024"))
        self.assertEqual(self.calls[0]["retries"], 0)  # never retried
        from scripts.youtube_factory.phase3.llm import SpendLedger

        self.assertAlmostEqual(SpendLedger(self.s.spend_ledger).total(), md["cost_usd"], places=6)  # actual, not the reservation

    def test_auto_quality_or_size_refused(self):
        for k in ("quality", "size"):
            ai = self.make({}, cfg={**self.cfg, k: "auto"})
            with self.assertRaises(AIGenerationRefused):
                self.gen(ai)
        self.assertEqual(self.calls, [])

    def test_over_reservation_raises_next_reservation_and_stops(self):
        usage = {"input_tokens": 0, "output_tokens": 12000}  # $0.36 > $0.105 reservation
        ai = self.make(usage)
        c = self.gen(ai)
        self.assertTrue(c.raw_metadata["over_reservation"])
        self.assertAlmostEqual(ai.reservation(), 0.36, places=6)
        with self.assertRaises(AIGenerationRefused):  # 0.36 spent + 0.36 reserved + ... : the next one must not start if it cannot fit
            self.gen(ai, 1, used=0.72)
        self.assertEqual(len(self.calls), 1)

    def test_timeout_recorded_as_possibly_charged_no_retry(self):
        from scripts.youtube_factory.visuals.ai_fallback import AIGenerationUncertain

        ai = self.make(fail=TimeoutError("read timed out"))
        with self.assertRaises(AIGenerationUncertain) as cm:
            self.gen(ai)
        self.assertAlmostEqual(cm.exception.cost, 0.105)
        self.assertEqual(len(self.calls), 1)
        from scripts.youtube_factory.phase3.llm import SpendLedger

        self.assertAlmostEqual(SpendLedger(self.s.spend_ledger).total(), 0.105, places=6)

    def test_rejected_request_not_charged(self):
        from scripts.youtube_factory.phase3.net import FetchError

        ai = self.make(fail=FetchError("HTTP 400 for https://api.openai.com/v1/images/generations: bad size"))
        with self.assertRaises(AIGenerationRefused) as cm:
            self.gen(ai)
        self.assertEqual(cm.exception.cost, 0.0)

    def test_gather_never_generates_ai(self):
        root = make_root()
        try:
            vp = root / "data" / "visual_policy.json"
            pol = json.loads(vp.read_text(encoding="utf-8"))
            pol["providers"]["ai_image"].update(self.cfg)
            vp.write_text(json.dumps(pol), encoding="utf-8")
            from scripts.youtube_factory.visuals.planner import write_plan
            from scripts.youtube_factory.visuals.search import gather

            p = Project(root, "x")
            write_plan(root, p)
            with mock.patch("scripts.youtube_factory.phase3.net.http_request", side_effect=AssertionError("network")):
                gather(Settings(root=root, max_spend_usd=5.0), p, web=False, local=False, allow_ai=True, budget=0.75, progress=lambda m: None)
            sel = json.loads((p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
            self.assertFalse([s for s in sel["scenes"] if (s.get("selected") or {}).get("origin") == "ai_generated"])
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
