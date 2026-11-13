"""Cloud automation scheduler (SAAS mode). Runs server-side as its own process, so customer automation works while their computer
is off. LOCAL mode keeps the existing Windows scheduler (ui/backend/automation.py) untouched.

Each tick, for every ENABLED profile: compute slots with the existing compute_upcoming_slots (same timezone/DST logic as local
automation), and when a slot's production time arrives create exactly one job (slot_key is unique: re-ticks and multiple scheduler
instances cannot double-create). Before creating a job it re-checks: workspace active, subscription access, plan includes
automation, feature flag, channel still connected, credits available, profile still enabled. Failing checks skip the slot with a
reason and notify the customer (no job runs merely because it was scheduled long ago). The worker re-checks again before running.
"""

from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import billing as BL
from .models import AutomationProfile, AutomationSlot, Channel, Topic, WorkerHeartbeat, Workspace
from .platform import Platform, audit, notify
from .tenancy import TenantContext


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def upcoming(p: AutomationProfile, now: datetime, n: int = 3) -> list[str]:
    """The next n publish times (UTC ISO) for display."""
    from ui.backend.automation import compute_upcoming_slots

    try:
        return [spec["scheduled_publish_utc"] for spec in compute_upcoming_slots(profile_dict(p), now_utc=now, max_slots=n)]
    except Exception:  # noqa: BLE001 - display only
        return []


def profile_dict(p: AutomationProfile) -> dict:
    return {"id": p.id, "schedule": {"frequency_type": "weekdays", "weekdays": ["MON", "WED", "FRI"], "publish_time": "09:00", "timezone": "UTC",
                                     "production_lead_hours": 24, "every_n_days": 1, **(p.schedule or {})}}


def _next_topic(s: Session, p: AutomationProfile, channel: Channel) -> Topic | None:
    """MANUAL_QUEUE: the oldest ready topic in the workspace queue (matching the channel's profile).
    MIXED: the queue first, then discovery. AUTO_DISCOVERY: discovery first, then the queue."""
    from .discovery import discover_topic

    q = select(Topic).where(Topic.workspace_id == p.workspace_id, Topic.status == "ready")
    if channel.domain_profile:
        q = q.where(Topic.domain == channel.domain_profile)
    queued = lambda: s.scalar(q.order_by(Topic.created_at).limit(1))  # noqa: E731
    discovered = lambda: discover_topic(s, p.workspace_id, channel.domain_profile or "general_education")  # noqa: E731
    if p.topic_strategy == "AUTO_DISCOVERY":
        return discovered() or queued()
    if p.topic_strategy == "MIXED":
        return queued() or discovered()
    return queued()


def buffer_warning(ready_buffer: int) -> str | None:
    if ready_buffer <= 0:
        return None
    return (f"Ready buffer is {ready_buffer}: when you enable this automation, production starts IMMEDIATELY for the next {ready_buffer} "
            f"scheduled video(s) (each uses a video credit and paid generation), instead of waiting for each video's normal production time.")


def paused(platform: Platform) -> bool:
    """Admin/deploy switch (platform setting 'scheduler_paused'): no new slots are created while paused; nothing is lost because a
    slot whose publish time passed during the pause is recorded as missed rather than produced late."""
    with platform.db.session() as s:
        return bool(platform.setting(s, "scheduler_paused", False))


