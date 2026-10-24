"""Phase 14: YouTube channel/video analytics (official APIs only), local history, insights and optional topic feedback.

Data sources (never scraping):
  * YouTube Data API v3 (scope youtube.readonly): channel + video PUBLIC statistics (view/like/comment counts). Fresh, cheap.
  * YouTube Analytics API v2 (scope yt-analytics.readonly): PROCESSED daily metrics (views, watch time, average view
    duration / percentage, likes, comments, subscribers gained/lost). Google processes these with a delay of roughly
    48-72 hours, so the most recent days are stored as `provisional` and the UI never presents them as realtime.

Authorization: analytics uses its OWN token file per credentials profile (secrets/youtube_analytics_<profile>.json), created
only by an explicit user action (Connect Analytics). The uploader's token (secrets/youtube_token.json) is never written,
refreshed, re-consented or invalidated here; its scopes are only read to report status.

Storage: ui/backend/data/analytics.db (SQLite, WAL). No tokens, client secrets or OAuth values are ever stored in it.

Sync: nothing syncs until the user runs the first sync (which turns on automatic sync for that channel). Then, while the
app runs: public statistics every PUBLIC_SYNC_HOURS, processed analytics every PROCESSED_SYNC_HOURS, with exponential
back-off after failures. Tests inject fake clients; the suite never calls Google.

Insights/labels are deterministic statistics over stored data with minimum sample sizes; their language is associative
("currently correlates with", "observed"), never causal. Topic feedback is OFF by default and, when on, is a bounded
(+/-15%) re-ranking input only.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

YT_READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
ANALYTICS_SCOPES = [YT_READONLY_SCOPE, ANALYTICS_SCOPE]

PUBLIC_SYNC_HOURS = 4
PROCESSED_SYNC_HOURS = 12
PROCESSED_LATENCY_DAYS = 3          # days newer than this are provisional (Analytics API delay is ~48-72 h)
MAX_PROCESSED_VIDEOS_PER_SYNC = 50  # quota-conscious: per-video daily reports only for the most recent uploads
MAX_UPLOADS_SCANNED = 500
FIRST_SYNC_LOOKBACK_DAYS = 365
BACKOFF_MINUTES = (30, 60, 120, 240, 480, 720)
SCHEDULER_THREAD_NAME = "ytf-analytics-sync"

MIN_VIDEO_AGE_DAYS = 3              # younger videos are "Too Early To Judge"
MIN_COMPARABLE_VIDEOS = 3           # fewer peers -> "Too Early To Judge"
STRONG_RATIO = 1.5
UNDER_RATIO = 0.5
MIN_STRONG_VIEWS = 50
MIN_INSIGHT_VIDEOS = 6              # total eligible videos before any pattern insight is produced
MIN_GROUP_VIDEOS = 3                # per-group sample size for a comparison insight
MIN_INSIGHT_DIFF = 0.20             # a group must differ by >= 20% to be mentioned
FEEDBACK_MAX_LIFT = 0.15
FEEDBACK_SHRINK_K = 5.0

LATENCY_NOTE = "YouTube Analytics data may be delayed by 48–72 hours. The most recent days are provisional and may still change."

METRICS = ("views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes", "comments",
           "subscribersGained", "subscribersLost")
_METRIC_COLUMNS = {"views": "views", "estimatedMinutesWatched": "minutes_watched", "averageViewDuration": "avg_view_duration",
                   "averageViewPercentage": "avg_view_pct", "likes": "likes", "comments": "comments",
                   "subscribersGained": "subs_gained", "subscribersLost": "subs_lost"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_iso8601_duration(value: str | None) -> int | None:
    """YouTube contentDetails.duration (e.g. PT7M31S, P0D) -> seconds."""
    if not value:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", str(value))
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


# ---------------------------------------------------------------- deterministic topic categorization

TOPIC_TYPES = {
    "diagnostic_code": "Diagnostic code",
    "symptom": "Symptom",
    "how_to": "How-to / test",
    "replacement_repair": "Replacement / repair",
    "maintenance": "Maintenance",
    "general": "General",
}
_CODE_RE = re.compile(r"\b[pbcu][0-3]\d{3}\b|\b(?:obd2?|check engine light|trouble code|engine code|error code)\b", re.I)
_MAINT_RE = re.compile(r"\b(?:maintenance|oil change|change (?:the |your )?oil|fluid (?:change|flush)|coolant flush|tire rotation|rotate (?:the |your )?tires|"
                       r"service interval|tune[- ]up|replace (?:the |your )?(?:air|cabin) filter|wiper blades?)\b", re.I)
_HOWTO_RE = re.compile(r"\bhow to\b|\bhow do (?:i|you)\b|\btest(?:ing)?\b|\bcheck(?:ing)?\b|\bstep[- ]by[- ]step\b", re.I)
_REPAIR_RE = re.compile(r"\b(?:replace|replacing|replacement|repair|repairing|install|installing|swap|fix(?:ing)?)\b", re.I)


def classify_topic(text: str, *, domain: str | None = None) -> dict[str, str]:
    """Deterministic topic type + family. Uses the existing Phase 4 problem taxonomy (scripts/youtube_factory/phase4/taxonomy.py)
    for the family and kind; keyword rules only fill in what the taxonomy does not cover. No LLM classification."""
    text = str(text or "")
    family, kind = "other", ""
    if (domain or "automotive") == "automotive":
        try:
            from scripts.youtube_factory.phase4.taxonomy import classify

            match = classify(text)
            if match:
                family, kind = match.concept.category, match.concept.kind
        except Exception:  # noqa: BLE001 - taxonomy unavailable: keyword rules only
            pass
    if kind == "code" or _CODE_RE.search(text):
        topic_type = "diagnostic_code"
        if family == "other":
            family = "codes"
    elif _MAINT_RE.search(text):
        topic_type = "maintenance"
    elif kind == "symptom":
        topic_type = "symptom"
    elif _HOWTO_RE.search(text) or kind == "component":
        topic_type = "how_to"
    elif _REPAIR_RE.search(text):
        topic_type = "replacement_repair"
    elif re.search(r"\bwhy (?:does|do|is|won't|will)\b|\bsymptoms?\b|\bnoise\b|\bshak(?:e|es|ing)\b|\bvibrat", text, re.I):
        topic_type = "symptom"
    else:
        topic_type = "general"
    return {"type": topic_type, "typeLabel": TOPIC_TYPES[topic_type], "family": family,
            "familyLabel": family.replace("_", " ").title() if family != "other" else "Other"}


def length_bucket(seconds: int | float | None) -> str | None:
    if not seconds:
        return None
    minutes = float(seconds) / 60.0
    if minutes < 6:
        return "Under 6 min"
    if minutes < 8:
        return "6–8 min"
    if minutes <= 10:
        return "8–10 min"
    return "Over 10 min"


# ---------------------------------------------------------------- authorization status (read-only; never returns secrets)

def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _token_scopes(path: Path) -> list[str] | None:
    data = _read_json(path)
    if not isinstance(data, dict):
        return None
    scopes = data.get("scopes") or data.get("scope") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    return [str(s) for s in scopes]


def configured_channels(root: Path) -> list[dict[str, Any]]:
    """Every channel referenced by a domain profile's publishing section, merged by channel id (one channel may serve several
    domain profiles; several channels are supported)."""
    from scripts.youtube_factory.core.publishing import credentials_registry

    root = Path(root)
    registry = credentials_registry(root)
    channels: dict[str, dict[str, Any]] = {}
    for file in sorted((root / "profiles").glob("*.json")):
        prof = _read_json(file, {}) or {}
        pub = prof.get("publishing") or {}
        cid = str(pub.get("youtube_channel_id") or "").strip()
        if not cid:
            continue
        cred_name = pub.get("youtube_credentials_profile") or "default"
        cred = registry.get(cred_name, {})
        row = channels.setdefault(cid, {
            "channelId": cid, "title": pub.get("youtube_channel_title") or cid, "domains": [], "domainLabels": [],
            "credentialsProfile": cred_name, "productionReady": False,
            "tokenPath": str(root / cred["token"]) if cred.get("token") else None,
            "clientSecretsPath": str(root / cred["client_secrets"]) if cred.get("client_secrets") else None,
            "authenticatedChannelId": cred.get("authenticated_channel_id"),
        })
        row["domains"].append(prof.get("id") or file.stem)
        row["domainLabels"].append(prof.get("label") or (prof.get("id") or file.stem).replace("_", " ").title())
        row["productionReady"] = row["productionReady"] or bool(pub.get("production_ready"))
    return list(channels.values())


def analytics_token_path(root: Path, credentials_profile: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", credentials_profile or "default")
    return Path(root) / "secrets" / f"youtube_analytics_{safe}.json"


def auth_status(root: Path, channel: dict[str, Any]) -> dict[str, Any]:
    """Scope detection for one channel. Booleans and scope URLs only; token values never leave this function."""
    upload_path = Path(channel["tokenPath"]) if channel.get("tokenPath") else None
    upload_scopes = _token_scopes(upload_path) if upload_path and upload_path.is_file() else None
    a_path = analytics_token_path(root, channel.get("credentialsProfile") or "default")
    a_scopes = _token_scopes(a_path) if a_path.is_file() else None
    a_meta = _read_json(a_path.with_suffix(".meta.json"), {}) or {}
    analytics_ok = bool(a_scopes) and ANALYTICS_SCOPE in a_scopes and YT_READONLY_SCOPE in a_scopes
    upload_has_analytics = bool(upload_scopes) and ANALYTICS_SCOPE in upload_scopes
    client_ok = bool(channel.get("clientSecretsPath")) and Path(channel["clientSecretsPath"]).is_file()
    if analytics_ok:
        message = "Analytics access is connected (read-only)."
    elif not client_ok:
        message = "The YouTube OAuth client file is missing, so analytics cannot be connected yet."
    else:
        message = ("YouTube Analytics needs one extra read-only permission (yt-analytics.readonly). Your upload connection "
                   "only has upload + read-only channel access. Connecting analytics creates a separate read-only token; "
                   "the uploader's credentials are not changed.")
    return {
        "channelId": channel.get("channelId"),
        "uploadToken": {"exists": upload_scopes is not None, "scopes": upload_scopes or [],
                        "hasReadonly": bool(upload_scopes) and YT_READONLY_SCOPE in upload_scopes,
                        "hasUpload": bool(upload_scopes) and UPLOAD_SCOPE in upload_scopes,
                        "hasAnalytics": upload_has_analytics},
        "analyticsToken": {"exists": a_scopes is not None, "scopes": a_scopes or [], "hasAnalytics": analytics_ok,
                           "connectedAt": a_meta.get("connectedAt"), "verifiedChannelId": a_meta.get("channelId")},
        "clientConfigured": client_ok,
        "requiredScopes": list(ANALYTICS_SCOPES),
        "analyticsAuthorized": analytics_ok,
        "needsConnection": not analytics_ok,
        "message": message,
    }


# ---------------------------------------------------------------- storage

class AnalyticsStore:
    """SQLite history of channel/video analytics. Never stores credentials."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA synchronous=FULL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS channels (
                    channel_id TEXT PRIMARY KEY, title TEXT, subscriber_count INTEGER, view_count INTEGER, video_count INTEGER,
                    uploads_playlist TEXT, fetched_at TEXT);
                CREATE TABLE IF NOT EXISTS channel_snapshots (
                    channel_id TEXT NOT NULL, captured_at TEXT NOT NULL, subscriber_count INTEGER, view_count INTEGER,
                    video_count INTEGER, PRIMARY KEY (channel_id, captured_at));
                CREATE TABLE IF NOT EXISTS videos (
                    video_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT, published_at TEXT, duration_seconds INTEGER,
                    privacy_status TEXT, project_slug TEXT, topic_question TEXT, topic_type TEXT, topic_family TEXT,
                    length_bucket TEXT, publish_weekday TEXT, view_count INTEGER, like_count INTEGER, comment_count INTEGER,
                    stats_fetched_at TEXT, first_seen_at TEXT);
                CREATE TABLE IF NOT EXISTS video_stats_snapshots (
                    video_id TEXT NOT NULL, captured_at TEXT NOT NULL, view_count INTEGER, like_count INTEGER, comment_count INTEGER,
                    PRIMARY KEY (video_id, captured_at));
                CREATE TABLE IF NOT EXISTS channel_daily (
                    channel_id TEXT NOT NULL, day TEXT NOT NULL, views INTEGER, minutes_watched REAL, avg_view_duration REAL,
                    avg_view_pct REAL, likes INTEGER, comments INTEGER, subs_gained INTEGER, subs_lost INTEGER,
                    provisional INTEGER NOT NULL DEFAULT 0, fetched_at TEXT, PRIMARY KEY (channel_id, day));
                CREATE TABLE IF NOT EXISTS video_daily (
                    video_id TEXT NOT NULL, day TEXT NOT NULL, views INTEGER, minutes_watched REAL, avg_view_duration REAL,
                    avg_view_pct REAL, likes INTEGER, comments INTEGER, subs_gained INTEGER, subs_lost INTEGER,
                    provisional INTEGER NOT NULL DEFAULT 0, fetched_at TEXT, PRIMARY KEY (video_id, day));
                CREATE TABLE IF NOT EXISTS analytics_sync (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, channel_id TEXT, trigger TEXT, started_at TEXT NOT NULL,
                    finished_at TEXT, status TEXT NOT NULL, error TEXT, details_json TEXT);
                CREATE TABLE IF NOT EXISTS analysis_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, generated_at TEXT NOT NULL, channel_id TEXT, kind TEXT NOT NULL,
                    insight_key TEXT NOT NULL, text TEXT NOT NULL, evidence_json TEXT, active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, alert_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, channel_id TEXT,
                    video_id TEXT, severity TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, dismissed_at TEXT);
                CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id, published_at);
                CREATE INDEX IF NOT EXISTS idx_sync_channel ON analytics_sync(channel_id, started_at);
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(channels)")}
            for col in ("handle", "thumbnail"):  # Phase 15: read-only identity values from the Data API
                if col not in cols:
                    conn.execute(f"ALTER TABLE channels ADD COLUMN {col} TEXT")
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")

    # ---- meta / settings
    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM meta WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value_json"]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO meta (key, value_json, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                         "value_json = excluded.value_json, updated_at = excluded.updated_at", (key, json.dumps(value), iso()))

    def settings(self) -> dict[str, Any]:
        return {"usePerformanceFeedback": False, **(self.get_meta("settings", {}) or {})}

    def update_settings(self, **values: Any) -> dict[str, Any]:
        current = self.settings()
        current.update({k: v for k, v in values.items() if v is not None})
        self.set_meta("settings", current)
        return current

    def sync_state(self, channel_id: str) -> dict[str, Any]:
        base = {"autoSyncEnabled": False, "lastPublicSync": None, "nextPublicSync": None, "lastProcessedSync": None,
                "nextProcessedSync": None, "lastResult": None, "lastError": None, "consecutiveFailures": 0,
                "processedThrough": None, "lastAttemptAt": None}
        return {**base, **(self.get_meta(f"sync_state:{channel_id}", {}) or {})}

    def save_sync_state(self, channel_id: str, state: dict[str, Any]) -> None:
        self.set_meta(f"sync_state:{channel_id}", state)

    # ---- channels / videos
    def upsert_channel(self, row: dict[str, Any], *, captured_at: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO channels (channel_id, title, subscriber_count, view_count, video_count, uploads_playlist, fetched_at, handle, thumbnail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title, "
                "subscriber_count=excluded.subscriber_count, view_count=excluded.view_count, video_count=excluded.video_count, "
                "uploads_playlist=excluded.uploads_playlist, fetched_at=excluded.fetched_at, "
                "handle=COALESCE(excluded.handle, channels.handle), thumbnail=COALESCE(excluded.thumbnail, channels.thumbnail)",
                (row["id"], row.get("title"), row.get("subscriberCount"), row.get("viewCount"), row.get("videoCount"),
                 row.get("uploadsPlaylistId"), captured_at, row.get("handle"), row.get("thumbnail")))
            conn.execute("INSERT OR REPLACE INTO channel_snapshots (channel_id, captured_at, subscriber_count, view_count, video_count) "
                         "VALUES (?, ?, ?, ?, ?)", (row["id"], captured_at, row.get("subscriberCount"), row.get("viewCount"), row.get("videoCount")))

    def get_channel(self, channel_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
            return dict(row) if row else None

    def upsert_video(self, row: dict[str, Any]) -> None:
        cols = ("video_id", "channel_id", "title", "published_at", "duration_seconds", "privacy_status", "project_slug", "topic_question",
                "topic_type", "topic_family", "length_bucket", "publish_weekday", "view_count", "like_count", "comment_count",
                "stats_fetched_at", "first_seen_at")
        values = [row.get(c) for c in cols]
        updates = ", ".join(f"{c}=COALESCE(excluded.{c}, videos.{c})" for c in cols[1:] if c != "first_seen_at")
        with self._lock, self._connect() as conn:
            conn.execute(f"INSERT INTO videos ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
                         f"ON CONFLICT(video_id) DO UPDATE SET {updates}", values)
            if row.get("stats_fetched_at") and row.get("view_count") is not None:
                conn.execute("INSERT OR REPLACE INTO video_stats_snapshots (video_id, captured_at, view_count, like_count, comment_count) "
                             "VALUES (?, ?, ?, ?, ?)", (row["video_id"], row["stats_fetched_at"], row.get("view_count"),
                                                        row.get("like_count"), row.get("comment_count")))

    def videos(self, channel_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if channel_id:
                rows = conn.execute("SELECT * FROM videos WHERE channel_id = ? ORDER BY published_at DESC", (channel_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM videos ORDER BY published_at DESC").fetchall()
            return [dict(r) for r in rows]

    def video(self, video_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE video_id = ?", (video_id,)).fetchone()
            return dict(row) if row else None

    def stat_snapshots(self, video_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM video_stats_snapshots WHERE video_id = ? ORDER BY captured_at", (video_id,))]

    # ---- daily rows
    def upsert_daily(self, table: str, key_col: str, key: str, rows: Iterable[dict[str, Any]], *, fetched_at: str) -> int:
        assert table in ("channel_daily", "video_daily") and key_col in ("channel_id", "video_id")
        count = 0
        with self._lock, self._connect() as conn:
            for r in rows:
                conn.execute(
                    f"INSERT OR REPLACE INTO {table} ({key_col}, day, views, minutes_watched, avg_view_duration, avg_view_pct, likes, "
                    "comments, subs_gained, subs_lost, provisional, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, r["day"], r.get("views"), r.get("minutes_watched"), r.get("avg_view_duration"), r.get("avg_view_pct"),
                     r.get("likes"), r.get("comments"), r.get("subs_gained"), r.get("subs_lost"), int(bool(r.get("provisional"))), fetched_at))
                count += 1
        return count

    def daily(self, table: str, key_col: str, key: str, start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
        assert table in ("channel_daily", "video_daily") and key_col in ("channel_id", "video_id")
        sql, args = f"SELECT * FROM {table} WHERE {key_col} = ?", [key]
        if start:
            sql += " AND day >= ?"
            args.append(start)
        if end:
            sql += " AND day <= ?"
            args.append(end)
        with self._lock, self._connect() as conn:
            return [dict(r) for r in conn.execute(sql + " ORDER BY day", args)]

    def last_day(self, table: str, key_col: str, key: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(f"SELECT MAX(day) AS d FROM {table} WHERE {key_col} = ? AND provisional = 0", (key,)).fetchone()  # noqa: S608
            return row["d"] if row and row["d"] else None

    # ---- sync log
    def start_sync(self, kind: str, channel_id: str | None, trigger: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("INSERT INTO analytics_sync (kind, channel_id, trigger, started_at, status) VALUES (?, ?, ?, ?, 'running')",
                               (kind, channel_id, trigger, iso()))
            return int(cur.lastrowid)

    def finish_sync(self, sync_id: int, status: str, *, error: str | None = None, details: dict[str, Any] | None = None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE analytics_sync SET finished_at = ?, status = ?, error = ?, details_json = ? WHERE id = ?",
                         (iso(), status, error, json.dumps(details or {}), sync_id))

    def sync_log(self, channel_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if channel_id:
                rows = conn.execute("SELECT * FROM analytics_sync WHERE channel_id = ? ORDER BY id DESC LIMIT ?", (channel_id, limit))
            else:
                rows = conn.execute("SELECT * FROM analytics_sync ORDER BY id DESC LIMIT ?", (limit,))
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json") or "{}")
                out.append(d)
            return out

    # ---- insights / alerts
    def replace_insights(self, channel_id: str, insights: list[dict[str, Any]]) -> None:
        now_s = iso()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE analysis_insights SET active = 0 WHERE channel_id = ? AND active = 1", (channel_id,))
            for ins in insights:
                conn.execute("INSERT INTO analysis_insights (generated_at, channel_id, kind, insight_key, text, evidence_json, active) "
                             "VALUES (?, ?, ?, ?, ?, ?, 1)", (now_s, channel_id, ins["kind"], ins["key"], ins["text"], json.dumps(ins.get("evidence") or {})))

    def insights(self, channel_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM analysis_insights WHERE channel_id = ? AND active = 1 ORDER BY id", (channel_id,)).fetchall()
            return [{**{k: r[k] for k in ("id", "generated_at", "kind", "text")}, "key": r["insight_key"],
                     "evidence": json.loads(r["evidence_json"] or "{}")} for r in rows]

    def add_alert(self, key: str, *, severity: str, title: str, message: str, channel_id: str | None = None, video_id: str | None = None) -> bool:
        """Idempotent by key: the same condition never alerts twice (no spam)."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO alerts (alert_key, created_at, channel_id, video_id, severity, title, message) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?)", (key, iso(), channel_id, video_id, severity, title, message))
            return cur.rowcount > 0

    def alerts(self, channel_id: str | None = None, include_dismissed: bool = False, limit: int = 30) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM alerts WHERE 1=1", []
        if channel_id:
            sql += " AND (channel_id = ? OR channel_id IS NULL)"
            args.append(channel_id)
        if not include_dismissed:
            sql += " AND dismissed_at IS NULL"
        with self._lock, self._connect() as conn:
            return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", [*args, limit])]

    def dismiss_alert(self, alert_id: int) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("UPDATE alerts SET dismissed_at = ? WHERE id = ? AND dismissed_at IS NULL", (iso(), alert_id)).rowcount > 0


# ---------------------------------------------------------------- API adapter (real implementation; tests use fakes)

class GoogleYouTubeClient:
    """Thin wrapper over the official YouTube Data API v3 and YouTube Analytics API v2. Read-only calls only."""

    def __init__(self, credentials: Any):
        from googleapiclient.discovery import build

        self.data = build("youtube", "v3", credentials=credentials, cache_discovery=False)
        self.analytics = build("youtubeAnalytics", "v2", credentials=credentials, cache_discovery=False)

    def my_channel(self) -> dict[str, Any]:
        res = self.data.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()
        items = res.get("items") or []
        if not items:
            raise RuntimeError("The authorized Google account has no YouTube channel.")
        it = items[0]
        st = it.get("statistics") or {}
        sn = it.get("snippet") or {}
        return {"id": it["id"], "title": sn.get("title"), "handle": sn.get("customUrl"),
                "thumbnail": ((sn.get("thumbnails") or {}).get("default") or {}).get("url"),
                "subscriberCount": None if st.get("hiddenSubscriberCount") else _int(st.get("subscriberCount")),
                "viewCount": _int(st.get("viewCount")), "videoCount": _int(st.get("videoCount")),
                "uploadsPlaylistId": ((it.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")}

    def upload_ids(self, playlist_id: str, limit: int = MAX_UPLOADS_SCANNED) -> list[str]:
        ids: list[str] = []
        token = None
        while len(ids) < limit:
            res = self.data.playlistItems().list(part="contentDetails", playlistId=playlist_id, maxResults=50, pageToken=token).execute()
            ids.extend((x.get("contentDetails") or {}).get("videoId") for x in res.get("items") or [])
            token = res.get("nextPageToken")
            if not token:
                break
        return [i for i in ids if i][:limit]

    def videos(self, ids: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(ids), 50):
            res = self.data.videos().list(part="snippet,statistics,contentDetails,status", id=",".join(ids[i:i + 50]), maxResults=50).execute()
            for it in res.get("items") or []:
                st, sn = it.get("statistics") or {}, it.get("snippet") or {}
                out.append({"id": it["id"], "title": sn.get("title"), "publishedAt": sn.get("publishedAt"),
                            "durationSeconds": parse_iso8601_duration((it.get("contentDetails") or {}).get("duration")),
                            "privacyStatus": (it.get("status") or {}).get("privacyStatus"), "publishAt": (it.get("status") or {}).get("publishAt"),
                            "viewCount": _int(st.get("viewCount")), "likeCount": _int(st.get("likeCount")), "commentCount": _int(st.get("commentCount"))})
        return out

    def daily_report(self, start: str, end: str, *, video_id: str | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": ",".join(METRICS),
                                  "dimensions": "day", "sort": "day"}
        if video_id:
            kwargs["filters"] = f"video=={video_id}"
        return self.analytics.reports().query(**kwargs).execute()


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_report(report: dict[str, Any], *, today: date) -> list[dict[str, Any]]:
    """Analytics API {columnHeaders, rows} -> daily rows keyed by our column names. Metrics missing from the response stay None
    (never 0). Days within PROCESSED_LATENCY_DAYS of today are flagged provisional."""
    headers = [h.get("name") for h in report.get("columnHeaders") or []]
    out = []
    for raw in report.get("rows") or []:
        rec = dict(zip(headers, raw))
        day = str(rec.get("day") or "")
        if not day:
            continue
        row: dict[str, Any] = {"day": day}
        for metric, col in _METRIC_COLUMNS.items():
            row[col] = rec.get(metric)
        try:
            row["provisional"] = (today - date.fromisoformat(day)).days < PROCESSED_LATENCY_DAYS
        except ValueError:
            row["provisional"] = True
        out.append(row)
    return out


def load_analytics_credentials(root: Path, channel: dict[str, Any]) -> Any:
    """Credentials from the ANALYTICS token only (never the uploader token). A refreshed access token is written back to the
    analytics token file, which this module owns."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = analytics_token_path(root, channel.get("credentialsProfile") or "default")
    if not path.is_file():
        raise PermissionError("Analytics is not connected for this channel. Use Connect Analytics first.")
    creds = Credentials.from_authorized_user_file(str(path), ANALYTICS_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            tmp = path.with_suffix(".tmp")
            tmp.write_text(creds.to_json(), encoding="utf-8")
            tmp.replace(path)
        else:
            raise PermissionError("The analytics authorization is no longer valid. Reconnect analytics.")
    return creds


def default_client_factory(root: Path, channel: dict[str, Any]) -> GoogleYouTubeClient:
    return GoogleYouTubeClient(load_analytics_credentials(root, channel))


# ---------------------------------------------------------------- connect flow (explicit user action only)

class ConnectManager:
    """Runs the Google consent flow for the read-only analytics scopes in a background thread (a browser window opens on this PC).
    The new token is saved ONLY after the authorized account is verified to own the expected channel; the uploader token is never
    touched."""

    def __init__(self, root: Path, *, flow_factory: Callable[..., Any] | None = None,
                 channel_fetcher: Callable[[Any], dict[str, Any]] | None = None):
        self.root = Path(root)
        self.flow_factory = flow_factory
        self.channel_fetcher = channel_fetcher
        self._lock = threading.Lock()
        self.state: dict[str, Any] = {"status": "idle"}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def start(self, channel: dict[str, Any], *, run_async: bool = True) -> dict[str, Any]:
        with self._lock:
            if self.state.get("status") == "waiting_for_browser":
                raise RuntimeError("A connection is already waiting for you in the browser.")
            if not channel.get("clientSecretsPath") or not Path(channel["clientSecretsPath"]).is_file():
                raise RuntimeError("The YouTube OAuth client file is missing.")
            self.state = {"status": "waiting_for_browser", "channelId": channel["channelId"], "startedAt": iso(),
                          "message": "A Google sign-in window opened in your browser. Approve read-only analytics access for "
                                     f"{channel.get('title')}."}
        if run_async:
            threading.Thread(target=self._run, args=(channel,), daemon=True, name="ytf-analytics-connect").start()
        else:
            self._run(channel)
        return self.status()

    def _run(self, channel: dict[str, Any]) -> None:
        try:
            if self.flow_factory:
                flow = self.flow_factory(channel["clientSecretsPath"], ANALYTICS_SCOPES)
            else:
                from google_auth_oauthlib.flow import InstalledAppFlow

                flow = InstalledAppFlow.from_client_secrets_file(channel["clientSecretsPath"], ANALYTICS_SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True, prompt="consent", timeout_seconds=600,
                                          authorization_prompt_message="", success_message="YouTubeFactory analytics access is connected. You can close this tab.")
            granted = set(getattr(creds, "scopes", None) or getattr(creds, "granted_scopes", None) or [])
            if granted and not set(ANALYTICS_SCOPES) <= granted:
                raise RuntimeError("Google did not grant the read-only analytics permission. Nothing was saved.")
            fetch = self.channel_fetcher or (lambda c: GoogleYouTubeClient(c).my_channel())
            ch = fetch(creds)
            if ch.get("id") != channel["channelId"]:
                raise RuntimeError(f"The Google account you approved owns '{ch.get('title')}' ({ch.get('id')}), not "
                                   f"'{channel.get('title')}' ({channel['channelId']}). Nothing was saved.")
            path = analytics_token_path(self.root, channel.get("credentialsProfile") or "default")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(creds.to_json(), encoding="utf-8")
            tmp.replace(path)
            path.with_suffix(".meta.json").write_text(json.dumps({"channelId": ch["id"], "channelTitle": ch.get("title"),
                                                                  "connectedAt": iso(), "scopes": ANALYTICS_SCOPES}), encoding="utf-8")
            with self._lock:
                self.state = {"status": "connected", "channelId": channel["channelId"], "finishedAt": iso(),
                              "message": "Analytics access connected. Run the first sync when you are ready."}
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI; nothing is saved on failure
            with self._lock:
                self.state = {"status": "failed", "channelId": channel.get("channelId"), "finishedAt": iso(), "message": str(exc)[:500]}


# ---------------------------------------------------------------- sync engine

class AnalyticsSyncEngine:
    def __init__(self, root: Path, store: AnalyticsStore, *, client_factory: Callable[[Path, dict[str, Any]], Any] | None = None,
                 now_fn: Callable[[], datetime] = utc_now, channels_fn: Callable[[Path], list[dict[str, Any]]] = configured_channels,
                 history_fn: Callable[[Path], list[dict[str, Any]]] | None = None):
        self.root = Path(root)
        self.store = store
        self.client_factory = client_factory or default_client_factory
        self.now_fn = now_fn
        self.channels_fn = channels_fn
        self.history_fn = history_fn
        self._sync_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.running_channel: str | None = None

    # ---- helpers
    def channel(self, channel_id: str) -> dict[str, Any]:
        for ch in self.channels_fn(self.root):
            if ch["channelId"] == channel_id:
                return ch
        raise LookupError(f"Channel '{channel_id}' is not configured in any publishing profile.")

    def _project_links(self) -> dict[str, dict[str, Any]]:
        if self.history_fn:
            rows = self.history_fn(self.root)
        else:
            from .publish_history import history_rows

            rows = history_rows(self.root)
        out = {}
        for r in rows:
            vid = str(r.get("videoId") or "")
            if not vid:
                continue
            slug = r.get("slug")
            topic = _read_json(self.root / "projects" / str(slug) / "topic.json", {}) if slug else {}
            out[vid] = {"slug": slug, "question": (topic or {}).get("question") or (topic or {}).get("idea"), "domain": (topic or {}).get("domain")}
        return out

    # ---- syncs
    def sync(self, channel_id: str, kind: str = "all", *, trigger: str = "manual") -> dict[str, Any]:
        if kind not in ("public", "processed", "all"):
            raise ValueError("kind must be public, processed or all")
        if not self._sync_lock.acquire(blocking=False):
            raise RuntimeError("An analytics sync is already running.")
        self.running_channel = channel_id
        state = self.store.sync_state(channel_id)
        now = self.now_fn()
        results: dict[str, Any] = {}
        try:
            channel = self.channel(channel_id)
            client = self.client_factory(self.root, channel)
            if kind in ("public", "all"):
                results["public"] = self._run_kind("public", channel, client, trigger)
                state.update(lastPublicSync=iso(now), nextPublicSync=iso(now + timedelta(hours=PUBLIC_SYNC_HOURS)))
            if kind in ("processed", "all"):
                results["processed"] = self._run_kind("processed", channel, client, trigger)
                state.update(lastProcessedSync=iso(now), nextProcessedSync=iso(now + timedelta(hours=PROCESSED_SYNC_HOURS)),
                             processedThrough=results["processed"].get("processedThrough"))
            state.update(lastResult="ok", lastError=None, consecutiveFailures=0, lastAttemptAt=iso(now))
            if trigger == "manual":
                state["autoSyncEnabled"] = True  # the first explicit sync turns on automatic background sync
            self.store.save_sync_state(channel_id, state)
            self.after_sync(channel_id)
            return {"ok": True, **results, "state": state}
        except Exception as exc:  # noqa: BLE001 - persisted, alerted, backed off
            failures = int(state.get("consecutiveFailures") or 0) + 1
            delay = BACKOFF_MINUTES[min(failures - 1, len(BACKOFF_MINUTES) - 1)]
            nxt = iso(now + timedelta(minutes=delay))
            msg = friendly_error(exc)
            state.update(lastResult="error", lastError=msg, consecutiveFailures=failures, lastAttemptAt=iso(now))
            if kind in ("public", "all"):
                state["nextPublicSync"] = nxt
            if kind in ("processed", "all"):
                state["nextProcessedSync"] = nxt
            self.store.save_sync_state(channel_id, state)
            self.store.add_alert(f"sync_failed:{channel_id}:{now.date().isoformat()}", severity="error", title="Analytics sync failed",
                                 message=f"{msg} The next attempt is scheduled automatically.", channel_id=channel_id)
            return {"ok": False, "error": msg, **results, "state": state}
        finally:
            self.running_channel = None
            self._sync_lock.release()

    def _run_kind(self, kind: str, channel: dict[str, Any], client: Any, trigger: str) -> dict[str, Any]:
        sync_id = self.store.start_sync(kind, channel["channelId"], trigger)
        try:
            res = self._sync_public(channel, client) if kind == "public" else self._sync_processed(channel, client)
            self.store.finish_sync(sync_id, "ok", details=res)
            return res
        except Exception as exc:
            self.store.finish_sync(sync_id, "error", error=friendly_error(exc))
            raise

    def _sync_public(self, channel: dict[str, Any], client: Any) -> dict[str, Any]:
        now_s = iso(self.now_fn())
        ch = client.my_channel()
        if ch.get("id") != channel["channelId"]:
            raise PermissionError(f"The analytics authorization belongs to '{ch.get('title')}' ({ch.get('id')}), not this channel.")
        self.store.upsert_channel(ch, captured_at=now_s)
        ids = client.upload_ids(ch["uploadsPlaylistId"]) if ch.get("uploadsPlaylistId") else []
        links = self._project_links()
        vids = client.videos(ids) if ids else []
        for v in vids:
            link = links.get(v["id"], {})
            question = link.get("question") or v.get("title") or ""
            cat = classify_topic(question + " " + (v.get("title") or ""), domain=link.get("domain"))
            pub = parse_dt(v.get("publishedAt"))
            self.store.upsert_video({
                "video_id": v["id"], "channel_id": ch["id"], "title": v.get("title"), "published_at": v.get("publishedAt"),
                "duration_seconds": v.get("durationSeconds"), "privacy_status": v.get("privacyStatus"), "project_slug": link.get("slug"),
                "topic_question": link.get("question"), "topic_type": cat["type"], "topic_family": cat["family"],
                "length_bucket": length_bucket(v.get("durationSeconds")), "publish_weekday": pub.strftime("%A") if pub else None,
                "view_count": v.get("viewCount"), "like_count": v.get("likeCount"), "comment_count": v.get("commentCount"),
                "stats_fetched_at": now_s, "first_seen_at": now_s,
            })
        return {"channel": ch.get("title"), "videos": len(vids), "subscribers": ch.get("subscriberCount")}

    def _sync_processed(self, channel: dict[str, Any], client: Any) -> dict[str, Any]:
        now = self.now_fn()
        today = now.date()
        end = (today - timedelta(days=1)).isoformat()
        fetched = iso(now)
        cid = channel["channelId"]
        if not self.store.videos(cid):  # processed analytics need the video list: run the public sync first
            self._sync_public(channel, client)
        videos = self.store.videos(cid)
        last = self.store.last_day("channel_daily", "channel_id", cid)
        earliest = min((parse_dt(v["published_at"]) for v in videos if v.get("published_at")), default=None)
        if last:
            start = (date.fromisoformat(last) - timedelta(days=PROCESSED_LATENCY_DAYS)).isoformat()
        else:
            floor = today - timedelta(days=FIRST_SYNC_LOOKBACK_DAYS)
            start = max(floor, (earliest.date() if earliest else floor)).isoformat()
        rows = parse_report(client.daily_report(start, end), today=today) if start <= end else []
        self.store.upsert_daily("channel_daily", "channel_id", cid, rows, fetched_at=fetched)
        video_rows = 0
        for v in videos[:MAX_PROCESSED_VIDEOS_PER_SYNC]:
            pub = parse_dt(v.get("published_at"))
            if not pub or v.get("privacy_status") not in (None, "public", "unlisted"):
                continue
            vlast = self.store.last_day("video_daily", "video_id", v["video_id"])
            vstart = (date.fromisoformat(vlast) - timedelta(days=PROCESSED_LATENCY_DAYS)).isoformat() if vlast else pub.date().isoformat()
            if vstart > end:
                continue
            vrows = parse_report(client.daily_report(vstart, end, video_id=v["video_id"]), today=today)
            video_rows += self.store.upsert_daily("video_daily", "video_id", v["video_id"], vrows, fetched_at=fetched)
        processed_through = max((r["day"] for r in rows if not r.get("provisional")), default=None)
        return {"channelDays": len(rows), "videoDays": video_rows, "start": start, "end": end, "processedThrough": processed_through}

    def after_sync(self, channel_id: str) -> None:
        """Recompute insights and alerts from stored data (no network)."""
        now = self.now_fn()
        self.store.replace_insights(channel_id, generate_insights(self.store, channel_id, now=now))
        generate_alerts(self.store, channel_id, now=now)

    # ---- background scheduler (only for channels the user has synced at least once)
    def due(self, channel_id: str) -> list[str]:
        st = self.store.sync_state(channel_id)
        if not st.get("autoSyncEnabled"):
            return []
        now = self.now_fn()
        kinds = []
        for kind, key in (("public", "nextPublicSync"), ("processed", "nextProcessedSync")):
            nxt = parse_dt(st.get(key))
            if nxt is None or nxt <= now:
                kinds.append(kind)
        return kinds

    def tick(self) -> list[dict[str, Any]]:
        out = []
        for ch in self.channels_fn(self.root):
            kinds = self.due(ch["channelId"])
            if not kinds:
                continue
            if not auth_status(self.root, ch)["analyticsAuthorized"]:
                continue
            kind = "all" if len(kinds) == 2 else kinds[0]
            try:
                out.append(self.sync(ch["channelId"], kind, trigger="scheduled"))
            except RuntimeError:  # a manual sync is running
                continue
        return out

    def start_background(self, interval_seconds: float = 900.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(interval_seconds,), daemon=True, name=SCHEDULER_THREAD_NAME)
        self._thread.start()

    def _loop(self, interval_seconds: float) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - never kill the thread
                pass
            self._stop.wait(interval_seconds)

    def stop_background(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
        self._thread = None


def friendly_error(exc: Exception) -> str:
    text = str(exc)
    low = text.lower()
    if "accessnotconfigured" in low or "has not been used in project" in low or "is disabled" in low:
        return "The YouTube Analytics API is not enabled in the Google Cloud project for this OAuth client. Enable it, then sync again."
    if "quota" in low:
        return "The YouTube API quota is exhausted for today. Sync will retry later."
    if "invalid_grant" in low or "revoked" in low or isinstance(exc, PermissionError):
        return text if isinstance(exc, PermissionError) else "The analytics authorization was revoked or expired. Reconnect analytics."
    if "insufficient" in low and "scope" in low:
        return "The analytics permission is missing. Reconnect analytics."
    return f"{type(exc).__name__}: {text[:300]}"


# ---------------------------------------------------------------- aggregation, labels, insights, signals, alerts

def _sum(rows: list[dict[str, Any]], col: str) -> float | None:
    vals = [r[col] for r in rows if r.get(col) is not None]
    return float(sum(vals)) if vals else None


def _weighted_avg(rows: list[dict[str, Any]], col: str) -> float | None:
    """View-weighted average for per-day averages (avg view duration / %)."""
    pairs = [(r[col], r.get("views") or 0) for r in rows if r.get(col) is not None]
    total = sum(w for _v, w in pairs)
    if not pairs:
        return None
    if total <= 0:
        return float(statistics.fmean(v for v, _w in pairs))
    return float(sum(v * w for v, w in pairs) / total)


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    gained, lost = _sum(rows, "subs_gained"), _sum(rows, "subs_lost")
    minutes = _sum(rows, "minutes_watched")
    return {"views": _sum(rows, "views"), "minutesWatched": minutes, "hoursWatched": round(minutes / 60.0, 2) if minutes is not None else None,
            "avgViewDuration": _weighted_avg(rows, "avg_view_duration"), "avgViewPct": _weighted_avg(rows, "avg_view_pct"),
            "likes": _sum(rows, "likes"), "comments": _sum(rows, "comments"), "subsGained": gained, "subsLost": lost,
            "subsNet": (gained or 0) - (lost or 0) if gained is not None or lost is not None else None,
            "days": len(rows), "provisionalDays": sum(1 for r in rows if r.get("provisional"))}


def range_start(range_key: str, today: date) -> str | None:
    days = {"7": 7, "28": 28, "90": 90}.get(str(range_key))
    return (today - timedelta(days=days)).isoformat() if days else None


def video_age_days(video: dict[str, Any], now: datetime) -> float | None:
    pub = parse_dt(video.get("published_at"))
    return (now - pub).total_seconds() / 86400 if pub else None


def first_days(store: AnalyticsStore, video: dict[str, Any], days: int) -> list[dict[str, Any]]:
    pub = parse_dt(video.get("published_at"))
    if not pub:
        return []
    end = (pub.date() + timedelta(days=days - 1)).isoformat()
    return store.daily("video_daily", "video_id", video["video_id"], pub.date().isoformat(), end)


def video_metrics(store: AnalyticsStore, video: dict[str, Any]) -> dict[str, Any]:
    return summarize_rows(store.daily("video_daily", "video_id", video["video_id"]))


def classify_performance(store: AnalyticsStore, video: dict[str, Any], peers: list[dict[str, Any]], *, now: datetime) -> dict[str, Any]:
    """Strong Performer / Average / Underperforming / Too Early To Judge, from views in the same number of days since publish
    compared with the median of this channel's other videos at that age. Small samples are never judged."""
    age = video_age_days(video, now)
    if age is None or age < MIN_VIDEO_AGE_DAYS:
        return {"label": "Too Early To Judge", "reason": f"Published less than {MIN_VIDEO_AGE_DAYS} days ago; YouTube analytics are still settling."}
    window = int(min(28, max(1, age - PROCESSED_LATENCY_DAYS + 1)))
    own_rows = [r for r in first_days(store, video, window) if not r.get("provisional")]
    if len(own_rows) < 2:
        return {"label": "Too Early To Judge", "reason": "Not enough processed analytics days for this video yet."}
    own = _sum(own_rows, "views") or 0.0
    peer_vals = []
    for p in peers:
        if p["video_id"] == video["video_id"]:
            continue
        p_age = video_age_days(p, now)
        if p_age is None or p_age < window + PROCESSED_LATENCY_DAYS:
            continue
        rows = [r for r in first_days(store, p, window) if not r.get("provisional")]
        if len(rows) >= max(2, window - 1):
            peer_vals.append(_sum(rows, "views") or 0.0)
    if len(peer_vals) < MIN_COMPARABLE_VIDEOS:
        return {"label": "Too Early To Judge", "reason": f"Fewer than {MIN_COMPARABLE_VIDEOS} older videos on this channel to compare against.",
                "windowDays": window, "views": own, "comparedTo": len(peer_vals)}
    median = statistics.median(peer_vals)
    ratio = (own / median) if median > 0 else (2.0 if own > 0 else 1.0)
    if ratio >= STRONG_RATIO and own >= MIN_STRONG_VIEWS:
        label = "Strong Performer"
    elif ratio <= UNDER_RATIO and age >= 7:
        label = "Underperforming"
    else:
        label = "Average"
    return {"label": label, "ratio": round(ratio, 2), "windowDays": window, "views": own, "peerMedian": median, "comparedTo": len(peer_vals),
            "reason": f"{int(own):,} views in its first {window} days vs a median of {int(median):,} for {len(peer_vals)} earlier videos at the same age."}


def _group_compare(videos: list[dict[str, Any]], metrics: dict[str, dict[str, Any]], group_key: str, metric: str,
                   labeler: Callable[[str], str]) -> dict[str, Any] | None:
    groups: dict[str, list[float]] = {}
    for v in videos:
        g = v.get(group_key)
        val = metrics.get(v["video_id"], {}).get(metric)
        if g and val is not None:
            groups.setdefault(g, []).append(float(val))
    eligible = {g: vals for g, vals in groups.items() if len(vals) >= MIN_GROUP_VIDEOS}
    if len(eligible) < 2:
        return None
    medians = {g: statistics.median(vals) for g, vals in eligible.items()}
    best = max(medians, key=medians.get)
    worst = min(medians, key=medians.get)
    if medians[worst] <= 0 or (medians[best] / medians[worst] - 1) < MIN_INSIGHT_DIFF:
        return None
    return {"best": best, "worst": worst, "bestLabel": labeler(best), "worstLabel": labeler(worst), "bestValue": medians[best],
            "worstValue": medians[worst], "bestN": len(eligible[best]), "worstN": len(eligible[worst]),
            "diff": medians[best] / medians[worst] - 1}


def _fmt_metric(metric: str, value: float) -> str:
    if metric == "avgViewDuration":
        return f"{int(value // 60)}:{int(value % 60):02d}"
    if metric == "avgViewPct":
        return f"{value:.0f}%"
    return f"{value:,.0f}"


METRIC_LABELS = {"views": "views", "avgViewDuration": "average view duration", "avgViewPct": "average percentage viewed",
                 "subsNet": "net subscribers gained"}


def eligible_videos(store: AnalyticsStore, channel_id: str, *, now: datetime) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    vids = [v for v in store.videos(channel_id) if (video_age_days(v, now) or 0) >= 7 and v.get("privacy_status") in (None, "public")]
    metrics = {}
    for v in vids:
        rows = [r for r in first_days(store, v, 28) if not r.get("provisional")]
        if rows:
            metrics[v["video_id"]] = summarize_rows(rows)
    return [v for v in vids if v["video_id"] in metrics], metrics


def generate_insights(store: AnalyticsStore, channel_id: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or utc_now()
    vids, metrics = eligible_videos(store, channel_id, now=now)
    if len(vids) < MIN_INSIGHT_VIDEOS:
        return [{"kind": "insufficient_data", "key": "insufficient_data",
                 "text": f"Not enough published data yet to identify patterns: {len(vids)} video(s) have at least 7 days of processed "
                         f"analytics; pattern insights start at {MIN_INSIGHT_VIDEOS}.", "evidence": {"eligibleVideos": len(vids)}}]
    out: list[dict[str, Any]] = []
    dims = [("topic_type", lambda g: TOPIC_TYPES.get(g, g).lower() + " videos", "Topic type"),
            ("topic_family", lambda g: g.replace("_", " ") + " videos", "Topic family"),
            ("length_bucket", lambda g: f"videos {g.lower()} long".replace("under 6 min long", "under 6 minutes long"), "Video length"),
            ("publish_weekday", lambda g: f"videos published on {g}", "Publish day")]
    for key, labeler, dim_label in dims:
        for metric in ("avgViewDuration", "views", "avgViewPct", "subsNet"):
            cmp_ = _group_compare(vids, metrics, key, metric, labeler)
            if not cmp_:
                continue
            text = (f"{cmp_['bestLabel'][0].upper()}{cmp_['bestLabel'][1:]} currently correlate with higher {METRIC_LABELS[metric]} than "
                    f"{cmp_['worstLabel']} ({_fmt_metric(metric, cmp_['bestValue'])} vs {_fmt_metric(metric, cmp_['worstValue'])} median in the "
                    f"first 28 days; {cmp_['bestN']} and {cmp_['worstN']} videos). This is an observed association, not proof of cause.")
            out.append({"kind": "comparison", "key": f"{key}:{metric}", "text": text,
                        "evidence": {"dimension": dim_label, "metric": metric, **cmp_}})
            break  # one insight per dimension keeps the panel readable
    if not out:
        out.append({"kind": "no_clear_pattern", "key": "no_clear_pattern",
                    "text": f"No clear pattern yet: across {len(vids)} videos, no topic type, family, length or publish day differs by "
                            f"{int(MIN_INSIGHT_DIFF * 100)}% or more with at least {MIN_GROUP_VIDEOS} videos per group.", "evidence": {}})
    return out


def topic_signals(store: AnalyticsStore, channel_id: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Relative first-28-day views per topic family / type vs the channel mean, shrunk toward 0 for small samples and capped."""
    now = now or utc_now()
    vids, metrics = eligible_videos(store, channel_id, now=now)
    vals = [metrics[v["video_id"]].get("views") for v in vids if metrics[v["video_id"]].get("views") is not None]
    if len(vals) < 2:
        return []
    overall = statistics.fmean(vals)
    if overall <= 0:
        return []
    out = []
    for key, kind, labeler in (("topic_family", "family", lambda g: g.replace("_", " ").title()), ("topic_type", "type", lambda g: TOPIC_TYPES.get(g, g))):
        groups: dict[str, list[float]] = {}
        for v in vids:
            g, val = v.get(key), metrics[v["video_id"]].get("views")
            if g and g != "other" and val is not None:
                groups.setdefault(g, []).append(val)
        for g, gv in groups.items():
            if len(gv) < 2:
                continue
            raw = statistics.fmean(gv) / overall - 1
            shrunk = raw * len(gv) / (len(gv) + FEEDBACK_SHRINK_K)
            lift = max(-FEEDBACK_MAX_LIFT, min(FEEDBACK_MAX_LIFT, shrunk))
            out.append({"key": f"{kind}:{g}", "kind": kind, "group": g, "label": labeler(g), "lift": round(lift, 4), "rawLift": round(raw, 4),
                        "videos": len(gv)})
    return sorted(out, key=lambda x: -x["lift"])


def feedback_adjustment(store: AnalyticsStore | None, channel_id: str | None, question: str, *, domain: str | None = None,
                        signals: list[dict[str, Any]] | None = None) -> float:
    """Bounded lift for one topic question. 0.0 whenever performance feedback is OFF (the default) or data is insufficient."""
    if store is None or not channel_id or not store.settings().get("usePerformanceFeedback"):
        return 0.0
    sig = signals if signals is not None else topic_signals(store, channel_id)
    if not sig:
        return 0.0
    cat = classify_topic(question, domain=domain)
    by_key = {s["key"]: s["lift"] for s in sig}
    lift = by_key.get(f"family:{cat['family']}", by_key.get(f"type:{cat['type']}", 0.0))
    return max(-FEEDBACK_MAX_LIFT, min(FEEDBACK_MAX_LIFT, float(lift)))


def apply_performance_feedback(candidates: list[dict[str, Any]], store: AnalyticsStore | None, channel_id: str | None, *,
                               domain: str | None = None) -> list[dict[str, Any]]:
    """Re-rank discovery candidates using analytics as ONE bounded input. With feedback OFF the input list is returned unchanged
    (same objects, same order). Original scores are never overwritten; duplicate/eligibility filtering happens elsewhere."""
    if store is None or not channel_id or not store.settings().get("usePerformanceFeedback"):
        return candidates
    sig = topic_signals(store, channel_id)
    if not sig:
        return candidates
    ranked = []
    for idx, cand in enumerate(candidates):
        q = str(cand.get("question") or cand.get("working_title") or "")
        lift = feedback_adjustment(store, channel_id, q, domain=domain, signals=sig)
        base = float(cand.get("score") or 0.0)
        ranked.append((-(base * (1 + lift)), idx, {**cand, "performance_feedback": {"lift": lift, "adjusted_score": round(base * (1 + lift), 2)}}))
    return [c for _s, _i, c in sorted(ranked, key=lambda t: (t[0], t[1]))]


def generate_alerts(store: AnalyticsStore, channel_id: str, *, now: datetime | None = None) -> list[str]:
    """Data-based, idempotent alerts. Each condition fires at most once (keyed), so repeated syncs never spam."""
    now = now or utc_now()
    created: list[str] = []
    vids = store.videos(channel_id)
    public_vids = [v for v in vids if v.get("privacy_status") in (None, "public")]
    for v in public_vids:
        age = video_age_days(v, now)
        if age is None or age > 21:
            continue
        perf = classify_performance(store, v, public_vids, now=now)
        if perf["label"] == "Strong Performer" and store.add_alert(
                f"strong:{v['video_id']}", severity="success", title="New video is outperforming the channel average",
                message=f"“{v.get('title')}”: {perf['reason']}", channel_id=channel_id, video_id=v["video_id"]):
            created.append(f"strong:{v['video_id']}")
        # subscriber gain at >= 2x the recent channel average (first 7 processed days)
        if age >= 7 + PROCESSED_LATENCY_DAYS:
            own = summarize_rows([r for r in first_days(store, v, 7) if not r.get("provisional")]).get("subsGained")
            recent = [summarize_rows([r for r in first_days(store, p, 7) if not r.get("provisional")]).get("subsGained")
                      for p in public_vids if p["video_id"] != v["video_id"] and (video_age_days(p, now) or 0) >= 7 + PROCESSED_LATENCY_DAYS][:10]
            recent = [x for x in recent if x is not None]
            if own is not None and len(recent) >= MIN_COMPARABLE_VIDEOS and own >= 5:
                avg = statistics.fmean(recent)
                if avg > 0 and own >= 2 * avg and store.add_alert(
                        f"subs2x:{v['video_id']}", severity="success", title="Strong subscriber growth",
                        message=f"“{v.get('title')}” gained {int(own)} subscribers in its first week, about {own / avg:.1f}× the recent channel average.",
                        channel_id=channel_id, video_id=v["video_id"]):
                    created.append(f"subs2x:{v['video_id']}")
    # average view duration drop: last 7 processed days vs the 28 before, with enough views in both windows
    rows = [r for r in store.daily("channel_daily", "channel_id", channel_id) if not r.get("provisional")]
    if len(rows) >= 35:
        recent, prior = rows[-7:], rows[-35:-7]
        r_s, p_s = summarize_rows(recent), summarize_rows(prior)
        if (r_s["views"] or 0) >= 100 and (p_s["views"] or 0) >= 400 and r_s["avgViewDuration"] and p_s["avgViewDuration"]:
            if r_s["avgViewDuration"] < 0.7 * p_s["avgViewDuration"]:
                week = recent[-1]["day"]
                if store.add_alert(f"avd_drop:{channel_id}:{week}", severity="warning", title="Average view duration dropped significantly",
                                   message=f"Last 7 processed days: {_fmt_metric('avgViewDuration', r_s['avgViewDuration'])} vs "
                                           f"{_fmt_metric('avgViewDuration', p_s['avgViewDuration'])} over the previous 28 days.",
                                   channel_id=channel_id):
                    created.append(f"avd_drop:{channel_id}:{week}")
    if len(public_vids) and len(eligible_videos(store, channel_id, now=now)[0]) < MIN_INSIGHT_VIDEOS:
        if store.add_alert(f"insufficient:{channel_id}", severity="info", title="Not enough data yet",
                           message=f"Performance patterns appear after {MIN_INSIGHT_VIDEOS} videos have at least a week of processed analytics. "
                                   "Monitoring continues automatically.", channel_id=channel_id):
            created.append(f"insufficient:{channel_id}")
    return created
