"""Edit Scene (2026-12-19): customers change scenes of a finished video and it is rendered again, without using a video credit.

API side:
  scenes_view(...)     the scene list the editor shows (from the "scenes" asset stored with every render), edits left, the edit job
  request_scenes(...)  videos made before this feature have no scene list yet: a small "edit" job reads it from the work files
  request_edit(...)    queues an "edit" job with the customer's changes (and the images they uploaded for scenes)

Worker side (execute_edit): the edit job runs on the render server that holds the video's work files (job kind "edit" is pinned like
"generate"). The engine applies the changes as a render-only overlay (scripts/youtube_factory/scene_edits.py), renders the video
again with only the edited scenes voiced again, and the new video, thumbnail, captions, Shorts, metadata and scene list replace the
old ones. The customer approves the edited video again before downloading or posting it. If anything fails, the video stays exactly
as it was and the saved edits are put back.

Limits: MAX_EDITS_PER_VIDEO renders per video; only a finished, not yet posted video; never while it is being posted.
"""

from __future__ import annotations

import json
import shutil
import traceback
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import billing as BL
from . import email as EM
from .models import Asset, GenerationJob, JobEvent, PublishAttempt, Video
from .platform import Platform, audit, notify
from .storage import store_file
from .tenancy import TenantContext, get_owned

MAX_EDITS_PER_VIDEO = 5
MAX_CHANGES = 80
OPEN = ("QUEUED", "STARTING", "NARRATION", "RENDERING", "QC")
EDITABLE_STATUS = ("ready",)
SCENES_KIND = "scenes"
RETIRED_KINDS = ("video", "captions", "short", "metadata", SCENES_KIND)   # replaced by every edit render (thumbnails: see _replace_assets)


# ---------------------------------------------------------------- API side

def _source_job(s: Session, v: Video) -> GenerationJob | None:
    """The job that made the video (its meta names the factory project and the render server holding its files)."""
    return s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == v.workspace_id, GenerationJob.video_id == v.id,
                                                GenerationJob.kind == "generate").order_by(GenerationJob.queued_at.desc()).limit(1))


def _edit_jobs(s: Session, v: Video) -> list[GenerationJob]:
    return list(s.scalars(select(GenerationJob).where(GenerationJob.workspace_id == v.workspace_id, GenerationJob.video_id == v.id,
                                                      GenerationJob.kind == "edit").order_by(GenerationJob.queued_at.desc())))


def edits_used(s: Session, v: Video) -> int:
    return sum(1 for j in _edit_jobs(s, v) if j.state == "READY" and not ((j.cost_estimate or {}).get("meta") or {}).get("snapshot_only"))


def _scenes_asset(s: Session, v: Video) -> Asset | None:
    return s.scalar(select(Asset).where(Asset.workspace_id == v.workspace_id, Asset.video_id == v.id, Asset.kind == SCENES_KIND,
                                        Asset.deleted_at.is_(None)).order_by(Asset.created_at.desc()).limit(1))


def _why_not(s: Session, v: Video) -> str | None:
    """Why this video's scenes can't be edited now, or None."""
    if v.status == "published" or v.youtube_video_id:
        return "This video is already on YouTube. YouTube doesn't let a posted video be replaced, so its scenes can't be edited."
    if v.status not in EDITABLE_STATUS:
        return "Scenes can be edited once the video is finished."
    from .library import OPEN_PUBLISH

    job = _source_job(s, v)
    if job is None or not ((job.cost_estimate or {}).get("meta") or {}).get("project"):
        return "This video wasn't made scene by scene (for example a cartoon episode), so it can't be edited here."
    if s.scalar(select(PublishAttempt.id).where(PublishAttempt.workspace_id == v.workspace_id, PublishAttempt.video_id == v.id,
                                                PublishAttempt.state.in_(OPEN_PUBLISH))
                .limit(1)) is not None:
        return "This video has an upload waiting or in progress. Cancel it first to edit the scenes."
    return None


def open_edit_job(s: Session, v: Video) -> GenerationJob | None:
    return next((j for j in _edit_jobs(s, v) if j.state in OPEN), None)


