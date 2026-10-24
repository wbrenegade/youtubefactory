"""SaaS analytics views (parity with the local Phase 14 analytics page).

Two categories, kept apart on purpose:
  * API-DERIVED metrics shown as YouTube reports them (views, watch time, average view duration, average view percentage,
    subscriber change, per-video totals, simple period-over-period trends). Retained for ANALYTICS_RETENTION_DAYS.
  * DERIVED INSIGHTS (performance labels, topic feedback that would influence what the factory makes next) are computed from that
    API data. Whether and how long such derived data may be stored or used is a YouTube API Services policy question that is still
    under review, so they sit behind YOUTUBE_DERIVED_ANALYTICS_ENABLED (default false) and are computed on request, never stored.
"""

from __future__ import annotations

from datetime import date, timedelta
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AnalyticsDaily, Channel, Topic, Video


def _num(x: Any) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


ALIASES = {"estimatedMinutesWatched": "minutes_watched", "averageViewDuration": "avg_view_duration", "averageViewPercentage": "avg_view_pct",
           "subscribersGained": "subs_gained", "subscribersLost": "subs_lost"}   # channel rows use the local Phase 14 column names


def _m(r: AnalyticsDaily, name: str) -> float:
    v = r.metrics.get(name)
    if v is None and name in ALIASES:
        v = r.metrics.get(ALIASES[name])
    return _num(v)


def _window(rows: list[AnalyticsDaily], start: date, end: date) -> list[AnalyticsDaily]:
    return [r for r in rows if start.isoformat() <= r.day <= end.isoformat()]


def _totals(rows: list[AnalyticsDaily]) -> dict[str, Any]:
    views = sum(_m(r, "views") for r in rows)
    minutes = sum(_m(r, "estimatedMinutesWatched") for r in rows)
    w = views or 1.0
    return {"views": int(views), "watchTimeMinutes": round(minutes, 1),
            "averageViewDurationSeconds": round(sum(_m(r, "averageViewDuration") * _m(r, "views") for r in rows) / w, 1) if views else None,
            "averageViewPercentage": round(sum(_m(r, "averageViewPercentage") * _m(r, "views") for r in rows) / w, 1) if views else None,
            "subscriberChange": int(sum(_m(r, "subscribersGained") - _m(r, "subscribersLost") for r in rows)),
            "days": len(rows)}


def _change(cur: float, prev: float) -> float | None:
    return None if not prev else round((cur - prev) / prev * 100, 1)


def channel_report(s: Session, workspace_id: str, channel: Channel, *, today: date) -> dict[str, Any]:
    daily = s.scalars(select(AnalyticsDaily).where(AnalyticsDaily.workspace_id == workspace_id, AnalyticsDaily.channel_id == channel.id,
                                                   AnalyticsDaily.video_key == "").order_by(AnalyticsDaily.day)).all()
    end = today - timedelta(days=1)
    last28, last7, prev7 = _window(daily, end - timedelta(days=27), end), _window(daily, end - timedelta(days=6), end), \
        _window(daily, end - timedelta(days=13), end - timedelta(days=7))
    t7, p7 = _totals(last7), _totals(prev7)
    per_video = s.scalars(select(AnalyticsDaily).where(AnalyticsDaily.workspace_id == workspace_id, AnalyticsDaily.channel_id == channel.id,
                                                       AnalyticsDaily.video_key != "").order_by(AnalyticsDaily.day.desc())).all()
    latest: dict[str, AnalyticsDaily] = {}
    for r in per_video:
        latest.setdefault(r.video_key, r)
    ours = {v.youtube_video_id: v for v in s.scalars(select(Video).where(Video.workspace_id == workspace_id, Video.youtube_video_id.in_(list(latest) or [""])))}
    videos = []
    for vid, r in latest.items():
        m = r.metrics
        videos.append({"youtubeVideoId": vid, "title": ours[vid].title if vid in ours else None, "madeHere": vid in ours, "views": int(_num(m.get("views"))),
                       "watchTimeMinutes": round(_num(m.get("estimatedMinutesWatched")), 1), "averageViewDurationSeconds": _num(m.get("averageViewDuration")),
                       "averageViewPercentage": _num(m.get("averageViewPercentage")),
                       "subscriberChange": int(_num(m.get("subscribersGained")) - _num(m.get("subscribersLost"))),
                       "periodStart": m.get("periodStart"), "periodEnd": m.get("periodEnd")})
    videos.sort(key=lambda x: -x["views"])
    return {"category": "api_derived", "latencyNote": "YouTube Analytics data may be delayed by 48–72 hours.",
            "last28Days": _totals(last28), "last7Days": t7, "previous7Days": p7,
            "trends": {"viewsChangePct": _change(t7["views"], p7["views"]), "watchTimeChangePct": _change(t7["watchTimeMinutes"], p7["watchTimeMinutes"]),
                       "subscriberChange7d": t7["subscriberChange"]},
            "series": [{"day": x.day, "provisional": x.provisional, **x.metrics} for x in daily], "videos": videos}


def derived_insights(s: Session, workspace_id: str, channel: Channel, report: dict[str, Any]) -> dict[str, Any]:
    """Computed on request from the API-derived report; NOT stored. Only reachable when YOUTUBE_DERIVED_ANALYTICS_ENABLED=true."""
    vids = [v for v in report["videos"] if v["views"] > 0]
    med = median([v["views"] for v in vids]) if vids else 0
    labels = []
    for v in vids:
        label = "Above your typical video" if med and v["views"] >= 1.5 * med else ("Below your typical video" if med and v["views"] <= 0.5 * med else "Typical")
        labels.append({"youtubeVideoId": v["youtubeVideoId"], "title": v["title"], "label": label})
    by_domain: dict[str, list[int]] = {}
    ours = {v.youtube_video_id: v for v in s.scalars(select(Video).where(Video.workspace_id == workspace_id, Video.youtube_video_id.is_not(None)))}
    for v in vids:
        row = ours.get(v["youtubeVideoId"])
        topic = s.get(Topic, row.topic_id) if row is not None and row.topic_id else None
        if topic is not None and topic.workspace_id == workspace_id:
            by_domain.setdefault(topic.domain, []).append(v["views"])
    feedback = [{"domain": d, "videos": len(x), "medianViews": median(x)} for d, x in sorted(by_domain.items())]
    return {"category": "derived", "stored": False, "note": "Derived from YouTube API data on request; not stored. Policy review pending.",
            "labels": labels, "topicFeedback": feedback}
