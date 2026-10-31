"""Recurring AI characters (Pro plan): the customer describes a host or mascot once, FaceFree draws one reference image of it, and every
AI scene in a video that uses the character is generated FROM that reference (image edits endpoint), so it looks the same everywhere.

Drawing runs in the worker as a job of kind "character" (the web container has no outbound network). It costs one AI image, recorded as
platform cost (ai_image) so the per-customer and platform spend caps include it; it never uses a video credit and is never redrawn
automatically (a lost worker may already have been billed).
"""

from __future__ import annotations

import json
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import Asset, Character, GenerationJob, JobEvent, Topic
from .platform import Platform, audit
from .security import redact
from .storage import signed_url, store_file
from .tenancy import TenantContext, get_owned, list_owned

MAX_CHARACTERS = 5
STYLES = {
    "illustrated": "clean modern flat illustration, bold shapes, soft shading",
    "cartoon": "friendly 2D cartoon, thick outlines, bright colors",
    "3d": "polished 3D animated-film character render, soft studio lighting",
    "anime": "anime style, crisp line art, cel shading",
    "realistic": "photorealistic portrait photography, natural light",
}
REFERENCE_SIZE = "1024x1024"


def reference_prompt(c: Character) -> str:
    return (f"Character reference sheet of ONE original character named {c.name}: {c.description}. Style: {STYLES.get(c.style, STYLES['illustrated'])}. "
            "Full body, front-facing, neutral standing pose, plain light background, the whole character visible with a little space around it. "
            "An original design: not a real person and not any existing film, game or cartoon character. No text, letters, logos or watermarks.")


def public_character(s: Session, platform: Platform, c: Character) -> dict[str, Any]:
    a = s.get(Asset, c.reference_asset_id) if c.reference_asset_id else None
    url = signed_url(platform.settings, platform.storage, a, now=platform.now().timestamp()) if a is not None and a.workspace_id == c.workspace_id and a.deleted_at is None else None
    return {"id": c.id, "name": c.name, "description": c.description, "style": c.style, "status": c.status, "message": c.message,
            "imageUrl": url, "createdAt": c.created_at}


def _enqueue_drawing(s: Session, platform: Platform, ctx: TenantContext, c: Character) -> None:
    if BL.workspace_spend_capped(s, platform, ctx.workspace_id):
        raise HTTPException(status_code=403, detail={"code": "SPEND_CAP", "message": "Your plan's monthly AI budget is used up. Characters can be drawn again next period."})
    n = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.kind == "character")) or 0
    job = GenerationJob(workspace_id=ctx.workspace_id, kind="character", requested_by=ctx.user_id, idempotency_key=f"character:{c.id}:{n + 1}",
                        queued_at=platform.now(), updated_at=platform.now(), completed_stages=[], priority=20, cost_estimate={"meta": {"character_id": c.id}})
    s.add(job)
    s.flush()
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Drawing character"))
    c.status, c.job_id, c.message = "drawing", job.id, None


def create_character(s: Session, platform: Platform, ctx: TenantContext, *, name: str, description: str, style: str) -> Character:
    BL.can_use_characters(s, platform, ctx.workspace_id).raise_if_denied()
    if style not in STYLES:
        raise HTTPException(status_code=422, detail="Choose one of the listed styles.")
    count = s.scalar(select(func.count()).select_from(Character).where(Character.workspace_id == ctx.workspace_id, Character.deleted_at.is_(None))) or 0
    if count >= MAX_CHARACTERS:
        raise HTTPException(status_code=409, detail=f"You can keep up to {MAX_CHARACTERS} characters. Delete one first.")
    c = Character(workspace_id=ctx.workspace_id, name=" ".join(name.split())[:60], description=" ".join(description.split())[:600], style=style,
                  created_by=ctx.user_id, created_at=platform.now())
    s.add(c)
    s.flush()
    _enqueue_drawing(s, platform, ctx, c)
    audit(s, "character.created", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="character", target_id=c.id)
    return c


def redraw_character(s: Session, platform: Platform, ctx: TenantContext, character_id: str) -> Character:
    BL.can_use_characters(s, platform, ctx.workspace_id).raise_if_denied()
    c = get_owned(s, Character, character_id, ctx)
    if c.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Not found.")
    if c.status == "drawing":
        raise HTTPException(status_code=409, detail="This character is already being drawn.")
    _enqueue_drawing(s, platform, ctx, c)
    return c


def delete_character(s: Session, platform: Platform, ctx: TenantContext, character_id: str) -> None:
    c = get_owned(s, Character, character_id, ctx)
    c.deleted_at = platform.now()
    for t in list_owned(s, Topic, ctx, Topic.character_id == c.id):
        t.character_id = None
    audit(s, "character.deleted", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="character", target_id=c.id)


def list_characters(s: Session, platform: Platform, ctx: TenantContext) -> list[dict[str, Any]]:
    return [public_character(s, platform, c) for c in list_owned(s, Character, ctx, Character.deleted_at.is_(None), order_by=Character.created_at)]


def mark_failed(s: Session, job: GenerationJob, message: str) -> None:
    cid = ((job.cost_estimate or {}).get("meta") or {}).get("character_id")
    c = s.get(Character, cid) if cid else None
    if c is not None and c.workspace_id == job.workspace_id and c.job_id == job.id:
        c.status, c.message = "failed", message[:300]