def job_view(j: GenerationJob | None) -> dict[str, Any] | None:
    if j is None:
        return None
    from .jobs import FRIENDLY

    meta = (j.cost_estimate or {}).get("meta") or {}
    return {"id": j.id, "state": j.state, "label": FRIENDLY.get(j.state, j.state.title()), "message": j.public_message,
            "snapshotOnly": bool(meta.get("snapshot_only")), "queuedAt": j.queued_at, "finishedAt": j.finished_at}


def read_scenes(platform: Platform, a: Asset) -> list[dict[str, Any]]:
    with platform.storage.open(a.storage_key) as fh:
        try:
            data = json.loads(fh.read(4 << 20).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return []
    return data if isinstance(data, list) else list(data.get("scenes") or [])


def scenes_view(s: Session, platform: Platform, ctx: TenantContext, video_id: str) -> dict[str, Any]:
    v = get_owned(s, Video, video_id, ctx)
    jobs = _edit_jobs(s, v)
    a = _scenes_asset(s, v)
    used = edits_used(s, v)
    return {"videoId": v.id, "editable": _why_not(s, v) is None, "reason": _why_not(s, v), "scenes": read_scenes(platform, a) if a else None,
            "editsUsed": used, "editsLeft": max(0, MAX_EDITS_PER_VIDEO - used), "maxEdits": MAX_EDITS_PER_VIDEO,
            "job": job_view(open_edit_job(s, v) or (jobs[0] if jobs else None))}


def _enqueue(s: Session, platform: Platform, ctx: TenantContext, v: Video, *, idempotency_key: str, meta: dict[str, Any]) -> GenerationJob:
    src = _source_job(s, v)
    src_meta = (src.cost_estimate or {}).get("meta") or {}
    meta = {**meta, "project": src_meta["project"], "source_job": src.id}
    if src_meta.get("work_host"):
        meta["work_host"] = src_meta["work_host"]   # the edit runs where the video's work files are
    job = GenerationJob(workspace_id=ctx.workspace_id, kind="edit", topic_id=v.topic_id, channel_id=None, video_id=v.id, requested_by=ctx.user_id,
                        source="manual", idempotency_key=idempotency_key, priority=src.priority or 0, queued_at=platform.now(),
                        updated_at=platform.now(), completed_stages=[], cost_estimate={"meta": meta})
    s.add(job)
    s.flush()
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Queued"))
    return job


def _guard(s: Session, platform: Platform, ctx: TenantContext, v: Video, idempotency_key: str) -> GenerationJob | None:
    if not idempotency_key or len(idempotency_key) > 80:
        raise HTTPException(status_code=422, detail="A request id is required.")
    existing = s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.idempotency_key == idempotency_key))
    if existing is not None:
        return existing
    why = _why_not(s, v)
    if why:
        raise HTTPException(status_code=409, detail=why)
    if open_edit_job(s, v) is not None:
        raise HTTPException(status_code=409, detail="Your last changes are still being made. Wait for them to finish.")
    return None


def request_scenes(s: Session, platform: Platform, ctx: TenantContext, video_id: str, *, idempotency_key: str) -> GenerationJob:
    """A video made before Edit Scene: read its scene list from the work files (no render)."""
    v = get_owned(s, Video, video_id, ctx)
    existing = _guard(s, platform, ctx, v, idempotency_key)
    if existing is not None:
        return existing
    if _scenes_asset(s, v) is not None:
        raise HTTPException(status_code=409, detail="This video's scenes are already loaded.")
    return _enqueue(s, platform, ctx, v, idempotency_key=idempotency_key, meta={"snapshot_only": True})


