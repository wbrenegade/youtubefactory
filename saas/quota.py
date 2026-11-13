"""YouTube API quota ACCOUNTING under Google's granular quota model (YouTube Data API revision history, 1 June 2026).

Google charges quota per Cloud project per day in separate BUCKETS (developers.google.com/youtube/v3/determine_quota_cost):
  * video_uploads: videos.insert, 1 unit per call, default 100 calls/day ("Video Uploads quota bucket")
  * search:        search.list, 1 unit per call, default 100 calls/day (FaceFree does not call it today)
  * general:       every other method, default 10,000 units/day (thumbnails.set 50, channels.list / videos.list /
                   playlistItems.list 1)
Daily quotas reset at midnight Pacific Time (America/Los_Angeles, daylight saving included).

Everything here is the platform's own ESTIMATE, not Google's authoritative number: usage is counted per call as FaceFree makes it
(api_usage), capacity for an upload is reserved atomically before it starts (quota_reservations, serialized by a lock on the
quota_windows row), and a bucket is marked exhausted only when GOOGLE answered with a quota error (a fact, labelled as such).
Limits are configuration (YOUTUBE_QUOTA_UPLOADS_PER_DAY, YOUTUBE_QUOTA_GENERAL_UNITS_PER_DAY, YOUTUBE_QUOTA_SEARCH_PER_DAY) because a
project's real limits can differ from Google's defaults.

api_usage rows written before this model (api = "youtube_data", videos.insert at 1,600 units) are never rewritten. For the
current day only, enforcement counts the CALLS they recorded at today's costs; their stored units stay as recorded.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from .models import ApiUsage, QuotaReservation, QuotaWindow

PACIFIC = ZoneInfo("America/Los_Angeles")

BUCKETS = ("video_uploads", "general", "search")
API_NAME = {"video_uploads": "yt_video_uploads", "general": "yt_general", "search": "yt_search"}   # api_usage.api value per bucket
BUCKET_OF_API = {v: k for k, v in API_NAME.items()}
LEGACY_API = "youtube_data"     # rows recorded under the pre-June-2026 single-pool model

# method -> (bucket or untracked api, units per call)
METHOD_COSTS: dict[str, tuple[str, int]] = {
    "videos.insert": ("video_uploads", 1),
    "search.list": ("search", 1),
    "thumbnails.set": ("general", 50),
    "channels.list": ("general", 1),
    "videos.list": ("general", 1),
    "playlistItems.list": ("general", 1),
    "analytics.reports": ("youtube_analytics", 1),    # YouTube Analytics API: its own quota; tracked for visibility only
    "oauth.token": ("oauth", 0),
    "oauth.revoke": ("oauth", 0),
}
UNIT_LABEL = {"video_uploads": "upload calls", "general": "units", "search": "search calls"}
RESERVATION_TTL = timedelta(hours=6)    # a reservation left behind by a crashed worker stops counting after this
QUOTA_ERROR_REASONS = frozenset({"quotaExceeded", "dailyLimitExceeded"})   # project quota used up (not per-user rate limits)


def bucket_of(method: str) -> str:
    return METHOD_COSTS.get(method, ("general", 1))[0]


def upload_plan(*, thumbnail: bool) -> dict[str, int]:
    """Quota one FaceFree upload needs: channels.list (right-channel check) + videos.insert + thumbnails.set + videos.list.
    The upload and general buckets are separate; nothing here is a single combined cost."""
    general = METHOD_COSTS["channels.list"][1] + METHOD_COSTS["videos.list"][1] + (METHOD_COSTS["thumbnails.set"][1] if thumbnail else 0)
    return {"video_uploads": METHOD_COSTS["videos.insert"][1], "general": general, "search": 0}


def limits(platform: Any) -> dict[str, int]:
    st = platform.settings
    return {"video_uploads": int(st.youtube_quota_uploads_per_day), "general": int(st.youtube_daily_quota_units),
            "search": int(st.youtube_quota_search_per_day)}


def quota_day(now: datetime) -> str:
    return now.astimezone(PACIFIC).date().isoformat()


def next_reset(now: datetime) -> datetime:
    """The next midnight in America/Los_Angeles, as UTC. Midnight never falls in a DST gap (the switch is at 02:00)."""
    local = now.astimezone(PACIFIC)
    return datetime.combine(local.date() + timedelta(days=1), time(0), tzinfo=PACIFIC).astimezone(timezone.utc)


class QuotaExhausted(Exception):
    """Google answered a call with a quota error for this bucket (403 quotaExceeded / dailyLimitExceeded)."""

    def __init__(self, bucket: str, reason: str = "quotaExceeded"):
        super().__init__(f"YouTube {bucket} quota exhausted ({reason})")
        self.bucket, self.reason = bucket, reason


# ---------------------------------------------------------------- recording (buffered; written outside open transactions)

def record(platform: Any, method: str, *, error: bool = False, calls: int = 1) -> None:
    """Buffered in memory and written by flush() OUTSIDE any open request/job transaction (a nested write transaction would
    deadlock SQLite and could be rolled back with a failing request). flush() runs after every request, worker job and tick."""
    bucket, units = METHOD_COSTS.get(method, ("general", 1))
    api = API_NAME.get(bucket, bucket)
    meter = getattr(platform.google, "pending", None)
    if meter is None:
        return
    with platform.google.lock:
        meter.append((quota_day(platform.now()), api, method, calls, units * calls, 1 if error else 0))


def note_exhausted(platform: Any, bucket: str, reason: str) -> None:
    google = platform.google
    if getattr(google, "pending_exhausted", None) is None:
        return
    with google.lock:
        google.pending_exhausted.append((quota_day(platform.now()), bucket, reason[:120], platform.now()))


def _window_row(s: Any, day: str, bucket: str) -> QuotaWindow:
    row = s.get(QuotaWindow, (day, bucket))
    if row is None:
        try:
            with s.begin_nested():
                s.add(QuotaWindow(day=day, bucket=bucket, lock_version=0))
        except IntegrityError:   # another process created it first
            pass
        row = s.get(QuotaWindow, (day, bucket))
    return row


def flush(platform: Any) -> int:
    google = platform.google
    if getattr(google, "pending", None) is None:
        return 0
    with google.lock:
        items, google.pending[:] = list(google.pending), []
        marks = list(getattr(google, "pending_exhausted", None) or [])
        if marks:
            google.pending_exhausted[:] = []
    if not items and not marks:
        return 0
    agg: dict[tuple[str, str, str], list[int]] = {}
    for day, api, method, calls, units, errors in items:
        a = agg.setdefault((day, api, method), [0, 0, 0])
        a[0] += calls
        a[1] += units
        a[2] += errors
    for attempt in range(3):
        try:
            with platform.db.session() as s:
                for (day, api, method), (calls, units, errors) in agg.items():
                    row = s.scalar(select(ApiUsage).where(ApiUsage.day == day, ApiUsage.api == api, ApiUsage.method == method))
                    if row is None:
                        row = ApiUsage(day=day, api=api, method=method, calls=0, units=0, errors=0)
                        s.add(row)
                        s.flush()
                    row.calls += calls
                    row.units += units
                    row.errors += errors
                for day, bucket, reason, at in marks:
                    w = _window_row(s, day, bucket)
                    if w.exhausted_at is None:
                        w.exhausted_at, w.exhausted_reason = at, reason
            return len(items)
        except IntegrityError:   # two processes inserted the same (day, api, method) row at once: retry as an update
            if attempt == 2:
                raise
    return 0


# ---------------------------------------------------------------- usage per bucket

def _pending(platform: Any, day: str) -> list[tuple[str, str, int, int]]:
    google = platform.google
    if getattr(google, "pending", None) is None:
        return []
    with google.lock:
        return [(api, m, c, u) for d, api, m, c, u, _e in google.pending if d == day]


def _usage_from(api: str, method: str, calls: int, units: int, used: dict[str, int]) -> None:
    if api in BUCKET_OF_API:
        used[BUCKET_OF_API[api]] += units
    elif api == LEGACY_API:   # old single-pool row: count the calls it recorded at today's costs (its stored units are not reused)
        bucket, cost = METHOD_COSTS.get(method, ("general", 1))
        if bucket in used:
            used[bucket] += calls * cost


def recorded_today(s: Any, platform: Any, day: str | None = None) -> dict[str, int]:
    """Calls recorded so far (stored + this process's unflushed buffer), per bucket."""
    day = day or quota_day(platform.now())
    used = {b: 0 for b in BUCKETS}
    for api, method, calls, units in s.execute(select(ApiUsage.api, ApiUsage.method, ApiUsage.calls, ApiUsage.units).where(ApiUsage.day == day)):
        _usage_from(api, method, int(calls), int(units), used)
    for api, method, calls, units in _pending(platform, day):
        _usage_from(api, method, calls, units, used)
    return used


def reserved_today(s: Any, platform: Any, day: str | None = None) -> dict[str, int]:
    day, now = day or quota_day(platform.now()), platform.now()
    row = s.execute(select(func.coalesce(func.sum(QuotaReservation.upload_calls), 0), func.coalesce(func.sum(QuotaReservation.general_units), 0),
                           func.coalesce(func.sum(QuotaReservation.search_calls), 0)).where(
        QuotaReservation.day == day, QuotaReservation.settled_at.is_(None), QuotaReservation.expires_at > now)).one()
    return {"video_uploads": int(row[0]), "general": int(row[1]), "search": int(row[2])}


def exhausted_today(s: Any, platform: Any, day: str | None = None) -> dict[str, str | None]:
    """Buckets GOOGLE reported as exhausted today (stored marks plus this process's unflushed ones)."""
    day = day or quota_day(platform.now())
    out: dict[str, str | None] = {b: None for b in BUCKETS}
    for w in s.scalars(select(QuotaWindow).where(QuotaWindow.day == day, QuotaWindow.exhausted_at.is_not(None))):
        out[w.bucket] = w.exhausted_reason or "quotaExceeded"
    google = platform.google
    if getattr(google, "pending_exhausted", None) is not None:
        with google.lock:
            for d, bucket, reason, _at in google.pending_exhausted:
                if d == day and bucket in out and out[bucket] is None:
                    out[bucket] = reason
    return out


def _shortfall(s: Any, platform: Any, need: dict[str, int], day: str) -> tuple[str, str] | None:
    """(bucket, why) for the first bucket that cannot take `need` now; None if every bucket can."""
    lim, used, held, gone = limits(platform), recorded_today(s, platform, day), reserved_today(s, platform, day), exhausted_today(s, platform, day)
    for b in BUCKETS:
        if need.get(b, 0) <= 0:
            continue
        if gone[b]:
            return b, "exhausted"          # Google said so: wait for the reset
        if used[b] + need[b] > lim[b]:
            return b, "used"
        if used[b] + held[b] + need[b] > lim[b]:
            return b, "reserved"           # in-flight uploads hold the rest; capacity may come back shortly
    return None


def can_afford_upload(s: Any, platform: Any, *, thumbnail: bool = True) -> bool:
    """Read-only check (the publish checklist). The worker's atomic reserve() is the real gate."""
    return _shortfall(s, platform, upload_plan(thumbnail=thumbnail), quota_day(platform.now())) is None


def general_available(s: Any, platform: Any, units: int = 1) -> bool:
    """For operations that only need general quota (analytics sync, reconciliation checks)."""
    return _shortfall(s, platform, {"general": units}, quota_day(platform.now())) is None


# ---------------------------------------------------------------- reservations (atomic)

class Reservation:
    def __init__(self, id: str | None, bucket: str | None = None, why: str | None = None, retry_at: datetime | None = None):
        self.id, self.bucket, self.why, self.retry_at = id, bucket, why, retry_at

    @property
    def ok(self) -> bool:
        return self.id is not None


def reserve(s: Any, platform: Any, purpose: str, need: dict[str, int]) -> Reservation:
    """Atomically holds `need` (per bucket) for one operation. Concurrent callers serialize on the quota_windows rows of the
    buckets involved (Postgres row lock via SELECT ... FOR UPDATE; SQLite's single writer via the version bump), so two workers can
    never both take the last capacity. Commits with the caller's session; settle() releases it once the calls are recorded."""
    now, day = platform.now(), quota_day(platform.now())
    for b in sorted(b for b in BUCKETS if need.get(b, 0) > 0):     # fixed order: no lock-order deadlocks
        _window_row(s, day, b)
        s.execute(select(QuotaWindow).where(QuotaWindow.day == day, QuotaWindow.bucket == b).with_for_update())
        s.execute(update(QuotaWindow).where(QuotaWindow.day == day, QuotaWindow.bucket == b).values(lock_version=QuotaWindow.lock_version + 1))
    short = _shortfall(s, platform, need, day)
    if short:
        bucket, why = short
        return Reservation(None, bucket, why, now + timedelta(minutes=10) if why == "reserved" else next_reset(now) + timedelta(minutes=5))
    r = QuotaReservation(day=day, purpose=purpose[:64], upload_calls=need.get("video_uploads", 0), general_units=need.get("general", 0),
                         search_calls=need.get("search", 0), created_at=now, expires_at=now + RESERVATION_TTL)
    s.add(r)
    s.flush()
    return Reservation(r.id)


def settle(platform: Any, reservation_id: str | None) -> None:
    """The operation is over: write its recorded calls first, then stop counting the reservation (no window where neither counts)."""
    if not reservation_id:
        return
    flush(platform)
    with platform.db.session() as s:
        r = s.get(QuotaReservation, reservation_id)
        if r is not None and r.settled_at is None:
            r.settled_at = platform.now()


# ---------------------------------------------------------------- admin summary

def summary(s: Any, platform: Any) -> dict[str, Any]:
    now = platform.now()
    day = quota_day(now)
    lim, used, held, gone = limits(platform), recorded_today(s, platform, day), reserved_today(s, platform, day), exhausted_today(s, platform, day)
    warn = float(platform.settings.youtube_quota_warn_ratio)
    names = {"video_uploads": "Video uploads", "general": "General API", "search": "Search"}
    buckets, warnings = {}, []
    for b in BUCKETS:
        u = used[b] + held[b]
        ratio = u / lim[b] if lim[b] else 0.0
        buckets[b] = {"name": names[b], "unit": UNIT_LABEL[b], "used": used[b], "reserved": held[b], "limit": lim[b],
                      "remaining": max(0, lim[b] - u), "percent": round(ratio * 100, 1), "exhaustedByGoogle": gone[b]}
        if gone[b]:
            warnings.append(f"{names[b]}: Google reported this quota as used up today ({gone[b]}). It resets at midnight Pacific Time.")
        elif ratio >= 1:
            warnings.append(f"{names[b]}: estimated usage has reached the daily limit; new work waits until midnight Pacific Time.")
        elif ratio >= warn:
            warnings.append(f"{names[b]}: estimated usage is at {ratio:.0%} of the daily limit.")
    rows = s.scalars(select(ApiUsage).where(ApiUsage.day == day).order_by(ApiUsage.api, ApiUsage.method)).all()
    plan = upload_plan(thumbnail=True)
    return {"day": day, "resetsAt": next_reset(now).isoformat(), "timezone": "America/Los_Angeles",
            "label": "ESTIMATE (FaceFree's own count of the calls it made, not Google Cloud metrics)", "source": "local_estimate",
            "buckets": buckets, "uploadPlan": plan,
            "uploadsRemainingEstimate": max(0, min(buckets["video_uploads"]["remaining"] // max(1, plan["video_uploads"]),
                                                   buckets["general"]["remaining"] // max(1, plan["general"]))),
            "byMethod": [{"api": r.api, "method": r.method, "calls": r.calls, "units": r.units, "errors": r.errors,
                          "model": "legacy single pool (units as recorded then)" if r.api == LEGACY_API else "2026 buckets"} for r in rows],
            "warnings": warnings, "unitCosts": {k: {"bucket": v[0], "units": v[1]} for k, v in METHOD_COSTS.items()}}


# ---------------------------------------------------------------- metering wrapper

class MeteredGoogle:
    """Wraps any Google client (real, mock or test fake) and records quota per call. Errors are counted, then re-raised. One
    videos.insert is recorded per upload_video call: the resumable session's chunk PUTs and status probes belong to that one call."""

    METHODS = {"exchange_code": "oauth.token", "refresh": "oauth.token", "revoke": "oauth.revoke", "my_channels": "channels.list",
               "analytics_daily": "analytics.reports", "analytics_by_video": "analytics.reports", "upload_video": "videos.insert",
               "set_thumbnail": "thumbnails.set", "video_status": "videos.list", "recent_uploads": "playlistItems.list",
               "search_videos": "search.list"}

    def __init__(self, inner: Any, platform: Any):
        import threading

        self.inner, self._platform = inner, platform
        self.pending: list[tuple[str, str, str, int, int, int]] = []
        self.pending_exhausted: list[tuple[str, str, str, datetime]] = []
        self.lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.inner, name)
        method = self.METHODS.get(name)
        if method is None or not callable(target):
            return target

        def call(*a: Any, **kw: Any) -> Any:
            try:
                out = target(*a, **kw)
            except QuotaExhausted as exc:     # Google said the bucket is used up: a fact, kept until the reset
                record(self._platform, method, error=True)
                note_exhausted(self._platform, exc.bucket, exc.reason)
                raise
            except Exception:
                record(self._platform, method, error=True)
                raise
            record(self._platform, method)
            if name == "recent_uploads":     # recent_uploads = channels.list (uploads playlist) + playlistItems.list
                record(self._platform, "channels.list")
            return out

        return call
