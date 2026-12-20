"""SaaS publishing to YouTube (official Data API) with the same safety rules as the local publisher (publish_youtube.py):

* a video is approved first: by a person, or (autopost.py) by an automation schedule the customer set to post automatically;
* the AUTHENTICATED channel id is re-checked against the stored channel before EVERY upload (mismatch -> nothing is sent);
* a scheduled upload is PRIVATE until publishAt; made-for-kids and synthetic-media declarations are always explicit;
* once bytes may have been sent and no confirmation came back, the attempt is AMBIGUOUS and is NEVER retried automatically:
  the customer (or an admin) runs RECONCILE UPLOAD, which looks for the video on the channel, links a known video id, or records
  that YouTube has no such video (only then can a new attempt start).

States of a PublishAttempt:
  QUEUED -> VALIDATING -> UPLOADING -> PROCESSING -> PUBLISHED | SCHEDULED
  VALIDATING -> FAILED (nothing sent);  UPLOADING -> AMBIGUOUS (uncertain; reconcile);  QUEUED -> CANCELED
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import billing as BL
from . import quota as Q
from .models import Asset, Channel, GenerationJob, JobEvent, PublishAttempt, Video, Workspace
from .platform import Platform, audit, notify
from .tenancy import TenantContext, get_owned

OPEN_STATES = ("QUEUED", "VALIDATING", "UPLOADING", "PROCESSING")
BLOCKING_STATES = OPEN_STATES + ("SCHEDULED", "PUBLISHED", "AMBIGUOUS")
CATEGORIES = {"1": "Film & Animation", "2": "Autos & Vehicles", "10": "Music", "15": "Pets & Animals", "17": "Sports", "19": "Travel & Events",
              "20": "Gaming", "22": "People & Blogs", "23": "Comedy", "24": "Entertainment", "25": "News & Politics", "26": "Howto & Style",
              "27": "Education", "28": "Science & Technology", "29": "Nonprofits & Activism"}
MIN_SCHEDULE_MINUTES = 15
MAX_SCHEDULE_DAYS = 180
RECONCILE_WINDOW = (timedelta(minutes=15), timedelta(hours=48))


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class PublishRequest:
    visibility: str = "private"
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    category_id: str | None = None
    publish_at: datetime | None = None          # aware UTC
    timezone: str | None = None
    contains_synthetic_media: bool = True       # narration is AI-generated: disclosed by default
    notify_subscribers: bool = True


def parse_schedule(value: str | None, tz_name: str | None) -> datetime | None:
    """'2026-11-03T09:00' + 'America/Los_Angeles' -> aware UTC datetime. An explicit offset in the string wins over tz_name."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="Enter a valid date and time for scheduling.") from None
    if dt.tzinfo is None:
        try:
            dt = dt.replace(tzinfo=ZoneInfo(tz_name or "UTC"))
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(status_code=422, detail="Unknown timezone.") from None
    return dt.astimezone(timezone.utc)


