"""YouTube API quota ACCOUNTING (an estimate kept by the platform, not Google's authoritative number).

Google charges quota per project per day; the day resets at midnight Pacific Time. Unit costs below are the published costs at
the time of writing and are configuration, not a guarantee; the admin dashboard always labels the totals as ESTIMATES.
Every Google call made through MeteredGoogle is recorded in api_usage(day, api, method) with calls, units and errors.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .models import ApiUsage

PACIFIC = ZoneInfo("America/Los_Angeles")

# method -> (api, units)
UNIT_COSTS: dict[str, tuple[str, int]] = {
    "videos.insert": ("youtube_data", 1600),
    "thumbnails.set": ("youtube_data", 50),
    "search.list": ("youtube_data", 100),
    "channels.list": ("youtube_data", 1),
    "videos.list": ("youtube_data", 1),
    "playlistItems.list": ("youtube_data", 1),
    "analytics.reports": ("youtube_analytics", 1),    # separate Analytics API quota; tracked for visibility
    "oauth.token": ("oauth", 0),
    "oauth.revoke": ("oauth", 0),
}
UPLOAD_UNITS = UNIT_COSTS["videos.insert"][1] + UNIT_COSTS["thumbnails.set"][1] + 2 * UNIT_COSTS["channels.list"][1] + UNIT_COSTS["videos.list"][1]


def quota_day(now: datetime) -> str:
    return now.astimezone(PACIFIC).date().isoformat()


def record(platform: Any, method: str, *, error: bool = False, calls: int = 1) -> None:
    """Buffered in memory and written by flush() OUTSIDE any open request/job transaction (a nested write transaction would
    deadlock SQLite and could be rolled back with a failing request). flush() runs after every request, worker job and tick."""
    api, units = UNIT_COSTS.get(method, ("youtube_data", 1))
    meter = getattr(platform.google, "pending", None)
    if meter is None:
        return
    with platform.google.lock:
        meter.append((quota_day(platform.now()), api, method, calls, units * calls, 1 if error else 0))


def flush(platform: Any) -> int:
    google = platform.google
    if getattr(google, "pending", None) is None:
        return 0
    with google.lock:
        items, google.pending[:] = list(google.pending), []
    if not items:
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
            return len(items)
        except IntegrityError:   # two processes inserted the same (day, api, method) row at once: retry as an update
            if attempt == 2:
                raise
    return 0


def _pending_units(platform: Any, day: str) -> int:
    google = platform.google
    if getattr(google, "pending", None) is None:
        return 0
    with google.lock:
        return sum(u for d, api, _m, _c, u, _e in google.pending if d == day and api == "youtube_data")


def data_units_today(s: Any, platform: Any) -> int:
    day = quota_day(platform.now())
    stored = int(s.scalar(select(func.coalesce(func.sum(ApiUsage.units), 0)).where(ApiUsage.day == day, ApiUsage.api == "youtube_data")) or 0)
    return stored + _pending_units(platform, day)


def summary(s: Any, platform: Any) -> dict[str, Any]:
    day = quota_day(platform.now())
    rows = s.scalars(select(ApiUsage).where(ApiUsage.day == day).order_by(ApiUsage.api, ApiUsage.method)).all()
    used = sum(r.units for r in rows if r.api == "youtube_data") + _pending_units(platform, day)
    limit = int(platform.settings.youtube_daily_quota_units)
    ratio = used / limit if limit else 0.0
    warnings = []
    if ratio >= 1:
        warnings.append("Estimated YouTube Data API quota for today is exhausted; new uploads wait until midnight Pacific Time.")
    elif ratio >= platform.settings.youtube_quota_warn_ratio:
        warnings.append(f"Estimated YouTube Data API usage is at {ratio:.0%} of the daily quota.")
    return {"day": day, "label": "ESTIMATE (platform-side accounting, not Google's authoritative quota)", "dailyLimitUnits": limit,
            "estimatedUnitsUsed": used, "estimatedUnitsRemaining": max(0, limit - used), "uploadsRemainingEstimate": max(0, (limit - used) // UPLOAD_UNITS),
            "byMethod": [{"api": r.api, "method": r.method, "calls": r.calls, "units": r.units, "errors": r.errors} for r in rows],
            "warnings": warnings, "unitCosts": {k: v[1] for k, v in UNIT_COSTS.items()}}


def can_afford_upload(s: Any, platform: Any) -> bool:
    return data_units_today(s, platform) + UPLOAD_UNITS <= int(platform.settings.youtube_daily_quota_units)


class MeteredGoogle:
    """Wraps any Google client (real, mock or test fake) and records quota per call. Errors are counted, then re-raised."""

    METHODS = {"exchange_code": "oauth.token", "refresh": "oauth.token", "revoke": "oauth.revoke", "my_channels": "channels.list",
               "analytics_daily": "analytics.reports", "analytics_by_video": "analytics.reports", "upload_video": "videos.insert",
               "set_thumbnail": "thumbnails.set", "video_status": "videos.list", "recent_uploads": "playlistItems.list",
               "search_videos": "search.list"}

    def __init__(self, inner: Any, platform: Any):
        import threading

        self.inner, self._platform = inner, platform
        self.pending: list[tuple[str, str, str, int, int, int]] = []
        self.lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.inner, name)
        method = self.METHODS.get(name)
        if method is None or not callable(target):
            return target

        def call(*a: Any, **kw: Any) -> Any:
            try:
                out = target(*a, **kw)
            except Exception:
                record(self._platform, method, error=True)
                raise
            extra = 1 if name == "recent_uploads" else 0      # recent_uploads = channels.list (uploads playlist) + playlistItems.list
            record(self._platform, method)
            if extra:
                record(self._platform, "channels.list")
            return out

        return call
