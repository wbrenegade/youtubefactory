"""Custom video thumbnails (Phase 23.1).

The customer either uploads an image or grabs a frame from the video player (the browser draws the paused frame onto a canvas
and uploads it through /api/uploads like any other image). Both arrive here as an `upload` asset, already sniffed as PNG, JPEG
or WebP. They are re-encoded as a 1280x720 JPEG under YouTube's 2 MB thumbnail limit, so the same file works for the
download package and for thumbnails.set. The thumbnail the factory rendered is never deleted: "Reset" brings it back.
"""
from __future__ import annotations

import io

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Asset, Video
from .platform import Platform, audit
from .storage import store_bytes
from .tenancy import TenantContext, get_owned

SIZE = (1280, 720)                      # YouTube's recommended thumbnail size (16:9)
YOUTUBE_MAX_BYTES = 2 * 1024 * 1024     # thumbnails.set refuses anything larger
MAX_PIXELS = 50_000_000                 # refuse absurd dimensions before decoding (decompression bombs)
CUSTOM = "custom-thumbnail"             # Asset.original_name marker: a customer's thumbnail, not the rendered original


def youtube_ready(data: bytes) -> bytes:
    """Any readable image -> a 1280x720 JPEG of at most 2 MB, cropped to 16:9 from the centre. ValueError if unusable."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as src:
            if src.width * src.height > MAX_PIXELS:
                raise ValueError("That image is too large. Use one under 50 megapixels.")
            if src.width < 320 or src.height < 180:
                raise ValueError("That image is too small. Use one at least 640 pixels wide.")
            im = ImageOps.exif_transpose(src)
            if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                im = Image.new("RGB", rgba.size, (0, 0, 0))
                im.paste(rgba, mask=rgba.getchannel("A"))
            else:
                im = im.convert("RGB")
            im = ImageOps.fit(im, SIZE, method=Image.Resampling.LANCZOS)
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - OSError, DecompressionBombError, truncated files: all "not a usable image"
        raise ValueError("That file could not be read as an image.") from exc
    for quality in (90, 82, 72, 60, 50):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
        if buf.tell() <= YOUTUBE_MAX_BYTES:
            return buf.getvalue()
    raise ValueError("That image could not be made small enough for YouTube (2 MB).")


def _editable(v: Video) -> None:
    if v.status == "published":
        raise HTTPException(status_code=409, detail="This video is already on YouTube. Change its thumbnail in YouTube Studio.")
    if v.status in ("publishing", "publish_unknown"):
        raise HTTPException(status_code=409, detail="This video is being posted. Wait until the upload finishes.")
    if v.status != "ready" or not v.video_asset_id:
        raise HTTPException(status_code=409, detail="The thumbnail can be changed once the video is finished.")


def is_custom(s: Session, v: Video) -> bool:
    a = s.get(Asset, v.thumbnail_asset_id) if v.thumbnail_asset_id else None
    return a is not None and a.original_name == CUSTOM


def _retire_custom(s: Session, platform: Platform, v: Video) -> None:
    """A replaced customer thumbnail is soft-deleted (storage cleanup removes it); the rendered original is always kept."""
    old = s.get(Asset, v.thumbnail_asset_id) if v.thumbnail_asset_id else None
    if old is not None and old.original_name == CUSTOM and old.deleted_at is None:
        old.deleted_at = platform.now()


def set_custom(s: Session, platform: Platform, ctx: TenantContext, video_id: str, upload_id: str) -> Video:
    v = get_owned(s, Video, video_id, ctx)
    _editable(v)
    up = s.get(Asset, upload_id)
    if up is None or up.workspace_id != ctx.workspace_id or up.kind != "upload" or up.deleted_at is not None \
            or not up.content_type.startswith("image/"):
        raise HTTPException(status_code=404, detail="That image was not found. Upload it again.")
    with platform.storage.open(up.storage_key) as fh:
        data = fh.read()
    try:
        jpg = youtube_ready(data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    a = store_bytes(s, platform.storage, workspace_id=ctx.workspace_id, kind="thumbnail", data=jpg, content_type="image/jpeg", ext=".jpg",
                    video_id=v.id, original_name=CUSTOM)
    _retire_custom(s, platform, v)
    v.thumbnail_asset_id = a.id
    up.deleted_at = platform.now()     # the raw upload was only a carrier
    audit(s, "video.thumbnail_set", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id)
    return v


def reset(s: Session, platform: Platform, ctx: TenantContext, video_id: str) -> Video:
    v = get_owned(s, Video, video_id, ctx)
    _editable(v)
    original = s.scalar(select(Asset).where(Asset.workspace_id == ctx.workspace_id, Asset.video_id == v.id, Asset.kind == "thumbnail",
                                            Asset.deleted_at.is_(None), (Asset.original_name.is_(None)) | (Asset.original_name != CUSTOM))
                        .order_by(Asset.created_at))
    if original is None:
        raise HTTPException(status_code=409, detail="This video has no original thumbnail to go back to.")
    if original.id != v.thumbnail_asset_id:
        _retire_custom(s, platform, v)
        v.thumbnail_asset_id = original.id
        audit(s, "video.thumbnail_reset", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id)
    return v
