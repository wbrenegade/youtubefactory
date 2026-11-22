"""The customer's video library: archive, folders and delete.

Archive and folders are only for organizing: they never change how a video is made, approved or posted.
Delete removes the video and its files from FaceFree for good. A video still waiting in the queue is canceled first
(its credit comes back); one that is being made or uploaded right now must be canceled or finish first.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import billing as BL
from .jobs import cancel_job, drop_job
from .models import Asset, CartoonEpisode, GenerationJob, PublishAttempt, Topic, Video
from .platform import Platform, audit
from .tenancy import TenantContext, get_owned

log = logging.getLogger(__name__)

FOLDER_MAX = 60
BUSY_VIDEO = ("publishing", "publish_unknown")
OPEN_PUBLISH = ("QUEUED", "VALIDATING", "UPLOADING", "PROCESSING", "AMBIGUOUS")


def clean_folder(name: str | None) -> str | None:
    """Folder names are free text the customer types: trimmed, inner whitespace collapsed, blank means no folder."""
    if name is None:
        return None
    name = " ".join(str(name).split())[:FOLDER_MAX]
    return name or None


def update_video(s: Session, platform: Platform, ctx: TenantContext, video_id: str, *, archived: bool | None = None,
                 folder: str | None = None, set_folder: bool = False) -> Video:
    v = get_owned(s, Video, video_id, ctx)
    if archived is not None:
        v.archived_at = (v.archived_at or platform.now()) if archived else None
    if set_folder:
        v.folder = clean_folder(folder)
    audit(s, "video.organized", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id,
          details={"archived": v.archived_at is not None, "folder": v.folder})
    return v


def folders(s: Session, ctx: TenantContext) -> list[str]:
    rows = s.scalars(select(Video.folder).where(Video.workspace_id == ctx.workspace_id, Video.folder.is_not(None)).distinct())
    return sorted({f for f in rows if f}, key=str.casefold)


BULK_MAX = 100
BULK_ACTIONS = ("archive", "unarchive", "delete")


def bulk(s: Session, platform: Platform, ctx: TenantContext, ids: list[str], action: str) -> dict[str, Any]:
    """Apply one action to many videos. Each video stands alone: one that can't be deleted right now (being made, uploading)
    is reported and skipped, the rest go ahead."""
    if action not in BULK_ACTIONS:
        raise HTTPException(status_code=422, detail="Unknown action.")
    ids = list(dict.fromkeys(i for i in ids if isinstance(i, str) and i))[:BULK_MAX]
    done: list[str] = []
    failed: list[dict[str, str]] = []
    for vid in ids:
        try:
            with s.begin_nested():
                if action == "delete":
                    delete_video(s, platform, ctx, vid)
                else:
                    update_video(s, platform, ctx, vid, archived=action == "archive")
            done.append(vid)
        except HTTPException as e:
            failed.append({"id": vid, "message": e.detail if isinstance(e.detail, str) else "Not possible right now."})
    return {"action": action, "done": done, "failed": failed}


def delete_video(s: Session, platform: Platform, ctx: TenantContext, video_id: str) -> dict[str, Any]:
    v = get_owned(s, Video, video_id, ctx)
    if v.status in BUSY_VIDEO:
        raise HTTPException(status_code=409, detail="This video is being uploaded to YouTube. Wait until the upload finishes, then delete it.")
    if s.scalar(select(PublishAttempt.id).where(PublishAttempt.workspace_id == ctx.workspace_id, PublishAttempt.video_id == v.id,
                                                PublishAttempt.state.in_(OPEN_PUBLISH)).limit(1)) is not None:
        raise HTTPException(status_code=409, detail="This video has an upload waiting or still being checked. Cancel or resolve it first.")
    jobs = list(s.scalars(select(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.video_id == v.id)))
    for j in jobs:
        if j.state in BL.ACTIVE_JOB_STATES:
            raise HTTPException(status_code=409, detail="This video is being made right now. Cancel it first; you can delete it once it has stopped.")
    canceled = False
    for j in jobs:
        if j.state == "QUEUED":
            cancel_job(s, platform, ctx, j.id)            # never started: its credit comes back
            canceled = True
        elif j.state in ("FAILED", "NEEDS_ATTENTION") and j.kind in ("generate", "cartoon"):
            drop_job(s, platform, ctx, j.id)              # stopped: same as Drop it, credit comes back
            canceled = True
    if canceled and v.topic_id:
        t = s.get(Topic, v.topic_id)
        if t is not None and t.workspace_id == ctx.workspace_id and t.status == "in_production":
            t.status = "ready"                            # the topic was never made, so it can be used again
    assets = list(s.scalars(select(Asset).where(Asset.workspace_id == ctx.workspace_id, Asset.deleted_at.is_(None),
                                                (Asset.video_id == v.id) | Asset.id.in_([a for a in (v.video_asset_id, v.thumbnail_asset_id) if a])))
                  )
    for a in assets:
        a.deleted_at = platform.now()
        try:
            platform.storage.delete(a.storage_key)
        except Exception:  # noqa: BLE001 - the row is marked deleted either way; an orphaned object is swept with the workspace
            log.warning("could not delete stored object for asset %s", a.id)
    for ep in s.scalars(select(CartoonEpisode).where(CartoonEpisode.workspace_id == ctx.workspace_id, CartoonEpisode.video_id == v.id)):
        ep.video_id = None
    for pa in s.scalars(select(PublishAttempt).where(PublishAttempt.workspace_id == ctx.workspace_id, PublishAttempt.video_id == v.id)):
        s.delete(pa)
    audit(s, "video.deleted", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id,
          details={"status": v.status, "files": len(assets), "canceled": canceled})
    s.delete(v)
    s.flush()
    return {"deleted": True, "canceled": canceled, "files": len(assets)}
