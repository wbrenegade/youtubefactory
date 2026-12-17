"""Customer footage (2026-11-28, Creator/Pro): the customer's own recording for a commentary video (e.g. gameplay), or (2026-12-17)
their own clips placed into a normal video, e.g. one per entry of a countdown (scripts/youtube_factory/user_clips.py).

Uploads are chunked: the browser sends PART_SIZE pieces (each well under the edge proxy's 26 MB request limit) that go straight to
object storage as a multipart upload, so a 2 GB file never sits in the web container's memory or its small /tmp. Each piece is
checked as it arrives (size, order; the first piece must carry an MP4/MOV or WebM/MKV signature). The worker downloads the finished
file, probes it with ffprobe and cuts highlights from it (scripts/youtube_factory/footage.py).

FaceFree never fetches footage from YouTube, Twitch or any other site: the customer uploads a recording they made or have the rights to,
and confirms that when uploading (the time is stored with the file).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import Asset, FootageClip, Topic
from .platform import Platform, audit
from .security import safe_display_name
from .storage import make_key
from .tenancy import TenantContext, get_owned

MAX_BYTES = 2_000_000_000          # assets.size_bytes is a 32-bit integer
MAX_SECONDS = 30 * 60
MAX_PER_TOPIC = 10                 # 2026-12-17: up from 3, so a "Top 10" can have a clip per entry
MAX_LABEL = 120
PART_SIZE = 16 * 1024 * 1024       # S3 parts must be >= 5 MiB (except the last); the edge proxy allows 26 MB per request
CONSENT_TEXT = ("I recorded this footage myself, or I have the rights to use it in my videos. I won't upload footage copied from "
                "other creators, streams, films or TV.")
TYPES = {"mp4": ("video/mp4", ".mp4"), "mov": ("video/quicktime", ".mov"), "webm": ("video/webm", ".webm"), "mkv": ("video/x-matroska", ".mkv")}


def sniff_video(head: bytes, name: str = "") -> tuple[str, str]:
    """(content type, extension) from the file's own first bytes; the name only tells WebM from MKV (same container)."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        return TYPES["mov"] if brand == b"qt  " else TYPES["mp4"]
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return TYPES["mkv"] if str(name).lower().endswith(".mkv") else TYPES["webm"]
    raise HTTPException(status_code=415, detail="Upload an MP4, MOV, WebM or MKV video file.")


def public_footage(f: FootageClip) -> dict[str, Any]:
    return {"id": f.id, "topicId": f.topic_id, "name": f.name, "label": f.label, "seconds": f.seconds, "sizeBytes": f.size_bytes, "status": f.status,
            "width": f.width, "height": f.height, "createdAt": f.created_at}


def footage_for_topic(s: Session, workspace_id: str, topic_id: str | None, *, ready_only: bool = True) -> list[FootageClip]:
    if not topic_id:
        return []
    q = select(FootageClip).where(FootageClip.workspace_id == workspace_id, FootageClip.topic_id == topic_id, FootageClip.deleted_at.is_(None))
    if ready_only:
        q = q.where(FootageClip.status == "ready")
    return list(s.scalars(q.order_by(FootageClip.created_at)))


def start_upload(s: Session, platform: Platform, ctx: TenantContext, *, topic_id: str, name: str, size_bytes: int, consent: bool,
                 label: str | None = None) -> FootageClip:
    BL.can_upload_footage(s, platform, ctx.workspace_id).raise_if_denied()
    if not consent:
        raise HTTPException(status_code=422, detail="Confirm that you recorded this footage or have the rights to use it.")
    topic = get_owned(s, Topic, topic_id, ctx)
    if topic.status != "ready":
        raise HTTPException(status_code=409, detail="This topic is already being made. Add footage before you start the video.")
    if not 0 < int(size_bytes) <= MAX_BYTES:
        raise HTTPException(status_code=413, detail="Each video can be up to 2 GB. Trim it or export it at a lower quality.")
    if len(footage_for_topic(s, ctx.workspace_id, topic.id, ready_only=False)) >= MAX_PER_TOPIC:
        raise HTTPException(status_code=409, detail=f"A topic can have up to {MAX_PER_TOPIC} clips. Remove one to add another.")
    display = safe_display_name(name)
    ext = Path(display).suffix.lower().lstrip(".")
    ctype, dot = TYPES.get(ext, TYPES["mp4"])
    key = make_key(ctx.workspace_id, "footage", dot)
    upload_id = platform.storage.begin_multipart(key, ctype)
    label = " ".join(str(label or "").split())[:MAX_LABEL] or None
    f = FootageClip(workspace_id=ctx.workspace_id, topic_id=topic.id, name=display, label=label, seconds=0.0, status="uploading", storage_key=key,
                    content_type=ctype, size_bytes=int(size_bytes), upload_id=upload_id, parts=[], consent_at=platform.now(),
                    created_by=ctx.user_id, created_at=platform.now())
    s.add(f)
    s.flush()
    audit(s, "footage.start", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="footage", target_id=f.id)
    return f


def part_count(size_bytes: int) -> int:
    return max(1, math.ceil(int(size_bytes) / PART_SIZE))