def _clean_tags(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags or []:
        t = " ".join(str(t).replace("<", "").replace(">", "").replace(",", " ").split())[:60]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def _item(key: str, label: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "ok": bool(ok), "detail": detail}


PRIVATE_LOCK_NOTE = ("Until FaceFree finishes Google's YouTube review, every upload arrives as Private. "
                     "Make it public (or schedule it) in YouTube Studio.")


def checklist(s: Session, platform: Platform, ws: Workspace, video: Video, channel: Channel | None, req: PublishRequest,
              *, for_attempt: str | None = None) -> list[dict[str, Any]]:
    """Full pre-upload checklist. Every item must pass before an attempt is queued (and the worker re-checks the critical ones)."""
    now = platform.now()
    items = [_item("approved", "Video approved (by you, or by a schedule set to post automatically)", video.accepted_at is not None),
             _item("ready", "Video finished and stored", video.status in ("ready", "publishing") and bool(video.video_asset_id))]
    asset = s.get(Asset, video.video_asset_id) if video.video_asset_id else None
    items.append(_item("file", "Video file present in storage", asset is not None and asset.workspace_id == video.workspace_id and asset.deleted_at is None
                       and platform.storage.exists(asset.storage_key)))
    items.append(_item("channel", "Channel connected", channel is not None and channel.status == "connected",
                       "" if channel is not None else "Choose a connected channel for this video."))
    blocked = channel is not None and channel.youtube_channel_id in platform.settings.youtube_blocked_channel_ids
    not_allowlisted = (channel is not None and platform.settings.youtube_mode == "real_test"
                       and channel.youtube_channel_id not in platform.settings.youtube_real_test_channel_ids)
    items.append(_item("channel_allowed", "Channel allowed in this environment", not blocked and not not_allowlisted,
                       "This channel is blocked in this environment." if blocked else ("REAL TEST YOUTUBE only posts to allow-listed test channels." if not_allowlisted else "")))
    items.append(_item("publishing_enabled", "Posting enabled for this workspace",
                       platform.flag(s, "publishing") and ws.status == "active" and not ws.publishing_disabled,
                       ws.enforcement_reason or "" if ws.publishing_disabled else ""))
    acc = BL.access_state(platform, BL.subscription_for(s, ws.id))
    items.append(_item("subscription", "Subscription allows posting", acc["level"] != "read_only", acc["reason"] if acc["level"] == "read_only" else ""))
    dup = s.scalar(select(PublishAttempt.id).where(PublishAttempt.video_id == video.id, PublishAttempt.state.in_(BLOCKING_STATES),
                                                   PublishAttempt.id != (for_attempt or "")))
    items.append(_item("not_duplicate", "Not already posted or in progress", dup is None and not video.youtube_video_id and video.status != "publish_unknown",
                       "A previous upload has an uncertain result. Reconcile it first." if video.status == "publish_unknown" else ""))
    title_ok = 1 <= len(req.title.strip()) <= 100 and "<" not in req.title and ">" not in req.title
    items.append(_item("title", "Title is 1-100 characters without < or >", title_ok))
    items.append(_item("description", "Description is at most 5,000 bytes without < or >",
                       len(req.description.encode("utf-8")) <= 5000 and "<" not in req.description and ">" not in req.description))
    tags = _clean_tags(req.tags)
    items.append(_item("tags", "Tags total at most 500 characters", sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1) <= 500))
    cat = req.category_id or (channel.category_id if channel else "27")
    items.append(_item("category", "Valid YouTube category", cat in CATEGORIES, CATEGORIES.get(cat, "")))
    items.append(_item("visibility", "Visibility chosen", req.visibility in ("private", "unlisted", "public")))
    if platform.settings.youtube_private_lock:
        items.append(_item("private_lock", "Uploads arrive as Private for now", True, PRIVATE_LOCK_NOTE))
    if req.publish_at is not None:
        ok = now + timedelta(minutes=MIN_SCHEDULE_MINUTES) <= req.publish_at <= now + timedelta(days=MAX_SCHEDULE_DAYS)
        items.append(_item("schedule", f"Scheduled time is at least {MIN_SCHEDULE_MINUTES} minutes in the future (and within {MAX_SCHEDULE_DAYS} days)", ok,
                           "Scheduled videos stay Private until the scheduled time."))
    kids = kids_cartoon(s, video)
    items.append(_item("made_for_kids", "Audience (made for kids) declared", kids or (channel is not None and channel.made_for_kids in (True, False)),
                       "Made for kids: a cartoon for young children is always posted as made for kids" if kids
                       else "Made for kids" if channel is not None and channel.made_for_kids else "Not made for kids"))
    items.append(_item("synthetic_media", "Altered or synthetic content declared", req.contains_synthetic_media in (True, False),
                       "Declared: contains synthetic media" if req.contains_synthetic_media else "Declared: no synthetic media"))
    items.append(_item("quota", "Estimated YouTube API quota available today (upload calls and general units)",
                       Q.can_afford_upload(s, platform, thumbnail=bool(video.thumbnail_asset_id)), "Uploads resume after midnight Pacific Time."))
    return items


KIDS_AUDIENCES = ("preschool", "kids")


def kids_cartoon(s: Session, video: Video | None) -> bool:
    """A Cartoon Studio episode from a show for preschool or kids (2-11): YouTube and COPPA require it to be declared made for kids."""
    from .models import CartoonEpisode, CartoonShow

    if video is None:
        return False
    ep = s.scalar(select(CartoonEpisode).where(CartoonEpisode.video_id == video.id, CartoonEpisode.workspace_id == video.workspace_id).limit(1))
    show = s.get(CartoonShow, ep.show_id) if ep is not None else None
    return bool(show is not None and show.workspace_id == video.workspace_id and (show.bible or {}).get("audience") in KIDS_AUDIENCES)