def image_config(platform: Platform) -> dict[str, Any]:
    from .config import REPO_ROOT

    policy = json.loads((Path(REPO_ROOT) / "data" / "visual_policy.json").read_text(encoding="utf-8"))
    return {**(policy.get("providers") or {}).get("ai_image", {}), "enabled": True, "size": REFERENCE_SIZE, "max_images_per_project": 1,
            "max_cost_per_project": 1.0}


def execute_character_job(platform: Platform, job_id: str, attempt_id: str, worker_id: str) -> None:
    from scripts.youtube_factory.visuals.ai_fallback import AIGenerationRefused, AIImageProvider

    from .jobs import _finish

    p = platform
    with p.db.session() as s:
        job = s.get(GenerationJob, job_id)
        cid = ((job.cost_estimate or {}).get("meta") or {}).get("character_id")
        c = s.get(Character, cid) if cid else None
        if c is None or c.workspace_id != job.workspace_id or c.deleted_at is not None:
            _finish(s, p, job, "CANCELED", "This character was deleted.")
            return
        blocked = BL.paid_work_blocked(s, p, job) or (BL.can_use_characters(s, p, job.workspace_id).reason or None)
        if blocked or BL.workspace_spend_capped(s, p, job.workspace_id):
            _finish(s, p, job, "FAILED", "The character could not be drawn right now.", blocked or "workspace spend cap")
            mark_failed(s, job, "Could not be drawn right now (plan or AI budget). Try again later.")
            return
        prompt = reference_prompt(c)
        job.state, job.paid_stage_in_flight, job.updated_at = "VISUALS", "VISUALS", p.now()
        s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="VISUALS", message="Drawing character", attempt_id=attempt_id, worker_id=worker_id))
        ws_id, char_id = job.workspace_id, c.id
    dest = Path(p.settings.work_root or "saas-work").resolve() / "tenants" / ws_id / "characters" / char_id / f"{attempt_id}.png"
    provider = AIImageProvider(image_config(p), transport=p.image_transport)
    try:
        cand = provider.generate_image(prompt, project=SimpleNamespace(slug=f"character-{char_id[:8]}"), scene_id="reference", dest=dest,
                                       used_images=0, used_cost=0.0, run_budget=1.0)
        cost = float(cand.raw_metadata.get("cost_usd") or 0.0)
        error = None
    except AIGenerationRefused as exc:
        cand, cost, error = None, float(getattr(exc, "cost", 0.0) or 0.0), exc
    except Exception as exc:  # noqa: BLE001 - unknown outcome: count the reservation as spent (fail closed), never retry
        cand, cost, error = None, float(provider.reservation()), exc
    with p.db.session() as s:
        job = s.get(GenerationJob, job_id)
        if job.attempt_id != attempt_id:
            return   # recovered by another worker meanwhile
        job.paid_stage_in_flight = None
        if cost or cand is not None:
            key = f"cost:{job.id}:{attempt_id}"
            BL.ledger(s, p, workspace_id=job.workspace_id, job_id=job.id, event_type="PLATFORM_COST", unit="usd", quantity=cost, cost_usd=cost,
                      idempotency_key=key, reason="character reference image")
            from .models import UsageLedger

            row = s.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == key))
            if row is not None:
                row.cost_breakdown = {"ai_image": cost}
        c = s.get(Character, char_id)
        if cand is None:
            _finish(s, p, job, "FAILED", "The character could not be drawn.", f"{type(error).__name__}: {redact(str(error))}\n{traceback.format_exc()}")
            refused = "safety" in str(error).lower() or "moderation" in str(error).lower()
            mark_failed(s, job, "The image service refused this description. Try describing an original character differently."
                        if refused else "Drawing failed. Try again.")
            return
        try:
            a = store_file(s, p.storage, workspace_id=job.workspace_id, kind="character", src=dest, content_type="image/png", ext=".png")
        except Exception as exc:  # noqa: BLE001 - storage problem after a billed image: report it, never redraw automatically
            _finish(s, p, job, "FAILED", "The character could not be saved.", f"{type(exc).__name__}: {redact(str(exc))}")
            mark_failed(s, job, "Saving the drawing failed. Try again.")
            return
        c.reference_asset_id, c.status, c.message = a.id, "ready", None
        _finish(s, p, job, "READY", f"{c.name} is ready.")


def character_for_job(platform: Platform, s: Session, workspace_id: str, character_id: str | None) -> dict[str, Any] | None:
    """The topic's character for a video job, or None when it is unset, deleted, not drawn or not in the plan."""
    if not character_id or not BL.can_use_characters(s, platform, workspace_id).ok:
        return None
    c = s.get(Character, character_id)
    if c is None or c.workspace_id != workspace_id or c.deleted_at is not None or c.status != "ready" or not c.reference_asset_id:
        return None
    a = s.get(Asset, c.reference_asset_id)
    if a is None or a.workspace_id != workspace_id or a.deleted_at is not None:
        return None
    return {"id": c.id, "name": c.name, "description": c.description, "storage_key": a.storage_key}


def fetch_reference(platform: Platform, character: dict[str, Any], dest_dir: Path) -> Path:
    dest = Path(dest_dir) / f"{character['id']}.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fh = platform.storage.open(character["storage_key"])
    try:
        dest.write_bytes(fh.read())
    finally:
        fh.close()
    return dest