def put_part(s: Session, platform: Platform, ctx: TenantContext, footage_id: str, n: int, data: bytes) -> FootageClip:
    f = get_owned(s, FootageClip, footage_id, ctx)
    if f.deleted_at is not None or f.status != "uploading" or not f.upload_id:
        raise HTTPException(status_code=409, detail="This upload is finished or was cancelled. Start it again.")
    total = part_count(f.size_bytes)
    if not 1 <= int(n) <= total:
        raise HTTPException(status_code=422, detail="Unexpected upload piece.")
    expected = PART_SIZE if int(n) < total else f.size_bytes - PART_SIZE * (total - 1)
    if len(data) != expected:
        raise HTTPException(status_code=422, detail="An upload piece arrived incomplete. Try the upload again.")
    if int(n) == 1:
        ctype, ext = sniff_video(data[:64], f.name)
        if not f.storage_key.endswith(ext):   # the real type decides the stored extension (e.g. a .mp4 name on a WebM file)
            platform.storage.abort_multipart(f.storage_key, f.upload_id)
            f.storage_key = make_key(ctx.workspace_id, "footage", ext)
            f.upload_id = platform.storage.begin_multipart(f.storage_key, ctype)
            f.parts = []
        f.content_type = ctype
    etag = platform.storage.put_part(f.storage_key, f.upload_id, int(n), data)
    parts = [p for p in (f.parts or []) if int(p["n"]) != int(n)] + [{"n": int(n), "etag": etag, "size": len(data)}]
    f.parts = sorted(parts, key=lambda p: p["n"])
    return f


def complete_upload(s: Session, platform: Platform, ctx: TenantContext, footage_id: str, *, seconds: float, width: int | None = None,
                    height: int | None = None) -> FootageClip:
    """`seconds`/size come from the browser for display; the worker probes the real file before using it (and cuts at MAX_SECONDS)."""
    f = get_owned(s, FootageClip, footage_id, ctx)
    if f.status == "ready":
        return f
    if f.deleted_at is not None or not f.upload_id:
        raise HTTPException(status_code=409, detail="This upload was cancelled. Start it again.")
    have = {int(p["n"]) for p in (f.parts or [])}
    if have != set(range(1, part_count(f.size_bytes) + 1)):
        raise HTTPException(status_code=409, detail="Some of the file hasn't arrived yet. Keep the page open until the upload finishes.")
    if seconds and float(seconds) > MAX_SECONDS + 5:
        raise HTTPException(status_code=422, detail="Each video can be up to 30 minutes long. Trim it and upload it again.")
    platform.storage.complete_multipart(f.storage_key, f.upload_id, list(f.parts or []))
    a = Asset(workspace_id=ctx.workspace_id, kind="footage", storage_key=f.storage_key, content_type=f.content_type, size_bytes=f.size_bytes,
              original_name=f.name, created_at=platform.now())
    s.add(a)
    s.flush()
    f.asset_id, f.status, f.upload_id = a.id, "ready", None
    f.seconds = round(max(0.0, min(float(seconds or 0.0), float(MAX_SECONDS))), 1)
    f.width, f.height = (int(width) if width else None), (int(height) if height else None)
    audit(s, "footage.upload", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="footage", target_id=f.id)
    return f


def delete_footage(s: Session, platform: Platform, ctx: TenantContext, footage_id: str) -> None:
    f = get_owned(s, FootageClip, footage_id, ctx)
    if f.deleted_at is not None:
        return
    f.deleted_at = platform.now()
    if f.upload_id:
        platform.storage.abort_multipart(f.storage_key, f.upload_id)
        f.upload_id = None
    a = s.get(Asset, f.asset_id) if f.asset_id else None
    if a is not None and a.workspace_id == f.workspace_id and a.deleted_at is None:
        try:
            platform.storage.delete(a.storage_key)
        except Exception:  # noqa: BLE001 - the row is gone either way; the storage sweep removes stragglers
            pass
        a.deleted_at = platform.now()
    audit(s, "footage.delete", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="footage", target_id=f.id)


def fetch_for_job(s: Session, platform: Platform, workspace_id: str, footage_ids: list[str], dest_dir: Path) -> list[Path]:
    """The topic's footage as local files for the worker (same tenant only), in upload order."""
    return [path for _, path in fetch_clips_for_job(s, platform, workspace_id, footage_ids, dest_dir)]


def fetch_clips_for_job(s: Session, platform: Platform, workspace_id: str, footage_ids: list[str], dest_dir: Path) -> list[tuple[FootageClip, Path]]:
    """(row, local file) for each of the topic's ready clips (same tenant only), in upload order."""
    out: list[tuple[FootageClip, Path]] = []
    for fid in footage_ids:
        f = s.get(FootageClip, fid)
        if f is None or f.workspace_id != workspace_id or f.deleted_at is not None or f.status != "ready" or not f.asset_id:
            continue
        a = s.get(Asset, f.asset_id)
        if a is None or a.workspace_id != workspace_id or a.deleted_at is not None:
            continue
        dest = Path(dest_dir) / f"{f.id}{Path(a.storage_key).suffix}"
        if not dest.is_file() or dest.stat().st_size != a.size_bytes:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".part")
            with platform.storage.open(a.storage_key) as fh, tmp.open("wb") as out_fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    out_fh.write(chunk)
            tmp.replace(dest)
        out.append((f, dest))
    return out