def made_for_kids(s: Session, video: Video | None, channel: Channel | None) -> bool:
    """Kids cartoon episodes are always made for kids, whatever the channel's default; everything else follows the channel."""
    return True if kids_cartoon(s, video) else bool(channel is not None and channel.made_for_kids)


def _request_json(req: PublishRequest, channel: Channel, *, kids: bool = False) -> dict[str, Any]:
    return {"title": req.title.strip()[:100], "description": req.description[:5000], "tags": _clean_tags(req.tags),
            "categoryId": req.category_id or channel.category_id, "visibility": "private" if req.publish_at else req.visibility,
            "requestedVisibility": req.visibility, "publishAt": req.publish_at.strftime("%Y-%m-%dT%H:%M:%SZ") if req.publish_at else None,
            "timezone": req.timezone, "madeForKids": kids or bool(channel.made_for_kids), "containsSyntheticMedia": bool(req.contains_synthetic_media),
            "notifySubscribers": bool(req.notify_subscribers), "expectedChannelId": channel.youtube_channel_id}


def attempt_json(a: PublishAttempt) -> dict[str, Any]:
    r = a.request or {}
    return {"id": a.id, "videoId": a.video_id, "channelId": a.channel_id, "state": a.state, "youtubeVideoId": a.youtube_video_id,
            "visibility": a.visibility, "publishAt": a.publish_at, "title": r.get("title"), "diagnostic": a.diagnostic,
            "reconciliation": a.reconciliation, "createdAt": a.created_at, "startedAt": a.started_at, "finishedAt": a.finished_at,
            "canReconcile": a.state == "AMBIGUOUS", "canCancel": a.state == "QUEUED"}


# ---------------------------------------------------------------- API side

def enqueue_publish(s: Session, platform: Platform, ctx: TenantContext, video_id: str, *, visibility: str, title: str, description: str,
                    idempotency_key: str, tags: list[str] | None = None, category_id: str | None = None, publish_at: datetime | None = None,
                    timezone_name: str | None = None, contains_synthetic_media: bool = True, notify_subscribers: bool = True) -> GenerationJob:
    if not platform.flag(s, "publishing"):
        raise HTTPException(status_code=503, detail="Posting is temporarily unavailable.")
    existing = s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.idempotency_key == idempotency_key))
    if existing is not None:
        return existing   # the same click delivered twice never creates a second upload
    v = s.get(Video, video_id, with_for_update=True)   # row lock: two concurrent publish requests for one video serialize here
    if v is None or v.workspace_id != ctx.workspace_id:
        get_owned(s, Video, video_id, ctx)   # uniform 404
    if v.status == "published" or v.youtube_video_id:
        raise HTTPException(status_code=409, detail="This video was already posted.")
    if v.status == "publish_unknown":
        raise HTTPException(status_code=409, detail="A previous upload has an uncertain result. Check YouTube and confirm before trying again.")
    if v.status == "publishing":
        raise HTTPException(status_code=409, detail="This video is already being posted.")
    if v.status != "ready" or not v.accepted_at:
        raise HTTPException(status_code=409, detail="Approve the video before posting it.")
    from .scene_edit import open_edit_job

    if open_edit_job(s, v) is not None:
        raise HTTPException(status_code=409, detail="Your scene changes are still being made. Post the video once the edited version is ready.")
    if not v.channel_id:
        raise HTTPException(status_code=409, detail="Choose a connected channel for this video.")
    ch = get_owned(s, Channel, v.channel_id, ctx)
    if ch.status != "connected":
        raise HTTPException(status_code=409, detail="That channel needs to be reconnected.")
    if visibility not in ("private", "unlisted", "public"):
        raise HTTPException(status_code=422, detail="Choose Private, Unlisted or Public.")
    chosen = visibility
    if platform.settings.youtube_private_lock:      # YouTube would lock it Private anyway; a schedule could never go live
        visibility, publish_at = "private", None
    req = PublishRequest(visibility=visibility, title=title, description=description, tags=list(tags or []), category_id=category_id,
                         publish_at=publish_at, timezone=timezone_name, contains_synthetic_media=contains_synthetic_media, notify_subscribers=notify_subscribers)
    ws = s.get(Workspace, ctx.workspace_id)
    failed = [i for i in checklist(s, platform, ws, v, ch, req) if not i["ok"]]
    if failed:
        raise HTTPException(status_code=409, detail={"code": "CHECKLIST", "message": failed[0]["label"] + (f": {failed[0]['detail']}" if failed[0]["detail"] else ""),
                                                     "items": failed})
    meta = _request_json(req, ch, kids=kids_cartoon(s, v))
    if platform.settings.youtube_private_lock:
        meta["privateLock"], meta["customerVisibility"] = True, chosen
    att = PublishAttempt(workspace_id=ctx.workspace_id, channel_id=ch.id, video_id=v.id, state="QUEUED", visibility=meta["visibility"],
                         publish_at=publish_at, request=meta, created_at=platform.now())
    s.add(att)
    s.flush()
    job = GenerationJob(workspace_id=ctx.workspace_id, kind="publish", video_id=v.id, channel_id=ch.id, requested_by=ctx.user_id, idempotency_key=idempotency_key,
                        cost_estimate={"meta": {**meta, "publish_attempt_id": att.id}}, queued_at=platform.now(), updated_at=platform.now())
    s.add(job)
    s.flush()
    att.job_id = job.id
    v.status = "publishing"
    audit(s, "video.publish_requested", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id,
          details={"visibility": meta["visibility"], "scheduled": bool(publish_at), "attempt": att.id})
    return job