def request_edit(s: Session, platform: Platform, ctx: TenantContext, video_id: str, changes: list[dict[str, Any]], *, idempotency_key: str) -> GenerationJob:
    v = get_owned(s, Video, video_id, ctx)
    existing = _guard(s, platform, ctx, v, idempotency_key)
    if existing is not None:
        return existing
    if not changes:
        raise HTTPException(status_code=422, detail="Change at least one scene first.")
    if len(changes) > MAX_CHANGES:
        raise HTTPException(status_code=422, detail="Too many changes at once.")
    if edits_used(s, v) >= MAX_EDITS_PER_VIDEO:
        raise HTTPException(status_code=409, detail=f"This video was already edited {MAX_EDITS_PER_VIDEO} times, the most one video can be.")
    listed = _scenes_asset(s, v)
    known = {str(sc.get("id")) for sc in (read_scenes(platform, listed) if listed else [])}
    images: dict[str, str] = {}
    clean = []
    for ch in changes:
        sid = str(ch.get("id") or "")
        if known and sid not in known:
            raise HTTPException(status_code=422, detail=f"There is no scene {sid or '(blank)'} in this video.")
        up_id = ch.get("imageUploadId")
        if up_id:
            up = s.get(Asset, up_id)
            if up is None or up.workspace_id != ctx.workspace_id or up.kind != "upload" or up.deleted_at is not None \
                    or not str(up.content_type).startswith("image/"):
                raise HTTPException(status_code=404, detail="A picture you picked was not found. Upload it again.")
            images[sid] = up.id
        clean.append({k: ch[k] for k in ("id", "narration", "headline", "card", "picture", "removed", "reset") if ch.get(k) is not None})
    job = _enqueue(s, platform, ctx, v, idempotency_key=idempotency_key, meta={"changes": clean, "images": images})
    audit(s, "video.scenes_edit", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="video", target_id=v.id,
          details={"scenes": len(clean), "job": job.id})
    return job


# ---------------------------------------------------------------- worker side

@dataclass
class EditRequest:
    job_id: str
    workspace_id: str
    project: str
    changes: list[dict[str, Any]]
    images: dict[str, Path]           # scene id -> the customer's image, already downloaded
    snapshot_only: bool
    log: Callable[[str], None]
    stage: Callable[..., Any]          # JobRun.stage
    record_cost: Callable[[str, float | None], None]


@dataclass
class EditOutput:
    scenes_path: Path
    video: Any = None                  # jobs.EngineOutput, None for a snapshot-only job
    costs: dict[str, float | None] = field(default_factory=dict)


class EditRefused(Exception):
    """The edit can't be made; the message is shown to the customer and the video stays as it was."""


class FactoryEditEngine:
    """Applies the changes inside the workspace's factory folder and renders the video again (scripts/youtube_factory)."""

    def __init__(self, platform: Platform, repo_root: Path | None = None):
        self.platform, self.repo_root = platform, repo_root

    def run(self, req: EditRequest) -> EditOutput:
        from scripts.youtube_factory import scene_edits as SE
        from scripts.youtube_factory.core.pipeline import _render, assemble_ready_for_review
        from scripts.youtube_factory.errors import PipelineError
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.project import Project

        from .jobs import VOICE_SPEND_FILE, EngineOutput, FactoryPipelineEngine, factory_shorts

        root = FactoryPipelineEngine(self.platform, self.repo_root).workspace_root(req.workspace_id, ai_visuals=False)
        project = Project(root, req.project)
        rfr = project.path("ready_for_review")
        if not project.exists() or not project.path("storyboard.json").exists():
            raise EditRefused("This video's working files are no longer on our servers, so its scenes can't be changed.")
        if req.snapshot_only:
            return EditOutput(scenes_path=project.write("ready_for_review/scenes.json", SE.scene_list(project, root)))
        backup = project.read(SE.EDITS_FILE, None)
        dest = {}
        for sid, src in req.images.items():
            d = project.path(f"{SE.EDITS_DIR}/{sid}{Path(src).suffix.lower()}")
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, d)
            dest[sid] = d
        try:
            SE.merge_edits(project, req.changes, images=dest)
        except SE.EditError as exc:
            raise EditRefused(str(exc)) from exc
        prev = project.path(f"{SE.EDITS_DIR}/previous_manifest.json")
        manifest = root / "logs" / f"{project.video_id}_manifest.json"
        if manifest.is_file():
            prev.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(manifest, prev)
        spend = project.read(VOICE_SPEND_FILE) or {}
        before = float(spend.get("total_usd") or 0.0)
        settings = load_settings(root)
        try:
            with req.stage("RENDERING", repeatable=True):
                report = _render(settings, project, req.log, reuse_unchanged_from=prev if prev.is_file() else None)
            if not report.get("qc_passed"):
                raise EditRefused("The edited video didn't pass our quality check. Try shorter text, or put the scene back the way it was.")
            with req.stage("QC", repeatable=True):
                assemble_ready_for_review(project)
        except EditRefused:
            self._restore(project, SE.EDITS_FILE, backup)
            raise
        except PipelineError as exc:
            self._restore(project, SE.EDITS_FILE, backup)
            text = str(exc)
            if "QC failed" in text:
                raise EditRefused("Some of your new text doesn't fit on screen. Shorten the headline or card text and try again.") from exc
            raise
        except BaseException:
            self._restore(project, SE.EDITS_FILE, backup)
            raise
        after = float((project.read(VOICE_SPEND_FILE) or {}).get("total_usd") or 0.0)
        costs = {"voice_clone": round(after - before, 6)} if after > before else {}
        rep = project.read("render_report.json") or {}
        out = EngineOutput(rfr / "video.mp4", rfr / "thumbnail.png" if (rfr / "thumbnail.png").is_file() else None, rep.get("duration_seconds"),
                           metadata_path=rfr / "metadata.json", captions_path=rfr / "captions.srt", shorts=factory_shorts(rfr / "shorts"))
        return EditOutput(scenes_path=project.write("ready_for_review/scenes.json", SE.scene_list(project, root)), video=out, costs=costs)

    @staticmethod
    def _restore(project: Any, name: str, backup: Any) -> None:
        if backup is None:
            project.path(name).unlink(missing_ok=True)
        else:
            project.write(name, backup)


