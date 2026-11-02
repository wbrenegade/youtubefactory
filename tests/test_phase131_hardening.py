"""Phase 13.1: automation hardening before the first live profile. No network, no OpenAI/YouTube/Pixabay/Wikimedia, no spend.

Every test uses a temporary automation database; the production ui/backend/data/automation.db must never be opened or changed."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fastapi.testclient import TestClient  # noqa: E402

import test_phase13_automation as P13  # noqa: E402  (module reference only: its TestCase is not re-collected here)
from ui.backend.automation import (  # noqa: E402
    AUTOMATION_REVIEWER,
    SCHEDULER_THREAD_NAME,
    AutomationStore,
    compute_upcoming_slots,
    evaluate_auto_script_approval,
    select_topic_for_slot,
    validate_and_normalize_profile,
)
from ui.backend.publish_history import history_rows, published_topic_corpus  # noqa: E402

PROD_DB = ROOT / "ui" / "backend" / "data" / "automation.db"
ORIGIN = {"Origin": "http://127.0.0.1:8765"}


class OpenedDatabases:
    """Records every SQLite database the automation layer opens in THIS process. The production backend may be running (and writing its
    own scheduler ticks) while tests run, so 'production untouched' is asserted as 'never opened by the tests', not as a file hash."""

    def __init__(self) -> None:
        import ui.backend.automation as automation

        self.paths: list[Path] = []
        real = sqlite3.connect

        def connect(database, *args, **kwargs):
            raw = str(database)
            if raw.startswith("file:"):
                raw = raw[5:].split("?", 1)[0]
            self.paths.append(Path(raw).resolve())
            return real(database, *args, **kwargs)

        self._patch = patch.object(automation.sqlite3, "connect", side_effect=connect)

    def __enter__(self) -> "OpenedDatabases":
        self._patch.start()
        return self

    def __exit__(self, *exc) -> None:
        self._patch.stop()

    def touched_production(self) -> bool:
        prod = PROD_DB.resolve()
        return any(p == prod for p in self.paths)


def _scheduler_threads() -> int:
    return sum(1 for t in threading.enumerate() if t.name == SCHEDULER_THREAD_NAME and t.is_alive())


def _counts(db: Path) -> dict[str, int]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("profiles", "slots", "automation_events")}
    finally:
        c.close()


class EngineBase(unittest.TestCase):
    """Temp factory root + temp DB + fake Phase 12 functions (the Phase 13 fixture)."""

    setUp = P13.Phase13AutomationTests.setUp
    tearDown = P13.Phase13AutomationTests.tearDown


class ProductionIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        import ui.backend.app as backend

        self.backend = backend
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "automation_test.db"
        self.audit = OpenedDatabases().__enter__()

    def tearDown(self) -> None:
        self.backend.stop_automation_runtime()
        self.backend.app.state.automation = None
        self.audit.__exit__(None, None, None)
        self.tmp.cleanup()
        self.assertFalse(self.audit.touched_production(), "a test opened the production automation.db")

    def test_import_has_no_automation_side_effects(self) -> None:
        import importlib

        importlib.reload(self.backend)  # a fresh import must not open the DB or start a scheduler
        self.assertIsNone(self.backend.automation_store)
        self.assertIsNone(self.backend.automation_engine)
        self.assertEqual(_scheduler_threads(), 0)
        r = TestClient(self.backend.app).get("/api/automation")  # no lifespan: runtime not started -> 503, nothing opened
        self.assertEqual(r.status_code, 503)

    def test_test_app_uses_injected_temp_db_and_never_touches_production(self) -> None:
        self.backend.app.state.automation = {"db_path": self.db, "classification": "Test", "interval_seconds": 3600.0}
        with TestClient(self.backend.app) as client:
            h = client.get("/api/health").json()["automation"]
            self.assertEqual(h["automation_db_path_classification"], "Test")
            self.assertTrue(h["scheduler_running"])
            self.assertEqual(h["scheduler_thread_count"], 1)
            self.assertEqual(Path(self.backend.automation_store.db_path), self.db)
            r = client.post("/api/automation/profiles", json={"name": "Isolation Test"}, headers=ORIGIN)
            self.assertEqual(r.status_code, 201)
            pid = r.json()["id"]
            self.assertEqual(client.get("/api/automation").status_code, 200)
            self.assertEqual(client.get("/api/automation/calendar").status_code, 200)
            self.assertEqual(client.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN).status_code, 200)
            self.assertEqual(client.post(f"/api/automation/profiles/{pid}/disable", headers=ORIGIN).status_code, 200)
            self.assertEqual(client.get("/api/automation/log").status_code, 200)
        self.assertGreater(_counts(self.db)["automation_events"], 0)  # everything landed in the temp DB
        self.assertTrue(any(p == self.db.resolve() for p in self.audit.paths))  # the audit really sees DB opens
        self.assertEqual(_scheduler_threads(), 0)  # lifespan shutdown joined the scheduler

    def test_scheduler_starts_exactly_once_and_stops_cleanly(self) -> None:
        e1 = self.backend.start_automation_runtime(db_path=self.db, classification="Test", interval_seconds=3600.0)
        e2 = self.backend.start_automation_runtime(db_path=self.db, classification="Test", interval_seconds=3600.0)
        self.assertIs(e1, e2)
        self.assertEqual(_scheduler_threads(), 1)
        self.assertTrue(self.backend.stop_automation_runtime())
        self.assertEqual(_scheduler_threads(), 0)
        self.assertFalse(e1.scheduler_alive())
        self.assertIsNone(self.backend.automation_engine)
        self.assertEqual(self.backend.automation_health()["automation_db_path_classification"], "Not started")

    def test_db_classification(self) -> None:
        self.assertEqual(self.backend.classify_automation_db(self.backend.AUTOMATION_DB_PATH), "Production")
        self.assertEqual(self.backend.classify_automation_db(self.db), "Temporary")
        self.assertEqual(self.backend.classify_automation_db(self.db, "Test"), "Test")


class AnchorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "a.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _prof(self, **sched):
        base = {"frequency_type": "every_n_days", "every_n_days": 3, "publish_time": "09:00", "timezone": "America/Los_Angeles", **sched}
        return validate_and_normalize_profile({"name": "Every 3", "schedule": base}, now_utc=datetime(2026, 10, 20, 18, 0, tzinfo=timezone.utc))

    @staticmethod
    def _dates(profile, day: datetime) -> list[str]:
        return [s["scheduled_publish_local"][:10] for s in compute_upcoming_slots(profile, now_utc=day)]

    def test_anchor_persisted_at_creation_and_stable_across_days(self) -> None:
        prof = self._prof()
        self.assertEqual(prof["schedule"]["anchor_date"], "2026-10-20")
        expected = {(date(2026, 10, 20) + timedelta(days=3 * k)).isoformat() for k in range(12)}
        for offset in range(0, 6):  # simulate six consecutive days
            day = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc) + timedelta(days=offset)
            got = self._dates(prof, day)
            self.assertTrue(got and set(got) <= expected, (offset, got))
        self.assertEqual(self._dates(prof, datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc))[:4], ["2026-10-20", "2026-10-23", "2026-10-26", "2026-10-29"])

    def test_anchor_survives_restart_and_edits(self) -> None:
        store = AutomationStore(self.db)
        saved = store.save_profile(self._prof(), is_new=True)
        edited = validate_and_normalize_profile({"name": "Every 3 (edited)"}, existing=saved, now_utc=datetime(2026, 11, 2, tzinfo=timezone.utc))
        store.save_profile(edited)
        restarted = AutomationStore(self.db)  # a new store on the same file = backend restart
        prof = restarted.get_profile(saved["id"])
        self.assertEqual(prof["schedule"]["anchor_date"], "2026-10-20")
        day = datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(all((date.fromisoformat(d) - date(2026, 10, 20)).days % 3 == 0 for d in self._dates(prof, day)))

    def test_explicit_start_date_is_the_anchor(self) -> None:
        prof = self._prof(start_date="2026-10-22")
        self.assertEqual(prof["schedule"]["anchor_date"], "2026-10-22")
        self.assertEqual(self._dates(prof, datetime(2026, 10, 21, tzinfo=timezone.utc))[:3], ["2026-10-22", "2026-10-25", "2026-10-28"])

    def test_missing_anchor_refuses_instead_of_using_today(self) -> None:
        prof = self._prof()
        prof["schedule"].pop("anchor_date")
        with self.assertRaises(ValueError):
            compute_upcoming_slots(prof, now_utc=datetime(2026, 10, 25, tzinfo=timezone.utc))

    def test_v1_database_migrates_with_backup_and_backfills_anchor(self) -> None:
        legacy = sqlite3.connect(self.db)
        legacy.executescript(P13_LEGACY_SCHEMA)
        sched = {"frequency_type": "every_n_days", "every_n_days": 2, "publish_time": "09:00", "timezone": "America/Los_Angeles",
                 "start_date": None, "end_date": None, "production_lead_hours": 24, "weekdays": ["MON"]}
        legacy.execute("INSERT INTO profiles VALUES ('p1','Legacy','UC1','Chan','automotive','ASSISTED','MANUAL_QUEUE',?,0,'{}','{}','{}','{}',"
                       "'HOLD_FOR_NEXT_SLOT','STOP_ON_FAILURE',0,0,0,'','2026-10-19T20:00:00Z','2026-10-19T20:00:00Z')", (json.dumps(sched),))
        legacy.commit()
        legacy.close()
        store = AutomationStore(self.db)
        self.assertEqual(store.schema_version(), 2)
        self.assertIsNotNone(store.migration_backup)
        self.assertTrue(store.migration_backup.exists())
        prof = store.get_profile("p1")
        self.assertEqual(prof["schedule"]["anchor_date"], "2026-10-19")  # created_at 20:00Z = Oct 19 in Los Angeles
        self.assertIsNone(prof["archived_at"])
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        c.close()


P13_LEGACY_SCHEMA = """
CREATE TABLE profiles (id TEXT PRIMARY KEY, name TEXT NOT NULL, channel_id TEXT NOT NULL, channel_title TEXT NOT NULL, domain TEXT NOT NULL,
  mode TEXT NOT NULL, topic_strategy TEXT NOT NULL, schedule_json TEXT NOT NULL, ready_buffer INTEGER NOT NULL DEFAULT 0, budgets_json TEXT NOT NULL,
  visual_permissions_json TEXT NOT NULL, gates_json TEXT NOT NULL, publishing_json TEXT NOT NULL, missed_slot_policy TEXT NOT NULL,
  failure_policy TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0, pause_after_current INTEGER NOT NULL DEFAULT 0,
  status_reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE scheduler_meta (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


class PublishedTopicTests(EngineBase):
    def _published(self) -> None:
        # Phase 12 UI upload (canonical list file) + a factory-pipeline upload (status.json history)
        (self.root / "ui" / "backend" / "data" / "publish-history.json").write_text(json.dumps([
            {"slug": "alt_proj", "title": "How to test a bad alternator with a multimeter", "videoId": "vid_alt", "status": "completed",
             "uploadedAt": "2026-10-19T10:00:00Z", "metadataUsed": {"title": "How to test a bad alternator with a multimeter"}}]), encoding="utf-8")
        p = self.root / "projects" / "starter_proj"
        p.mkdir(parents=True)
        (p / "topic.json").write_text(json.dumps({"question": "Why does my starter click but not crank", "domain": "automotive"}), encoding="utf-8")
        (p / "status.json").write_text(json.dumps({"pipeline": {"state": "uploaded", "history": [
            {"state": "uploaded", "video_id": "vid_starter", "at": "2026-10-18T10:00:00Z"}]}}), encoding="utf-8")

    def test_shared_history_includes_both_sources(self) -> None:
        self._published()
        rows = history_rows(self.root)
        self.assertEqual({r["videoId"] for r in rows}, {"vid_alt", "vid_starter"})
        import ui.backend.app as backend

        with patch.object(backend, "ROOT", self.root):
            self.assertEqual([r["videoId"] for r in backend._publish_history_rows()], [r["videoId"] for r in rows])  # the UI reads the same rows
        texts = [t for _l, t in published_topic_corpus(self.root)]
        self.assertIn("Why does my starter click but not crank", texts)

    def test_published_topic_cannot_be_selected_again(self) -> None:
        self._published()
        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Disc", "topic_strategy": "AUTO_DISCOVERY"}))

        def discover(root, api_key=""):
            return {"candidates": [
                {"question": "How to test a bad alternator with a multimeter", "score": 0.99, "source": "fake"},  # published (UI history)
                {"question": "Why does my starter click but not crank?", "score": 0.98, "source": "fake"},  # published (factory upload)
                {"question": "Why is my check engine light flashing", "score": 0.5, "source": "fake"},
            ]}

        res = select_topic_for_slot(self.root, prof, self.store, discover_fn=discover)
        self.assertTrue(res["ok"])
        self.assertEqual(res["candidate"]["question"], "Why is my check engine light flashing")

    def test_topic_claimed_by_an_automation_slot_is_excluded(self) -> None:
        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Disc2", "topic_strategy": "AUTO_DISCOVERY"}))
        p = self.root / "projects" / "slot_proj"
        p.mkdir(parents=True)
        (p / "topic.json").write_text(json.dumps({"question": "Why do my brakes squeal in the morning", "domain": "automotive"}), encoding="utf-8")
        spec = compute_upcoming_slots(prof, now_utc=datetime(2026, 10, 20, tzinfo=timezone.utc))[0]
        self.store.ensure_slot(spec)
        self.store.update_slot(spec["id"], assigned_project="slot_proj", status="READY")
        corpus_hit = select_topic_for_slot(self.root, prof, self.store, discover_fn=lambda root, api_key="": {"candidates": [
            {"question": "Why do my brakes squeal in the morning", "score": 1.0, "source": "fake"}]})
        self.assertFalse(corpus_hit["ok"])
        self.assertEqual(corpus_hit["code"], "NO_UNIQUE_TOPICS")


class ApiStateTests(EngineBase):
    """Profile state semantics through the real FastAPI routes (module globals patched to the temp store/engine)."""

    def _client(self):
        import ui.backend.app as backend

        self._patches = [patch.object(backend, "automation_store", self.store), patch.object(backend, "automation_engine", self.engine)]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])
        return TestClient(backend.app)

    def _create(self, client, **extra):
        r = client.post("/api/automation/profiles", json={"name": "State Test", **extra}, headers=ORIGIN)
        self.assertEqual(r.status_code, 201)
        return r.json()

    def test_create_and_patch_cannot_enable(self) -> None:
        c = self._client()
        prof = self._create(c, enabled=True, paused=True)
        self.assertFalse(prof["enabled"])
        self.assertFalse(prof["paused"])
        r = c.patch(f"/api/automation/profiles/{prof['id']}", json={"enabled": True, "name": "State Test 2"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["enabled"])
        self.assertEqual(r.json()["name"], "State Test 2")

    def test_every_transition(self) -> None:
        c = self._client()
        pid = self._create(c)["id"]
        state = lambda: {k: self.store.get_profile(pid)[k] for k in ("enabled", "paused")}  # noqa: E731
        self.assertEqual(state(), {"enabled": False, "paused": False})  # disabled
        r = c.post(f"/api/automation/profiles/{pid}/resume", headers=ORIGIN)
        self.assertEqual(r.status_code, 409)
        self.assertIn("disabled", r.json()["detail"])
        self.assertEqual(state(), {"enabled": False, "paused": False})  # resume never enables
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/pause", headers=ORIGIN).status_code, 409)  # nothing to pause
        self.assertEqual(state(), {"enabled": False, "paused": False})
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN).status_code, 200)
        self.assertEqual(state(), {"enabled": True, "paused": False})  # active
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/pause", headers=ORIGIN).status_code, 200)
        self.assertEqual(state(), {"enabled": True, "paused": True})  # enabled, temporarily paused
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/resume", headers=ORIGIN).status_code, 200)
        self.assertEqual(state(), {"enabled": True, "paused": False})
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/pause", headers=ORIGIN).status_code, 200)
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/disable", headers=ORIGIN).status_code, 200)
        self.assertEqual(state(), {"enabled": False, "paused": False})  # disable clears both
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/resume", headers=ORIGIN).status_code, 409)
        self.assertEqual(state(), {"enabled": False, "paused": False})

    def test_run_now_refuses_disabled_and_paused(self) -> None:
        c = self._client()
        pid = self._create(c)["id"]
        with patch.object(self.engine, "tick", side_effect=AssertionError("tick must not run")):
            r = c.post(f"/api/automation/profiles/{pid}/run-now", headers=ORIGIN)
            self.assertEqual(r.status_code, 409)
            self.assertIn("Profile is disabled", r.json()["detail"])
            c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN)
            c.post(f"/api/automation/profiles/{pid}/pause", headers=ORIGIN)
            r = c.post(f"/api/automation/profiles/{pid}/run-now", headers=ORIGIN)
            self.assertEqual(r.status_code, 409)
            self.assertIn("Profile is paused", r.json()["detail"])
        self.assertFalse([e for e in self.store.list_events(limit=200) if e["event_type"] in ("manual_run_now",) or e["event_type"].startswith("topic")])
        c.post(f"/api/automation/profiles/{pid}/resume", headers=ORIGIN)
        with patch.object(self.engine, "tick", return_value={"status": "ok", "actions": []}) as tick:  # enabled + lock free: allowed
            r = c.post(f"/api/automation/profiles/{pid}/run-now", headers=ORIGIN)
        self.assertEqual(r.status_code, 200)
        tick.assert_called_once()

    def test_engine_tick_never_processes_disabled_or_paused_even_forced(self) -> None:
        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Forced"}))
        with patch.object(self.engine, "_advance_slot", side_effect=AssertionError("must not advance")):
            self.assertEqual(self.engine.tick(force_profile_id=prof["id"])["actions"], [])
            prof["enabled"], prof["paused"] = True, True
            self.store.save_profile(prof)
            self.assertEqual(self.engine.tick(force_profile_id=prof["id"])["actions"], [])
        self.assertEqual(self.store.list_slots(prof["id"]), [])

    def test_calendar_and_slots_get_are_side_effect_free(self) -> None:
        c = self._client()
        pid = self._create(c)["id"]  # disabled
        db = self.store.db_path
        before, fp = _counts(db), hashlib.sha256(db.read_bytes()).hexdigest()
        r = c.get("/api/automation/calendar")
        self.assertEqual(r.status_code, 200)
        prev = [s for s in r.json()["slots"] if s.get("preview")]
        self.assertTrue(prev and all(s["profile_id"] == pid and s["status"] == "PREVIEW" for s in prev))
        self.assertEqual(c.get("/api/automation/slots").json(), [])
        ov = c.get("/api/automation").json()
        self.assertTrue(ov["previewSlots"] and all(s["preview"] for s in ov["previewSlots"]))
        self.assertEqual(_counts(db), before)
        self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(), fp)
        c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN)  # an explicit action materializes slots
        n = _counts(db)["slots"]
        self.assertGreater(n, 0)
        c.get("/api/automation/calendar")
        c.get("/api/automation/slots")
        self.assertEqual(_counts(db)["slots"], n)

    def test_archive_profile_safety_and_audit(self) -> None:
        c = self._client()
        pid = self._create(c)["id"]
        c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN)
        slots = self.store.list_slots(pid)
        # 1) refused while a slot is publishing
        self.store.update_slot(slots[0]["id"], status="PUBLISHING")
        self.assertEqual(c.delete(f"/api/automation/profiles/{pid}", headers=ORIGIN).status_code, 409)
        self.store.update_slot(slots[0]["id"], status="PLANNED")
        # 2) refused while a heavy job runs / lock state unknown
        with patch.object(self.engine, "heavy_job_state", return_value=(True, "Unable to verify factory job lock (test).")):
            r = c.delete(f"/api/automation/profiles/{pid}", headers=ORIGIN)
            self.assertEqual(r.status_code, 409)
            self.assertIn("Unable to verify", r.json()["detail"])
        # 3) refused while an assigned project has an ambiguous upload attempt
        self.store.update_slot(slots[1]["id"], assigned_project="amb_proj", status="READY")
        self.attempts_by_slug["amb_proj"] = {"id": "a1", "slug": "amb_proj", "status": "uploading"}
        self.assertEqual(c.delete(f"/api/automation/profiles/{pid}", headers=ORIGIN).status_code, 409)
        self.attempts_by_slug.pop("amb_proj")
        # 4) archive: projects / publish history / queue untouched, audit kept
        proj = P13._create_ready_project(self.root, "kept_proj", state="ready_to_upload")
        (self.root / "ui" / "backend" / "data" / "publish-history.json").write_text("[]", encoding="utf-8")
        watched = [f for f in (self.root / "projects").rglob("*") if f.is_file()] + list((self.root / "queue").rglob("*.json")) + \
                  [self.root / "ui" / "backend" / "data" / "publish-history.json"]
        before = {str(f): hashlib.sha256(f.read_bytes()).hexdigest() for f in watched}
        events_before = len(self.store.list_events(limit=500))
        r = c.delete(f"/api/automation/profiles/{pid}", headers=ORIGIN)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["profile"]["archived_at"])
        self.assertFalse(r.json()["profile"]["enabled"])
        self.assertEqual(c.get("/api/automation/profiles").json(), [])  # hidden from active list
        self.assertEqual([p["id"] for p in c.get("/api/automation/profiles?include_archived=true").json()], [pid])
        kept = self.store.list_slots(pid)
        self.assertEqual(len(kept), len(slots))  # slot rows retained for audit
        self.assertTrue(all(s["status"] == "SKIPPED" for s in kept))
        self.assertGreater(len(self.store.list_events(limit=500)), events_before)
        self.assertEqual({str(f): hashlib.sha256(f.read_bytes()).hexdigest() for f in watched}, before)
        self.assertTrue(proj.dir.exists())
        self.assertEqual(c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN).status_code, 404)  # archived: no actions
        archived_event = next(e for e in self.store.list_events(limit=50) if e["event_type"] == "profile_archived")
        self.assertEqual(archived_event["actor"], "Human Operator")

    def test_unreadable_lock_is_busy_and_blocks_run_now(self) -> None:
        c = self._client()
        pid = self._create(c)["id"]
        c.post(f"/api/automation/profiles/{pid}/enable", headers=ORIGIN)
        lock = self.root / "queue" / "autopilot.lock"
        for garbage in ("{not json", json.dumps(["list"]), json.dumps({"pid": "abc"}), json.dumps({"command": "no pid"})):
            lock.write_text(garbage, encoding="utf-8")
            busy, why = self.engine.heavy_job_state()
            self.assertTrue(busy, garbage)
            self.assertIn("Unable to verify factory job lock", why)
            with patch.object(self.engine, "_advance_slot", side_effect=AssertionError("must not start")):
                r = c.post(f"/api/automation/profiles/{pid}/run-now", headers=ORIGIN)
                self.assertEqual(r.status_code, 409)
                self.assertIn("Unable to verify factory job lock", r.json()["detail"])
                res = self.engine.tick(force_profile_id=pid)
                self.assertEqual(res["status"], "deferred_heavy_job")
        deferred = [e for e in self.store.list_events(limit=50) if e["event_type"] == "scheduler_deferred"]
        self.assertTrue(deferred and "Unable to verify factory job lock" in deferred[0]["message"])
        lock.write_text(json.dumps({"pid": 999999, "command": "gone"}), encoding="utf-8")  # determinable: dead owner = stale lock
        self.assertFalse(self.engine.heavy_job_state()[0])
        lock.unlink()
        self.assertEqual(self.engine.heavy_job_state(), (False, ""))


