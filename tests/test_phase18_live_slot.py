"""Phase 18 regression: the live 'Car clicks but won't start' slot (queue item I3) stayed PRODUCTION_QUEUED with attempt_count 0.

Root cause: AutomationEngine._advance_slot called q.get(q_id) on the factory Queue, which only has find(). The AttributeError
happened before the slot was marked IN_PRODUCTION, the tick loop swallowed it, and the dashboard kept showing WAITING.
These tests drive a queued slot through the REAL factory Queue (no queue mocks), which no earlier test did."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest.mock import patch

try:   # same module object the suite already loaded (discover -s tests), and never re-collected here
    import test_phase13_automation as _p13
except ImportError:
    from tests import test_phase13_automation as _p13
from scripts.youtube_factory.core.autopilot import Queue
from ui.backend.automation import queue_item, validate_and_normalize_profile


class _Boom(RuntimeError):
    pass


class LiveSlotRegressionTests(unittest.TestCase):
    setUp = _p13.Phase13AutomationTests.setUp
    def tearDown(self) -> None:
        import logging

        for name in [n for n in list(logging.Logger.manager.loggerDict) if n == "ytf" or n.startswith("ytf.project.")]:
            lg = logging.getLogger(name)
            for h in list(lg.handlers):   # project loggers keep factory.log open; Windows cannot delete the temp dir otherwise
                if isinstance(h, logging.FileHandler) and str(self.root) in str(getattr(h, "baseFilename", "")):
                    h.close()
                    lg.removeHandler(h)
        _p13.Phase13AutomationTests.tearDown(self)

    def _queued_slot(self, *, failure_policy: str = "STOP_ON_FAILURE", with_item: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        prof = self.store.save_profile(validate_and_normalize_profile(
            {"name": "Before You Replace It", "enabled": True, "mode": "ASSISTED", "domain": "automotive", "failure_policy": failure_policy}))
        ideas = {"ideas": [{"id": "I3", "idea": "Car clicks but won't start: what it means", "added_at": "2026-10-22T16:00:08+00:00",
                            "status": "queued", "domain": "automotive", "project_slug": None, "priority": "normal", "history": []}] if with_item else []}
        (self.root / "queue").mkdir(parents=True, exist_ok=True)
        (self.root / "queue" / "ideas.json").write_text(json.dumps(ideas), encoding="utf-8")
        slot = self.store.ensure_slot({
            "id": f"{prof['id']}__2026-10-23T09-00-America-Los_Angeles", "profile_id": prof["id"],
            "scheduled_publish_local": "2026-10-23T09:00:00-0700", "scheduled_publish_utc": "2026-10-23T16:00:00Z",
            "production_start_utc": "2026-10-22T16:00:00Z", "timezone": "America/Los_Angeles"})
        self.store.update_slot(slot["id"], status="PRODUCTION_QUEUED", queue_item_id="I3")
        return prof, self.store.get_slot(slot["id"])

    def _advance(self, prof: dict[str, Any], slot: dict[str, Any], pipeline_side_effect: Any) -> tuple[dict[str, Any], Any]:
        """Real project creation + real duplicate detection; only the (paid) pipeline run is replaced."""
        from datetime import datetime, timezone

        with patch("scripts.youtube_factory.core.pipeline.run_pipeline", side_effect=pipeline_side_effect) as run:
            res = self.engine._advance_slot(prof, slot, now_utc=datetime(2026, 10, 22, 16, 0, 39, tzinfo=timezone.utc))
        return res, run

    def test_queue_has_no_get_and_the_helper_reads_it(self) -> None:
        self._queued_slot()
        q = Queue(self.root)
        self.assertFalse(hasattr(q, "get"))                      # the method the old code called never existed
        self.assertEqual(queue_item(q, "I3")["idea"], "Car clicks but won't start: what it means")
        self.assertIsNone(queue_item(q, "I99"))
        self.assertIsNone(queue_item(q, None))

    def test_queued_slot_creates_and_binds_its_project_before_paid_work(self) -> None:
        prof, slot = self._queued_slot()
        res, run = self._advance(prof, slot, _Boom("stop the pipeline here"))
        run.assert_called_once()                                                    # bug 2: was ApprovalError (duplicate of itself)
        project = run.call_args.args[1]
        self.assertEqual(project.read("topic.json")["idea"], "Car clicks but won't start: what it means")
        self.assertEqual(project.read("topic.json")["domain"], "automotive")
        after = self.store.get_slot(slot["id"])
        self.assertEqual(after["attempt_count"], 1)                                  # bug 1: was stuck at 0
        self.assertEqual(after["assigned_project"], project.slug)                    # bound before the pipeline ran
        item = queue_item(Queue(self.root), "I3")
        self.assertEqual((item["status"], item["project_slug"]), ("running", project.slug))   # never released once a project exists
        self.assertEqual(res["action"], "failed_stopped")

    def test_real_duplicates_are_still_refused_and_the_item_released(self) -> None:
        prof, slot = self._queued_slot()
        q = Queue(self.root)
        q.items.append({"id": "I9", "idea": "Car clicks but won't start: what it means", "status": "completed", "domain": "automotive",
                        "history": [], "priority": "normal"})
        q.save()
        res, run = self._advance(prof, slot, AssertionError("pipeline must not run for a duplicate"))
        run.assert_not_called()
        self.assertIn("duplicate", self.store.get_slot(slot["id"])["reason"])
        item = queue_item(Queue(self.root), "I3")
        self.assertEqual((item["status"], item.get("project_slug")), ("queued", None))   # nothing produced: back in the queue
        self.assertIn("released", item["history"][-1])

    def test_missing_queue_item_blocks_instead_of_inventing_a_topic(self) -> None:
        prof, slot = self._queued_slot(with_item=False)
        res, run = self._advance(prof, slot, AssertionError("must not run"))
        run.assert_not_called()
        self.assertEqual(res["action"], "blocked")
        after = self.store.get_slot(slot["id"])
        self.assertEqual((after["status"], after["attempt_count"]), ("PRODUCTION_QUEUED", 0))
        self.assertIn("I3", after["reason"])
        self.assertEqual(self.engine.overview()["status"], "BLOCKED")

    def test_skip_failed_policy_pauses_the_real_queue_item(self) -> None:
        prof, slot = self._queued_slot(failure_policy="SKIP_FAILED_PROJECT_AND_CONTINUE")
        res, _run = self._advance(prof, slot, _Boom("pipeline failed"))
        self.assertEqual(res["action"], "failed_skipped")                            # this path also called q.get() before
        self.assertEqual(queue_item(Queue(self.root), "I3")["status"], "paused")

    def test_startup_releases_items_orphaned_by_the_old_bug_only(self) -> None:
        from datetime import datetime, timezone

        prof, slot = self._queued_slot()
        q = Queue(self.root)
        q.items.append({"id": "I4", "idea": "Why does my brake pedal feel soft?", "status": "running", "domain": "automotive",
                        "history": [], "priority": "normal", "project_slug": None})
        queue_item(q, "I3")["status"] = "running"                                     # held by the still-active slot below
        q.save()
        self.store.update_slot(slot["id"], status="FAILED")                           # the slot that held I3 is no longer active...
        held = self.store.ensure_slot({"id": f"{prof['id']}__2026-10-26T09-00-America-Los_Angeles", "profile_id": prof["id"],
                                       "scheduled_publish_local": "2026-10-26T09:00:00-0700", "scheduled_publish_utc": "2026-10-26T16:00:00Z",
                                       "production_start_utc": "2026-10-25T16:00:00Z", "timezone": "America/Los_Angeles"})
        self.store.update_slot(held["id"], status="PRODUCTION_QUEUED", queue_item_id="I4")   # ...but I4 is held by an active one
        self.engine.recover_on_startup(now_utc=datetime(2026, 10, 23, 4, 47, tzinfo=timezone.utc))
        q = Queue(self.root)
        self.assertEqual(queue_item(q, "I3")["status"], "queued")                    # orphan (FAILED slot, no project) released
        self.assertEqual(queue_item(q, "I4")["status"], "running")                   # active claim untouched

    def test_a_failing_tick_is_surfaced_not_shown_as_waiting(self) -> None:
        self._queued_slot()

        def boom(*_a: Any, **_k: Any) -> None:
            self.engine._stop_event.set()
            raise AttributeError("'Queue' object has no attribute 'get'")

        with patch.object(self.engine, "tick", side_effect=boom):
            self.engine._loop(0)
        ov = self.engine.overview()
        self.assertEqual(ov["status"], "SCHEDULER ERROR")
        self.assertIn("AttributeError", ov["nextAction"])
        ev = next(e for e in self.store.list_events(limit=5) if e["event_type"] == "scheduler_error")
        details = ev.get("details") or json.loads(ev.get("details_json") or "{}")
        self.assertEqual(details["exception"], "AttributeError")
        self.assertIn("test_phase18_live_slot.py", details["where"])


if __name__ == "__main__":
    unittest.main()