def attempt_for_job(s: Session, job: GenerationJob) -> PublishAttempt | None:
    aid = ((job.cost_estimate or {}).get("meta") or {}).get("publish_attempt_id")
    a = s.get(PublishAttempt, aid) if aid else s.scalar(select(PublishAttempt).where(PublishAttempt.job_id == job.id))
    return a if a is not None and a.workspace_id == job.workspace_id else None


def cancel_attempt(s: Session, platform: Platform, ctx: TenantContext, attempt_id: str) -> PublishAttempt:
    a = get_owned(s, PublishAttempt, attempt_id, ctx)
    if a.state != "QUEUED":
        raise HTTPException(status_code=409, detail="Only an upload that has not started can be canceled.")
    job = s.get(GenerationJob, a.job_id) if a.job_id else None
    if job is not None and job.state != "QUEUED":
        raise HTTPException(status_code=409, detail="This upload has already started.")
    from .jobs import _finish

    a.state, a.finished_at, a.diagnostic = "CANCELED", platform.now(), "Canceled before the upload started."
    if job is not None:
        _finish(s, platform, job, "CANCELED", "Canceled before the upload started.")
    v = s.get(Video, a.video_id)
    if v is not None and v.status == "publishing":
        v.status = "ready"
    audit(s, "publish.canceled", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="publish_attempt", target_id=a.id)
    return a


def mark_interrupted(s: Session, platform: Platform, job: GenerationJob) -> None:
    """Worker died while an upload was in flight (stale lease): the outcome is uncertain."""
    a = attempt_for_job(s, job)
    if a is not None and a.state in OPEN_STATES:
        a.state, a.finished_at = "AMBIGUOUS", platform.now()
        a.diagnostic = "The upload was interrupted and YouTube did not confirm it. Reconcile before posting again."


# ---------------------------------------------------------------- worker side

def _fail(s: Session, platform: Platform, job: GenerationJob, att: PublishAttempt | None, message: str, internal: str, *, job_state: str = "FAILED") -> None:
    from .jobs import _finish

    if att is not None:
        att.state, att.finished_at, att.diagnostic = "FAILED", platform.now(), message[:500]
    v = s.get(Video, job.video_id) if job.video_id else None
    if v is not None and v.status == "publishing":
        v.status = "ready"
    job.paid_stage_in_flight = None
    _finish(s, platform, job, job_state, message, internal)


def _wait_for_quota(s: Session, platform: Platform, job: GenerationJob, att: PublishAttempt, retry_at: Any, why: str) -> None:
    """Not enough YouTube quota for this upload right now: nothing was sent, so it goes back to the queue until capacity returns
    (the next midnight Pacific Time, or a few minutes when only in-flight uploads hold the rest). Never counted as a failure."""
    att.state, att.started_at, att.worker_attempt_id = "QUEUED", None, None
    att.diagnostic = f"Waiting for YouTube quota ({why}). Nothing was uploaded; it starts again automatically."[:500]
    job.state, job.lease_owner, job.lease_expires_at, job.paid_stage_in_flight = "QUEUED", None, None, None
    job.not_before, job.updated_at = retry_at, platform.now()
    job.public_message = "Waiting for YouTube's daily upload allowance. It will be posted automatically when it resets."
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Waiting for YouTube quota", attempt_id=job.attempt_id))
    notify(s, job.workspace_id, "needs_review", "Upload waiting for YouTube", "YouTube's daily upload allowance for FaceFree is used up. "
           "Your video will be posted automatically after it resets (midnight Pacific Time).", link=f"/app/videos/{job.video_id}",
           dedupe_key=f"quotawait:{att.id}:{Q.quota_day(platform.now())}")
    audit(s, "publish.quota_wait", workspace_id=job.workspace_id, target_type="publish_attempt", target_id=att.id, details={"why": why})