class FakeEditEngine:
    """Tests: no factory, no FFmpeg. Writes placeholder files and a scene list reflecting the changes."""

    def __init__(self, work_dir: Path, *, refuse: str | None = None, error: Exception | None = None):
        self.work_dir, self.refuse, self.error = Path(work_dir), refuse, error
        self.requests: list[EditRequest] = []
        self.image_bytes: dict[str, bytes] = {}

    def run(self, req: EditRequest) -> EditOutput:
        from .jobs import EngineOutput

        self.requests.append(req)
        self.image_bytes.update({sid: Path(p).read_bytes() for sid, p in req.images.items()})
        d = self.work_dir / req.workspace_id / req.job_id
        d.mkdir(parents=True, exist_ok=True)
        if self.refuse:
            raise EditRefused(self.refuse)
        if self.error:
            raise self.error
        base = [{"id": f"scene_{i:03d}", "n": i, "headline": f"Headline {i}", "narration": f"Scene {i} narration.", "card": f"Card {i}",
                 "cardEditable": True, "picture": "auto", "removed": False, "edited": False, "start": (i - 1) * 5.0} for i in range(1, 5)]
        by = {sc["id"]: sc for sc in base}
        for ch in req.changes:
            sc = by.get(ch["id"])
            if sc:
                sc.update({k: ch[k] for k in ("narration", "headline", "card", "picture", "removed") if k in ch}, edited=True)
        scenes = d / "scenes.json"
        scenes.write_text(json.dumps(base), encoding="utf-8")
        if req.snapshot_only:
            return EditOutput(scenes_path=scenes)
        with req.stage("RENDERING", repeatable=True):
            pass
        vid = d / "video.mp4"
        vid.write_bytes(b"\x00\x00\x00\x18ftypmp42edited-video")
        thumb = d / "thumbnail.png"
        thumb.write_bytes(b"\x89PNG\r\n\x1a\nedited-thumb")
        meta = d / "metadata.json"
        meta.write_text(json.dumps({"titles": ["Edited"], "selected": {"title": 0}, "description_full": "Edited."}), encoding="utf-8")
        srt = d / "captions.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nEdited\n\n", encoding="utf-8")
        return EditOutput(scenes_path=scenes, video=EngineOutput(vid, thumb, 300.0, metadata_path=meta, captions_path=srt))


def _download_images(platform: Platform, s: Session, workspace_id: str, images: dict[str, str], dest: Path) -> dict[str, Path]:
    out = {}
    dest.mkdir(parents=True, exist_ok=True)
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
    for sid, asset_id in images.items():
        a = s.get(Asset, asset_id)
        if a is None or a.workspace_id != workspace_id or a.deleted_at is not None:
            raise EditRefused("A picture you picked is no longer available. Upload it again.")
        p = dest / f"{sid}{ext.get(a.content_type, '.jpg')}"
        with platform.storage.open(a.storage_key) as fh, p.open("wb") as w:
            shutil.copyfileobj(fh, w)
        out[sid] = p
    return out


