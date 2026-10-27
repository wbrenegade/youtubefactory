"""Phase 14: Simple Creator Mode + YouTube analytics.

Every test runs against a temporary factory root with FAKE YouTube Data/Analytics clients and a FAKE pipeline. No network, no
Google/OpenAI calls, no real OAuth, and the production databases (ui/backend/data/automation.db / analytics.db) are never opened.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

import ui.backend.app as backend
import ui.backend.creator as creator
from scripts.youtube_factory.core import state as S
from scripts.youtube_factory.core.autopilot import Queue
from scripts.youtube_factory.core.pipeline import RunResult
from scripts.youtube_factory.phase3.project import Project
from tests.test_phase13_automation import _create_ready_project, _init_temp_factory, _mark_rendered
from ui.backend import analytics as A
from ui.backend.automation import AutomationStore, select_topic_for_slot, validate_and_normalize_profile

CH = "UCWlvSA0Pl8dR5vcouJv0l0g"
NOW = datetime(2026, 10, 21, 18, 0, tzinfo=timezone.utc)
ORIGIN = {"Origin": "http://127.0.0.1:8765"}
REAL_ROOT = Path(__file__).resolve().parents[1]
PROD_ANALYTICS = REAL_ROOT / "ui" / "backend" / "data" / "analytics.db"


def _prod_state() -> tuple[bool, float | None]:
    return PROD_ANALYTICS.exists(), (PROD_ANALYTICS.stat().st_mtime if PROD_ANALYTICS.exists() else None)


PROD_BEFORE = _prod_state()


def _factory(root: Path, *, spend: float = 0.25) -> None:
    _init_temp_factory(root, lifetime_spend=spend)
    (root / "secrets").mkdir(exist_ok=True)
    (root / "data" / "publishing" / "credentials_profiles.json").write_text(json.dumps({"profiles": {"default": {
        "client_secrets": "secrets/youtube_oauth_client.json", "token": "secrets/youtube_token.json",
        "authenticated_channel_id": CH, "authenticated_channel_title": "Before You Replace It"}}}), encoding="utf-8")
    (root / "secrets" / "youtube_oauth_client.json").write_text(json.dumps({"installed": {"client_id": "fake-client-id", "client_secret": "FAKE-CLIENT-SECRET"}}), encoding="utf-8")
    (root / "secrets" / "youtube_token.json").write_text(json.dumps({"token": "UPLOAD-ACCESS-TOKEN-SECRET", "refresh_token": "UPLOAD-REFRESH-SECRET",
                                                                     "scopes": [A.UPLOAD_SCOPE, A.YT_READONLY_SCOPE]}), encoding="utf-8")


def _authorize_analytics(root: Path) -> None:
    path = A.analytics_token_path(root, "default")
    path.write_text(json.dumps({"token": "ANALYTICS-ACCESS-SECRET", "refresh_token": "ANALYTICS-REFRESH-SECRET", "scopes": A.ANALYTICS_SCOPES}), encoding="utf-8")


# ---------------------------------------------------------------- fake YouTube APIs

class FakeYouTube:
    """Deterministic stand-in for GoogleYouTubeClient. `videos` maps id -> spec; per-day metrics come from the spec."""

    def __init__(self, videos: dict[str, dict[str, Any]], *, channel_id: str = CH, fail: Exception | None = None,
                 missing_metrics: tuple[str, ...] = ()):
        self.spec = videos
        self.channel_id = channel_id
        self.fail = fail
        self.missing = missing_metrics
        self.calls: list[tuple[str, Any]] = []

    def my_channel(self) -> dict[str, Any]:
        self.calls.append(("channel", None))
        if self.fail:
            raise self.fail
        return {"id": self.channel_id, "title": "Before You Replace It", "subscriberCount": 1200, "viewCount": 54321,
                "videoCount": len(self.spec), "uploadsPlaylistId": "UUfake"}

    def upload_ids(self, playlist_id: str, limit: int = 500) -> list[str]:
        return list(self.spec)

    def videos(self, ids: list[str]) -> list[dict[str, Any]]:
        out = []
        for vid in ids:
            s = self.spec[vid]
            out.append({"id": vid, "title": s["title"], "publishedAt": s["published"].isoformat().replace("+00:00", "Z"),
                        "durationSeconds": s.get("duration", 480), "privacyStatus": s.get("privacy", "public"),
                        "viewCount": s.get("views_total", 1000), "likeCount": s.get("likes", 40), "commentCount": s.get("comments", 5)})
        return out

    def daily_report(self, start: str, end: str, *, video_id: str | None = None) -> dict[str, Any]:
        self.calls.append(("report", (start, end, video_id)))
        metrics = [m for m in A.METRICS if m not in self.missing]
        headers = [{"name": "day"}] + [{"name": m} for m in metrics]
        rows = []
        d, last = date.fromisoformat(start), date.fromisoformat(end)
        while d <= last:
            vals = self._day(d, video_id)
            if vals is not None:
                rows.append([d.isoformat()] + [vals[m] for m in metrics])
            d += timedelta(days=1)
        return {"columnHeaders": headers, "rows": rows}

    def _day(self, d: date, video_id: str | None) -> dict[str, Any] | None:
        specs = [self.spec[video_id]] if video_id else list(self.spec.values())
        total = {m: 0.0 for m in A.METRICS}
        any_live = False
        for s in specs:
            if d < s["published"].date():
                continue
            any_live = True
            v = s.get("per_day", 10)
            total["views"] += v
            total["estimatedMinutesWatched"] += v * s.get("avd", 200) / 60
            total["averageViewDuration"] = s.get("avd", 200)
            total["averageViewPercentage"] = s.get("pct", 45)
            total["likes"] += s.get("likes_per_day", 1)
            total["comments"] += 0
            total["subscribersGained"] += s.get("subs_per_day", 1)
            total["subscribersLost"] += 0
        if video_id and not any_live:
            return None
        return total


def _vid(title: str, days_ago: int, **kw: Any) -> dict[str, Any]:
    return {"title": title, "published": NOW - timedelta(days=days_ago), **kw}


class AnalyticsBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        _factory(self.root)
        self.store = A.AnalyticsStore(self.root / "ui" / "backend" / "data" / "analytics.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def engine(self, client: FakeYouTube, *, now: datetime = NOW) -> A.AnalyticsSyncEngine:
        return A.AnalyticsSyncEngine(self.root, self.store, client_factory=lambda root, ch: client, now_fn=lambda: now,
                                     history_fn=lambda root: [])


# ---------------------------------------------------------------- import / storage / latency

class AnalyticsImportTests(AnalyticsBase):
    def test_channel_and_video_public_import(self) -> None:
        yt = FakeYouTube({"vidA111111": _vid("Why does my car shake when braking?", 20, duration=464),
                          "vidB222222": _vid("P0420 Code: What to Check", 40, duration=700)})
        res = self.engine(yt).sync(CH, "public")
        self.assertTrue(res["ok"], res)
        ch = self.store.get_channel(CH)
        self.assertEqual(ch["subscriber_count"], 1200)
        vids = {v["video_id"]: v for v in self.store.videos(CH)}
        self.assertEqual(set(vids), {"vidA111111", "vidB222222"})
        self.assertEqual(vids["vidA111111"]["topic_type"], "symptom")
        self.assertEqual(vids["vidA111111"]["topic_family"], "brakes")
        self.assertEqual(vids["vidB222222"]["topic_type"], "diagnostic_code")
        self.assertEqual(vids["vidA111111"]["length_bucket"], "6–8 min")
        self.assertEqual(vids["vidB222222"]["length_bucket"], "Over 10 min")

    def test_video_processed_import_and_daily_snapshots(self) -> None:
        yt = FakeYouTube({"vidA111111": _vid("Car clicks but won't start", 10, per_day=20)})
        eng = self.engine(yt)
        self.assertTrue(eng.sync(CH, "all")["ok"])
        rows = self.store.daily("video_daily", "video_id", "vidA111111")
        self.assertEqual(rows[0]["day"], (NOW - timedelta(days=10)).date().isoformat())
        self.assertEqual(rows[-1]["day"], "2026-10-20")  # through yesterday
        self.assertTrue(all(r["views"] == 20 for r in rows))
        # a second public sync later adds a second stats snapshot; daily rows are upserted, never duplicated
        later = self.engine(yt, now=NOW + timedelta(hours=5))
        later.sync(CH, "all")
        self.assertEqual(len(self.store.stat_snapshots("vidA111111")), 2)
        self.assertEqual(len(self.store.daily("video_daily", "video_id", "vidA111111")), len(rows))
        with self.store._connect() as conn:
            snaps = conn.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0]
        self.assertEqual(snaps, 2)

    def test_latency_handling_marks_recent_days_provisional(self) -> None:
        yt = FakeYouTube({"vidA111111": _vid("Brakes squeal when stopping", 12)})
        res = self.engine(yt).sync(CH, "all")
        rows = {r["day"]: r for r in self.store.daily("channel_daily", "channel_id", CH)}
        self.assertTrue(rows["2026-10-20"]["provisional"])
        self.assertTrue(rows["2026-10-19"]["provisional"])
        self.assertFalse(rows["2026-10-18"]["provisional"])
        self.assertEqual(res["processed"]["processedThrough"], "2026-10-18")
        self.assertEqual(self.store.last_day("channel_daily", "channel_id", CH), "2026-10-18")
        # the next processed sync re-reads the provisional window (last final day minus the latency window)
        yt.calls.clear()
        self.engine(yt, now=NOW + timedelta(days=1)).sync(CH, "processed")
        starts = [c[1][0] for c in yt.calls if c[0] == "report" and c[1][2] is None]
        self.assertEqual(starts, ["2026-10-15"])
        self.assertIn("48–72 hours", A.LATENCY_NOTE)

    def test_missing_metrics_stay_none(self) -> None:
        yt = FakeYouTube({"vidA111111": _vid("Car pulls to one side while driving", 10)}, missing_metrics=("averageViewPercentage", "comments"))
        self.engine(yt).sync(CH, "all")
        r = self.store.daily("video_daily", "video_id", "vidA111111")[0]
        self.assertIsNone(r["avg_view_pct"])
        self.assertIsNone(r["comments"])
        summary = A.summarize_rows(self.store.daily("video_daily", "video_id", "vidA111111"))
        self.assertIsNone(summary["avgViewPct"])
        self.assertIsNotNone(summary["views"])

    def test_date_ranges(self) -> None:
        today = NOW.date()
        self.assertEqual(A.range_start("7", today), "2026-10-14")
        self.assertEqual(A.range_start("28", today), "2026-09-23")
        self.assertEqual(A.range_start("90", today), "2026-07-23")
        self.assertIsNone(A.range_start("lifetime", today))
        yt = FakeYouTube({"vidA111111": _vid("Car AC blowing warm air", 60, per_day=5)})
        self.engine(yt).sync(CH, "all")
        last7 = self.store.daily("channel_daily", "channel_id", CH, A.range_start("7", today))
        lifetime = self.store.daily("channel_daily", "channel_id", CH)
        self.assertEqual(len(last7), 7)
        self.assertEqual(A.summarize_rows(last7)["views"], 35)
        self.assertGreater(len(lifetime), 50)


# ---------------------------------------------------------------- labels, insights, alerts

class PerformanceTests(AnalyticsBase):
    def _peers(self, n: int = 4, per_day: int = 10, days_ago: int = 60) -> dict[str, dict[str, Any]]:
        names = ["Car clicks but won't start", "Brakes squeal when stopping", "Car AC blowing warm air", "Burning oil smell after driving",
                 "Car pulls to one side while driving", "Sweet smell from the car vents"]
        return {f"peer{i}xxxxx": _vid(names[i], days_ago + i, per_day=per_day) for i in range(n)}

    def test_new_video_with_insufficient_data_is_too_early(self) -> None:
        spec = {**self._peers(), "newv111111": _vid("Grinding noise when turning the steering wheel", 2, per_day=500)}
        self.engine(FakeYouTube(spec)).sync(CH, "all")
        v = self.store.video("newv111111")
        perf = A.classify_performance(self.store, v, self.store.videos(CH), now=NOW)
        self.assertEqual(perf["label"], "Too Early To Judge")

    def test_too_few_comparable_videos_is_too_early(self) -> None:
        spec = {**self._peers(n=2), "vidx111111": _vid("Car hesitates when accelerating", 20, per_day=100)}
        self.engine(FakeYouTube(spec)).sync(CH, "all")
        perf = A.classify_performance(self.store, self.store.video("vidx111111"), self.store.videos(CH), now=NOW)
        self.assertEqual(perf["label"], "Too Early To Judge")
        self.assertIn("Fewer than", perf["reason"])

    def test_performance_classification(self) -> None:
        spec = {**self._peers(), "strong1111": _vid("Coolant level keeps dropping", 20, per_day=30),
                "weak111111": _vid("Key fob stopped working", 21, per_day=3), "avg1111111": _vid("Rough idle when stopped", 22, per_day=11)}
        self.engine(FakeYouTube(spec)).sync(CH, "all")
        vids = self.store.videos(CH)
        label = lambda vid: A.classify_performance(self.store, self.store.video(vid), vids, now=NOW)["label"]  # noqa: E731
        self.assertEqual(label("strong1111"), "Strong Performer")
        self.assertEqual(label("weak111111"), "Underperforming")
        self.assertEqual(label("avg1111111"), "Average")

    def test_insights_need_enough_data(self) -> None:
        self.engine(FakeYouTube(self._peers(n=3))).sync(CH, "all")
        ins = self.store.insights(CH)
        self.assertEqual([i["kind"] for i in ins], ["insufficient_data"])
        self.assertIn("Not enough published data", ins[0]["text"])

    def test_insight_generation_uses_associative_language(self) -> None:
        spec = {
            "sym1xxxxxx": _vid("Car clicks but won't start", 40, avd=320), "sym2xxxxxx": _vid("Brakes squeal when stopping", 45, avd=300),
            "sym3xxxxxx": _vid("Steering wheel shakes at highway speed", 50, avd=310),
            "cod1xxxxxx": _vid("P0420 code: what to check", 41, avd=150), "cod2xxxxxx": _vid("P0300 code meaning", 46, avd=140),
            "cod3xxxxxx": _vid("P0171 code system too lean", 51, avd=160),
        }
        self.engine(FakeYouTube(spec)).sync(CH, "all")
        ins = self.store.insights(CH)
        cmp_ = [i for i in ins if i["kind"] == "comparison" and i["key"] == "topic_type:avgViewDuration"]
        self.assertEqual(len(cmp_), 1, ins)
        text = cmp_[0]["text"]
        self.assertIn("symptom videos currently correlate with higher average view duration than diagnostic code videos", text.lower())
        self.assertIn("not proof of cause", text)
        self.assertEqual(cmp_[0]["evidence"]["bestN"], 3)

    def test_alerts_are_data_based_and_not_repeated(self) -> None:
        spec = {**self._peers(), "strong1111": _vid("Coolant level keeps dropping", 14, per_day=40)}
        eng = self.engine(FakeYouTube(spec))
        eng.sync(CH, "all")
        eng.after_sync(CH)
        eng.after_sync(CH)
        keys = [a["alert_key"] for a in self.store.alerts(CH)]
        self.assertEqual(keys.count("strong:strong1111"), 1)
        self.assertEqual(len(keys), len(set(keys)))


# ---------------------------------------------------------------- topic feedback

class FeedbackTests(AnalyticsBase):
    def _seed(self) -> None:
        spec = {
            "cod1xxxxxx": _vid("P0420 code: what to check", 40, per_day=60), "cod2xxxxxx": _vid("P0300 code meaning", 45, per_day=55),
            "cod3xxxxxx": _vid("P0171 code system too lean", 50, per_day=65),
            "brk1xxxxxx": _vid("Brakes squeal when stopping", 41, per_day=10), "brk2xxxxxx": _vid("Brakes grinding when stopping", 46, per_day=12),
            "brk3xxxxxx": _vid("Why does my car shake when braking?", 51, per_day=8),
        }
        self.engine(FakeYouTube(spec)).sync(CH, "all")

    def test_feedback_disabled_by_default(self) -> None:
        self._seed()
        self.assertFalse(self.store.settings()["usePerformanceFeedback"])
        cands = [{"question": "Brake pedal feels soft", "score": 80}, {"question": "P0455 code: EVAP leak", "score": 70}]
        self.assertIs(A.apply_performance_feedback(cands, self.store, CH), cands)
        self.assertEqual(A.feedback_adjustment(self.store, CH, "P0455 code: EVAP leak"), 0.0)

    def test_feedback_scoring_when_enabled_is_bounded_and_preserves_scores(self) -> None:
        self._seed()
        self.store.update_settings(usePerformanceFeedback=True)
        sig = {s["key"]: s for s in A.topic_signals(self.store, CH, now=NOW)}
        self.assertGreater(sig["family:codes"]["lift"], 0)
        self.assertLess(sig["family:brakes"]["lift"], 0)
        self.assertTrue(all(abs(s["lift"]) <= A.FEEDBACK_MAX_LIFT for s in sig.values()))
        cands = [{"question": "Why do my brakes squeal in the rain?", "score": 80}, {"question": "P0455 code: EVAP leak", "score": 75}]
        ranked = A.apply_performance_feedback(cands, self.store, CH)
        self.assertEqual(ranked[0]["question"], "P0455 code: EVAP leak")
        self.assertEqual(ranked[0]["score"], 75)  # original score untouched
        self.assertLessEqual(ranked[0]["performance_feedback"]["lift"], A.FEEDBACK_MAX_LIFT)
        # a large score gap is never overturned by feedback (bounded input, not the decider)
        far = [{"question": "Why do my brakes squeal in the rain?", "score": 95}, {"question": "P0455 code: EVAP leak", "score": 60}]
        self.assertEqual(A.apply_performance_feedback(far, self.store, CH)[0]["score"], 95)

    def test_automation_topic_selection_unchanged_when_feedback_off(self) -> None:
        self._seed()
        store = AutomationStore(self.root / "ui" / "backend" / "data" / "automation.db")
        prof = validate_and_normalize_profile({"name": "BYRI", "channel_id": CH, "topic_strategy": "AUTO_DISCOVERY"})
        cands = {"candidates": [{"question": "Why do my brakes squeal in the rain?", "score": 80}, {"question": "What does code P0455 mean?", "score": 75}]}
        res = select_topic_for_slot(self.root, prof, store, discover_fn=lambda root, api_key="": json.loads(json.dumps(cands)))
        self.assertEqual(res["queue_item"]["idea"], "Why do my brakes squeal in the rain?")
        # ON: analytics may re-order already-eligible candidates (duplicate checks still run on the result)
        self.store.update_settings(usePerformanceFeedback=True)
        res2 = select_topic_for_slot(self.root, prof, store, discover_fn=lambda root, api_key="": json.loads(json.dumps(cands)))
        self.assertEqual(res2["queue_item"]["idea"], "What does code P0455 mean?")


# ---------------------------------------------------------------- sync errors, scheduling, OAuth

class SyncAndAuthTests(AnalyticsBase):
    def test_sync_error_backoff_and_retry(self) -> None:
        bad = FakeYouTube({}, fail=RuntimeError("HttpError 403 accessNotConfigured: YouTube Analytics API has not been used in project"))
        r1 = self.engine(bad).sync(CH, "all")
        self.assertFalse(r1["ok"])
        self.assertIn("not enabled", r1["error"])
        st = self.store.sync_state(CH)
        self.assertEqual(st["consecutiveFailures"], 1)
        self.assertEqual(st["nextPublicSync"], A.iso(NOW + timedelta(minutes=30)))
        self.engine(bad, now=NOW + timedelta(minutes=31)).sync(CH, "all")
        st = self.store.sync_state(CH)
        self.assertEqual(st["consecutiveFailures"], 2)
        self.assertEqual(st["nextPublicSync"], A.iso(NOW + timedelta(minutes=31 + 60)))
        self.assertEqual(len([a for a in self.store.alerts(CH) if a["alert_key"].startswith("sync_failed")]), 1)  # no alert spam
        self.assertEqual([s["status"] for s in self.store.sync_log(CH)][:1], ["error"])
        ok = self.engine(FakeYouTube({"vidA111111": _vid("Car clicks but won't start", 9)}), now=NOW + timedelta(hours=3)).sync(CH, "all")
        self.assertTrue(ok["ok"])
        st = self.store.sync_state(CH)
        self.assertEqual((st["consecutiveFailures"], st["lastError"], st["lastResult"]), (0, None, "ok"))

    def test_wrong_channel_authorization_is_refused(self) -> None:
        res = self.engine(FakeYouTube({}, channel_id="UCsomeoneElse")).sync(CH, "public")
        self.assertFalse(res["ok"])
        self.assertIsNone(self.store.get_channel(CH))

    def test_background_sync_waits_for_first_manual_sync(self) -> None:
        _authorize_analytics(self.root)
        yt = FakeYouTube({"vidA111111": _vid("Car clicks but won't start", 9)})
        eng = self.engine(yt)
        self.assertEqual(eng.due(CH), [])
        self.assertEqual(eng.tick(), [])
        self.assertEqual(yt.calls, [])  # nothing synced automatically before the user's first sync
        eng.sync(CH, "public", trigger="manual")
        self.assertTrue(self.store.sync_state(CH)["autoSyncEnabled"])
        later = self.engine(yt, now=NOW + timedelta(hours=A.PUBLIC_SYNC_HOURS, minutes=1))
        self.assertIn("public", later.due(CH))

    def test_oauth_scope_detection_never_exposes_secrets(self) -> None:
        ch = A.configured_channels(self.root)[0]
        st = A.auth_status(self.root, ch)
        self.assertTrue(st["uploadToken"]["exists"])
        self.assertTrue(st["uploadToken"]["hasUpload"])
        self.assertTrue(st["uploadToken"]["hasReadonly"])
        self.assertFalse(st["uploadToken"]["hasAnalytics"])
        self.assertFalse(st["analyticsAuthorized"])
        self.assertTrue(st["needsConnection"])
        self.assertIn("yt-analytics.readonly", st["message"])
        _authorize_analytics(self.root)
        st2 = A.auth_status(self.root, ch)
        self.assertTrue(st2["analyticsAuthorized"])
        dumped = json.dumps([st, st2])
        for secret in ("UPLOAD-ACCESS-TOKEN-SECRET", "UPLOAD-REFRESH-SECRET", "ANALYTICS-ACCESS-SECRET", "FAKE-CLIENT-SECRET", "fake-client-id"):
            self.assertNotIn(secret, dumped)

    def test_connect_flow_verifies_channel_and_never_touches_upload_token(self) -> None:
        upload = self.root / "secrets" / "youtube_token.json"
        before = hashlib.sha256(upload.read_bytes()).hexdigest()

        class FakeCreds:
            scopes = A.ANALYTICS_SCOPES

            def to_json(self) -> str:
                return json.dumps({"token": "NEW", "scopes": A.ANALYTICS_SCOPES})

        class FakeFlow:
            def run_local_server(self, **kw: Any) -> FakeCreds:
                return FakeCreds()

        ch = A.configured_channels(self.root)[0]
        wrong = A.ConnectManager(self.root, flow_factory=lambda path, scopes: FakeFlow(), channel_fetcher=lambda c: {"id": "UCother", "title": "Other"})
        wrong.start(ch, run_async=False)
        self.assertEqual(wrong.status()["status"], "failed")
        self.assertFalse(A.analytics_token_path(self.root, "default").exists())
        right = A.ConnectManager(self.root, flow_factory=lambda path, scopes: FakeFlow(), channel_fetcher=lambda c: {"id": CH, "title": "BYRI"})
        right.start(ch, run_async=False)
        self.assertEqual(right.status()["status"], "connected")
        self.assertTrue(A.auth_status(self.root, ch)["analyticsAuthorized"])
        self.assertEqual(hashlib.sha256(upload.read_bytes()).hexdigest(), before)


# ---------------------------------------------------------------- creator mode (topics, generation, videos)

def _fake_pipeline(outcomes: list[str]):
    """Replacement for core.pipeline.run_pipeline. Each call consumes one outcome:
    'to_review' (writes the research/script/visual/render artifacts, state -> review), 'to_ready' (state -> ready_to_upload,
    only if the script approval is valid), 'coverage' (coverage gate not met), 'ai_visual' (to_review with an AI image)."""
    calls: list[str] = []

    def run(settings: Any, project: Project, *, allow_paid: bool, progress: Any = print, stages: Any = None, max_steps: int = 20) -> RunResult:
        assert allow_paid  # Standard Generation runs paid stages within the project budget
        outcome = outcomes.pop(0) if outcomes else "noop"
        calls.append(outcome)
        topic = project.read("topic.json")
        if outcome in ("to_review", "ai_visual", "warnings", "safety"):
            _create_ready_project(settings.root, project.slug, state="review", ai_visual=outcome == "ai_visual",
                                  warning_flags=2 if outcome == "warnings" else 0)
            if outcome == "safety":
                project.write("flags.json", [{"id": "S1", "severity": "warn", "kind": "safety_hazard", "where": "s1", "message": "Hazard"}])
            project.write("topic.json", topic)
            project.path("final_narration_review.txt").write_text("INTRO\n\nTest narration.\n", encoding="utf-8")
            return RunResult(project.slug, "review", "HUMAN GATE: approve the script", ["script $0.10"])
        if outcome == "to_ready":
            project.check_render_allowed()
            _mark_rendered(project)
            return RunResult(project.slug, "ready_to_upload", "HUMAN GATE: accept-render", ["rendered + QC passed"])
        if outcome == "coverage":
            return RunResult(project.slug, "researching", "coverage gate not met: no tier 1 source", ["research $0.05"])
        return RunResult(project.slug, S.resume_point(project), "step limit reached", [])

    run.calls = calls  # type: ignore[attr-defined]
    return run


class CreatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        _factory(self.root)
        self.jobs = backend.JobManager(self.root)
        # The temp .env sets the $5 lifetime cap; a live YTF_MAX_SPEND_USD in the machine's environment would win over it.
        env = {k: v for k, v in os.environ.items() if k != "YTF_MAX_SPEND_USD"}
        self.patches = [patch.object(backend, "ROOT", self.root), patch.object(backend, "jobs", self.jobs),
                        patch.object(backend, "automation_engine", None), patch.dict(os.environ, env, clear=True)]
        for p in self.patches:
            p.start()
        self.client = TestClient(backend.app)

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _wait_job(self) -> dict[str, Any]:
        for _ in range(400):
            if not self.jobs.active:
                break
            time.sleep(0.02)
        return self.jobs.list()[0]

    def _queue(self, idea: str) -> str:
        q = Queue(self.root)
        rec = q.add(idea, domain="automotive")
        q.save()
        return rec["id"]

    def _used_brake_project(self) -> None:
        qid = self._queue("Why does my car shake when braking?")
        proj = _create_ready_project(self.root, "brake_proj", state="ready_to_upload")
        proj.write("topic.json", {"question": "Why does my car shake when braking?", "domain": "automotive", "theme": "workshop_slate"})
        proj.write("video_acceptance.json", {"decision": "accepted", "reviewer": "Human Operator", "published": False})
        q = Queue(self.root)
        rec = q.find(qid)
        rec["project_slug"] = "brake_proj"
        q.set_status(rec, "completed")
        q.save()

    def test_topic_library_sources_statuses_and_concept_dedupe(self) -> None:
        self._used_brake_project()
        self._queue("Why does my car pull to the left?")
        (self.root / "data" / "curated_topics.json").write_text(json.dumps({"topics": [
            {"question": "Car shakes when braking", "usefulness": 0.9}, {"question": "Sweet smell from the car vents", "usefulness": 0.8}]}), encoding="utf-8")
        topics = self.client.get("/api/creator/topics").json()
        by_title = {t["title"]: t for t in topics}
        brake = by_title["Why does my car shake when braking?"]
        self.assertEqual((brake["statusLabel"], brake["used"]), ("Already Used", True))
        self.assertEqual(by_title["Why does my car pull to the left?"]["statusLabel"], "Ready")
        self.assertIn("Sweet smell from the car vents", by_title)
        self.assertNotIn("Car shakes when braking", by_title)  # same problem as an already-used topic: hidden
        self.assertEqual(by_title["Sweet smell from the car vents"]["sourceLabel"], "Curated list")

    def test_create_topic_uses_existing_queue_and_warns_on_duplicates(self) -> None:
        self._used_brake_project()
        r = self.client.post("/api/creator/topics", json={"idea": "Why does my car hesitate when accelerating?", "channelId": CH}, headers=ORIGIN)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertTrue(r.json()["id"].startswith("queue:I"))
        self.assertTrue(any(x["idea"] == "Why does my car hesitate when accelerating?" for x in Queue(self.root).items))
        dup = self.client.post("/api/creator/topics", json={"idea": "Car shakes when braking", "channelId": CH}, headers=ORIGIN)
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(dup.json()["detail"]["code"], "DUPLICATE")
        ok = self.client.post("/api/creator/topics", json={"idea": "Car shakes when braking", "channelId": CH,
                                                           "allowDuplicateReason": "rear drum brakes only"}, headers=ORIGIN)
        self.assertEqual(ok.status_code, 201, ok.text)

    def test_generate_refuses_used_topic_without_confirmation(self) -> None:
        self._used_brake_project()
        r = self.client.post("/api/creator/generate", json={"topicId": "queue:I1", "channelId": CH}, headers=ORIGIN)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "ALREADY_USED")
        r2 = self.client.post("/api/creator/generate", json={"topicId": "queue:I1", "channelId": CH, "confirmDuplicate": True}, headers=ORIGIN)
        self.assertEqual(r2.status_code, 422)
        self.assertIsNone(self.jobs.active)

    def test_generate_refuses_when_busy_or_over_budget(self) -> None:
        qid = self._queue("Why does my car pull to the left?")
        self.jobs.active = "abc123abc123"
        try:
            r = self.client.post("/api/creator/generate", json={"topicId": f"queue:{qid}", "channelId": CH}, headers=ORIGIN)
            self.assertEqual(r.status_code, 409)
            self.assertIn("busy", r.json()["detail"])
        finally:
            self.jobs.active = None
        (self.root / "logs" / "llm_spend.json").write_text(json.dumps({"total_usd": 4.6, "calls": []}), encoding="utf-8")
        r = self.client.post("/api/creator/generate", json={"topicId": f"queue:{qid}", "channelId": CH}, headers=ORIGIN)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "BUDGET")

    def test_standard_generation_reaches_video_ready_and_stops_for_human(self) -> None:
        qid = self._queue("Why does my car pull to the left?")
        fake = _fake_pipeline(["to_review", "to_ready"])
        with patch("scripts.youtube_factory.core.pipeline.run_pipeline", fake):
            r = self.client.post("/api/creator/generate", json={"topicId": f"queue:{qid}", "channelId": CH}, headers=ORIGIN)
            self.assertEqual(r.status_code, 200, r.text)
            job = self._wait_job()
        self.assertEqual(job["status"], "completed", job)
        gen = self.client.get("/api/creator/generation/current").json()["generation"]
        self.assertEqual(gen["status"], "ready", gen)
        slug = gen["projectSlug"]
        self.assertTrue(all(s["state"] == "done" for s in gen["steps"]), gen["steps"])
        proj = Project(self.root, slug)
        approval = proj.read("approval.json")
        self.assertEqual(approval["reviewer"], creator.STANDARD_REVIEWER)  # never "YouTubeFactory Automation" nor a human name
        self.assertEqual(approval["approval_mode"], "standard_generation")
        self.assertEqual(proj.read("visuals/visual_approval.json")["reviewer"], creator.STANDARD_REVIEWER)
        self.assertIsNone(proj.read("video_acceptance.json", None))  # render acceptance stays human
        self.assertFalse((self.root / "ui" / "backend" / "data" / "publish-attempts.json").exists())  # nothing uploaded
        self.assertEqual(Queue(self.root).find(qid)["project_slug"], slug)
        self.assertEqual(proj.read("budget.json")["total"], 0.75)
        videos = self.client.get("/api/creator/videos").json()
        self.assertEqual([v["slug"] for v in videos["ready"]], [slug])
        self.assertEqual(videos["ready"][0]["statusLabel"], "Ready to Review")
        detail = self.client.get(f"/api/creator/videos/{slug}").json()
        self.assertTrue(detail["canAccept"])
        self.assertFalse(detail["accepted"])

    def test_unresolved_script_warnings_stop_cleanly_because_render_requires_resolution(self) -> None:
        qid = self._queue("Why does my car pull to the left?")
        with patch("scripts.youtube_factory.core.pipeline.run_pipeline", _fake_pipeline(["warnings", "to_ready"])) as fake:
            self.client.post("/api/creator/generate", json={"topicId": f"queue:{qid}"}, headers=ORIGIN)
            self._wait_job()
        gen = self.client.get("/api/creator/generation/current").json()["generation"]
        self.assertEqual(gen["status"], "needs_attention")
        self.assertEqual(gen["attention"]["kind"], "script_review")
        self.assertTrue(any("warning flag" in r for r in gen["attention"]["reasons"]), gen["attention"])
        self.assertEqual(fake.calls, ["warnings"])  # no approval was written and no render was attempted
        self.assertIsNone(Project(self.root, gen["projectSlug"]).read("approval.json", None))

    def test_standard_generation_stops_on_real_blockers(self) -> None:
        cases = [("coverage", "Research could not verify enough evidence"), ("ai_visual", "Visual asset requires technical review"),
                 ("safety", "Script needs your review")]
        for i, (outcome, title) in enumerate(cases):
            with self.subTest(outcome=outcome):
                qid = self._queue(["Why does my car pull to the left?", "Why is my car hard to steer?", "Why does my car smell like gas?"][i])
                with patch("scripts.youtube_factory.core.pipeline.run_pipeline", _fake_pipeline([outcome, "to_ready"])):
                    r = self.client.post("/api/creator/generate", json={"topicId": f"queue:{qid}"}, headers=ORIGIN)
                    self.assertEqual(r.status_code, 200, r.text)
                    self._wait_job()
                gen = self.client.get("/api/creator/generation/current").json()["generation"]
                self.assertEqual(gen["status"], "needs_attention")
                self.assertEqual(gen["attention"]["title"], title)
                self.assertNotIn("Traceback", json.dumps(gen))
                self.assertNotIn("technical", gen)  # technical text only via the details endpoint
                self.assertIn("summary", self.client.get(f"/api/creator/generation/{gen['id']}").json()["technical"])
                self.assertIsNone(Project(self.root, gen["projectSlug"]).read("video_acceptance.json", None))

    def test_human_actions_cannot_use_machine_identities(self) -> None:
        for name in ("YouTubeFactory Automation", creator.STANDARD_REVIEWER):
            with self.assertRaises(ValueError):
                backend.ReviewIn(reviewer=name)

    def test_home_channels_and_videos(self) -> None:
        self._used_brake_project()
        home = self.client.get("/api/creator/home").json()
        self.assertEqual(home["budget"]["cap"], 5.0)
        self.assertAlmostEqual(home["budget"]["remaining"], 4.75)
        self.assertEqual([c["channelId"] for c in home["channels"]], [CH])
        self.assertTrue(home["channels"][0]["connected"])
        self.assertFalse(home["channels"][0]["analytics"]["authorized"])
        self.assertEqual([v["slug"] for v in home["readyToPost"]], ["brake_proj"])
        chans = self.client.get("/api/creator/channels").json()
        self.assertFalse(chans[0]["automationOn"])
        self.assertNotIn("UPLOAD-ACCESS-TOKEN-SECRET", json.dumps(chans))


# ---------------------------------------------------------------- analytics API + runtime isolation

class AnalyticsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        _factory(self.root)
        self.yt = FakeYouTube({"vidA111111": _vid("Car clicks but won't start", 30, per_day=25)})
        self.p = patch.object(backend, "ROOT", self.root)
        self.p.start()
        creator.start_analytics_runtime(self.root / "ui" / "backend" / "data" / "analytics.db", root=self.root, background=False,
                                        client_factory=lambda root, ch: self.yt)
        self.client = TestClient(backend.app)

    def tearDown(self) -> None:
        creator.stop_analytics_runtime()
        self.p.stop()
        self.tmp.cleanup()

    def test_status_requires_connection_and_sync_is_refused_without_it(self) -> None:
        st = self.client.get("/api/analytics/status").json()
        self.assertTrue(st["auth"]["needsConnection"])
        self.assertIn("48–72 hours", st["latencyNote"])
        r = self.client.post("/api/analytics/sync", json={"channelId": CH}, headers=ORIGIN)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.yt.calls, [])

    def test_overview_separates_live_and_processed(self) -> None:
        _authorize_analytics(self.root)
        engine = creator._ANALYTICS["engine"]
        self.assertTrue(engine.sync(CH, "all")["ok"])
        o = self.client.get("/api/analytics/overview?range=28").json()
        self.assertEqual(o["live"]["subscribers"], 1200)
        self.assertEqual(o["processed"]["videosPublished"], 0)  # published 30 days ago: outside the 28-day range
        self.assertGreater(o["processed"]["views"], 0)
        self.assertTrue(any(r["provisional"] for r in o["series"]))
        self.assertEqual(o["videos"][0]["label"], "Too Early To Judge")
        v = self.client.get("/api/analytics/videos/vidA111111").json()
        self.assertIn("channelAverage", v["compare"])
        sig = self.client.get("/api/analytics/signals").json()
        self.assertFalse(sig["enabled"])
        s = self.client.post("/api/creator/settings", json={"usePerformanceFeedback": True}, headers=ORIGIN).json()
        self.assertTrue(s["usePerformanceFeedback"])

    def test_lifespan_uses_isolated_analytics_db_without_background_sync(self) -> None:
        creator.stop_analytics_runtime()
        db = self.root / "ui" / "backend" / "data" / "automation.db"
        backend.app.state.automation = {"db_path": db, "classification": "Test", "start_scheduler": False}
        try:
            with TestClient(backend.app) as client:
                self.assertEqual(client.get("/api/analytics/status").status_code, 200)
                self.assertTrue((db.parent / "analytics.db").is_file())
                self.assertFalse([t for t in threading.enumerate() if t.name == A.SCHEDULER_THREAD_NAME])
        finally:
            backend.app.state.automation = None
        self.assertIsNone(creator.analytics_store_or_none())


class ProductionUntouchedTests(unittest.TestCase):
    def test_production_analytics_db_untouched(self) -> None:
        self.assertEqual(_prod_state(), PROD_BEFORE)


if __name__ == "__main__":
    unittest.main()