def execute_publish(platform: Platform, job_id: str, attempt_id: str, worker_id: str) -> None:
    holder: dict[str, str | None] = {"reservation": None}
    try:
        _execute_publish(platform, job_id, attempt_id, worker_id, holder)
    finally:   # whatever happened, the calls made are recorded and the held capacity is released
        Q.settle(platform, holder["reservation"])


def _execute_publish(platform: Platform, job_id: str, attempt_id: str, worker_id: str, holder: dict[str, str | None]) -> None:
    from .jobs import _finish
    from .storage import check_key
    from .youtube import UploadAmbiguous, UploadQuotaExceeded, UploadRejected, access_token_for

    with platform.db.session() as s:
        job = s.get(GenerationJob, job_id)
        v = s.get(Video, job.video_id)
        ch = s.get(Channel, job.channel_id)
        att = attempt_for_job(s, job)
        if v is None or ch is None or v.workspace_id != job.workspace_id or ch.workspace_id != job.workspace_id:
            _fail(s, platform, job, att, "This upload could not start.", "cross-tenant or missing rows")
            return
        if att is None:   # a Phase 16 publish job queued before this release: create its attempt record now
            meta = dict((job.cost_estimate or {}).get("meta") or {})
            att = PublishAttempt(workspace_id=job.workspace_id, channel_id=ch.id, video_id=v.id, job_id=job.id, state="QUEUED",
                                 visibility=meta.get("visibility") or "private", request={**meta, "madeForKids": bool(ch.made_for_kids),
                                                                                           "containsSyntheticMedia": True, "expectedChannelId": ch.youtube_channel_id})
            s.add(att)
            s.flush()
        att.state, att.started_at, att.worker_attempt_id = "VALIDATING", platform.now(), attempt_id
        meta = dict(att.request or {})
        meta["madeForKids"] = bool(meta.get("madeForKids")) or made_for_kids(s, v, ch)   # re-checked at upload time: never posts a kids cartoon as not for kids
        ws = s.get(Workspace, job.workspace_id)
        req = PublishRequest(visibility=meta.get("requestedVisibility") or meta.get("visibility") or "private", title=meta.get("title") or v.title,
                             description=meta.get("description") or "", tags=meta.get("tags") or [], category_id=meta.get("categoryId"),
                             publish_at=_aware(att.publish_at), contains_synthetic_media=bool(meta.get("containsSyntheticMedia", True)))
        # quota is not a failure condition here: the atomic reservation below is the gate, and a shortage waits instead of failing
        critical = {"file", "channel", "channel_allowed", "publishing_enabled", "schedule", "made_for_kids", "synthetic_media", "title"}
        failed = [i for i in checklist(s, platform, ws, v, ch, req, for_attempt=att.id) if not i["ok"] and i["key"] in critical]
        if failed:
            _fail(s, platform, job, att, f"Not posted: {failed[0]['label']}." + (f" {failed[0]['detail']}" if failed[0]["detail"] else ""),
                  f"pre-upload check failed: {failed[0]['key']}")
            return
        res = Q.reserve(s, platform, f"upload:{att.id}", Q.upload_plan(thumbnail=bool(v.thumbnail_asset_id)))
        if not res.ok:
            _wait_for_quota(s, platform, job, att, res.retry_at, f"{res.bucket} {res.why}")
            return
        holder["reservation"] = res.id
        try:
            token = access_token_for(s, platform, ch)
            identities = {c["id"] for c in platform.google.my_channels(access_token=token)}
        except HTTPException as exc:
            _fail(s, platform, job, att, f"Not posted: {exc.detail}", "token refresh failed", job_state="NEEDS_ATTENTION")
            return
        except Q.QuotaExhausted as exc:   # general quota used up (Google said so) before any upload byte: wait for the reset
            _wait_for_quota(s, platform, job, att, Q.next_reset(platform.now()) + timedelta(minutes=5), f"{exc.bucket} {exc.reason} reported by Google")
            return
        except Exception as exc:  # noqa: BLE001 - Google unreachable before any upload byte: definitive, safe to try again later
            _fail(s, platform, job, att, "Not posted: YouTube could not be reached. Nothing was uploaded; you can try again.", repr(exc))
            return
        if ch.youtube_channel_id not in identities or meta.get("expectedChannelId", ch.youtube_channel_id) != ch.youtube_channel_id:
            _fail(s, platform, job, att, "Not posted: the YouTube account behind this connection is not this channel. Reconnect the channel.",
                  "authenticated channel mismatch", job_state="NEEDS_ATTENTION")
            audit(s, "publish.channel_mismatch", workspace_id=job.workspace_id, target_type="channel", target_id=ch.id)
            return
        asset = s.get(Asset, v.video_asset_id)
        check_key(asset.storage_key, job.workspace_id)
        thumb = s.get(Asset, v.thumbnail_asset_id) if v.thumbnail_asset_id else None
        thumb_key = thumb.storage_key if thumb is not None and thumb.workspace_id == job.workspace_id and thumb.deleted_at is None else None
        thumb_type = thumb.content_type if thumb_key else None
        # committed BEFORE any byte is sent: a crash from here on is treated as an uncertain upload
        att.state = "UPLOADING"
        job.state, job.paid_stage_in_flight = "PUBLISHING", "UPLOAD"
        s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="PUBLISHING", message="Posting to YouTube", attempt_id=attempt_id, worker_id=worker_id))
        key, att_id, publish_at = asset.storage_key, att.id, req.publish_at
    upload_meta = {k: meta.get(k) for k in ("title", "description", "tags", "categoryId", "visibility", "publishAt", "madeForKids",
                                             "containsSyntheticMedia", "notifySubscribers")}
    try:
        with tempfile.TemporaryDirectory(prefix="ytf-up-") as td:
            local = Path(td) / "upload.mp4"
            with platform.storage.open(key) as src, open(local, "wb") as dst:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    dst.write(chunk)
            yt_id = platform.google.upload_video(access_token=token, path=str(local), metadata=upload_meta)
    except UploadQuotaExceeded as exc:   # Google refused the session for quota: nothing was sent; wait for the reset
        with platform.db.session() as s:
            job, att = s.get(GenerationJob, job_id), s.get(PublishAttempt, att_id)
            _wait_for_quota(s, platform, job, att, Q.next_reset(platform.now()) + timedelta(minutes=5), f"video_uploads {exc.reason} reported by Google")
        return
    except UploadRejected as exc:
        with platform.db.session() as s:
            job, att = s.get(GenerationJob, job_id), s.get(PublishAttempt, att_id)
            if "uploadLimitExceeded" in str(exc):   # the CHANNEL's own YouTube upload limit, not FaceFree's project quota
                _fail(s, platform, job, att, "YouTube says this channel has reached its own upload limit for now. Nothing was posted; "
                      "try again later.", str(exc))
                return
            _fail(s, platform, job, att, "YouTube refused the upload before anything was sent. Nothing was posted; you can try again.", str(exc))
            notify(s, job.workspace_id, "needs_review", "Upload failed", "YouTube refused the upload. Nothing was posted.", link=f"/app/videos/{job.video_id}",
                   dedupe_key=f"upfail:{att_id}")
        return
    except Exception as exc:  # noqa: BLE001 - UploadAmbiguous or anything unexpected after bytes may have been sent: NEVER retried automatically
        with platform.db.session() as s:
            job, att = s.get(GenerationJob, job_id), s.get(PublishAttempt, att_id)
            v = s.get(Video, job.video_id)
            v.status = "publish_unknown"
            att.state, att.finished_at = "AMBIGUOUS", platform.now()
            att.diagnostic = "YouTube did not confirm the upload. Reconcile it before posting again; it will not be retried automatically."
            job.paid_stage_in_flight = None
            _finish(s, platform, job, "NEEDS_ATTENTION", "The upload did not confirm. Reconcile it before trying again; it will not be retried automatically.",
                    f"{'ambiguous' if isinstance(exc, UploadAmbiguous) else 'unexpected'}: {exc!r}")
            _attention(s, platform, job.workspace_id, "Upload needs reconciliation", f"“{v.title}”: YouTube did not confirm the upload.",
                       f"/app/videos/{v.id}", f"ambiguous:{att_id}")
        return
    with platform.db.session() as s:   # the YouTube id is stored immediately, before any follow-up call can fail
        job, att = s.get(GenerationJob, job_id), s.get(PublishAttempt, att_id)
        v = s.get(Video, job.video_id)
        att.state, att.youtube_video_id = "PROCESSING", yt_id
        v.youtube_video_id, v.status, v.published_at = yt_id, "published", platform.now()
        job.paid_stage_in_flight = None
    notes = []
    if thumb_key:
        try:
            with tempfile.TemporaryDirectory(prefix="ytf-th-") as td:
                tp = Path(td) / ("thumb.png" if thumb_type == "image/png" else "thumb.jpg")
                with platform.storage.open(thumb_key) as src:
                    tp.write_bytes(src.read())
                platform.google.set_thumbnail(access_token=token, video_id=yt_id, path=str(tp), content_type=thumb_type)
        except Q.QuotaExhausted:
            notes.append("Custom thumbnail not set: YouTube's daily API quota is used up. Set it in YouTube Studio or try again tomorrow.")
        except Exception as exc:  # noqa: BLE001 - the video is posted; a missing custom thumbnail is reported, not fatal
            notes.append(f"Custom thumbnail not set ({str(exc)[:80]}).")
    status = None
    try:
        status = platform.google.video_status(access_token=token, video_id=yt_id)
    except Exception:  # noqa: BLE001
        pass
    with platform.db.session() as s:
        job, att = s.get(GenerationJob, job_id), s.get(PublishAttempt, att_id)
        v = s.get(Video, job.video_id)
        _finalize(s, platform, att, v, status, notes)
        _finish(s, platform, job, "READY", "Scheduled on YouTube." if att.state == "SCHEDULED" else "Posted to YouTube.")
        if att.state == "SCHEDULED":
            notify(s, job.workspace_id, "scheduled_publish", "Scheduled on YouTube", f"“{v.title}” goes live at {att.request.get('publishAt')} (UTC).",
                   link=f"/app/videos/{v.id}", dedupe_key=f"scheduled:{att.id}")
        else:
            notify(s, job.workspace_id, "upload_complete", "Upload complete", f"“{v.title}” was posted.", link=f"/app/videos/{v.id}", dedupe_key=f"uploaded:{v.id}")
        audit(s, "video.published", workspace_id=job.workspace_id, target_type="video", target_id=v.id,
              details={"youtube_video_id": yt_id, "state": att.state, "attempt": att.id})