def _replace_assets(s: Session, platform: Platform, v: Video, out: Any, scenes_path: Path) -> None:
    """Store the new files, then soft-delete the old ones (storage cleanup removes them). A customer's own thumbnail stays chosen;
    the old rendered thumbnail is retired so "Use the original" brings back the edited render."""
    from .thumbnails import CUSTOM

    now = platform.now()
    keep: set[str] = set()
    ws = v.workspace_id
    if out is not None:
        vid = store_file(s, platform.storage, workspace_id=ws, kind="video", src=Path(out.video_path), content_type="video/mp4", ext=".mp4", video_id=v.id)
        keep.add(vid.id)
        thumb = None
        if out.thumbnail_path and Path(out.thumbnail_path).is_file():
            thumb = store_file(s, platform.storage, workspace_id=ws, kind="thumbnail", src=Path(out.thumbnail_path), content_type="image/png", ext=".png", video_id=v.id)
            keep.add(thumb.id)
        for path, kind, ctype, ext in ((out.metadata_path, "metadata", "application/json", ".json"), (out.captions_path, "captions", "application/x-subrip", ".srt")):
            if path and Path(path).is_file():
                keep.add(store_file(s, platform.storage, workspace_id=ws, kind=kind, src=Path(path), content_type=ctype, ext=ext, video_id=v.id).id)
        for short_path, short_title in out.shorts or []:
            if Path(short_path).is_file():
                a = store_file(s, platform.storage, workspace_id=ws, kind="short", src=Path(short_path), content_type="video/mp4", ext=".mp4", video_id=v.id)
                a.original_name = (short_title or "")[:200] or None
                keep.add(a.id)
        custom = s.get(Asset, v.thumbnail_asset_id) if v.thumbnail_asset_id else None
        custom_kept = custom is not None and custom.original_name == CUSTOM and custom.deleted_at is None
        retire = set(RETIRED_KINDS) | ({"thumbnail"} if thumb is not None else set())
        for a in s.scalars(select(Asset).where(Asset.workspace_id == ws, Asset.video_id == v.id, Asset.kind.in_(retire), Asset.deleted_at.is_(None))):
            if a.id in keep or (a.kind == "thumbnail" and a.original_name == CUSTOM):
                continue
            if a.kind in ("metadata",) and not (out.metadata_path and Path(out.metadata_path).is_file()):
                continue
            a.deleted_at = now
        v.video_asset_id = vid.id
        if thumb is not None and not custom_kept:
            v.thumbnail_asset_id = thumb.id
        v.duration_seconds = out.duration_seconds or v.duration_seconds
    sc = store_file(s, platform.storage, workspace_id=ws, kind=SCENES_KIND, src=scenes_path, content_type="application/json", ext=".json", video_id=v.id)
    for a in s.scalars(select(Asset).where(Asset.workspace_id == ws, Asset.video_id == v.id, Asset.kind == SCENES_KIND, Asset.deleted_at.is_(None))):
        if a.id != sc.id:
            a.deleted_at = now


