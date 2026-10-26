"""Phase 13: Persistent Schedule-Driven Full Automation Engine for YouTubeFactory Control Center.

Wraps existing factory functionality (Phase 3 topic discovery, Phase 7/8 resumable pipeline,
Phase 9 queue/autopilot, Phase 10 visual review & AI visual planning, Phase 11 JobManager,
and Phase 12 YouTube publishing workflow) without creating a duplicate queue, renderer, or uploader.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

AUTOMATION_REVIEWER = "YouTubeFactory Automation"
HUMAN_OPERATOR = "Human Operator"  # safe fallback identity for human UI actions when no explicit reviewer name is given
SCHEDULER_THREAD_NAME = "ytf-automation-scheduler"
SCHEMA_VERSION = 2
POLICY_VERSION = "13.0"
AUTO_PUBLISH_CONFIRMATION_TEXT = (
    "I understand that eligible videos may be uploaded to YouTube without another manual confirmation."
)

VALID_MODES = ("MANUAL", "ASSISTED", "FULL_AUTOMATION")
VALID_TOPIC_STRATEGIES = ("MANUAL_QUEUE", "AUTO_DISCOVERY", "MIXED")
VALID_FREQUENCIES = ("daily", "weekdays", "every_n_days")
VALID_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
WEEKDAY_MAP = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}
VALID_PUBLISH_MODES = ("EXACT_SCHEDULE", "PUBLISH_WHEN_READY")
VALID_VISIBILITIES = ("private", "unlisted", "public")
VALID_MISSED_POLICIES = ("HOLD_FOR_NEXT_SLOT", "PUBLISH_WHEN_READY", "SKIP_MISSED_SLOT")
VALID_FAILURE_POLICIES = ("STOP_ON_FAILURE", "SKIP_FAILED_PROJECT_AND_CONTINUE")
VALID_SLOT_STATUSES = (
    "PLANNED",
    "PRODUCTION_QUEUED",
    "IN_PRODUCTION",
    "WAITING_FOR_REVIEW",
    "READY",
    "WAITING_FOR_PUBLISH",
    "PUBLISHING",
    "PUBLISHED",
    "MISSED",
    "FAILED",
    "SKIPPED",
)

SENSITIVE_VISUAL_KEYWORDS = (
    "cutaway",
    "diagram",
    "cross-section",
    "cross section",
    "caliper",
    "piston",
    "rotor",
    "runout",
    "micrometer",
    "dial indicator",
    " schematic",
    "wiring",
    "multimeter",
    "sensor",
    "catalytic",
    "oscilloscope",
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    target = dt or utc_now()
    return target.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def slugify_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:48].rstrip("-") or "channel"


def validate_timezone(tz_name: str) -> ZoneInfo:
    if not tz_name or not isinstance(tz_name, str):
        raise ValueError("An IANA timezone is required (for example, America/Los_Angeles).")
    try:
        return ZoneInfo(tz_name.strip())
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {tz_name}") from exc


def default_profile_payload(
    *,
    name: str = "Before You Replace It",
    channel_id: str = "UCWlvSA0Pl8dR5vcouJv0l0g",
    channel_title: str = "Before You Replace It",
    domain: str = "automotive",
) -> dict[str, Any]:
    return {
        "name": name,
        "channel_id": channel_id,
        "channel_title": channel_title,
        "domain": domain,
        "mode": "ASSISTED",
        "topic_strategy": "MANUAL_QUEUE",
        "schedule": {
            "frequency_type": "weekdays",
            "weekdays": ["MON", "WED", "FRI"],
            "every_n_days": 2,
            "publish_time": "09:00",
            "timezone": "America/Los_Angeles",
            "start_date": None,
            "end_date": None,
            "production_lead_hours": 24,
            "target_videos_per_week": 3,
        },
        "ready_buffer": 0,
        "budgets": {
            "max_spend_per_video": 1.00,
            "max_spend_per_day": 2.00,
            "max_spend_per_week": 5.00,
            "min_remaining_lifetime_budget": 0.50,
        },
        "visual_permissions": {
            "allow_web_visuals": True,
            "allow_ai_visuals": False,
        },
        "gates": {
            "auto_resolve_research_conflicts": False,
            "auto_script_approval": False,
            "stop_on_warning": True,
            "auto_visual_approval": False,
            "auto_ai_visual_approval": False,
            "auto_render_acceptance": False,
            "auto_publish": False,
            "auto_publish_confirmation": "",
        },
        "publishing": {
            "publish_mode": "EXACT_SCHEDULE",
            "visibility": "private",
            "title_template": "{generated_title}",
            "description_behavior": "generated",
            "description_template": "",
            "default_tags": [],
        },
        "missed_slot_policy": "HOLD_FOR_NEXT_SLOT",
        "failure_policy": "STOP_ON_FAILURE",
        "enabled": False,
        "paused": False,
        "pause_after_current": False,
        "status_reason": "Automation is off.",
    }


def validate_and_normalize_profile(payload: dict[str, Any], existing: dict[str, Any] | None = None, *,
                                   now_utc: datetime | None = None) -> dict[str, Any]:
    base = default_profile_payload()
    if existing:
        for k, v in existing.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                base[k] = {**base[k], **v}
            else:
                base[k] = v

    merged: dict[str, Any] = dict(base)
    for key in (
        "id",
        "name",
        "channel_id",
        "channel_title",
        "domain",
        "mode",
        "topic_strategy",
        "ready_buffer",
        "missed_slot_policy",
        "failure_policy",
        "enabled",
        "paused",
        "pause_after_current",
        "status_reason",
    ):
        if key in payload and payload[key] is not None:
            merged[key] = payload[key]

    for dict_key in ("schedule", "budgets", "visual_permissions", "gates", "publishing"):
        if dict_key in payload and isinstance(payload[dict_key], dict):
            merged[dict_key] = {**merged.get(dict_key, {}), **payload[dict_key]}

    name = str(merged.get("name") or "").strip()
    if not name:
        raise ValueError("Profile name is required.")
    merged["name"] = name[:100]
    merged["channel_id"] = str(merged.get("channel_id") or "").strip()
    merged["channel_title"] = str(merged.get("channel_title") or name).strip()
    merged["domain"] = str(merged.get("domain") or "automotive").strip()

    if merged["mode"] not in VALID_MODES:
        raise ValueError(f"Invalid automation mode '{merged['mode']}'. Must be one of {VALID_MODES}.")
    if merged["topic_strategy"] not in VALID_TOPIC_STRATEGIES:
        raise ValueError(f"Invalid topic strategy '{merged['topic_strategy']}'. Must be one of {VALID_TOPIC_STRATEGIES}.")
    if merged["missed_slot_policy"] not in VALID_MISSED_POLICIES:
        raise ValueError(f"Invalid missed slot policy '{merged['missed_slot_policy']}'.")
    if merged["failure_policy"] not in VALID_FAILURE_POLICIES:
        raise ValueError(f"Invalid failure policy '{merged['failure_policy']}'.")

    # Schedule validation
    sched = dict(merged["schedule"])
    freq = str(sched.get("frequency_type") or "weekdays").lower()
    if freq not in VALID_FREQUENCIES:
        raise ValueError(f"Invalid schedule frequency_type '{freq}'. Must be one of {VALID_FREQUENCIES}.")
    sched["frequency_type"] = freq

    weekdays = [str(w).upper().strip()[:3] for w in (sched.get("weekdays") or []) if str(w).strip()]
    weekdays = [w for w in VALID_WEEKDAYS if w in weekdays]
    if freq == "weekdays" and not weekdays:
        raise ValueError("At least one weekday must be selected for weekday schedules.")
    sched["weekdays"] = weekdays or ["MON", "WED", "FRI"]

    every_n = int(sched.get("every_n_days") or 1)
    if every_n < 1 or every_n > 90:
        raise ValueError("every_n_days must be between 1 and 90.")
    sched["every_n_days"] = every_n

    pub_time = str(sched.get("publish_time") or "09:00").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", pub_time):
        raise ValueError("publish_time must be in 24-hour HH:MM format (for example, 09:00).")
    sched["publish_time"] = pub_time

    tz_name = str(sched.get("timezone") or "America/Los_Angeles").strip()
    validate_timezone(tz_name)
    sched["timezone"] = tz_name

    for date_field in ("start_date", "end_date"):
        val = sched.get(date_field)
        if val:
            val_str = str(val).strip()
            try:
                date.fromisoformat(val_str)
            except ValueError as exc:
                raise ValueError(f"{date_field} must be YYYY-MM-DD.") from exc
            sched[date_field] = val_str
        else:
            sched[date_field] = None
    if sched["start_date"] and sched["end_date"]:
        if date.fromisoformat(sched["end_date"]) < date.fromisoformat(sched["start_date"]):
            raise ValueError("end_date cannot be earlier than start_date.")

    # Stable schedule anchor (every-N-days counts from it). An explicit start_date is the anchor; otherwise the anchor is persisted
    # once, at profile creation (local date in the profile's timezone), and is never recomputed from today's date afterwards.
    prior_anchor = ((existing or {}).get("schedule") or {}).get("anchor_date") or (payload.get("schedule") or {}).get("anchor_date")
    if sched["start_date"]:
        sched["anchor_date"] = sched["start_date"]
    elif prior_anchor:
        sched["anchor_date"] = str(date.fromisoformat(str(prior_anchor)))
    else:
        sched["anchor_date"] = (now_utc or utc_now()).astimezone(validate_timezone(tz_name)).date().isoformat()

    lead_hours = int(sched.get("production_lead_hours") if sched.get("production_lead_hours") is not None else 24)
    if lead_hours < 0 or lead_hours > 336:
        raise ValueError("production_lead_hours must be between 0 and 336.")
    sched["production_lead_hours"] = lead_hours

    if freq == "daily":
        sched["target_videos_per_week"] = 7
    elif freq == "weekdays":
        sched["target_videos_per_week"] = len(sched["weekdays"])
    else:
        sched["target_videos_per_week"] = max(1, round(7 / every_n))
    merged["schedule"] = sched

    ready_buffer = int(merged.get("ready_buffer") or 0)
    if ready_buffer < 0 or ready_buffer > 20:
        raise ValueError("ready_buffer must be between 0 and 20.")
    merged["ready_buffer"] = ready_buffer

    # Budgets validation
    budgets = dict(merged["budgets"])
    for bkey in ("max_spend_per_video", "max_spend_per_day", "max_spend_per_week", "min_remaining_lifetime_budget"):
        val = float(budgets.get(bkey) if budgets.get(bkey) is not None else 0.0)
        if val < 0:
            raise ValueError(f"{bkey} cannot be negative.")
        budgets[bkey] = round(val, 4)
    merged["budgets"] = budgets

    # Visual permissions
    vperm = dict(merged["visual_permissions"])
    vperm["allow_web_visuals"] = bool(vperm.get("allow_web_visuals", True))
    vperm["allow_ai_visuals"] = bool(vperm.get("allow_ai_visuals", False))
    merged["visual_permissions"] = vperm

    # Gates & Mode safety
    gates = dict(merged["gates"])
    gates["auto_resolve_research_conflicts"] = bool(gates.get("auto_resolve_research_conflicts", False))
    gates["auto_script_approval"] = bool(gates.get("auto_script_approval", False))
    gates["stop_on_warning"] = bool(gates.get("stop_on_warning", True))
    gates["auto_visual_approval"] = bool(gates.get("auto_visual_approval", False))
    gates["auto_ai_visual_approval"] = bool(gates.get("auto_ai_visual_approval", False))
    gates["auto_render_acceptance"] = bool(gates.get("auto_render_acceptance", False))
    gates["auto_publish"] = bool(gates.get("auto_publish", False))
    gates["auto_publish_confirmation"] = str(gates.get("auto_publish_confirmation") or "").strip()

    if merged["mode"] == "MANUAL":
        gates["auto_resolve_research_conflicts"] = False
        gates["auto_script_approval"] = False
        gates["auto_visual_approval"] = False
        gates["auto_ai_visual_approval"] = False
        gates["auto_render_acceptance"] = False
        gates["auto_publish"] = False
    elif merged["mode"] == "ASSISTED":
        gates["auto_publish"] = False

    if gates["auto_publish"]:
        if gates["auto_publish_confirmation"] != AUTO_PUBLISH_CONFIRMATION_TEXT:
            raise ValueError(
                "Enabling Auto Publish requires explicit confirmation: "
                f'"{AUTO_PUBLISH_CONFIRMATION_TEXT}"'
            )
    merged["gates"] = gates

    # Publishing settings
    pub = dict(merged["publishing"])
    pmode = str(pub.get("publish_mode") or "EXACT_SCHEDULE").upper()
    if pmode not in VALID_PUBLISH_MODES:
        raise ValueError(f"Invalid publish_mode '{pmode}'. Must be one of {VALID_PUBLISH_MODES}.")
    pub["publish_mode"] = pmode
    vis = str(pub.get("visibility") or "private").lower()
    if vis not in VALID_VISIBILITIES:
        raise ValueError(f"Invalid visibility '{vis}'. Must be one of {VALID_VISIBILITIES}.")
    pub["visibility"] = vis
    pub["title_template"] = str(pub.get("title_template") or "{generated_title}").strip() or "{generated_title}"
    pub["description_behavior"] = str(pub.get("description_behavior") or "generated").lower()
    pub["description_template"] = str(pub.get("description_template") or "")
    raw_tags = pub.get("default_tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    pub["default_tags"] = [str(t).strip() for t in raw_tags if str(t).strip()][:30]
    merged["publishing"] = pub

    merged["enabled"] = bool(merged.get("enabled", False))
    merged["paused"] = bool(merged.get("paused", False))
    merged["pause_after_current"] = bool(merged.get("pause_after_current", False))
    merged["status_reason"] = str(merged.get("status_reason") or ("Enabled" if merged["enabled"] else "Automation is off."))

    if not merged.get("id"):
        merged["id"] = slugify_id(merged.get("channel_title") or merged["name"])
    return merged


def _resolve_local_datetime(d: date, hh: int, mm: int, tz: ZoneInfo) -> datetime:
    """Resolve local date + HH:MM in IANA timezone, handling DST gaps (spring-forward) and folds (fall-back) deterministically."""
    candidate0 = datetime(d.year, d.month, d.day, hh, mm, 0, tzinfo=tz, fold=0)
    utc0 = candidate0.astimezone(timezone.utc)
    roundtrip0 = utc0.astimezone(tz)
    if (roundtrip0.year, roundtrip0.month, roundtrip0.day, roundtrip0.hour, roundtrip0.minute) == (
        d.year,
        d.month,
        d.day,
        hh,
        mm,
    ):
        return candidate0
    # Spring-forward gap: advance by 1 hour to land in valid post-transition local time
    shifted = (datetime(d.year, d.month, d.day, hh, mm, 0) + timedelta(hours=1)).replace(tzinfo=tz, fold=1)
    return shifted.astimezone(timezone.utc).astimezone(tz)


def make_slot_id(profile_id: str, local_dt: datetime, tz_name: str) -> str:
    tz_slug = re.sub(r"[^A-Za-z0-9_-]+", "-", tz_name.strip())
    stamp = local_dt.strftime("%Y-%m-%dT%H-%M")
    return f"{slugify_id(profile_id)}__{stamp}-{tz_slug}"


def compute_upcoming_slots(
    profile: dict[str, Any],
    *,
    now_utc: datetime | None = None,
    horizon_days: int = 21,
    max_slots: int = 12,
) -> list[dict[str, Any]]:
    """Calculate upcoming publish slots and production start times in the profile's IANA timezone."""
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    sched = profile["schedule"]
    tz_name = sched["timezone"]
    tz = validate_timezone(tz_name)
    now_local = now_utc.astimezone(tz)

    hh, mm = (int(x) for x in sched["publish_time"].split(":"))
    lead_hours = int(sched.get("production_lead_hours") or 24)
    freq = sched["frequency_type"]
    weekdays_allowed = {WEEKDAY_MAP[w] for w in sched.get("weekdays", []) if w in WEEKDAY_MAP}
    every_n = max(1, int(sched.get("every_n_days") or 1))

    start_d = date.fromisoformat(sched["start_date"]) if sched.get("start_date") else now_local.date() - timedelta(days=1)
    end_d = date.fromisoformat(sched["end_date"]) if sched.get("end_date") else None
    cursor_d = max(now_local.date() - timedelta(days=1), start_d)
    anchor_d: date | None = None
    if freq == "every_n_days":
        anchor_raw = sched.get("start_date") or sched.get("anchor_date")
        if not anchor_raw:
            raise ValueError("every_n_days schedule has no persisted anchor_date (refusing to anchor on today's date).")
        anchor_d = date.fromisoformat(str(anchor_raw))

    results: list[dict[str, Any]] = []
    for day_offset in range(horizon_days + 2):
        d = cursor_d + timedelta(days=day_offset)
        if d < start_d:
            continue
        if end_d and d > end_d:
            break
        if freq == "weekdays" and d.weekday() not in weekdays_allowed:
            continue
        if freq == "every_n_days" and anchor_d is not None and ((d - anchor_d).days % every_n) != 0:
            continue

        local_dt = _resolve_local_datetime(d, hh, mm, tz)
        pub_utc = local_dt.astimezone(timezone.utc)
        if pub_utc < now_utc - timedelta(minutes=1):
            continue
        prod_utc = pub_utc - timedelta(hours=lead_hours)
        slot_id = make_slot_id(profile["id"], local_dt, tz_name)
        results.append(
            {
                "id": slot_id,
                "profile_id": profile["id"],
                "scheduled_publish_local": local_dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "scheduled_publish_local_display": local_dt.strftime("%Y-%m-%d %H:%M %Z"),
                "scheduled_publish_utc": iso_utc(pub_utc),
                "production_start_utc": iso_utc(prod_utc),
                "timezone": tz_name,
            }
        )
        if len(results) >= max_slots:
            break
    return results


