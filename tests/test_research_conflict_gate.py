"""Research conflict review as a profile setting (gates.auto_resolve_research_conflicts).

Off (default): a project whose coverage gate is blocked by conflicting claims waits for a human; nothing is written for it.
On (ASSISTED / FULL_AUTOMATION): every unresolved pair is recorded as 'resolved_excluded' for both claims and research is rerun.
MANUAL mode always forces the setting off. Only the (paid) pipeline resume is mocked."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

try:   # same module object the suite already loaded (discover -s tests), and never re-collected here
    import test_phase13_automation as _p13
except ImportError:
    from tests import test_phase13_automation as _p13
from scripts.youtube_factory.core.pipeline import RunResult
from scripts.youtube_factory.phase3.project import Project
from scripts.youtube_factory.phase5.conflicts import load_resolutions, resolved_pair
from ui.backend.automation import auto_resolve_research_conflicts, default_profile_payload, validate_and_normalize_profile

SLUG = "car_clicks_but_won_t_start_what_it_means"
BLOCKER = "diagnostic_sequence has 1 unresolved conflicting claim(s)"


def _claim(cid: str, other: str, *, phase3_rule: bool = True) -> dict[str, Any]:
    note = (f"possible conflict with {other} (V values differ); human review required" if phase3_rule
            else f"conflict with {other}: contradicting advice (llm screen; human review required)")
    return {"claim_id": cid, "claim": f"claim {cid}", "quote": f"quote {cid}", "source_id": "S1", "verification_status": "disputed",
            "notes": [note, "vehicle_specific: contains a specific value - do not generalize"]}


class ResearchConflictGateTests(unittest.TestCase):
    setUp = _p13.Phase13AutomationTests.setUp
    tearDown = _p13.Phase13AutomationTests.tearDown

    def _profile(self, *, auto: bool, mode: str = "ASSISTED") -> dict[str, Any]:
        return self.store.save_profile(validate_and_normalize_profile(
            {"name": "Before You Replace It", "enabled": True, "mode": mode, "domain": "automotive",
             "gates": {"auto_resolve_research_conflicts": auto}}), is_new=True)

    def _researching_project(self, conflicting: list[dict[str, Any]]) -> Project:
        p = Project(self.root, SLUG)
        p.write("topic.json", {"question": "Car clicks but won't start: what it means", "domain": "automotive"})
        p.write("status.json", {"pipeline": {"state": "researching", "history": [{"state": "researching", "at": "2026-10-25T16:00:05Z"}]},
                                "stages": {}})
        p.write("claims.json", {"counts": {"conflicting": len(conflicting)}, "conflicting": conflicting, "verified": []})
        p.write("coverage_matrix.json", {"ready": False, "blockers": [BLOCKER] if conflicting else []})
        return p

    def _slot(self, prof: dict[str, Any]) -> dict[str, Any]:
        slot = self.store.ensure_slot({
            "id": f"{prof['id']}__2026-10-26T09-00-America-Los_Angeles", "profile_id": prof["id"],
            "scheduled_publish_local": "2026-10-26T09:00:00-0700", "scheduled_publish_utc": "2026-10-26T16:00:00Z",
            "production_start_utc": "2026-10-25T16:00:00Z", "timezone": "America/Los_Angeles"})
        self.store.update_slot(slot["id"], status="PRODUCTION_QUEUED", assigned_project=SLUG, queue_item_id="I3")
        (self.root / "queue" / "ideas.json").write_text(json.dumps({"ideas": [
            {"id": "I3", "idea": "Car clicks but won't start: what it means", "status": "running", "domain": "automotive",
             "project_slug": SLUG, "priority": "normal", "history": []}]}), encoding="utf-8")
        return self.store.get_slot(slot["id"])

    def _advance(self, prof: dict[str, Any], slot: dict[str, Any], resume_effect: Any) -> tuple[dict[str, Any], Any]:
        with patch("scripts.youtube_factory.core.pipeline.resume", side_effect=resume_effect) as resume:
            res = self.engine._advance_slot(prof, slot, now_utc=datetime(2026, 10, 26, 0, 12, tzinfo=timezone.utc))
        return res, resume

    # ---------------------------------------------------------------- settings
    def test_setting_defaults_off_and_manual_forces_it_off(self) -> None:
        self.assertFalse(validate_and_normalize_profile(default_profile_payload())["gates"]["auto_resolve_research_conflicts"])
        self.assertTrue(self._profile(auto=True)["gates"]["auto_resolve_research_conflicts"])                 # ASSISTED keeps it
        manual = validate_and_normalize_profile({"name": "m", "mode": "MANUAL", "gates": {"auto_resolve_research_conflicts": True}})
        self.assertFalse(manual["gates"]["auto_resolve_research_conflicts"])
        self.assertFalse(manual["gates"]["auto_script_approval"])                                              # other gates unchanged

    def test_enabling_it_does_not_touch_script_review_or_publishing(self) -> None:
        g = self._profile(auto=True)["gates"]
        self.assertEqual((g["auto_script_approval"], g["auto_render_acceptance"], g["auto_publish"]), (False, False, False))

    # ---------------------------------------------------------------- off: human review
    def test_off_waits_for_human_and_writes_nothing(self) -> None:
        prof = self._profile(auto=False)
        p = self._researching_project([_claim("C24", "C71"), _claim("C71", "C24")])
        stuck = RunResult(SLUG, "researching", "coverage gate not met: " + BLOCKER)
        res, resume = self._advance(prof, self._slot(prof), [stuck])
        resume.assert_called_once()
        self.assertFalse(p.path("conflict_resolutions.json").exists())
        self.assertEqual(res["state"], "researching")
        after = self.store.get_slot(res["slot_id"])
        self.assertEqual(after["status"], "PRODUCTION_QUEUED")
        self.assertIn(BLOCKER, after["reason"])
        self.assertIn("Waiting for human conflict review", after["reason"])

    # ---------------------------------------------------------------- on: exclude both claims and recheck
    def test_on_excludes_both_claims_logs_and_reruns_research(self) -> None:
        prof = self._profile(auto=True)
        p = self._researching_project([_claim("C24", "C71"), _claim("C71", "C24")])

        def resume_effect(*_a: Any, **_k: Any) -> RunResult:
            if p.path("conflict_resolutions.json").exists():   # research rerun applies the resolution; the gate now passes
                p.write("status.json", {"pipeline": {"state": "review", "history": []}, "stages": {}})
                return RunResult(SLUG, "review", "HUMAN GATE: script review")
            return RunResult(SLUG, "researching", "coverage gate not met: " + BLOCKER)

        res, resume = self._advance(prof, self._slot(prof), resume_effect)
        self.assertEqual(resume.call_count, 2)
        [r] = load_resolutions(p.dir)
        self.assertEqual((r["a"], r["b"], r["status"], r["exclude"]), ("C24", "C71", "resolved_excluded", ["C24", "C71"]))
        self.assertTrue(r["auto"])
        self.assertEqual(r["reviewer"], "YouTubeFactory Automation")
        self.assertTrue(resolved_pair(p.dir, "C71", "C24"))
        self.assertEqual(res["action"], "waiting_for_script_review")                       # script review is still human (ASSISTED)
        ev = next(e for e in self.store.list_events(limit=20) if e["event_type"] == "research_conflicts_auto_resolved")
        self.assertIn("C24 vs C71", ev["message"])

    def test_existing_resolutions_are_kept_and_not_duplicated(self) -> None:
        prof = self._profile(auto=True)
        p = self._researching_project([_claim("C24", "C71"), _claim("C71", "C24"), _claim("C5", "C9", phase3_rule=False),
                                       _claim("C9", "C5", phase3_rule=False)])
        p.write("conflict_resolutions.json", {"resolutions": [{"a": "C9", "b": "C5", "status": "resolved", "reviewer": "human"}]})
        first = auto_resolve_research_conflicts(self.root, SLUG, prof, self.store)
        self.assertEqual(first["resolved"], [["C24", "C71"]])                                 # the human-resolved pair is left alone
        again = auto_resolve_research_conflicts(self.root, SLUG, prof, self.store)
        self.assertEqual(again["resolved"], [])
        self.assertEqual([(r["a"], r["b"]) for r in load_resolutions(p.dir)], [("C9", "C5"), ("C24", "C71")])

    def test_manual_mode_never_auto_resolves(self) -> None:
        prof = self._profile(auto=False)
        prof["mode"], prof["gates"]["auto_resolve_research_conflicts"] = "MANUAL", True     # even a hand-edited profile
        p = self._researching_project([_claim("C24", "C71"), _claim("C71", "C24")])
        self.assertEqual(auto_resolve_research_conflicts(self.root, SLUG, prof, self.store)["resolved"], [])
        self.assertFalse(p.path("conflict_resolutions.json").exists())


if __name__ == "__main__":
    unittest.main()