def execute_edit(platform: Platform, job_id: str, attempt_id: str, worker_id: str, engine: Any = None) -> None:
    from .jobs import JobCancelled, JobRun, LostLease, _finish

    p = platform
    with p.db.session() as s:
        job = s.get(GenerationJob, job_id)
        meta = dict((job.cost_estimate or {}).get("meta") or {})
        v = s.get(Video, job.video_id) if job.video_id else None
        why = None if v is not None and v.workspace_id == job.workspace_id else "The video was deleted."
        if why is None and (v.status not in EDITABLE_STATUS or v.youtube_video_id):
            why = "The video changed (posted or being posted) before the edit started, so it was left as it was."
        if why:
            _finish(s, p, job, "CANCELED", why)
            return
        snapshot = bool(meta.get("snapshot_only"))
        if not snapshot and any(c.get("narration") for c in meta.get("changes") or []):
            blocked = BL.paid_work_blocked(s, p, job)   # a premium or cloned narrator re-voices the edited scenes
            if blocked:
                job.state, job.lease_owner, job.lease_expires_at = "QUEUED", None, None
                job.not_before, job.public_message = p.now() + timedelta(minutes=30), "High demand: your changes will start shortly."
                s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Waiting for capacity"))
                return
    tmp = Path(p.settings.work_root or "saas-work").resolve() / "tenants" / job.workspace_id / "edit-uploads" / job_id
    try:
        run = JobRun(p, job_id, attempt_id, worker_id)
        with run.stage("STARTING", repeatable=True):
            with p.db.session() as s:
                images = _download_images(p, s, run.workspace_id, meta.get("images") or {}, tmp)
        req = EditRequest(job_id=job_id, workspace_id=run.workspace_id, project=str(meta["project"]), changes=list(meta.get("changes") or []),
                          images=images, snapshot_only=snapshot, log=run.log, stage=run.stage, record_cost=run.record_cost)
        factory = getattr(p, "edit_engine_factory", None)
        out = (engine or (factory() if factory else FactoryEditEngine(p))).run(req)
        with p.db.session() as s:
            job = run._job(s)
            v = s.get(Video, job.video_id)
            if v is None or v.workspace_id != job.workspace_id:
                _finish(s, p, job, "CANCELED", "The video was deleted.")
                return
            _replace_assets(s, p, v, out.video, Path(out.scenes_path))
            costs = {**run.costs, **(out.costs or {})}
            if costs:
                job.cost_estimate = {**(job.cost_estimate or {}), "costs": costs}
                total = round(sum(c for c in costs.values() if c), 6)
                BL.ledger(s, p, workspace_id=job.workspace_id, job_id=job.id, event_type="PLATFORM_COST", unit="usd", quantity=total, cost_usd=total,
                          idempotency_key=f"cost:{job.id}:{attempt_id}", reason="provider cost (scene edit)")
            if snapshot:
                _finish(s, p, job, "READY", "The scenes are ready to edit.")
                return
            v.accepted_at, v.accepted_by = None, None   # the customer watches and approves the edited video again
            for up_id in (meta.get("images") or {}).values():   # the raw uploads were only carriers; the image is in the work files now
                up = s.get(Asset, up_id)
                if up is not None and up.workspace_id == job.workspace_id and up.kind == "upload":
                    up.deleted_at = p.now()
            src = s.get(GenerationJob, meta.get("source_job")) if meta.get("source_job") else None
            if src is not None and src.source == "automation" and src.workspace_id == job.workspace_id:
                from . import series as SR

                SR.apply_overrides(s, p, src, v)   # the series' own title / description stay in place of the new metadata
            _finish(s, p, job, "READY", "Your edited video is ready. Watch it and approve it again.")
            notify(s, job.workspace_id, "video_ready", "Your edited video is ready", f"“{v.title}” was rendered again with your changes.",
                   link=f"/app/videos/{v.id}", dedupe_key=f"edit:{job.id}")
    except LostLease:
        return
    except JobCancelled:
        with p.db.session() as s:
            _finish(s, p, s.get(GenerationJob, job_id), "CANCELED", "Canceled. The video was left as it was.")
    except EditRefused as exc:
        with p.db.session() as s:
            job = s.get(GenerationJob, job_id)
            job.paid_stage_in_flight = None
            _finish(s, p, job, "NEEDS_ATTENTION", f"{exc} The video was left as it was.")
    except Exception as exc:  # noqa: BLE001 - never shown raw to the customer
        with p.db.session() as s:
            job = s.get(GenerationJob, job_id)
            job.paid_stage_in_flight = None
            if job.attempt < p.settings.job_max_attempts and isinstance(exc, OSError):
                job.state, job.lease_owner, job.lease_expires_at, job.not_before = "QUEUED", None, None, p.now() + timedelta(seconds=30 * job.attempt)
                s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Retrying after a temporary problem"))
            else:
                _finish(s, p, job, "FAILED", "Something went wrong while making your changes. The video was left as it was. You can try again.",
                        f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
                EM.operator_alert(s, p, "a scene edit failed", f"Job {job.id}: {type(exc).__name__}: {str(exc)[:300]}", key=f"job:{job.id}:{job.attempt_id}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