class IdentityTests(EngineBase):
    def test_human_operator_default_and_identity_separation(self) -> None:
        import ui.backend.app as backend

        self.assertEqual(backend.ReviewIn().reviewer, "Human Operator")
        self.assertEqual(backend.ReviewIn(reviewer="   ").reviewer, "Human Operator")
        self.assertEqual(backend.ReviewIn(reviewer="Tyler").reviewer, "Tyler")  # an explicit name is kept
        with self.assertRaises(ValueError):
            backend.ReviewIn(reviewer=AUTOMATION_REVIEWER)  # a human action can never claim the automation identity
        root = self.root
        (root / "projects" / "test_project").mkdir(parents=True)
        (root / "projects" / "test_project" / "topic.json").write_text("{}", encoding="utf-8")
        with patch.object(backend, "ROOT", root), patch.object(backend, "_run_cli", return_value={"ok": True}) as runner, \
                patch.object(backend.jobs, "ensure_idle", return_value=None):
            r = TestClient(backend.app).post("/api/projects/test_project/approve-script", json={}, headers=ORIGIN)
        self.assertEqual(r.status_code, 200)
        argv = runner.call_args.args[0]
        self.assertIn("Human Operator", argv)
        self.assertNotIn("Tyler", argv)

    def test_automated_approval_identity(self) -> None:
        self.assertEqual(AUTOMATION_REVIEWER, "YouTubeFactory Automation")
        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Full", "mode": "FULL_AUTOMATION",
                                                                        "gates": {"auto_script_approval": True}}))
        P13._create_ready_project(self.root, "auto_proj", state="review")
        res = evaluate_auto_script_approval(self.root, "auto_proj", prof, self.store)
        self.assertTrue(res["approved"])
        approval = json.loads((self.root / "projects" / "auto_proj" / "approval.json").read_text(encoding="utf-8"))
        self.assertEqual(approval["reviewer"], "YouTubeFactory Automation")
        self.assertNotIn(approval["reviewer"], ("Tyler", "Human Operator"))

    def test_saas_standard_tolerates_a_near_miss_word_count_only(self) -> None:
        """FaceFree (saas_standard) accepts a script slightly off its word target; automation and wild misses still stop."""
        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Full", "mode": "FULL_AUTOMATION",
                                                                        "gates": {"auto_script_approval": True}}))
        for slug, words, mode, approved in (("near_auto", 2100, "full_automation", False), ("near_saas", 2100, "saas_standard", True),
                                            ("far_saas", 2400, "saas_standard", False), ("short_saas", 600, "saas_standard", False)):
            p = P13._create_ready_project(self.root, slug, state="review")
            p.write("script.json", {**p.read("script.json"), "word_count": words})   # target range is 800-2000
            res = evaluate_auto_script_approval(self.root, slug, prof, self.store, approval_mode=mode)
            self.assertEqual(res["approved"], approved, (slug, res.get("reason")))
            if not approved:
                self.assertIn("word count", res["reason"])


if __name__ == "__main__":
    unittest.main()