def _finalize(s: Session, platform: Platform, att: PublishAttempt, v: Video, status: dict[str, Any] | None, notes: list[str]) -> None:
    expected_privacy = "private" if att.publish_at else (att.request or {}).get("visibility")
    if status is None:
        notes.append("YouTube has not listed the video yet (still processing); refresh its status later.")
        att.state = "PROCESSING"
    else:
        if status.get("channelId") and status["channelId"] != (att.request or {}).get("expectedChannelId"):
            notes.append("Warning: YouTube reports a different channel for this video.")
        if expected_privacy and status.get("privacyStatus") and status["privacyStatus"] != expected_privacy:
            notes.append(f"Warning: YouTube reports visibility {status['privacyStatus']} (requested {expected_privacy}).")
        att.state = "SCHEDULED" if att.publish_at else "PUBLISHED"
    if att.state != "PROCESSING":
        att.finished_at = platform.now()
    att.diagnostic = " ".join(notes)[:500] or None
    v.status = "published"


def _attention(s: Session, platform: Platform, workspace_id: str, title: str, body: str, link: str, key: str) -> None:
    from . import email as EM

    if notify(s, workspace_id, "needs_review", title, body, link=link, dedupe_key=key):
        EM.send_needs_attention(s, platform, workspace_id, title=title, reason=body, link=f"{platform.settings.public_base_url}{link}")