from contextlib import contextmanager


class AutomationStore:
    """SQLite persistence layer for automation profiles, slots, events, and scheduler metadata."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.migration_backup: Path | None = None
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA synchronous=FULL")  # durability: every committed transaction is on disk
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
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_title TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    topic_strategy TEXT NOT NULL,
                    schedule_json TEXT NOT NULL,
                    ready_buffer INTEGER NOT NULL DEFAULT 0,
                    budgets_json TEXT NOT NULL,
                    visual_permissions_json TEXT NOT NULL,
                    gates_json TEXT NOT NULL,
                    publishing_json TEXT NOT NULL,
                    missed_slot_policy TEXT NOT NULL,
                    failure_policy TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    paused INTEGER NOT NULL DEFAULT 0,
                    pause_after_current INTEGER NOT NULL DEFAULT 0,
                    status_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS slots (
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL,
                    scheduled_publish_local TEXT NOT NULL,
                    scheduled_publish_utc TEXT NOT NULL,
                    production_start_utc TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    assigned_project TEXT,
                    queue_item_id TEXT,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    publish_result_json TEXT,
                    video_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_slots_profile_utc ON slots(profile_id, scheduled_publish_utc);
                CREATE INDEX IF NOT EXISTS idx_slots_project ON slots(assigned_project);

                CREATE TABLE IF NOT EXISTS automation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    profile_id TEXT,
                    slot_id TEXT,
                    project_slug TEXT,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT,
                    actor TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_events_ts ON automation_events(timestamp DESC);

                CREATE TABLE IF NOT EXISTS scheduler_meta (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        with self._lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")  # persistent setting; crash-safe with synchronous=FULL
            self._migrate()

    def schema_version(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM scheduler_meta WHERE key = 'schema_version'").fetchone()
            return int(json.loads(row["value_json"])) if row else 1

    def backup_to(self, dest: Path) -> Path:
        """Consistent online copy (SQLite backup API)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src = sqlite3.connect(str(self.db_path), timeout=15.0)
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        return dest

    def _migrate(self) -> None:
        """Schema v2 (Phase 13.1): profiles.archived_at + a persisted schedule anchor_date. One transaction; never drops data.
        A database that already holds rows is backed up first."""
        if self.schema_version() >= SCHEMA_VERSION:
            return
        with self._connect() as conn:
            has_rows = any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("profiles", "slots", "automation_events", "scheduler_meta"))
        if has_rows:
            self.migration_backup = self.backup_to(self.db_path.with_name(f"{self.db_path.stem}.pre-v{SCHEMA_VERSION}-{utc_now().strftime('%Y%m%dT%H%M%SZ')}.bak"))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(profiles)")}
            if "archived_at" not in cols:
                conn.execute("ALTER TABLE profiles ADD COLUMN archived_at TEXT")
            for row in conn.execute("SELECT id, schedule_json, created_at FROM profiles").fetchall():
                sched = json.loads(row["schedule_json"])
                if not sched.get("anchor_date"):
                    created = parse_iso_utc(row["created_at"]) or utc_now()
                    try:
                        tz = validate_timezone(sched.get("timezone") or "America/Los_Angeles")
                    except ValueError:
                        tz = ZoneInfo("UTC")
                    sched["anchor_date"] = sched.get("start_date") or created.astimezone(tz).date().isoformat()
                    conn.execute("UPDATE profiles SET schedule_json = ? WHERE id = ?", (json.dumps(sched), row["id"]))
            conn.execute(
                "INSERT INTO scheduler_meta (key, value_json, updated_at) VALUES ('schema_version', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (json.dumps(SCHEMA_VERSION), iso_utc()),
            )

    def _row_to_profile(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "channel_id": row["channel_id"],
            "channel_title": row["channel_title"],
            "domain": row["domain"],
            "mode": row["mode"],
            "topic_strategy": row["topic_strategy"],
            "schedule": json.loads(row["schedule_json"]),
            "ready_buffer": int(row["ready_buffer"]),
            "budgets": json.loads(row["budgets_json"]),
            "visual_permissions": json.loads(row["visual_permissions_json"]),
            "gates": json.loads(row["gates_json"]),
            "publishing": json.loads(row["publishing_json"]),
            "missed_slot_policy": row["missed_slot_policy"],
            "failure_policy": row["failure_policy"],
            "enabled": bool(row["enabled"]),
            "paused": bool(row["paused"]),
            "pause_after_current": bool(row["pause_after_current"]),
            "status_reason": row["status_reason"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "archived_at": row["archived_at"] if "archived_at" in row.keys() else None,
        }

    def _row_to_slot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "profile_id": row["profile_id"],
            "scheduled_publish_local": row["scheduled_publish_local"],
            "scheduled_publish_utc": row["scheduled_publish_utc"],
            "production_start_utc": row["production_start_utc"],
            "timezone": row["timezone"],
            "assigned_project": row["assigned_project"],
            "queue_item_id": row["queue_item_id"],
            "status": row["status"],
            "attempt_count": int(row["attempt_count"]),
            "publish_result": json.loads(row["publish_result_json"]) if row["publish_result_json"] else None,
            "video_id": row["video_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
            "reason": row["reason"],
        }

    def list_profiles(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        """Active (non-archived) profiles; archived ones only on request (audit)."""
        with self._lock, self._connect() as conn:
            sql = "SELECT * FROM profiles " + ("" if include_archived else "WHERE archived_at IS NULL ") + "ORDER BY created_at ASC"
            return [self._row_to_profile(r) for r in conn.execute(sql).fetchall()]

    def archive_profile(self, profile_id: str, *, reason: str) -> dict[str, Any] | None:
        """Soft delete: the profile row, its slots and its events stay for audit; it is disabled and hidden from scheduling."""
        now_s = iso_utc()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE profiles SET archived_at = ?, enabled = 0, paused = 0, pause_after_current = 0, status_reason = ?, updated_at = ? "
                    "WHERE id = ? AND archived_at IS NULL",
                    (now_s, reason, now_s, profile_id),
                )
            return self.get_profile(profile_id)

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            return self._row_to_profile(row) if row else None

    def save_profile(self, profile: dict[str, Any], *, is_new: bool = False) -> dict[str, Any]:
        now_s = iso_utc()
        with self._lock:
            existing = self.get_profile(profile["id"])
            if is_new and existing:
                suffix = 2
                base_id = profile["id"]
                while self.get_profile(f"{base_id}-{suffix}"):
                    suffix += 1
                profile = {**profile, "id": f"{base_id}-{suffix}"}
                existing = None
            created_at = existing["created_at"] if existing else (profile.get("created_at") or now_s)
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO profiles (
                        id, name, channel_id, channel_title, domain, mode, topic_strategy,
                        schedule_json, ready_buffer, budgets_json, visual_permissions_json,
                        gates_json, publishing_json, missed_slot_policy, failure_policy,
                        enabled, paused, pause_after_current, status_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name,
                        channel_id=excluded.channel_id,
                        channel_title=excluded.channel_title,
                        domain=excluded.domain,
                        mode=excluded.mode,
                        topic_strategy=excluded.topic_strategy,
                        schedule_json=excluded.schedule_json,
                        ready_buffer=excluded.ready_buffer,
                        budgets_json=excluded.budgets_json,
                        visual_permissions_json=excluded.visual_permissions_json,
                        gates_json=excluded.gates_json,
                        publishing_json=excluded.publishing_json,
                        missed_slot_policy=excluded.missed_slot_policy,
                        failure_policy=excluded.failure_policy,
                        enabled=excluded.enabled,
                        paused=excluded.paused,
                        pause_after_current=excluded.pause_after_current,
                        status_reason=excluded.status_reason,
                        updated_at=excluded.updated_at
                    """,
                    (
                        profile["id"],
                        profile["name"],
                        profile["channel_id"],
                        profile["channel_title"],
                        profile["domain"],
                        profile["mode"],
                        profile["topic_strategy"],
                        json.dumps(profile["schedule"]),
                        int(profile["ready_buffer"]),
                        json.dumps(profile["budgets"]),
                        json.dumps(profile["visual_permissions"]),
                        json.dumps(profile["gates"]),
                        json.dumps(profile["publishing"]),
                        profile["missed_slot_policy"],
                        profile["failure_policy"],
                        1 if profile["enabled"] else 0,
                        1 if profile["paused"] else 0,
                        1 if profile["pause_after_current"] else 0,
                        profile.get("status_reason") or "",
                        created_at,
                        now_s,
                    ),
                )
            return self.get_profile(profile["id"]) or profile

    def list_slots(self, profile_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if profile_id:
                rows = conn.execute(
                    "SELECT * FROM slots WHERE profile_id = ? ORDER BY scheduled_publish_utc ASC LIMIT ?",
                    (profile_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM slots ORDER BY scheduled_publish_utc ASC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_slot(r) for r in rows]

    def get_slot(self, slot_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()
            return self._row_to_slot(row) if row else None

    def ensure_slot(self, slot_spec: dict[str, Any]) -> dict[str, Any]:
        """Idempotently insert a planned slot if it does not already exist."""
        now_s = iso_utc()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO slots (
                        id, profile_id, scheduled_publish_local, scheduled_publish_utc,
                        production_start_utc, timezone, assigned_project, queue_item_id,
                        status, attempt_count, publish_result_json, video_id,
                        created_at, updated_at, completed_at, reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?, ?, NULL, ?)
                    """,
                    (
                        slot_spec["id"],
                        slot_spec["profile_id"],
                        slot_spec["scheduled_publish_local"],
                        slot_spec["scheduled_publish_utc"],
                        slot_spec["production_start_utc"],
                        slot_spec["timezone"],
                        slot_spec.get("assigned_project"),
                        slot_spec.get("queue_item_id"),
                        slot_spec.get("status") or "PLANNED",
                        now_s,
                        now_s,
                        slot_spec.get("reason") or "Scheduled slot planned.",
                    ),
                )
            return self.get_slot(slot_spec["id"])  # type: ignore[return-value]

    def update_slot(self, slot_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            cur = self.get_slot(slot_id)
            if not cur:
                return None
            new_project = fields.get("assigned_project", cur["assigned_project"])
            new_status = fields.get("status", cur["status"])
            with self._connect() as conn:
                if new_project and new_status not in ("MISSED", "SKIPPED", "FAILED"):
                    conflict = conn.execute(
                        """
                        SELECT id FROM slots
                        WHERE assigned_project = ? AND id != ?
                          AND status NOT IN ('MISSED', 'SKIPPED', 'FAILED')
                        """,
                        (new_project, slot_id),
                    ).fetchone()
                    if conflict:
                        raise ValueError(
                            f"Project '{new_project}' is already assigned to slot '{conflict['id']}'. "
                            "A video cannot be assigned to multiple slots."
                        )

                updated = {**cur, **fields, "updated_at": iso_utc()}
                conn.execute(
                    """
                    UPDATE slots SET
                        scheduled_publish_local = ?,
                        scheduled_publish_utc = ?,
                        production_start_utc = ?,
                        timezone = ?,
                        assigned_project = ?,
                        queue_item_id = ?,
                        status = ?,
                        attempt_count = ?,
                        publish_result_json = ?,
                        video_id = ?,
                        updated_at = ?,
                        completed_at = ?,
                        reason = ?
                    WHERE id = ?
                    """,
                    (
                        updated["scheduled_publish_local"],
                        updated["scheduled_publish_utc"],
                        updated["production_start_utc"],
                        updated["timezone"],
                        updated["assigned_project"],
                        updated["queue_item_id"],
                        updated["status"],
                        int(updated["attempt_count"]),
                        json.dumps(updated["publish_result"]) if updated.get("publish_result") is not None else None,
                        updated.get("video_id"),
                        updated["updated_at"],
                        updated.get("completed_at"),
                        updated.get("reason") or "",
                        slot_id,
                    ),
                )
            return self.get_slot(slot_id)

    def log_event(
        self,
        event_type: str,
        message: str,
        *,
        status: str = "info",
        profile_id: str | None = None,
        slot_id: str | None = None,
        project_slug: str | None = None,
        details: dict[str, Any] | None = None,
        actor: str = AUTOMATION_REVIEWER,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        ts = timestamp or iso_utc()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO automation_events (
                    timestamp, profile_id, slot_id, project_slug,
                    event_type, status, message, details_json, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    profile_id,
                    slot_id,
                    project_slug,
                    event_type,
                    status,
                    message,
                    json.dumps(details) if details is not None else None,
                    actor,
                ),
            )
            row_id = cur.lastrowid
            return {
                "id": row_id,
                "timestamp": ts,
                "profile_id": profile_id,
                "slot_id": slot_id,
                "project_slug": project_slug,
                "event_type": event_type,
                "status": status,
                "message": message,
                "details": details or {},
                "actor": actor,
            }

    def list_events(self, limit: int = 100, profile_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if profile_id:
                rows = conn.execute(
                    "SELECT * FROM automation_events WHERE profile_id = ? ORDER BY id DESC LIMIT ?",
                    (profile_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM automation_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "id": r["id"],
                    "timestamp": r["timestamp"],
                    "profile_id": r["profile_id"],
                    "slot_id": r["slot_id"],
                    "project_slug": r["project_slug"],
                    "event_type": r["event_type"],
                    "status": r["status"],
                    "message": r["message"],
                    "details": json.loads(r["details_json"]) if r["details_json"] else {},
                    "actor": r["actor"],
                }
                for r in rows
            ]

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM scheduler_meta WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value_json"]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        now_s = iso_utc()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduler_meta (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value), now_s),
            )


# ---------------------------------------------------------------- Policy & Gate Evaluation


def evaluate_budget_limits(
    root: Path,
    profile: dict[str, Any],
    *,
    project_slug: str | None = None,
    estimated_next_cost: float = 0.0,
    now_utc: datetime | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify per-video, daily, weekly, minimum remaining lifetime, and hard lifetime cap before paid work."""
    from scripts.youtube_factory.phase3.config import load_settings
    from scripts.youtube_factory.phase3.llm import SpendLedger

    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    settings = load_settings(root)
    ledger = SpendLedger(settings.spend_ledger)
    loaded = ledger.load()
    entries = list(loaded.get("calls") or loaded.get("entries") or [])

    lifetime_spend = round(float(loaded.get("total_usd", 0.0)), 6)
    lifetime_cap = float(settings.max_spend_usd or 5.0)
    remaining_lifetime = round(max(0.0, lifetime_cap - lifetime_spend), 6)

    day_cutoff = now_utc - timedelta(hours=24)
    week_cutoff = now_utc - timedelta(days=7)
    daily_spend = 0.0
    weekly_spend = 0.0
    for entry in entries:
        cost = float(entry.get("usd") or entry.get("cost_usd") or entry.get("amount_usd") or 0.0)
        ts = parse_iso_utc(entry.get("at") or entry.get("timestamp"))
        if ts:
            if ts >= day_cutoff:
                daily_spend += cost
            if ts >= week_cutoff:
                weekly_spend += cost

    project_spend = 0.0
    if project_slug:
        bpath = root / "projects" / project_slug / "budget.json"
        if bpath.is_file():
            try:
                bdata = json.loads(bpath.read_text(encoding="utf-8"))
                project_spend = sum(float(v) for v in (bdata.get("spent") or {}).values())
            except Exception:
                project_spend = 0.0

    budgets = profile.get("budgets") or {}
    max_video = float(budgets.get("max_spend_per_video", 1.0))
    max_day = float(budgets.get("max_spend_per_day", 2.0))
    max_week = float(budgets.get("max_spend_per_week", 5.0))
    min_rem = float(budgets.get("min_remaining_lifetime_budget", 0.5))

    summary = {
        "lifetimeSpend": round(lifetime_spend, 4),
        "lifetimeCap": round(lifetime_cap, 4),
        "remainingLifetime": round(remaining_lifetime, 4),
        "dailySpend": round(daily_spend, 4),
        "weeklySpend": round(weekly_spend, 4),
        "projectSpend": round(project_spend, 4),
    }

    if lifetime_spend + estimated_next_cost > lifetime_cap + 1e-9:
        return False, f"Budget Limit: Lifetime spend (${lifetime_spend:.2f}) reached cap (${lifetime_cap:.2f}).", summary
    if remaining_lifetime - estimated_next_cost < min_rem - 1e-9:
        return (
            False,
            f"Budget Limit: Remaining lifetime budget (${remaining_lifetime:.2f}) is below minimum reserve (${min_rem:.2f}).",
            summary,
        )
    if project_spend + estimated_next_cost > max_video + 1e-9:
        return (
            False,
            f"Budget Limit: Project spend (${project_spend:.2f}) reached max spend per video (${max_video:.2f}).",
            summary,
        )
    if daily_spend + estimated_next_cost > max_day + 1e-9:
        return (
            False,
            f"Budget Limit: Daily spend (${daily_spend:.2f}) reached max daily budget (${max_day:.2f}).",
            summary,
        )
    if weekly_spend + estimated_next_cost > max_week + 1e-9:
        return (
            False,
            f"Budget Limit: Weekly spend (${weekly_spend:.2f}) reached max weekly budget (${max_week:.2f}).",
            summary,
        )
    return True, "OK", summary


def queue_item(q: Any, item_id: str | None) -> dict[str, Any] | None:
    """The factory Queue's record for item_id, or None. (Queue exposes find(), which raises when the id is unknown; it has no get().)"""
    if not item_id:
        return None
    return next((rec for rec in q.items if rec.get("id") == item_id), None)


def _read_topic(root: Path, slug: str) -> str | None:
    try:
        topic = json.loads((root / "projects" / slug / "topic.json").read_text(encoding="utf-8"))
        return str(topic.get("question") or "").strip() or None
    except (OSError, ValueError, AttributeError):
        return None


def _performance_ranked(root: Path, profile: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Phase 14 optional topic feedback: analytics may re-order already-discovered candidates by a bounded (+/-15%) lift. Duplicate
    protection, eligibility, domain fit and editorial checks are unchanged (they run on the result). OFF by default; any analytics
    problem leaves the original order."""
    try:
        from .analytics import AnalyticsStore, apply_performance_feedback

        db = Path(root) / "ui" / "backend" / "data" / "analytics.db"
        if not db.is_file():
            return candidates
        return apply_performance_feedback(candidates, AnalyticsStore(db), profile.get("channel_id"), domain=profile.get("domain"))
    except Exception:  # noqa: BLE001 - feedback must never block topic selection
        return candidates


def select_topic_for_slot(
    root: Path,
    profile: dict[str, Any],
    store: AutomationStore,
    slot_id: str | None = None,
    *,
    discover_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Select a topic for an automation slot using MANUAL_QUEUE, AUTO_DISCOVERY, or MIXED strategy."""
    from scripts.youtube_factory.core.autopilot import Queue
    from scripts.youtube_factory.phase3.topics import discover, existing_topics, find_duplicates

    strategy = profile["topic_strategy"]
    domain = profile["domain"]
    q = Queue(root)

    # Active slots' queue items or projects so we don't pick an already-assigned queue item
    assigned_queue_ids = {
        s.get("queue_item_id")
        for s in store.list_slots()
        if s.get("queue_item_id") and s.get("status") not in ("MISSED", "SKIPPED", "FAILED")
    }

    def pick_from_manual_queue() -> dict[str, Any] | None:
        for item in q.items:
            if (
                item.get("status") == "queued"
                and (item.get("domain") or "automotive") == domain
                and item.get("id") not in assigned_queue_ids
            ):
                return item
        return None

    if strategy in ("MANUAL_QUEUE", "MIXED"):
        queued_item = pick_from_manual_queue()
        if queued_item:
            reason = f"Selected queued topic '{queued_item['idea']}' ({queued_item['id']}) from manual queue for domain '{domain}'."
            store.log_event(
                "topic_selected",
                reason,
                status="completed",
                profile_id=profile["id"],
                slot_id=slot_id,
                project_slug=queued_item.get("project_slug"),
                details={"strategy": strategy, "source": "manual_queue", "queue_item_id": queued_item["id"], "idea": queued_item["idea"]},
            )
            return {"ok": True, "source": "manual_queue", "queue_item": queued_item, "reason": reason}
        if strategy == "MANUAL_QUEUE":
            reason = f"Queue Empty: No queued ideas available for domain '{domain}' in MANUAL_QUEUE mode."
            store.log_event(
                "topic_selection_blocked",
                reason,
                status="blocked",
                profile_id=profile["id"],
                slot_id=slot_id,
                details={"strategy": strategy, "domain": domain},
            )
            return {"ok": False, "reason": reason, "code": "QUEUE_EMPTY"}

    # AUTO_DISCOVERY or MIXED fallback when manual queue is empty
    run_discover = discover_fn or discover
    disc = run_discover(root, api_key="")
    candidates = disc.get("candidates") or []
    candidates = _performance_ranked(root, profile, candidates)  # Phase 14: no-op unless Performance Feedback is ON

    # Build comprehensive duplicate corpus: existing projects + queue items + publish history
    corpus: list[tuple[str, str]] = list(existing_topics(root))
    for item in q.items:
        if item.get("idea"):
            corpus.append((f"queue/{item.get('id')}", str(item["idea"])))
    from .publish_history import published_topic_corpus

    corpus.extend(published_topic_corpus(root))  # the canonical Phase 12 history (UI uploads + factory pipeline uploads)
    queue_by_id = {item.get("id"): item for item in q.items}
    for s in store.list_slots(limit=1000):  # topics already claimed by automation slots
        if s.get("status") in ("MISSED", "SKIPPED", "FAILED"):
            continue
        if s.get("assigned_project"):
            t = _read_topic(root, s["assigned_project"])
            if t:
                corpus.append((f"slot/{s['id']}", t))
        item = queue_by_id.get(s.get("queue_item_id"))
        if item and item.get("idea"):
            corpus.append((f"slot/{s['id']}", str(item["idea"])))

    chosen_cand: dict[str, Any] | None = None
    for cand in candidates:
        question = str(cand.get("question") or "").strip()
        if not question:
            continue
        dups = find_duplicates(question, corpus)
        if dups:
            continue
        chosen_cand = cand
        break

    if not chosen_cand:
        reason = f"Topic Discovery Exhausted: All discovered candidates for '{domain}' matched existing projects, queue, or publish history."
        store.log_event(
            "topic_selection_blocked",
            reason,
            status="blocked",
            profile_id=profile["id"],
            slot_id=slot_id,
            details={"strategy": strategy, "domain": domain},
        )
        return {"ok": False, "reason": reason, "code": "NO_UNIQUE_TOPICS"}

    rec = q.add(
        chosen_cand["question"],
        domain=domain,
    )
    rec["notes"] = f"Auto-discovered by {AUTOMATION_REVIEWER} (score {chosen_cand.get('score')}, source {chosen_cand.get('source')})"
    q.save()
    reason = (
        f"Auto-discovered topic '{chosen_cand['question']}' (score {chosen_cand.get('score')}, "
        f"source {chosen_cand.get('source')}) and added as queue item {rec['id']}."
    )
    store.log_event(
        "topic_discovered",
        reason,
        status="completed",
        profile_id=profile["id"],
        slot_id=slot_id,
        details={
            "strategy": strategy,
            "source": "auto_discovery",
            "queue_item_id": rec["id"],
            "idea": chosen_cand["question"],
            "score": chosen_cand.get("score"),
            "score_breakdown": chosen_cand.get("score_breakdown"),
        },
    )
    return {"ok": True, "source": "auto_discovery", "queue_item": rec, "candidate": chosen_cand, "reason": reason}


CONFLICT_NOTE_RE = re.compile(r"^(?:possible )?conflict with (C\d+)\b")


def auto_resolve_research_conflicts(
    root: Path,
    slug: str,
    profile: dict[str, Any],
    store: AutomationStore,
    slot_id: str | None = None,
) -> dict[str, Any]:
    """Research conflict review as a profile setting. With 'auto_resolve_research_conflicts' on (ASSISTED or FULL_AUTOMATION), every
    unresolved conflicting claim pair is recorded in conflict_resolutions.json as 'resolved_excluded' for BOTH claims, so neither value
    reaches the script (the writer only uses verified claims). Claim text and quotes are never edited; the next research rerun applies
    the resolutions and recomputes the coverage gate. With the setting off nothing is written and the project waits for a human."""
    from scripts.youtube_factory.phase3.project import Project
    from scripts.youtube_factory.phase5.conflicts import load_resolutions, resolved_pair

    gates = profile.get("gates") or {}
    if profile.get("mode") == "MANUAL" or not gates.get("auto_resolve_research_conflicts"):
        return {"resolved": [], "reason": "Research conflicts wait for human review (Auto-Resolve Research Conflicts is off)."}

    project = Project(root, slug)
    claims = project.read("claims.json", None) or {}
    pairs: list[tuple[str, str]] = []
    for rec in claims.get("conflicting") or []:
        cid = rec.get("claim_id")
        for note in rec.get("notes") or []:
            m = CONFLICT_NOTE_RE.match(note)
            if cid and m and m.group(1) != cid:
                pair = tuple(sorted((cid, m.group(1)), key=lambda x: int(x[1:])))
                if pair not in pairs and not resolved_pair(project.dir, *pair):
                    pairs.append(pair)
    if not pairs:
        return {"resolved": [], "reason": "No unresolved research conflicts."}

    resolutions = load_resolutions(project.dir)
    decided_at = iso_utc()
    for a, b in pairs:
        resolutions.append({
            "a": a, "b": b, "status": "resolved_excluded", "exclude": [a, b],
            "reason": "auto-resolved by profile setting Auto-Resolve Research Conflicts (no human review): both claims kept out of the script",
            "reviewer": AUTOMATION_REVIEWER, "decided_at": decided_at, "profile_id": profile.get("id"), "auto": True,
        })
    project.write("conflict_resolutions.json", {"resolutions": resolutions})
    names = ", ".join(f"{a} vs {b}" for a, b in pairs)
    msg = f"Auto-resolved {len(pairs)} research conflict(s) by excluding both claims ({names}); research will be rechecked."
    store.log_event("research_conflicts_auto_resolved", msg, status="completed", profile_id=profile.get("id"), slot_id=slot_id,
                    project_slug=slug, details={"pairs": [list(p) for p in pairs]})
    return {"resolved": [list(p) for p in pairs], "reason": msg}


def evaluate_auto_script_approval(
    root: Path,
    slug: str,
    profile: dict[str, Any],
    store: AutomationStore,
    slot_id: str | None = None,
    *,
    reviewer: str = AUTOMATION_REVIEWER,
    approval_mode: str = "full_automation",
) -> dict[str, Any]:
    """Evaluate and optionally execute automated script approval under strict Phase 13 policy. `reviewer`/`approval_mode` record
    WHO approved (Phase 14 Standard Generation uses its own identity, never the automation or a human name)."""
    from scripts.youtube_factory.core import state as S
    from scripts.youtube_factory.phase3.project import Project

    gates = profile.get("gates") or {}
    if profile.get("mode") != "FULL_AUTOMATION" or not gates.get("auto_script_approval"):
        msg = "Waiting for human script review (Auto Script Approval is off)."
        store.log_event(
            "script_gate_waiting",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
        )
        return {"approved": False, "waiting_for_review": True, "reason": msg}

    project = Project(root, slug)
    for req_file in ("script.json", "evidence.json", "storyboard.json", "flags.json", "review.md", "coverage_matrix.json"):
        if not project.path(req_file).exists():
            msg = f"Auto script approval blocked: required file '{req_file}' is missing."
            store.log_event("script_auto_approval_blocked", msg, status="blocked", profile_id=profile["id"], slot_id=slot_id, project_slug=slug)
            return {"approved": False, "waiting_for_review": True, "reason": msg}

    script = project.read("script.json") or {}
    matrix = project.read("coverage_matrix.json") or {}
    topic = project.read("topic.json") or {}
    flags = project.flags()
    unresolved = project.unresolved()

    blocking_flags = [f for f in flags if f.severity == "block"]
    warning_flags = [f for f in unresolved if f.severity != "block"]
    conflict_flags = [
        f
        for f in unresolved
        if "conflict" in f.kind.lower() or "contradict" in f.message.lower() or "conflict" in f.message.lower()
    ]
    safety_flags = [
        f
        for f in unresolved
        if "safety" in f.kind.lower() or "hazard" in f.kind.lower() or "medical" in f.kind.lower()
    ]

    word_count = int(script.get("word_count") or 0)
    targets = script.get("targets") or {}
    min_words = int(targets.get("min") or 400)
    max_words = int(targets.get("max") or 3000)
    word_count_ok = min_words <= word_count <= max_words
    domain_ok = (topic.get("domain") or "automotive") == profile.get("domain", "automotive")
    coverage_ok = bool(matrix.get("ready")) and not bool(matrix.get("blockers"))

    checks = {
        "deterministic_blockers": len(blocking_flags),
        "coverage_ready": coverage_ok,
        "unresolved_conflicts": len(conflict_flags),
        "safety_flags": len(safety_flags),
        "domain_match": domain_ok,
        "word_count": word_count,
        "word_count_in_range": word_count_ok,
        "unresolved_warnings": len(warning_flags),
        "stop_on_warning": bool(gates.get("stop_on_warning", True)),
    }

    reasons: list[str] = []
    if blocking_flags:
        reasons.append(f"{len(blocking_flags)} blocking flag(s) present")
    if not coverage_ok:
        reasons.append("evidence coverage gate not ready")
    if conflict_flags:
        reasons.append(f"{len(conflict_flags)} unresolved conflict(s)")
    if safety_flags:
        reasons.append(f"{len(safety_flags)} safety flag(s)")
    if not domain_ok:
        reasons.append(f"project domain '{topic.get('domain')}' != profile domain '{profile.get('domain')}'")
    if not word_count_ok:
        reasons.append(f"word count {word_count} outside target [{min_words}, {max_words}]")
    if gates.get("stop_on_warning", True) and warning_flags:
        reasons.append(f"{len(warning_flags)} warning flag(s) require human review (Stop On Warning enabled)")

    if reasons:
        msg = "Auto script approval stopped for human review: " + "; ".join(reasons)
        store.log_event(
            "script_auto_approval_blocked",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
            details=checks,
        )
        return {"approved": False, "waiting_for_review": True, "reason": msg, "checks": checks}

    approved_at = iso_utc()
    approval_record = {
        "reviewer": reviewer,
        "approval_mode": approval_mode,
        "policy_version": POLICY_VERSION,
        "approved_at": approved_at,
        "hashes": project.hashes(),
        "script_generated_by": script.get("generated_by"),
        "checks": checks,
    }
    project.write("approval.json", approval_record)
    project.set_stage("approved", reviewer=reviewer, approval_mode=approval_mode, policy_version=POLICY_VERSION)
    if S.pipeline(project) and S.resume_point(project) == "review":
        S.advance(project, "approved", reviewer=reviewer, approval_mode=approval_mode)

    msg = f"Script automatically approved by {reviewer} (policy v{POLICY_VERSION})."
    store.log_event(
        "script_auto_approved",
        msg,
        status="completed",
        profile_id=profile["id"],
        slot_id=slot_id,
        project_slug=slug,
        details=approval_record,
    )
    return {"approved": True, "waiting_for_review": False, "approval": approval_record, "reason": msg}


def evaluate_auto_visual_approval(
    root: Path,
    slug: str,
    profile: dict[str, Any],
    store: AutomationStore,
    slot_id: str | None = None,
    *,
    reviewer: str = AUTOMATION_REVIEWER,
    approval_mode: str = "full_automation",
) -> dict[str, Any]:
    """Evaluate and optionally execute automated visual review & package approval under Phase 13 policy."""
    from scripts.youtube_factory.phase3.config import load_settings
    from scripts.youtube_factory.phase3.project import Project
    from scripts.youtube_factory.visuals.ai_plan import approve_package
    from scripts.youtube_factory.visuals.downloader import sha256_file
    from scripts.youtube_factory.visuals.models import load_policy, read_json as vread_json, visuals_dir, write_json as vwrite_json
    from scripts.youtube_factory.visuals.visual_review import WARN_FLAGS, decide, load as load_review, status_for

    gates = profile.get("gates") or {}
    vperm = profile.get("visual_permissions") or {}
    if profile.get("mode") != "FULL_AUTOMATION" or not gates.get("auto_visual_approval"):
        msg = "Waiting for human visual review (Auto Visual Approval is off)."
        store.log_event(
            "visual_gate_waiting",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
        )
        return {"approved": False, "waiting_for_review": True, "reason": msg}

    project = Project(root, slug)
    vdir = visuals_dir(project)
    selection = vread_json(vdir / "selection_report.json")
    plan = vread_json(vdir / "visual_plan.json")
    if not selection or not plan:
        msg = "Auto visual approval blocked: visual_plan.json or selection_report.json missing."
        store.log_event("visual_auto_approval_blocked", msg, status="waiting_for_review", profile_id=profile["id"], slot_id=slot_id, project_slug=slug)
        return {"approved": False, "waiting_for_review": True, "reason": msg}

    policy = load_policy(root)
    review = load_review(project)
    plan_by_id = {s.get("scene_id"): s for s in plan.get("scenes", [])}

    scenes_to_approve: list[str] = []
    block_reasons: list[str] = []

    for scene in selection.get("scenes", []):
        sid = scene.get("scene_id")
        asset = scene.get("selected")
        if scene.get("state") == "NEEDS_REPLACEMENT":
            block_reasons.append(f"{sid}: rejected visual needs replacement")
            continue
        if not asset:
            continue

        origin = asset.get("origin") or ""
        if origin == "local":
            continue

        st = status_for(asset, review, policy)
        if st == "rejected":
            block_reasons.append(f"{sid}: asset is rejected")
            continue

        # Check AI vs Web permissions and separate toggles
        if origin == "ai_generated":
            if not vperm.get("allow_ai_visuals"):
                block_reasons.append(f"{sid}: AI visual present but profile allow_ai_visuals is False")
                continue
            if not gates.get("auto_ai_visual_approval"):
                block_reasons.append(f"{sid}: AI-generated image requires human review (Auto AI Visual Approval is off)")
                continue
            # Check if technically sensitive scene
            pscene = plan_by_id.get(sid, {})
            goal_text = f"{scene.get('visual_goal') or ''} {pscene.get('visual_goal') or ''} {pscene.get('narration') or ''}".lower()
            if any(kw in goal_text for kw in SENSITIVE_VISUAL_KEYWORDS):
                block_reasons.append(f"{sid}: technically sensitive AI visual requires human mechanical verification")
                continue
        else:
            if not vperm.get("allow_web_visuals", True):
                block_reasons.append(f"{sid}: web/stock visual present but profile allow_web_visuals is False")
                continue

        # Check provenance & file integrity
        sel_path = Path(asset.get("selected_path") or "")
        if not sel_path.is_file() or sha256_file(sel_path) != asset.get("sha256"):
            block_reasons.append(f"{sid}: selected file missing or sha256 mismatch")
            continue
        if not asset.get("provider") or not asset.get("license_name"):
            block_reasons.append(f"{sid}: missing provenance (provider/license)")
            continue

        # Check license
        from scripts.youtube_factory.visuals.models import AUTO_RIGHTS
        rights_status = (asset.get("rights") or {}).get("status")
        if rights_status not in AUTO_RIGHTS:
            block_reasons.append(f"{sid}: license status '{rights_status}' not eligible for auto approval")
            continue

        # Check relevance / narration match
        score_parts = asset.get("score_parts") or {}
        if origin != "ai_generated" and score_parts.get("action_match") == 0.0:
            block_reasons.append(f"{sid}: weak narration/action match")
            continue

        # Check brand, damage, confuser, safety flags
        asset_flags = [f for f in (asset.get("flags") or []) if f in WARN_FLAGS or "CONFUSER" in f or "SAFETY" in f or "RISK" in f]
        if asset_flags:
            block_reasons.append(f"{sid}: visual warning flags present ({', '.join(asset_flags)})")
            continue

        if st == "pending":
            scenes_to_approve.append(sid)

    if block_reasons:
        msg = "Auto visual approval stopped for human review: " + "; ".join(block_reasons[:10])
        store.log_event(
            "visual_auto_approval_blocked",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
            details={"reasons": block_reasons},
        )
        return {"approved": False, "waiting_for_review": True, "reason": msg, "reasons": block_reasons}

    if scenes_to_approve:
        decide(
            project,
            selection,
            approve=scenes_to_approve,
            reject=[],
            reviewer=reviewer,
            note=f"Auto-approved by {reviewer} (policy v{POLICY_VERSION})",
        )

    settings = load_settings(root)
    pkg = approve_package(settings, project, reviewer=reviewer)
    pkg["approval_mode"] = approval_mode
    pkg["policy_version"] = POLICY_VERSION
    vwrite_json(vdir / "visual_approval.json", pkg)

    msg = f"Visual package ({len(pkg.get('assets', {}))} assets) auto-approved by {reviewer}."
    store.log_event(
        "visual_auto_approved",
        msg,
        status="completed",
        profile_id=profile["id"],
        slot_id=slot_id,
        project_slug=slug,
        details=pkg,
    )
    return {"approved": True, "waiting_for_review": False, "package": pkg, "reason": msg}


def evaluate_auto_render_acceptance(
    root: Path,
    slug: str,
    profile: dict[str, Any],
    store: AutomationStore,
    slot_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate and optionally execute automated render acceptance under Phase 13 policy."""
    from scripts.youtube_factory.core.autopilot import accept_render
    from scripts.youtube_factory.phase3.config import load_settings
    from scripts.youtube_factory.phase3.project import Project, sha256_file
    from scripts.youtube_factory.visuals.ai_plan import package_approved
    from scripts.youtube_factory.visuals.models import read_json as vread_json, visuals_dir

    gates = profile.get("gates") or {}
    if profile.get("mode") != "FULL_AUTOMATION" or not gates.get("auto_render_acceptance"):
        msg = "Waiting for human video review (Auto Render Acceptance is off)."
        store.log_event(
            "render_gate_waiting",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
        )
        return {"accepted": False, "waiting_for_review": True, "reason": msg}

    project = Project(root, slug)
    report = project.read("render_report.json") or {}
    qc = project.read("render_qc.json") or {}
    if not report or not qc:
        msg = "Auto render acceptance blocked: render_report.json or render_qc.json missing."
        store.log_event("render_auto_acceptance_blocked", msg, status="waiting_for_review", profile_id=profile["id"], slot_id=slot_id, project_slug=slug)
        return {"accepted": False, "waiting_for_review": True, "reason": msg}

    reasons: list[str] = []
    if not report.get("qc_passed") or not qc.get("passed"):
        reasons.append("render QC did not pass")

    # Audio QC check
    streams = (report.get("ffprobe") or {}).get("streams") or []
    has_audio = any(s.get("codec_type") == "audio" for s in streams) or bool(qc.get("audio_ok", True))
    if not has_audio or qc.get("audio_errors"):
        reasons.append("audio QC failed")

    # Visual package match
    vdir = visuals_dir(project)
    selection = vread_json(vdir / "selection_report.json")
    if selection:
        pkg_ok, pkg_why = package_approved(project, selection)
        if not pkg_ok:
            reasons.append(f"approved visual package mismatch ({pkg_why})")

    vqc = qc.get("visual_qc") or {}
    if vqc.get("errors"):
        reasons.append("visual QC errors: " + ", ".join(str(e) for e in vqc["errors"]))
    if report.get("skipped_assets") or vqc.get("missing_assets"):
        reasons.append("missing or skipped visual assets detected")

    # Duration check
    duration = float(report.get("duration_seconds") or 0.0)
    if duration < 30.0 or duration > 3600.0:
        reasons.append(f"render duration ({duration:.1f}s) outside valid limits")

    # Video file & hash check
    video_rel = report.get("video") or ""
    video_path = Path(video_rel) if Path(video_rel).is_absolute() else (root / video_rel)
    if not video_path.is_file():
        alt = project.dir / "ready_for_review" / "video.mp4"
        video_path = alt if alt.is_file() else video_path
    if not video_path.is_file():
        reasons.append("rendered video file missing on disk")

    if gates.get("stop_on_warning", True) and qc.get("warnings"):
        reasons.append(f"{len(qc['warnings'])} QC warning(s) require human review")

    if reasons:
        msg = "Auto render acceptance stopped for human review: " + "; ".join(reasons)
        store.log_event(
            "render_auto_acceptance_blocked",
            msg,
            status="waiting_for_review",
            profile_id=profile["id"],
            slot_id=slot_id,
            project_slug=slug,
            details={"reasons": reasons},
        )
        return {"accepted": False, "waiting_for_review": True, "reason": msg, "reasons": reasons}

    from scripts.youtube_factory.phase3.project import ApprovalError

    settings = load_settings(root)
    video_hash = sha256_file(video_path)
    try:
        res = accept_render(settings, slug, reviewer=AUTOMATION_REVIEWER)
    except ApprovalError as exc:  # the real Phase 9 acceptance gate refused: stop for human review (fail closed)
        msg = f"Auto render acceptance stopped for human review: {exc}"
        store.log_event("render_auto_acceptance_blocked", msg, status="waiting_for_review", profile_id=profile["id"], slot_id=slot_id,
                        project_slug=slug, details={"reasons": [str(exc)]})
        return {"accepted": False, "waiting_for_review": True, "reason": msg, "reasons": [str(exc)]}
    acceptance_path = project.path("video_acceptance.json")
    acc_data = project.read("video_acceptance.json") or {}
    acc_data.update(
        {
            "reviewer": AUTOMATION_REVIEWER,
            "approval_mode": "full_automation",
            "policy_version": POLICY_VERSION,
            "render_sha256": video_hash,
            "qc_summary": {
                "passed": True,
                "duration_seconds": duration,
                "visual_coverage": vqc.get("nontext_share"),
            },
        }
    )
    acceptance_path.write_text(json.dumps(acc_data, indent=2, ensure_ascii=False), encoding="utf-8")

    msg = f"Render accepted automatically by {AUTOMATION_REVIEWER} (sha256 {video_hash[:12]}…)."
    store.log_event(
        "render_auto_accepted",
        msg,
        status="completed",
        profile_id=profile["id"],
        slot_id=slot_id,
        project_slug=slug,
        details=acc_data,
    )
    return {"accepted": True, "waiting_for_review": False, "acceptance": acc_data, "result": res, "reason": msg}


def build_slot_publish_draft(
    slug: str,
    profile: dict[str, Any],
    slot: dict[str, Any] | None,
    gate: dict[str, Any],
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build Phase 12 metadata override payload for a slot without mutating accepted video files."""
    pub = profile.get("publishing") or {}
    defaults = gate.get("defaults") or {}
    base_title = str(defaults.get("title") or gate.get("title") or slug).strip()
    base_desc = str(defaults.get("description") or gate.get("description") or "").strip()

    tmpl = str(pub.get("title_template") or "{generated_title}").strip()
    title = tmpl.replace("{generated_title}", base_title).replace("{title}", base_title).strip()[:100] or base_title[:100]

    if pub.get("description_behavior") == "template" and pub.get("description_template"):
        desc = str(pub["description_template"]).replace("{generated_description}", base_desc).strip()
    else:
        desc = base_desc

    visibility = str(pub.get("visibility") or "private").lower()
    return {
        "title": title,
        "description": desc,
        "visibility": visibility,
        "publishAt": None,
        "timezone": (slot or {}).get("timezone") or profile["schedule"]["timezone"],
    }


# ---------------------------------------------------------------- Windows Startup Manager


def get_windows_startup_status(root: Path, store: AutomationStore) -> dict[str, Any]:
    """The SAVED PREFERENCE only (cheap, no OS query). Whether a Windows task is actually installed is reported separately by
    windows_startup_status(), which verifies the task in Task Scheduler."""
    from .windows_startup import AVAILABILITY_NOTE, TASK_NAME

    meta = store.get_meta("windows_startup", {}) or {}
    return {
        "startWithWindows": bool(meta.get("start_with_windows", False)),
        "runMinimized": bool(meta.get("run_minimized", False)),
        "wakeForAutomation": bool(meta.get("wake_for_automation", False)),
        "wakeTime": meta.get("wake_time") or "07:30",
        "taskName": TASK_NAME,
        "launcher": "ui/backend/launcher.py",
        "launcherExists": (root / "ui" / "backend" / "launcher.py").is_file(),
        "lastResult": meta.get("os_result"),
        "updatedAt": meta.get("updated_at"),
        "preferenceOnly": True,
        "availabilityNote": AVAILABILITY_NOTE,
    }


def windows_startup_status(root: Path, store: AutomationStore, adapter: Any) -> dict[str, Any]:
    """Preference + the VERIFIED Task Scheduler state (task exists, enabled, current user, this repo's .venv launcher)."""
    from .windows_startup import query

    pref = get_windows_startup_status(root, store)
    live = query(adapter, root)
    pref.update(live, preferenceOnly=False,
                preferenceMatchesTask=bool(pref["startWithWindows"]) == (live.get("taskStatus") == "Installed"))
    return pref


def configure_windows_startup(
    root: Path,
    store: AutomationStore,
    *,
    start_with_windows: bool,
    run_minimized: bool = False,
    apply_os_task: bool = False,
    wake_for_automation: bool = False,
    wake_time: str = "07:30",
    adapter: Any = None,
) -> dict[str, Any]:
    """Save the Start With Windows preference; with apply_os_task (an explicit user action) also install or remove the Windows task
    through `adapter`, then verify it. Without apply_os_task nothing outside the automation DB changes."""
    from .windows_startup import HHMM, install, remove

    if wake_for_automation and not HHMM.match(wake_time or ""):
        raise ValueError("wakeTime must be HH:MM (24-hour).")
    os_result = "preference_saved"
    if apply_os_task:
        if adapter is None:
            raise ValueError("A Task Scheduler adapter is required to change the Windows task.")
        if start_with_windows:
            ok, msg = install(adapter, root, minimized=run_minimized, wake=wake_for_automation, wake_time=wake_time)
            os_result = "task_installed" if ok else f"task_error: {msg}"
        else:
            ok, msg = remove(adapter)
            os_result = "task_removed" if ok else f"task_error: {msg}"
    meta = {
        "start_with_windows": bool(start_with_windows),
        "run_minimized": bool(run_minimized),
        "wake_for_automation": bool(wake_for_automation),
        "wake_time": wake_time if wake_for_automation else None,
        "os_result": os_result,
        "updated_at": iso_utc(),
    }
    store.set_meta("windows_startup", meta)
    store.log_event(
        "windows_startup_updated",
        f"Start With Windows {'ON' if start_with_windows else 'OFF'} (run minimized {bool(run_minimized)}, wake {bool(wake_for_automation)}); "
        f"{os_result}.",
        status="completed" if not os_result.startswith("task_error") else "failed",
        actor=HUMAN_OPERATOR,
        details=meta,
    )
    return windows_startup_status(root, store, adapter) if adapter is not None else get_windows_startup_status(root, store)


# ---------------------------------------------------------------- Automation Engine & Scheduler


class AutomationEngine:
    """Persistent schedule-driven automation coordinator wrapping existing YouTubeFactory stages."""

    def __init__(
        self,
        root: Path,
        store: AutomationStore,
        jobs: Any,
        *,
        publish_gate_fn: Callable[..., dict[str, Any]],
        normalise_draft_fn: Callable[..., dict[str, Any]],
        save_draft_fn: Callable[..., dict[str, Any]],
        create_attempt_fn: Callable[..., dict[str, Any]],
        run_publish_job_fn: Callable[..., dict[str, Any]],
        latest_attempt_fn: Callable[[str], dict[str, Any] | None],
    ):
        self.root = root
        self.store = store
        self.jobs = jobs
        self.publish_gate_fn = publish_gate_fn
        self.normalise_draft_fn = normalise_draft_fn
        self.save_draft_fn = save_draft_fn
        self.create_attempt_fn = create_attempt_fn
        self.run_publish_job_fn = run_publish_job_fn
        self.latest_attempt_fn = latest_attempt_fn
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.scheduler_running = False

    def start_background_scheduler(self, interval_seconds: float = 30.0) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self.scheduler_running = True
            self._thread = threading.Thread(
                target=self._loop,
                args=(interval_seconds,),
                name="ytf-automation-scheduler",
                daemon=True,
            )
            self._thread.start()

    def stop_background_scheduler(self, *, join: bool = True, timeout: float = 10.0) -> bool:
        """Signal the scheduler and (by default) join its thread. Returns True when no scheduler thread of this engine is alive."""
        self._stop_event.set()
        self.scheduler_running = False
        thread = self._thread
        if join and thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
        stopped = not (thread and thread.is_alive())
        if stopped:
            self._thread = None
        return stopped

    def scheduler_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self, interval_seconds: float) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                import traceback

                frame = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
                where = f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}" if frame else "unknown"
                self.store.log_event("scheduler_error", f"Scheduler tick error: {type(exc).__name__}: {exc}", status="failed",
                                     details={"exception": type(exc).__name__, "where": where})
            self._stop_event.wait(interval_seconds)

    def heavy_job_state(self) -> tuple[bool, str]:
        """Single-heavy-job rule (UI JobManager + factory autopilot lock). FAIL-SAFE: if the lock state cannot be determined,
        report BUSY, never "safe to run". Returns (busy, reason)."""
        from scripts.youtube_factory.core.autopilot import _pid_alive, lock_for

        if getattr(self.jobs, "active", None):
            return True, f"UI factory job {self.jobs.active} is running."
        try:
            lock = lock_for(self.root)
            if not lock.path.exists():
                return False, ""
            data = json.loads(lock.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("lock file is not a JSON object")
            pid = int(data.get("pid") or 0)
            if pid <= 0:
                raise ValueError("lock file has no valid pid")
            if _pid_alive(pid):
                return True, f"Factory job lock held by process {pid} ({data.get('command') or 'factory command'})."
            return False, ""  # determinable: the owning process is gone (stale lock)
        except Exception as exc:  # unreadable / malformed / unverifiable lock: assume BUSY
            return True, f"Unable to verify factory job lock ({type(exc).__name__}: {str(exc)[:160]})."

    def is_heavy_job_running(self) -> bool:
        return self.heavy_job_state()[0]

    def recover_on_startup(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Reconcile interrupted slots, stale locks, upload attempts, and missed slots on backend startup."""
        now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
        recovered_slots: list[str] = []
        missed_handled: list[str] = []

        with self._lock:
            profiles = {p["id"]: p for p in self.store.list_profiles()}
            slots = self.store.list_slots(limit=500)

            for slot in slots:
                sid = slot["id"]
                pid = slot["profile_id"]
                prof = profiles.get(pid)
                if not prof:
                    continue
                st = slot["status"]
                slug = slot.get("assigned_project")

                # 1. Reconcile PUBLISHING slots with Phase 12 upload attempts
                if st == "PUBLISHING":
                    attempt = self.latest_attempt_fn(slug) if slug else None
                    if attempt and attempt.get("status") == "completed":
                        self.store.update_slot(
                            sid,
                            status="PUBLISHED",
                            video_id=attempt.get("videoId"),
                            publish_result=attempt,
                            completed_at=iso_utc(now_utc),
                            reason="Reconciled completed upload on startup.",
                        )
                        recovered_slots.append(sid)
                    else:
                        reason = (
                            "Upload was interrupted by restart; manual YouTube check required. "
                            "Automation will never auto-retry an uncertain upload."
                        )
                        self.store.update_slot(sid, status="FAILED", reason=reason)
                        prof["paused"] = True
                        prof["status_reason"] = "Blocked: Interrupted upload requires manual check."
                        self.store.save_profile(prof)
                        self.store.log_event(
                            "upload_recovery_blocked",
                            reason,
                            status="failed",
                            profile_id=pid,
                            slot_id=sid,
                            project_slug=slug,
                        )
                        recovered_slots.append(sid)
                    continue

                # 2. Reconcile IN_PRODUCTION slots if no job is currently running
                if st == "IN_PRODUCTION" and not self.is_heavy_job_running():
                    self.store.update_slot(
                        sid,
                        status="PRODUCTION_QUEUED",
                        reason="Backend restarted during production; queued to resume from idempotent checkpoint.",
                    )
                    self.store.log_event(
                        "slot_production_recovered",
                        f"Slot {sid} recovered from interrupted IN_PRODUCTION to PRODUCTION_QUEUED.",
                        status="info",
                        profile_id=pid,
                        slot_id=sid,
                        project_slug=slug,
                    )
                    recovered_slots.append(sid)
                    st = "PRODUCTION_QUEUED"

                # 3. Handle missed slots (scheduled_publish_utc < now_utc and not yet published/terminal)
                pub_dt = parse_iso_utc(slot.get("scheduled_publish_utc"))
                if pub_dt and pub_dt < now_utc and st in (
                    "PLANNED",
                    "PRODUCTION_QUEUED",
                    "IN_PRODUCTION",
                    "WAITING_FOR_REVIEW",
                    "READY",
                    "WAITING_FOR_PUBLISH",
                ):
                    self._apply_missed_slot_policy(prof, slot, now_utc=now_utc)
                    missed_handled.append(sid)

            # 4. Queue items left 'running' without a project and not held by any active slot (claimed by a slot that failed
            #    before production began) go back to 'queued'. Nothing was produced or spent for them.
            if not self.is_heavy_job_running():
                from scripts.youtube_factory.core.autopilot import Queue

                held = {s.get("queue_item_id") for s in self.store.list_slots(limit=500)
                        if s.get("queue_item_id") and s["status"] in ("PLANNED", "PRODUCTION_QUEUED", "IN_PRODUCTION", "WAITING_FOR_REVIEW",
                                                                       "READY", "WAITING_FOR_PUBLISH", "PUBLISHING")}
                for rec in list(Queue(self.root).items):
                    if rec.get("status") == "running" and not rec.get("project_slug") and rec.get("id") not in held:
                        self._release_unstarted_queue_item(rec["id"], reason="startup reconciliation: claimed without a project by a slot that is no longer active")

            # Materialize upcoming slots for enabled profiles
            for prof in profiles.values():
                if prof.get("enabled"):
                    self.sync_profile_slots(prof, now_utc=now_utc)

        self.store.set_meta(
            "last_recovery",
            {"at": iso_utc(now_utc), "recovered_slots": recovered_slots, "missed_handled": missed_handled},
        )
        return {"recovered_slots": recovered_slots, "missed_handled": missed_handled}

    def _apply_missed_slot_policy(self, profile: dict[str, Any], slot: dict[str, Any], *, now_utc: datetime) -> None:
        policy = profile.get("missed_slot_policy") or "HOLD_FOR_NEXT_SLOT"
        sid = slot["id"]
        pid = profile["id"]
        slug = slot.get("assigned_project")
        q_id = slot.get("queue_item_id")

        if policy == "SKIP_MISSED_SLOT":
            self.store.update_slot(
                sid,
                status="SKIPPED",
                assigned_project=None,
                completed_at=iso_utc(now_utc),
                reason="Missed slot skipped per SKIP_MISSED_SLOT policy.",
            )
            self.store.log_event(
                "missed_slot_skipped",
                f"Missed slot {sid} was skipped per policy.",
                status="skipped",
                profile_id=pid,
                slot_id=sid,
                project_slug=slug,
            )
            return

        if policy == "PUBLISH_WHEN_READY":
            new_status = "WAITING_FOR_PUBLISH" if slot["status"] in ("READY", "WAITING_FOR_PUBLISH") else slot["status"]
            self.store.update_slot(
                sid,
                status=new_status,
                reason="Missed scheduled time; continuing under PUBLISH_WHEN_READY policy.",
            )
            self.store.log_event(
                "missed_slot_publish_when_ready",
                f"Missed slot {sid} will publish when ready per policy.",
                status="info",
                profile_id=pid,
                slot_id=sid,
                project_slug=slug,
            )
            return

        # Default: HOLD_FOR_NEXT_SLOT
        self.store.update_slot(
            sid,
            status="MISSED",
            assigned_project=None,
            completed_at=iso_utc(now_utc),
            reason="Missed scheduled slot; holding work for the next scheduled slot.",
        )
        # Materialize upcoming slots and attach carried project/queue item to the next available PLANNED slot
        upcoming = self.sync_profile_slots(profile, now_utc=now_utc)
        carried_to = None
        if slug or q_id:
            for next_slot in upcoming:
                if (
                    next_slot["status"] == "PLANNED"
                    and not next_slot.get("assigned_project")
                    and not next_slot.get("queue_item_id")
                ):
                    carried_status = "READY" if slot["status"] in ("READY", "WAITING_FOR_PUBLISH") else "PRODUCTION_QUEUED"
                    self.store.update_slot(
                        next_slot["id"],
                        assigned_project=slug,
                        queue_item_id=q_id,
                        status=carried_status,
                        reason=f"Carried over from missed slot {sid} per HOLD_FOR_NEXT_SLOT policy.",
                    )
                    carried_to = next_slot["id"]
                    break
        self.store.log_event(
            "missed_slot_held",
            f"Missed slot {sid} marked MISSED; work held for next slot ({carried_to or 'buffer'}).",
            status="info",
            profile_id=pid,
            slot_id=sid,
            project_slug=slug,
            details={"carried_to": carried_to},
        )

    def sync_profile_slots(self, profile: dict[str, Any], *, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        """Ensure upcoming scheduled slots exist in SQLite for the given profile."""
        computed = compute_upcoming_slots(profile, now_utc=now_utc)
        out: list[dict[str, Any]] = []
        for spec in computed:
            out.append(self.store.ensure_slot(spec))
        return out

    def ready_inventory_for_profile(self, profile: dict[str, Any]) -> list[dict[str, Any]]:
        """Return automation-eligible ready videos (accepted, not published) for this profile's domain/channel.
        NOTE: Pre-existing manual projects that were never created or assigned by automation are NOT hijacked."""
        from scripts.youtube_factory.core.autopilot import managed_projects

        domain = profile.get("domain") or "automotive"
        known_auto_projects: set[str] = set()
        for s in self.store.list_slots(profile["id"]):
            if s.get("assigned_project"):
                known_auto_projects.add(s["assigned_project"])
        for ev in self.store.list_events(limit=500, profile_id=profile["id"]):
            if ev.get("project_slug"):
                known_auto_projects.add(ev["project_slug"])

        ready_list: list[dict[str, Any]] = []
        for proj in managed_projects(self.root):
            if proj.slug not in known_auto_projects:
                continue
            topic = proj.read("topic.json") or {}
            if (topic.get("domain") or "automotive") != domain or topic.get("fixture"):
                continue
            acc = proj.read("video_acceptance.json") or {}
            if acc.get("decision") != "accepted" or acc.get("published"):
                continue
            gate = self.publish_gate_fn(proj.slug)
            if gate.get("published"):
                continue
            ready_list.append(
                {
                    "slug": proj.slug,
                    "title": gate.get("title") or topic.get("question") or proj.slug,
                    "acceptedAt": acc.get("accepted_at"),
                    "eligible": bool(gate.get("eligible")),
                }
            )
        return ready_list

    def tick(self, *, now_utc: datetime | None = None, force_profile_id: str | None = None) -> dict[str, Any]:
        """Evaluate schedules, buffers, production runs, review gates, and publishing slots."""
        now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
        self.store.set_meta("last_tick", {"at": iso_utc(now_utc)})

        with self._lock:
            profiles = self.store.list_profiles()
            actions_taken: list[dict[str, Any]] = []

            for prof in profiles:
                pid = prof["id"]
                if force_profile_id and pid != force_profile_id:
                    continue
                if not prof.get("enabled") or prof.get("paused"):
                    continue  # disabled or paused profiles are never processed, not even by Run Now (forced)

                # Sync upcoming slots
                self.sync_profile_slots(prof, now_utc=now_utc)
                slots = self.store.list_slots(pid)

                # Check for missed slots first
                for slot in slots:
                    pub_dt = parse_iso_utc(slot.get("scheduled_publish_utc"))
                    if (
                        pub_dt
                        and pub_dt < now_utc - timedelta(minutes=2)
                        and slot["status"] in ("PLANNED", "PRODUCTION_QUEUED", "IN_PRODUCTION", "WAITING_FOR_REVIEW", "READY", "WAITING_FOR_PUBLISH")
                        and not (prof.get("missed_slot_policy") == "PUBLISH_WHEN_READY" and slot["status"] in ("READY", "WAITING_FOR_PUBLISH"))
                    ):
                        self._apply_missed_slot_policy(prof, slot, now_utc=now_utc)

                slots = self.store.list_slots(pid)

                # Check if any slot is due for publishing or production
                for slot in slots:
                    if slot["status"] in ("PUBLISHED", "MISSED", "FAILED", "SKIPPED"):
                        continue

                    prod_dt = parse_iso_utc(slot.get("production_start_utc"))
                    pub_dt = parse_iso_utc(slot.get("scheduled_publish_utc"))

                    # Should this slot start or continue work?
                    due_for_prod = bool(
                        force_profile_id == pid
                        or (prod_dt and prod_dt <= now_utc)
                        or slot["status"] in ("PRODUCTION_QUEUED", "IN_PRODUCTION", "READY", "WAITING_FOR_PUBLISH")
                    )

                    # Or does ready_buffer require starting an extra future slot early?
                    if not due_for_prod and int(prof.get("ready_buffer") or 0) > 0:
                        ready_count = sum(
                            1 for s in slots if s["status"] in ("READY", "WAITING_FOR_PUBLISH")
                        )
                        in_flight = sum(
                            1 for s in slots if s["status"] in ("PRODUCTION_QUEUED", "IN_PRODUCTION", "WAITING_FOR_REVIEW")
                        )
                        if ready_count + in_flight < int(prof["ready_buffer"]):
                            due_for_prod = True

                    if not due_for_prod:
                        continue

                    busy, busy_reason = self.heavy_job_state()
                    if busy:
                        self.store.log_event(
                            "scheduler_deferred",
                            f"Automation paused/deferred: {busy_reason}",
                            status="waiting",
                            profile_id=pid,
                            slot_id=slot["id"],
                            details={"lock": busy_reason},
                        )
                        return {"status": "deferred_heavy_job", "reason": busy_reason, "actions": actions_taken}

                    step_res = self._advance_slot(prof, slot, now_utc=now_utc, forced=(force_profile_id == pid))
                    actions_taken.append(step_res)

                    # Reload profile in case pause_after_current or budget pause triggered
                    updated_prof = self.store.get_profile(pid)
                    if updated_prof and updated_prof.get("pause_after_current"):
                        updated_prof["paused"] = True
                        updated_prof["pause_after_current"] = False
                        updated_prof["status_reason"] = "Paused after completing current job as requested."
                        self.store.save_profile(updated_prof)
                        self.store.log_event(
                            "paused_after_current",
                            "Automation paused after current job completed.",
                            status="paused",
                            profile_id=pid,
                            slot_id=slot["id"],
                        )
                    break  # Process one active slot action per tick per profile

            return {"status": "ok", "actions": actions_taken}

    def _advance_slot(
        self,
        profile: dict[str, Any],
        slot: dict[str, Any],
        *,
        now_utc: datetime,
        forced: bool = False,
    ) -> dict[str, Any]:
        """Advance a single slot through Topic Selection -> Production -> Gates -> Publishing."""
        from scripts.youtube_factory.core import budget as B, state as S
        from scripts.youtube_factory.core.autopilot import Queue
        from scripts.youtube_factory.core.ideas import new_idea
        from scripts.youtube_factory.core.pipeline import resume, run_pipeline
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.project import Project

        pid = profile["id"]
        sid = slot["id"]
        slug = slot.get("assigned_project")
        q_id = slot.get("queue_item_id")

        if profile.get("mode") == "MANUAL" and not forced:
            return {"slot_id": sid, "action": "none", "reason": "Profile is in MANUAL mode."}

        # 1. Check budget before starting/continuing work
        budget_ok, budget_reason, budget_summary = evaluate_budget_limits(
            self.root, profile, project_slug=slug, now_utc=now_utc
        )
        if not budget_ok:
            profile["paused"] = True
            profile["status_reason"] = budget_reason
            self.store.save_profile(profile)
            self.store.update_slot(sid, reason=budget_reason)
            self.store.log_event(
                "budget_paused",
                budget_reason,
                status="budget_paused",
                profile_id=pid,
                slot_id=sid,
                project_slug=slug,
                details=budget_summary,
            )
            return {"slot_id": sid, "action": "budget_paused", "reason": budget_reason}

        # 2. Topic Selection if no project or queue item assigned yet
        if not slug and not q_id:
            # First check if there is already an unassigned automation-ready video in inventory
            assigned_projects = {
                s.get("assigned_project")
                for s in self.store.list_slots()
                if s.get("assigned_project") and s.get("status") not in ("MISSED", "SKIPPED", "FAILED")
            }
            for inv in self.ready_inventory_for_profile(profile):
                if inv["slug"] not in assigned_projects:
                    slug = inv["slug"]
                    self.store.update_slot(
                        sid,
                        assigned_project=slug,
                        status="READY",
                        reason=f"Assigned ready inventory video '{slug}' to slot.",
                    )
                    slot = self.store.get_slot(sid) or slot
                    break

        if not slug and not q_id:
            sel = select_topic_for_slot(self.root, profile, self.store, slot_id=sid)
            if not sel.get("ok"):
                profile["status_reason"] = sel["reason"]
                self.store.save_profile(profile)
                self.store.update_slot(sid, reason=sel["reason"])
                return {"slot_id": sid, "action": "blocked", "reason": sel["reason"]}
            q_item = sel["queue_item"]
            q_id = q_item["id"]
            slug = q_item.get("project_slug")
            self.store.update_slot(
                sid,
                queue_item_id=q_id,
                assigned_project=slug,
                status="PRODUCTION_QUEUED",
                reason=sel["reason"],
            )
            slot = self.store.get_slot(sid) or slot

        # 3. Create or resume project pipeline
        settings = load_settings(self.root)
        max_video_budget = float((profile.get("budgets") or {}).get("max_spend_per_video") or 1.0)
        q = Queue(self.root)
        q_item = queue_item(q, q_id)
        if q_id and q_item is None and not slug:
            # Phase 18: never fall back to a generic idea when the assigned queue item is gone; block with a clear reason
            reason = f"Blocked: queue item {q_id} assigned to this slot was not found in queue/ideas.json. Production was not started."
            profile["status_reason"] = reason
            self.store.save_profile(profile)
            self.store.update_slot(sid, reason=reason)
            self.store.log_event("slot_blocked", reason, status="blocked", profile_id=pid, slot_id=sid)
            return {"slot_id": sid, "action": "blocked", "reason": reason}

        try:
            self.store.update_slot(sid, status="IN_PRODUCTION", attempt_count=int(slot.get("attempt_count") or 0) + 1)
            if not slug:
                idea_text = (q_item or {}).get("idea") or "Automotive diagnostic topic"
                domain = (q_item or {}).get("domain") or profile["domain"]
                if q_item:
                    q_item["status"] = "running"
                    q.save()
                # Phase 18: create the project and bind it to the queue item + slot BEFORE any paid work (same order as the
                # factory autopilot), so a later failure can never orphan the project or release an item that has one.
                # A queued item is never a duplicate of its own queue entry (exclude), as in Creator mode.
                project_new = new_idea(self.root, idea_text, domain=domain, allow_duplicate=(q_item or {}).get("allow_duplicate_reason") or "",
                                       exclude={f"queue/{q_id}"} if q_id else None)
                slug = project_new.slug
                B.set_budget(project_new, max_video_budget)
                if q_item:
                    q_item["project_slug"] = slug
                    q.save()
                self.store.update_slot(sid, assigned_project=slug, reason=f"Created project '{slug}'.")
                res = run_pipeline(settings, project_new, allow_paid=True)
                self.store.update_slot(sid, reason=f"Created project '{slug}' ({res.state}).")
                self.store.log_event(
                    "project_created",
                    f"Created project '{slug}' for slot {sid}.",
                    status="running",
                    profile_id=pid,
                    slot_id=sid,
                    project_slug=slug,
                )
            else:
                proj_check = Project(self.root, slug)
                cur_state = S.resume_point(proj_check) if S.pipeline(proj_check) else "ready_to_upload"
                if cur_state not in ("review", "ready_to_upload", "uploaded"):
                    res = resume(settings, slug, allow_paid=True, budget=max_video_budget)
                else:
                    res = None

            project = Project(self.root, slug)
            cur_state = S.resume_point(project) if S.pipeline(project) else "ready_to_upload"

            # 3b. Research conflict review: human by default; the profile setting may resolve conflicts by excluding both claims
            if cur_state == "researching" and not (res and res.state == "failed"):
                auto = auto_resolve_research_conflicts(self.root, slug, profile, self.store, slot_id=sid)
                if auto["resolved"]:
                    self.store.update_slot(sid, reason=auto["reason"])
                    res = resume(settings, slug, allow_paid=True, budget=max_video_budget)
                    cur_state = S.resume_point(project) if S.pipeline(project) else "ready_to_upload"

            # Handle pipeline failure
            if cur_state == "failed" or (res and res.state == "failed"):
                return self._handle_slot_failure(
                    profile,
                    slot,
                    slug,
                    reason=(res.stopped if res else "Pipeline entered failed state."),
                )

            # 4. Script Review Gate
            if cur_state == "review":
                s_gate = evaluate_auto_script_approval(self.root, slug, profile, self.store, slot_id=sid)
                if not s_gate.get("approved"):
                    self.store.update_slot(sid, status="WAITING_FOR_REVIEW", reason=s_gate["reason"])
                    profile["status_reason"] = s_gate["reason"]
                    self.store.save_profile(profile)
                    return {"slot_id": sid, "action": "waiting_for_script_review", "project": slug, "reason": s_gate["reason"]}

                # Script was auto-approved! Check if visual review package exists and needs approval before render
                vdir = project.dir / "visuals"
                if (vdir / "selection_report.json").is_file() and not (vdir / "visual_approval.json").is_file():
                    v_gate = evaluate_auto_visual_approval(self.root, slug, profile, self.store, slot_id=sid)
                    if not v_gate.get("approved"):
                        self.store.update_slot(sid, status="WAITING_FOR_REVIEW", reason=v_gate["reason"])
                        profile["status_reason"] = v_gate["reason"]
                        self.store.save_profile(profile)
                        return {"slot_id": sid, "action": "waiting_for_visual_review", "project": slug, "reason": v_gate["reason"]}

                # Advance to render
                res = resume(settings, slug, allow_paid=True, budget=max_video_budget)
                cur_state = S.resume_point(project) if S.pipeline(project) else res.state
                if cur_state == "failed":
                    return self._handle_slot_failure(profile, slot, slug, reason=res.stopped)

            # 5. Visual Review Gate (if project is at approved/rendering but waiting on visual approval)
            vdir = project.dir / "visuals"
            if (vdir / "selection_report.json").is_file() and not (vdir / "visual_approval.json").is_file():
                v_gate = evaluate_auto_visual_approval(self.root, slug, profile, self.store, slot_id=sid)
                if not v_gate.get("approved"):
                    self.store.update_slot(sid, status="WAITING_FOR_REVIEW", reason=v_gate["reason"])
                    profile["status_reason"] = v_gate["reason"]
                    self.store.save_profile(profile)
                    return {"slot_id": sid, "action": "waiting_for_visual_review", "project": slug, "reason": v_gate["reason"]}

            # 6. Render Acceptance Gate
            acc = project.read("video_acceptance.json") or {}
            if cur_state == "ready_to_upload" and acc.get("decision") != "accepted":
                r_gate = evaluate_auto_render_acceptance(self.root, slug, profile, self.store, slot_id=sid)
                if not r_gate.get("accepted"):
                    self.store.update_slot(sid, status="WAITING_FOR_REVIEW", reason=r_gate["reason"])
                    profile["status_reason"] = r_gate["reason"]
                    self.store.save_profile(profile)
                    return {"slot_id": sid, "action": "waiting_for_render_review", "project": slug, "reason": r_gate["reason"]}
                acc = project.read("video_acceptance.json") or {}

            # 7. Ready / Publishing Gate
            if acc.get("decision") == "accepted":
                if q_item and q_item.get("status") != "completed":
                    q_item["status"] = "completed"
                    q.save()

                gates = profile.get("gates") or {}
                pub_cfg = profile.get("publishing") or {}
                if profile.get("mode") != "FULL_AUTOMATION" or not gates.get("auto_publish"):
                    reason = "Video accepted and Ready to Upload (Auto Publish is off; waiting for manual publish)."
                    self.store.update_slot(sid, status="WAITING_FOR_PUBLISH", reason=reason)
                    profile["status_reason"] = reason
                    self.store.save_profile(profile)
                    self.store.log_event(
                        "ready_for_manual_publish",
                        reason,
                        status="waiting_for_publish",
                        profile_id=pid,
                        slot_id=sid,
                        project_slug=slug,
                    )
                    return {"slot_id": sid, "action": "waiting_for_manual_publish", "project": slug, "reason": reason}

                # Auto Publish is enabled! Check publish timing (EXACT_SCHEDULE vs PUBLISH_WHEN_READY)
                pub_dt = parse_iso_utc(slot.get("scheduled_publish_utc"))
                if pub_cfg.get("publish_mode", "EXACT_SCHEDULE") == "EXACT_SCHEDULE" and pub_dt and pub_dt > now_utc and not forced:
                    reason = f"Video accepted and ready; waiting for scheduled publish time ({slot['scheduled_publish_local']})."
                    self.store.update_slot(sid, status="READY", reason=reason)
                    profile["status_reason"] = reason
                    self.store.save_profile(profile)
                    return {"slot_id": sid, "action": "ready_waiting_for_slot", "project": slug, "reason": reason}

                return self._execute_slot_publish(profile, slot, slug, now_utc=now_utc)

            reason = f"Project '{slug}' at pipeline stage '{cur_state}'."
            blockers = (project.read("coverage_matrix.json", None) or {}).get("blockers") if cur_state == "researching" else None
            if blockers:
                reason += " Research gate: " + "; ".join(blockers) + "."
                if any("conflicting claim" in b for b in blockers) and not (profile.get("gates") or {}).get("auto_resolve_research_conflicts"):
                    reason += " Waiting for human conflict review (Auto-Resolve Research Conflicts is off)."
            self.store.update_slot(sid, status="PRODUCTION_QUEUED", reason=reason)
            return {"slot_id": sid, "action": "progressed", "project": slug, "state": cur_state, "reason": reason}

        except Exception as exc:
            return self._handle_slot_failure(profile, slot, slug, reason=f"{type(exc).__name__}: {exc}")

    def _execute_slot_publish(
        self,
        profile: dict[str, Any],
        slot: dict[str, Any],
        slug: str,
        *,
        now_utc: datetime,
    ) -> dict[str, Any]:
        """Run Phase 12 publishing workflow for an eligible accepted video."""
        pid = profile["id"]
        sid = slot["id"]

        # Never publish a slot twice
        if slot.get("status") == "PUBLISHED" or slot.get("video_id"):
            return {"slot_id": sid, "action": "already_published", "project": slug, "reason": "Slot already published."}

        # Check Phase 12 eligibility & duplicate-upload protection
        gate = self.publish_gate_fn(slug)
        if gate.get("published"):
            reason = f"Project '{slug}' is already published; refusing duplicate upload."
            self.store.update_slot(sid, status="FAILED", reason=reason)
            return {"slot_id": sid, "action": "duplicate_blocked", "project": slug, "reason": reason}

        latest_att = self.latest_attempt_fn(slug)
        if latest_att and latest_att.get("status") in (
            "preparing",
            "starting",
            "uploading",
            "reconciling",
            "reconciliation_required",
            "unknown",
            "failed_uncertain",
            "completed",
        ):
            reason = f"Project '{slug}' has an existing upload attempt in status '{latest_att.get('status')}'; refusing automatic retry."
            self.store.update_slot(sid, status="FAILED", reason=reason)
            return {"slot_id": sid, "action": "duplicate_attempt_blocked", "project": slug, "reason": reason}

        if not gate.get("eligible"):
            reason = "Publishing preflight blocked: " + "; ".join(gate.get("blockers") or ["ineligible"])
            return self._handle_slot_failure(profile, slot, slug, reason=reason)

        # Verify channel matches profile
        gate_channel_id = (gate.get("channel") or {}).get("id") or ""
        if profile.get("channel_id") and gate_channel_id and profile["channel_id"] != gate_channel_id:
            reason = f"Channel mismatch: profile expects '{profile['channel_id']}', project gate has '{gate_channel_id}'."
            return self._handle_slot_failure(profile, slot, slug, reason=reason)

        # Prepare Phase 12 metadata draft
        raw_draft = build_slot_publish_draft(slug, profile, slot, gate, now_utc=now_utc)
        draft = self.normalise_draft_fn(raw_draft, require_future=False)
        self.save_draft_fn(slug, draft)

        self.store.update_slot(sid, status="PUBLISHING", reason="Uploading to YouTube via Phase 12 publisher.")
        attempt_id = uuid.uuid4().hex[:12]
        self.create_attempt_fn(slug, draft, gate, job_id=f"auto_{attempt_id}", attempt_id=attempt_id)

        logs: list[str] = []
        try:
            record = self.run_publish_job_fn(slug, draft, attempt_id, logs.append)
            video_id = record.get("videoId")
            self.store.update_slot(
                sid,
                status="PUBLISHED",
                video_id=video_id,
                publish_result=record,
                completed_at=iso_utc(now_utc),
                reason=f"Published to YouTube ({video_id}).",
            )
            msg = f"Published '{slug}' to YouTube ({video_id}) for slot {sid}."
            self.store.log_event(
                "slot_published",
                msg,
                status="completed",
                profile_id=pid,
                slot_id=sid,
                project_slug=slug,
                details=record,
            )
            profile["status_reason"] = msg
            self.store.save_profile(profile)
            return {"slot_id": sid, "action": "published", "project": slug, "video_id": video_id, "reason": msg}
        except Exception as exc:
            return self._handle_slot_failure(profile, slot, slug, reason=f"Publish failed: {exc}")

    def _release_unstarted_queue_item(self, item_id: str, *, reason: str) -> bool:
        """A queue item claimed ('running') by a slot that failed before creating a project goes back to 'queued' so a later slot
        can produce it. Items that already have a project are never touched (their project carries the state)."""
        from scripts.youtube_factory.core.autopilot import Queue

        q = Queue(self.root)
        item = queue_item(q, item_id)
        if not item or item.get("status") != "running" or item.get("project_slug"):
            return False
        q.set_status(item, "queued", released=reason[:300], by="YouTubeFactory Automation")
        q.save()
        self.store.log_event("queue_item_released", f"Queue item {item_id} released back to queued ({reason[:200]}).", status="info")
        return True

    def _handle_slot_failure(
        self,
        profile: dict[str, Any],
        slot: dict[str, Any],
        slug: str | None,
        *,
        reason: str,
    ) -> dict[str, Any]:
        from scripts.youtube_factory.core.autopilot import Queue

        pid = profile["id"]
        sid = slot["id"]
        f_policy = profile.get("failure_policy") or "STOP_ON_FAILURE"
        if not slug and slot.get("queue_item_id"):
            self._release_unstarted_queue_item(slot["queue_item_id"], reason=f"slot {sid} failed before a project was created: {reason}"[:300])

        self.store.update_slot(sid, status="FAILED", completed_at=iso_utc(), reason=reason)
        self.store.log_event(
            "slot_failed",
            f"Slot {sid} failed: {reason}",
            status="failed",
            profile_id=pid,
            slot_id=sid,
            project_slug=slug,
            details={"failure_policy": f_policy, "reason": reason},
        )

        if f_policy == "SKIP_FAILED_PROJECT_AND_CONTINUE":
            # Pause the failed queue item so subsequent slots can proceed cleanly
            if slot.get("queue_item_id"):
                q = Queue(self.root)
                item = queue_item(q, slot["queue_item_id"])
                if item and item.get("status") in ("queued", "running", "failed"):
                    item["status"] = "paused"
                    q.save()
            msg = f"Skipped failed slot {sid} ({reason}); continuing with future slots per SKIP_FAILED_PROJECT_AND_CONTINUE."
            profile["status_reason"] = msg
            self.store.save_profile(profile)
            return {"slot_id": sid, "action": "failed_skipped", "project": slug, "reason": msg}

        # Default: STOP_ON_FAILURE
        profile["paused"] = True
        profile["status_reason"] = f"Stopped on failure: {reason}"
        self.store.save_profile(profile)
        return {"slot_id": sid, "action": "failed_stopped", "project": slug, "reason": profile["status_reason"]}

    def preview_slots(self, profile: dict[str, Any], *, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        """Hypothetical upcoming slots for a profile that is not materializing slots (disabled/paused). In memory only: never persisted."""
        try:
            specs = compute_upcoming_slots(profile, now_utc=now_utc)
        except ValueError:
            return []
        return [{**sp, "preview": True, "status": "PREVIEW", "assigned_project": None, "queue_item_id": None,
                 "reason": "Preview only (profile is not enabled): not scheduled, not stored."} for sp in specs]

    def archive_profile(self, profile_id: str, *, actor: str = HUMAN_OPERATOR) -> dict[str, Any]:
        """Safe soft delete. Refuses while any heavy job runs (or its state is unknown), while a slot of this profile is in production
        or publishing, or while an assigned project has an ambiguous upload attempt. Never touches projects, videos, publish history or
        queue items; the profile, its slots and its events remain for audit."""
        prof = self.store.get_profile(profile_id)
        if not prof:
            raise LookupError(f"Automation profile '{profile_id}' not found.")
        if prof.get("archived_at"):
            return prof
        busy, why = self.heavy_job_state()
        if busy:
            raise PermissionError(f"Cannot archive while a heavy factory job may be running: {why}")
        slots = self.store.list_slots(profile_id, limit=1000)
        active = [s["id"] for s in slots if s["status"] in ("PRODUCTION_QUEUED", "IN_PRODUCTION", "PUBLISHING")]
        if active:
            raise PermissionError(f"Cannot archive: slot(s) in production or publishing: {', '.join(active[:5])}")
        ambiguous = ("preparing", "starting", "uploading", "reconciling", "reconciliation_required", "unknown", "failed_uncertain")
        for s in slots:
            slug = s.get("assigned_project")
            att = self.latest_attempt_fn(slug) if slug else None
            if att and att.get("status") in ambiguous:
                raise PermissionError(f"Cannot archive: project '{slug}' has an ambiguous upload attempt ('{att.get('status')}').")
        with self._lock:
            released = []
            for s in slots:
                if s["status"] not in ("PUBLISHED", "MISSED", "FAILED", "SKIPPED"):
                    self.store.update_slot(s["id"], status="SKIPPED", completed_at=iso_utc(), reason="Profile archived; slot not used.")
                    released.append(s["id"])
            archived = self.store.archive_profile(profile_id, reason="Archived by user. History kept for audit.")
            self.store.log_event("profile_archived", f"Archived automation profile '{prof['name']}' ({len(released)} open slot(s) skipped).",
                                 status="completed", profile_id=profile_id, actor=actor, details={"skipped_slots": released})
        return archived or prof

    def overview(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        """Compute full status dashboard data for GET /api/automation."""
        now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
        profiles = self.store.list_profiles()
        slots = self.store.list_slots(limit=300)
        events = self.store.list_events(limit=50)
        heavy_busy, heavy_reason = self.heavy_job_state()

        # Spend calculation
        default_prof = profiles[0] if profiles else default_profile_payload()
        _, _, spend_summary = evaluate_budget_limits(self.root, default_prof, now_utc=now_utc)

        # Week window (Monday 00:00 UTC to Sunday 23:59 UTC)
        week_start = (now_utc - timedelta(days=now_utc.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        week_end = week_start + timedelta(days=7)

        scheduled_this_week = 0
        completed_this_week = 0
        for s in slots:
            pub_dt = parse_iso_utc(s.get("scheduled_publish_utc"))
            if pub_dt and week_start <= pub_dt < week_end and s["status"] not in ("SKIPPED",):
                scheduled_this_week += 1
            comp_dt = parse_iso_utc(s.get("completed_at"))
            if s["status"] in ("PUBLISHED", "READY", "WAITING_FOR_PUBLISH") and (
                (comp_dt and week_start <= comp_dt < week_end) or (pub_dt and week_start <= pub_dt < week_end)
            ):
                if s["status"] == "PUBLISHED":
                    completed_this_week += 1

        ready_inventory: list[dict[str, Any]] = []
        seen_ready: set[str] = set()
        for p in profiles:
            for item in self.ready_inventory_for_profile(p):
                if item["slug"] not in seen_ready:
                    seen_ready.add(item["slug"])
                    ready_inventory.append(item)

        future_slots = [
            s
            for s in slots
            if s["status"] in ("PLANNED", "PRODUCTION_QUEUED", "IN_PRODUCTION", "WAITING_FOR_REVIEW", "READY", "WAITING_FOR_PUBLISH")
        ]
        next_publish_slot = future_slots[0] if future_slots else None
        next_prod_slot = next(
            (s for s in future_slots if s["status"] in ("PLANNED", "PRODUCTION_QUEUED")),
            next_publish_slot,
        )
        active_slot = next(
            (s for s in slots if s["status"] in ("IN_PRODUCTION", "PUBLISHING", "WAITING_FOR_REVIEW", "WAITING_FOR_PUBLISH")),
            None,
        )

        # Determine top-level global status
        enabled_profiles = [p for p in profiles if p.get("enabled")]
        recent_error = next((e for e in events[:5] if e.get("event_type") == "scheduler_error"), None)
        if not profiles or not enabled_profiles:
            global_status = "OFF"
        elif recent_error and events and events[0].get("event_type") == "scheduler_error":
            # Phase 18: a tick that keeps failing must never look like a healthy WAITING scheduler
            global_status = "SCHEDULER ERROR"
        elif any("Budget Limit" in (p.get("status_reason") or "") for p in enabled_profiles):
            global_status = "BUDGET PAUSED"
        elif any(s["status"] == "WAITING_FOR_REVIEW" for s in slots):
            global_status = "WAITING FOR HUMAN REVIEW"
        elif any(p.get("paused") and "Stopped on failure" in (p.get("status_reason") or "") for p in enabled_profiles):
            global_status = "BLOCKED"
        elif any("Queue Empty" in (p.get("status_reason") or "") or "Blocked" in (p.get("status_reason") or "") for p in enabled_profiles):
            global_status = "BLOCKED"
        elif all(p.get("paused") for p in enabled_profiles):
            global_status = "PAUSED"
        elif any(s["status"] in ("IN_PRODUCTION", "PUBLISHING") for s in slots) or self.is_heavy_job_running():
            global_status = "RUNNING"
        else:
            global_status = "WAITING"

        last_event = events[0] if events else None
        next_action = "Create or enable an automation profile to begin scheduled production."
        if global_status == "SCHEDULER ERROR":
            next_action = f"The scheduler is failing on every tick: {events[0]['message']}. No production can start until this is fixed."
        elif global_status == "WAITING FOR HUMAN REVIEW" and active_slot:
            next_action = f"Human review required for '{active_slot.get('assigned_project')}': {active_slot.get('reason')}"
        elif global_status == "BUDGET PAUSED":
            next_action = enabled_profiles[0].get("status_reason") or "Automation paused due to budget limit."
        elif global_status == "BLOCKED":
            next_action = enabled_profiles[0].get("status_reason") or "Automation is blocked; review status details."
        elif global_status == "PAUSED":
            next_action = "Automation is paused. Click Resume when ready."
        elif next_prod_slot:
            next_action = (
                f"Next production run at {next_prod_slot['production_start_utc']} for slot "
                f"{next_prod_slot['scheduled_publish_local']} ({next_prod_slot['timezone']})."
            )

        return {
            "status": global_status,
            "nextProductionRun": next_prod_slot["production_start_utc"] if next_prod_slot else None,
            "nextPublishSlot": next_publish_slot,
            "currentProject": active_slot.get("assigned_project") if active_slot else None,
            "readyInventory": ready_inventory,
            "readyInventoryCount": len(ready_inventory),
            "videosScheduledThisWeek": scheduled_this_week,
            "videosCompletedThisWeek": completed_this_week,
            "weeklySpend": spend_summary["weeklySpend"],
            "dailySpend": spend_summary["dailySpend"],
            "lifetimeSpend": spend_summary["lifetimeSpend"],
            "lifetimeCap": spend_summary["lifetimeCap"],
            "remainingLifetimeBudget": spend_summary["remainingLifetime"],
            "lastAction": last_event["message"] if last_event else "No automation actions recorded yet.",
            "lastActionAt": last_event["timestamp"] if last_event else None,
            "nextAction": next_action,
            "profiles": profiles,
            "upcomingSlots": future_slots[:15],
            "recentEvents": events[:20],
            "previewSlots": [p for prof in profiles if not prof.get("enabled") or prof.get("paused")
                             for p in self.preview_slots(prof, now_utc=now_utc)][:15],
            "runtime": {
                "backendRunning": True,
                "schedulerActive": self.scheduler_running and self.scheduler_alive(),
                "heavyJobActive": heavy_busy,
                "heavyJobReason": heavy_reason,
                "windowsStartup": get_windows_startup_status(self.root, self.store),
            },
            "confirmationRequiredText": AUTO_PUBLISH_CONFIRMATION_TEXT,
        }
