"""Operational metrics for the admin dashboard + an error-tracking abstraction.

Error tracking: Sentry when SENTRY_DSN is set AND the optional sentry-sdk package is installed (send_default_pii=False, request
bodies/cookies never sent); otherwise structured JSON logs only. Callers use capture_exception(); they never import Sentry.
"""

from __future__ import annotations

import logging
from datetime import timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import (Asset, AuditEvent, AuthSession, EmailOutbox, GenerationJob, PublishAttempt, UsageLedger, WebhookEvent, WorkerHeartbeat)
from .security import redact

log = logging.getLogger("ytf.saas.errors")
_sentry = None


def setup_error_tracking(settings: Any) -> str:
    global _sentry
    if not settings.sentry_dsn:
        return "local structured logging"
    try:
        import sentry_sdk  # type: ignore[import-not-found]
    except ImportError:
        log.warning("SENTRY_DSN is set but sentry-sdk is not installed; using local structured logging")
        return "local structured logging (sentry-sdk not installed)"
    sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment, send_default_pii=False, traces_sample_rate=0.0,
                    before_send=lambda event, _hint: redact(event))
    _sentry = sentry_sdk
    return "sentry"


def capture_exception(exc: BaseException, **context: Any) -> None:
    safe = redact({k: str(v)[:200] for k, v in context.items()})
    log.error("exception %s: %s | %s", type(exc).__name__, str(redact(str(exc)))[:300], safe)
    if _sentry is not None:
        with _sentry.push_scope() as scope:
            for k, v in safe.items():
                scope.set_tag(k, v)
            _sentry.capture_exception(exc)


def _aware(dt: Any) -> Any:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def metrics(s: Session, platform: Any) -> dict[str, Any]:
    from . import billing as BL
    from . import quota as Q

    now = platform.now()
    day = now - timedelta(hours=24)
    count = lambda m, *w: int(s.scalar(select(func.count()).select_from(m).where(*w)) or 0)  # noqa: E731
    beats = s.scalars(select(WorkerHeartbeat)).all()
    fresh = lambda b: _aware(b.last_seen) > now - timedelta(minutes=2)  # noqa: E731
    jobs_by_state = dict(s.execute(select(GenerationJob.state, func.count()).group_by(GenerationJob.state)).all())
    attempts_by_state = dict(s.execute(select(PublishAttempt.state, func.count()).group_by(PublishAttempt.state)).all())
    emails_by_status = dict(s.execute(select(EmailOutbox.status, func.count()).group_by(EmailOutbox.status)).all())
    measured = [r.cost_usd for r in s.scalars(select(UsageLedger).where(UsageLedger.event_type == "PLATFORM_COST"))]
    known = [c for c in measured if c is not None]
    return {
        "generatedAt": now.isoformat(),
        "activeUsers24h": int(s.scalar(select(func.count(func.distinct(AuthSession.user_id))).where(AuthSession.last_seen_at >= day)) or 0),
        "jobs": {"byState": jobs_by_state, "queueDepth": jobs_by_state.get("QUEUED", 0),
                 "failed24h": count(GenerationJob, GenerationJob.state.in_(("FAILED", "NEEDS_ATTENTION")), GenerationJob.finished_at >= day)},
        "workers": {"total": sum(1 for b in beats if b.kind == "worker"), "healthy": sum(1 for b in beats if b.kind == "worker" and fresh(b)),
                    "list": [{"id": b.worker_id, "kind": b.kind, "lastSeen": b.last_seen, "job": b.current_job_id, "healthy": fresh(b)} for b in beats]},
        "scheduler": {"healthy": any(b.kind == "scheduler" and fresh(b) for b in beats)},
        "uploads": {"byState": attempts_by_state, "ambiguous": attempts_by_state.get("AMBIGUOUS", 0)},
        "youtubeQuota": Q.summary(s, platform),
        "email": {"mode": platform.settings.email_mode.upper(), "byStatus": emails_by_status, "failures": emails_by_status.get("failed", 0)},
        "webhooks": {"failedOrIgnored24h": count(WebhookEvent, WebhookEvent.status.in_(("failed", "ignored")), WebhookEvent.received_at >= day),
                     "stale24h": count(WebhookEvent, WebhookEvent.status == "stale", WebhookEvent.received_at >= day)},
        "oauth": {"failures24h": count(AuditEvent, AuditEvent.action.in_(("oauth.callback_rejected", "channel.token_revoked", "publish.channel_mismatch")),
                                       AuditEvent.at >= day)},
        "storage": {"bytes": int(s.scalar(select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(Asset.deleted_at.is_(None))) or 0),
                    "backend": getattr(platform.storage, "name", "unknown")},
        "costs": {"label": "MEASURED provider costs recorded by jobs; UNKNOWN costs are counted, never guessed",
                  "measuredTotalUsd": round(sum(known), 4), "jobsWithMeasuredCost": len(known), "jobsWithUnknownCost": len(measured) - len(known),
                  "guardSpendTodayUsd": BL.conservative_spend(s, platform, now.replace(hour=0, minute=0, second=0, microsecond=0)),
                  "paidGenerationsToday": BL.paid_generations_today(s, platform)},
    }


def percentile(values: list[float], pct: float) -> float:
    xs = sorted(values)
    k = (len(xs) - 1) * pct
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 4)


def cost_report(s: Session, platform: Any, *, min_samples: int = 5) -> dict[str, Any]:
    """Per-video MEASURED costs. Percentiles only once enough measured samples exist; nothing is estimated or invented."""
    rows = s.scalars(select(UsageLedger).where(UsageLedger.event_type == "PLATFORM_COST").order_by(UsageLedger.id)).all()
    known = [r.cost_usd for r in rows if r.cost_usd is not None]
    out: dict[str, Any] = {"videosWithMeasuredCost": len(known), "videosWithUnknownCost": sum(1 for r in rows if r.cost_usd is None),
                           "totalMeasuredUsd": round(sum(known), 4)}
    if len(known) >= min_samples:
        out.update({"p50": percentile(known, 0.5), "p90": percentile(known, 0.9), "max": round(max(known), 4), "mean": round(sum(known) / len(known), 4)})
    else:
        out["percentiles"] = f"NOT MEASURED YET (need >= {min_samples} measured videos, have {len(known)})"
    breakdown: dict[str, float] = {}
    for r in rows:
        for k, v in (r.cost_breakdown or {}).items():
            if v is not None:
                breakdown[k] = round(breakdown.get(k, 0.0) + float(v), 6)
    out["byStageMeasuredUsd"] = breakdown
    return out