# ---------------------------------------------------------------- reconciliation (human-triggered)

YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def reconcile(s: Session, platform: Platform, ctx: TenantContext, attempt_id: str, *, action: str, youtube_video_id: str | None = None) -> dict[str, Any]:
    from .youtube import access_token_for

    ctx.require_role("admin")
    a = get_owned(s, PublishAttempt, attempt_id, ctx)
    v = get_owned(s, Video, a.video_id, ctx)
    ch = get_owned(s, Channel, a.channel_id, ctx)
    if action in ("refresh", "link", "check") and not Q.general_available(s, platform, 4):
        raise HTTPException(status_code=429, detail="YouTube's daily API quota for FaceFree is used up. Try again after midnight Pacific Time; "
                                                    "nothing is posted again in the meantime.")
    if action == "refresh":
        if a.state != "PROCESSING" or not a.youtube_video_id:
            raise HTTPException(status_code=409, detail="Only an upload that is still processing can be refreshed.")
        token = access_token_for(s, platform, ch)
        _finalize(s, platform, a, v, platform.google.video_status(access_token=token, video_id=a.youtube_video_id), [])
        return {"result": "refreshed", "attempt": attempt_json(a)}
    if a.state != "AMBIGUOUS":
        raise HTTPException(status_code=409, detail="Only an upload with an uncertain result can be reconciled.")
    if action == "not_uploaded":
        a.state, a.reconciled_by = "FAILED", ctx.user_id
        a.reconciliation = "Confirmed by the customer: the video is not on YouTube. A new upload may be started."
        if v.status == "publish_unknown":
            v.status = "ready"
        audit(s, "publish.reconciled", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="publish_attempt", target_id=a.id, details={"result": "not_uploaded"})
        return {"result": "not_uploaded", "attempt": attempt_json(a)}
    token = access_token_for(s, platform, ch)
    if ch.youtube_channel_id not in {c["id"] for c in platform.google.my_channels(access_token=token)}:
        raise HTTPException(status_code=409, detail="The stored authorization no longer matches this channel. Reconnect it first.")
    if action == "link":
        if not youtube_video_id or not YT_ID_RE.fullmatch(youtube_video_id):
            raise HTTPException(status_code=422, detail="Enter the YouTube video id.")
        st = platform.google.video_status(access_token=token, video_id=youtube_video_id)
        if st is None or st.get("channelId") != ch.youtube_channel_id:
            raise HTTPException(status_code=409, detail="That video is not on this channel.")
        _link(s, platform, ctx, a, v, youtube_video_id, st, "linked by the customer to a video verified on the channel")
        return {"result": "linked", "attempt": attempt_json(a)}
    if action != "check":
        raise HTTPException(status_code=422, detail="Unknown reconcile action.")
    started = _aware(a.started_at) or _aware(a.created_at)
    lo, hi = started - RECONCILE_WINDOW[0], started + RECONCILE_WINDOW[1]
    want = " ".join(str((a.request or {}).get("title") or v.title).split()).casefold()
    matches = []
    for up in platform.google.recent_uploads(access_token=token, max_results=50):
        if up.get("channelId") and up["channelId"] != ch.youtube_channel_id:
            continue
        try:
            when = datetime.fromisoformat(str(up.get("publishedAt")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if " ".join(str(up.get("title") or "").split()).casefold() == want and lo <= when <= hi:
            matches.append(up)
    taken = set(s.scalars(select(Video.youtube_video_id).where(Video.youtube_video_id.is_not(None))))
    matches = [m for m in matches if m.get("videoId") and m["videoId"] not in taken]
    if len(matches) == 1:
        st = platform.google.video_status(access_token=token, video_id=matches[0]["videoId"]) or {}
        _link(s, platform, ctx, a, v, matches[0]["videoId"], st, "found on the channel by title and upload time")
        return {"result": "linked", "attempt": attempt_json(a)}
    audit(s, "publish.reconcile_checked", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="publish_attempt", target_id=a.id,
          details={"matches": len(matches)})
    if not matches:
        return {"result": "not_found", "attempt": attempt_json(a),
                "message": "No matching upload was found on the channel. If YouTube Studio also shows nothing, choose “It was not uploaded”."}
    return {"result": "multiple", "attempt": attempt_json(a), "candidates": [{"youtubeVideoId": m["videoId"], "title": m.get("title"), "publishedAt": m.get("publishedAt")} for m in matches],
            "message": "More than one matching upload was found. Pick the right one."}


def _link(s: Session, platform: Platform, ctx: TenantContext, a: PublishAttempt, v: Video, yt_id: str, status: dict[str, Any], how: str) -> None:
    a.youtube_video_id, a.reconciled_by, a.reconciliation = yt_id, ctx.user_id, how
    a.state, a.finished_at = ("SCHEDULED" if a.publish_at else "PUBLISHED"), platform.now()
    v.youtube_video_id, v.status, v.published_at = yt_id, "published", v.published_at or platform.now()
    audit(s, "publish.reconciled", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="publish_attempt", target_id=a.id,
          details={"result": "linked", "youtube_video_id": yt_id, "privacy": status.get("privacyStatus")})