def tick(platform: Platform, *, scheduler_id: str | None = None) -> dict[str, int]:
    from ui.backend.automation import compute_upcoming_slots

    from .jobs import enqueue_generation

    now = platform.now()
    created = skipped = 0
    with platform.db.session() as s:
        hb_id = scheduler_id or f"scheduler-{socket.gethostname()}"
        hb = s.get(WorkerHeartbeat, hb_id)
        if hb is None:
            s.add(WorkerHeartbeat(worker_id=hb_id, kind="scheduler", last_seen=now))
        else:
            hb.last_seen = now
        profiles = s.scalars(select(AutomationProfile).where(AutomationProfile.enabled.is_(True))).all()
    for p_id in [p.id for p in profiles]:
        with platform.db.session() as s:
            p = s.get(AutomationProfile, p_id)
            ws = s.get(Workspace, p.workspace_id)
            ch = s.get(Channel, p.channel_id)
            if p is None or not p.enabled or ch is None or ch.workspace_id != p.workspace_id:
                continue
            buffer = max(0, min(int(p.ready_buffer or 0), 3))
            ahead = 0
            for spec in compute_upcoming_slots(profile_dict(p), now_utc=now - timedelta(hours=int((p.schedule or {}).get("production_lead_hours", 24)) + 1),
                                               max_slots=6 + buffer):
                prod_at, pub_at = _parse(spec["production_start_utc"]), _parse(spec["scheduled_publish_utc"])
                if prod_at > now:
                    if ahead >= buffer:   # ready buffer: the next N future slots are produced early so they are ready in advance
                        continue
                    ahead += 1
                key = f"{p.id}:{spec['scheduled_publish_utc']}"
                if s.scalar(select(AutomationSlot.id).where(AutomationSlot.slot_key == key)):
                    continue
                slot = AutomationSlot(workspace_id=p.workspace_id, profile_id=p.id, slot_key=key, publish_at=pub_at, production_at=prod_at)
                reason = None
                if pub_at <= now:
                    slot.status, reason = "missed", "The publish time passed before production could start."
                elif ws is None or ws.status != "active":
                    reason = "Workspace is not active."
                elif ch.status != "connected":
                    reason = "The channel is not connected."
                else:
                    d = BL.can_run_automation(s, platform, p.workspace_id)
                    if not d.ok:
                        reason = d.reason
                topic = None if reason else _next_topic(s, p, ch)
                if not reason and topic is None:
                    reason = "No ready topics for this channel. Add topics to keep automation running."
                if reason:
                    slot.status = slot.status if slot.status == "missed" else "skipped"
                    slot.reason = reason
                    try:
                        with s.begin_nested():
                            s.add(slot)
                    except IntegrityError:
                        continue
                    p.status_reason = reason
                    if notify(s, p.workspace_id, "automation_stopped", "Automation skipped a video", f"{p.name}: {reason}", link="/app/automation",
                              dedupe_key=f"autoskip:{key}"):
                        from . import email as EM

                        EM.send_automation_failure(s, platform, p.workspace_id, name=p.name, reason=reason,
                                                   link=f"{platform.settings.public_base_url}/app/automation")
                    skipped += 1
                    continue
                try:
                    with s.begin_nested():
                        s.add(slot)
                        s.flush()
                except IntegrityError:
                    continue  # another scheduler instance created this slot
                owner = BL._owner_email(s, p.workspace_id)
                ctx = TenantContext(user_id=p.id, workspace_id=p.workspace_id, role="owner", session_id="scheduler", email=owner or "")
                try:
                    job = enqueue_generation(s, platform, ctx, topic_id=topic.id, channel_id=ch.id, idempotency_key=f"auto:{key}"[:80],
                                             source="automation", automation_profile_id=p.id)
                    slot.job_id = job.id
                    created += 1
                    audit(s, "automation.slot_enqueued", workspace_id=p.workspace_id, target_type="job", target_id=job.id, details={"slot": key})
                except Exception as exc:  # noqa: BLE001 - HTTPException from entitlement checks
                    slot.status, slot.reason = "skipped", str(getattr(exc, "detail", exc))[:300]
                    skipped += 1
    from .autopost import retry_pending

    posted = retry_pending(platform)
    from .youtube import check_credentials, sync_due_analytics

    checked = check_credentials(platform)
    synced = sync_due_analytics(platform)
    return {"created": created, "skipped": skipped, "posted": posted, "credentialsChecked": checked, "analyticsSynced": synced}
