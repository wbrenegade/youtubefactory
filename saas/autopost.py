"""Posting scheduled videos (automation) to YouTube.

Each automation profile has publishing = {"auto_publish": bool}:
* auto_publish ON: when a scheduled video finishes AND passed quality checks (it only reaches READY if it did), the schedule approves
  it on the customer's behalf (audited as video.auto_accepted) and uploads it right away as PRIVATE with YouTube's scheduled publish
  time set to the slot's publish time, so YouTube has finished processing before it goes public.
* auto_publish OFF (default): the video waits for the customer's Approve click; approving it queues the same scheduled upload.
If the publish time has already passed (late finish, late approval), the video goes public as soon as it is uploaded.

Every upload goes through publishing.enqueue_publish, i.e. the full pre-upload checklist (channel connected, quota, subscription,
duplicates...). A check that fails is retried by the scheduler tick for a week (quota resets daily, a channel can be reconnected);
the customer is told once per slot and can always post or download the video by hand.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import Asset, AutomationProfile, AutomationSlot, GenerationJob, PublishAttempt, Video
from .platform import Platform, audit, notify
from .publishing import MIN_SCHEDULE_MINUTES, PRIVATE_LOCK_NOTE, _aware, enqueue_publish
from .tenancy import TenantContext

LEAD_MINUTES = MIN_SCHEDULE_MINUTES + 5     # closer than this to the publish time: upload public now instead of scheduling
RETRY_DAYS = 7


def video_metadata(platform: Platform, s: Session, v: Video) -> dict[str, Any]:
    """The factory's metadata.json for this video (title options, description with chapters and sources, tags); {} if none."""
    a = s.scalar(select(Asset).where(Asset.workspace_id == v.workspace_id, Asset.video_id == v.id, Asset.kind == "metadata",
                                     Asset.deleted_at.is_(None)).order_by(Asset.created_at.desc()).limit(1))
    if a is None:
        return {}
    fh = platform.storage.open(a.storage_key)
    try:
        data = json.loads(fh.read(1 << 20).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    finally:
        fh.close()
    return data if isinstance(data, dict) else {}


def upload_fields(platform: Platform, s: Session, v: Video) -> tuple[str, str, list[str]]:
    """(title, description, tags) exactly as the download package offers them."""
    meta = video_metadata(platform, s, v)
    titles = [str(t) for t in meta.get("titles") or [] if str(t).strip()]
    pick = (meta.get("selected") or {}).get("title", 0)
    title = (titles[pick] if isinstance(pick, int) and 0 <= pick < len(titles) else titles[0] if titles else v.title or "Untitled")[:100]
    description = str(meta.get("description_full") or meta.get("description") or "")[:5000]
    tags = [str(t)[:60] for t in meta.get("tags") or [] if str(t).strip()][:30]
    return title, description, tags


def auto_publish_on(p: AutomationProfile) -> bool:
    return bool((p.publishing or {}).get("auto_publish"))


def slot_for_video(s: Session, video_id: str) -> tuple[AutomationSlot, AutomationProfile] | None:
    row = s.execute(select(AutomationSlot, AutomationProfile).join(GenerationJob, GenerationJob.id == AutomationSlot.job_id)
                    .join(AutomationProfile, AutomationProfile.id == AutomationSlot.profile_id)
                    .where(GenerationJob.video_id == video_id, GenerationJob.kind == "generate")).first()
    return (row[0], row[1]) if row else None


def when_text(slot: AutomationSlot, p: AutomationProfile) -> str:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    tz_name = (p.schedule or {}).get("timezone") or "UTC"
    try:
        local = _aware(slot.publish_at).astimezone(ZoneInfo(tz_name))
    except ZoneInfoNotFoundError:
        local, tz_name = _aware(slot.publish_at), "UTC"
    return f"{local:%a %b} {local.day}, {local:%H:%M} {tz_name}"


def queue_post(s: Session, platform: Platform, v: Video, slot: AutomationSlot, p: AutomationProfile) -> tuple[bool, str]:
    """Queue the YouTube upload for an approved scheduled video. Returns (queued, message for the customer)."""
    if s.scalar(select(PublishAttempt.id).where(PublishAttempt.video_id == v.id).limit(1)):
        return False, "This video already has an upload."
    now = platform.now()
    publish_at = _aware(slot.publish_at)
    scheduled = publish_at is not None and publish_at >= now + timedelta(minutes=LEAD_MINUTES)
    ctx = TenantContext(user_id=v.accepted_by or p.id, workspace_id=v.workspace_id, role="owner", session_id="autopost",
                        email=BL._owner_email(s, v.workspace_id) or "")
    title, description, tags = upload_fields(platform, s, v)
    try:
        with s.begin_nested():
            enqueue_publish(s, platform, ctx, v.id, visibility="public", title=title, description=description, tags=tags,
                            publish_at=publish_at if scheduled else None, timezone_name=(p.schedule or {}).get("timezone"),
                            idempotency_key=f"autopost:{slot.id}")
    except HTTPException as exc:
        d = exc.detail
        reason = str(d.get("message") if isinstance(d, dict) else d)[:240]
        if notify(s, v.workspace_id, "automation_stopped", "A scheduled video was not posted yet",
                  f"“{v.title}” ({p.name}): {reason}. FaceFree keeps trying for {RETRY_DAYS} days; you can also post or download it from the video page.",
                  link=f"/app/videos/{v.id}", dedupe_key=f"autopostfail:{slot.id}"):
            from . import email as EM

            EM.send_automation_failure(s, platform, v.workspace_id, name=p.name, reason=f"“{v.title}” was not posted yet: {reason}",
                                       link=f"{platform.settings.public_base_url}/app/videos/{v.id}")
        return False, f"Not posted yet: {reason}"
    audit(s, "automation.autopost_queued", workspace_id=v.workspace_id, target_type="video", target_id=v.id,
          details={"slot": slot.slot_key, "scheduled": scheduled})
    if platform.settings.youtube_private_lock:
        return True, f"Uploading to YouTube now as Private. {PRIVATE_LOCK_NOTE}"
    if scheduled:
        return True, f"Uploading to YouTube now as Private. It goes public {when_text(slot, p)}."
    return True, "Uploading to YouTube now. It goes public as soon as YouTube finishes processing."


def on_ready(s: Session, platform: Platform, v: Video) -> str | None:
    """Called when a generation job finishes READY. Returns the 'video ready' notification text for scheduled videos, else None."""
    hit = slot_for_video(s, v.id)
    if hit is None:
        return None
    slot, p = hit
    if not auto_publish_on(p):
        return f"“{v.title}” is ready. Watch it and click Approve: it then posts to YouTube automatically ({when_text(slot, p)})."
    if v.accepted_at is None:
        v.accepted_at, v.accepted_by = platform.now(), None
        audit(s, "video.auto_accepted", workspace_id=v.workspace_id, target_type="video", target_id=v.id,
              details={"automation_profile": p.id, "reason": "schedule set to post automatically; quality checks passed"})
    _, msg = queue_post(s, platform, v, slot, p)
    return f"“{v.title}” is ready. {msg}"


def after_approval(s: Session, platform: Platform, v: Video) -> str | None:
    """The customer approved a video: if it came from a schedule, queue its upload. Returns a message, or None for non-scheduled videos."""
    hit = slot_for_video(s, v.id)
    if hit is None:
        return None
    return queue_post(s, platform, v, *hit)[1]


def retry_pending(platform: Platform) -> int:
    """Scheduler tick: approved scheduled videos with no upload yet (a check failed earlier) get another try. Returns uploads queued."""
    now = platform.now()
    queued = 0
    with platform.db.session() as s:
        ids = s.scalars(select(Video.id).join(GenerationJob, GenerationJob.video_id == Video.id)
                        .join(AutomationSlot, AutomationSlot.job_id == GenerationJob.id)
                        .where(Video.status == "ready", Video.accepted_at.is_not(None), Video.youtube_video_id.is_(None),
                               AutomationSlot.publish_at > now - timedelta(days=RETRY_DAYS),
                               ~select(PublishAttempt.id).where(PublishAttempt.video_id == Video.id).exists())).all()
    for vid in ids:
        with platform.db.session() as s:
            v = s.get(Video, vid)
            hit = slot_for_video(s, vid)
            if v is not None and hit is not None and queue_post(s, platform, v, *hit)[0]:
                queued += 1
    return queued
