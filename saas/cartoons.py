"""Cartoon Studio add-on: customer shows, episode requests and the 'cartoon' job engine.

A show is a bible (concept, audience, tone, a cast of 1-4 with looks and Kokoro voices). Each episode request becomes a normal
Video made by a GenerationJob of kind "cartoon", so approval, download package, YouTube posting, retry, drop and notifications are the
same as for any FaceFree video. The job uses one Cartoon Studio episode from the add-on allowance (CARTOON_EPISODE_* ledger rows)
instead of a video credit.

Engine stages: STARTING (checks) -> SCRIPTING (paid: the script is written by the platform's metered model, at most
CARTOON_SCRIPT_BUDGET per episode; without a configured model the offline writer is used) -> RENDERING (local CPU: Kokoro voices,
Pillow frames, FFmpeg). The finished script is saved in the job's work directory, so a retry after a render problem never pays
for the script twice.
"""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import CartoonEpisode, CartoonShow, Channel, GenerationJob, JobEvent, Video
from .platform import Platform, audit
from .tenancy import TenantContext, get_owned, list_owned

CARTOON_SCRIPT_BUDGET = 0.25     # USD per episode for cast design + script (a standard script is ~$0.02-0.10 on the platform model)
MAX_SHOWS = 20


# ---------------------------------------------------------------- shows

def public_show(show: CartoonShow, episodes: list[CartoonEpisode] | None = None) -> dict[str, Any]:
    b = show.bible or {}
    out = {"id": show.id, "title": show.title, "concept": b.get("concept", ""), "notes": b.get("notes", ""), "logline": b.get("logline", ""),
           "audience": b.get("audience", "family"), "tone": b.get("tone", []), "locations": b.get("locations", []), "music": b.get("music", ""),
           "characters": [{k: c.get(k) for k in ("name", "description", "role", "personality", "catchphrase", "gender", "voice", "speed", "look")}
                          for c in b.get("characters", [])],
           "createdAt": show.created_at, "updatedAt": show.updated_at}
    if episodes is not None:
        out["episodes"] = [public_episode(e) for e in episodes]
    return out


def public_episode(e: CartoonEpisode) -> dict[str, Any]:
    return {"id": e.id, "showId": e.show_id, "title": e.title, "description": e.description, "length": e.length, "summary": e.summary,
            "videoId": e.video_id, "jobId": e.job_id, "createdAt": e.created_at}


def _develop_offline(bible: dict[str, Any]) -> dict[str, Any]:
    """Looks and voices for the cast with the offline designer (instant, no model call). AI design happens in the first episode job."""
    from scripts.cartoon_studio import facefree as F, llm

    if llm.BACKEND is not None:   # never a paid call from a web request
        raise RuntimeError("cartoon model backend unexpectedly set in the web process")
    bible, _note = F.develop(bible)
    bible.pop("developed", None)   # the AI designer may still refine the cast (personalities, catchphrases) in the first episode job
    return bible


def create_show(s: Session, platform: Platform, ctx: TenantContext, data: dict[str, Any]) -> CartoonShow:
    from scripts.cartoon_studio import facefree as F

    BL.can_use_cartoons(s, platform, ctx.workspace_id).raise_if_denied()
    n = s.scalar(select(func.count()).select_from(CartoonShow).where(CartoonShow.workspace_id == ctx.workspace_id, CartoonShow.deleted_at.is_(None))) or 0
    if n >= MAX_SHOWS:
        raise HTTPException(status_code=409, detail=f"You can keep up to {MAX_SHOWS} shows. Delete one to start another.")
    try:
        bible = F.sanitize_show(data)
        if not bible["characters"]:
            raise ValueError("Add at least one character (up to 4).")
        if len(bible["concept"]) < 10:
            raise ValueError("Describe the show's concept in at least 10 characters.")
        bible = _develop_offline(bible)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    show = CartoonShow(workspace_id=ctx.workspace_id, title=bible["title"], bible=bible, created_by=ctx.user_id, created_at=platform.now(), updated_at=platform.now())
    s.add(show)
    s.flush()
    audit(s, "cartoon.show_created", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="cartoon_show", target_id=show.id)
    return show


def update_show(s: Session, platform: Platform, ctx: TenantContext, show_id: str, data: dict[str, Any]) -> CartoonShow:
    from scripts.cartoon_studio import facefree as F

    BL.can_use_cartoons(s, platform, ctx.workspace_id).raise_if_denied()
    show = owned_show(s, ctx, show_id)
    try:
        bible = F.sanitize_show(data, dict(show.bible or {}))
        if not bible["characters"]:
            raise ValueError("Add at least one character (up to 4).")
        bible = _develop_offline(bible)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    show.title, show.bible, show.updated_at = bible["title"], bible, platform.now()
    return show


def owned_show(s: Session, ctx: TenantContext, show_id: str) -> CartoonShow:
    show = get_owned(s, CartoonShow, show_id, ctx)
    if show.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Not found.")
    return show


def delete_show(s: Session, platform: Platform, ctx: TenantContext, show_id: str) -> None:
    show = owned_show(s, ctx, show_id)
    show.deleted_at = platform.now()   # its finished episodes stay in Videos
    audit(s, "cartoon.show_deleted", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="cartoon_show", target_id=show.id)


def list_shows(s: Session, ctx: TenantContext) -> list[CartoonShow]:
    return list_owned(s, CartoonShow, ctx, CartoonShow.deleted_at.is_(None), order_by=CartoonShow.created_at.desc(), limit=MAX_SHOWS)


def show_episodes(s: Session, ctx: TenantContext, show_id: str) -> list[CartoonEpisode]:
    return list_owned(s, CartoonEpisode, ctx, CartoonEpisode.show_id == show_id, order_by=CartoonEpisode.created_at.desc(), limit=200)


# ---------------------------------------------------------------- episodes

def enqueue_episode(s: Session, platform: Platform, ctx: TenantContext, *, show_id: str, data: dict[str, Any], idempotency_key: str,
                    channel_id: str | None = None) -> GenerationJob:
    from scripts.cartoon_studio import facefree as F

    if not idempotency_key or len(idempotency_key) > 80:
        raise HTTPException(status_code=422, detail="A request id is required.")
    existing = s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.idempotency_key == idempotency_key))
    if existing is not None:
        return existing   # the same click delivered twice never creates a second episode
    show = owned_show(s, ctx, show_id)
    desc = str(data.get("description") or "").strip()
    if not 4 <= len(desc) <= 2000:
        raise HTTPException(status_code=422, detail="Describe the episode in 4-2000 characters.")
    length = data.get("length") if data.get("length") in F.LENGTHS else "standard"
    channel = None
    if channel_id:
        channel = get_owned(s, Channel, channel_id, ctx)
        if channel.status != "connected":
            raise HTTPException(status_code=409, detail="That channel is not connected. Reconnect it first.")
    BL.can_make_cartoon(s, platform, ctx.workspace_id).raise_if_denied()
    unreserved_open = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id,
                               GenerationJob.state.in_(BL.OPEN_JOB_STATES), GenerationJob.credit_state == "none", GenerationJob.kind == "cartoon")) or 0
    if unreserved_open >= BL.cartoon_allowance(s, platform, ctx.workspace_id)["remaining"]:
        raise HTTPException(status_code=403, detail={"code": "CREDITS", "message": "Your remaining Cartoon Studio episodes are already committed to queued episodes."})
    sub = BL.subscription_for(s, ctx.workspace_id)
    open_jobs = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id,
                                                                              GenerationJob.state.in_(BL.OPEN_JOB_STATES), GenerationJob.kind != "character")) or 0
    if open_jobs >= BL.queued_limit(platform, sub):
        raise HTTPException(status_code=429, detail={"code": "QUEUE_FULL", "message": "You already have the maximum number of videos waiting. Try again when one finishes."})
    title = str(data.get("title") or "").strip()[:100]
    video = Video(workspace_id=ctx.workspace_id, channel_id=channel.id if channel else None, title=(title or f"{show.title}: new episode")[:240],
                  status="generating")
    s.add(video)
    s.flush()
    ep = CartoonEpisode(workspace_id=ctx.workspace_id, show_id=show.id, video_id=video.id, title=title or None, description=desc,
                        scenes_text=str(data.get("scenesText") or "")[:4000] or None, length=length, created_by=ctx.user_id, created_at=platform.now())
    s.add(ep)
    s.flush()
    job = GenerationJob(workspace_id=ctx.workspace_id, kind="cartoon", channel_id=channel.id if channel else None, video_id=video.id,
                        requested_by=ctx.user_id, source="manual", idempotency_key=idempotency_key, priority=0, queued_at=platform.now(),
                        updated_at=platform.now(), completed_stages=[], cost_estimate={"meta": {"cartoon_episode_id": ep.id, "cartoon_show_id": show.id}})
    s.add(job)
    s.flush()
    ep.job_id = job.id
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Queued"))
    audit(s, "job.enqueued", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="job", target_id=job.id, details={"source": "cartoon"})
    return job


# ---------------------------------------------------------------- engine

class CartoonEngine:
    """Makes one Cartoon Studio episode for a 'cartoon' job (see the module docstring)."""

    def __init__(self, platform: Platform, repo_root: Path | None = None):
        from .config import REPO_ROOT

        self.platform = platform
        self.repo_root = Path(repo_root or REPO_ROOT)

    def _work(self, run: Any) -> Path:
        import re

        if not re.fullmatch(r"[0-9a-f-]{36}", run.workspace_id) or not re.fullmatch(r"[0-9a-f-]{36}", run.job_id):
            raise PermissionError("invalid workspace or job id")
        d = Path(self.platform.settings.work_root or "saas-work").resolve() / "tenants" / run.workspace_id / "cartoons" / run.job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _load(self, run: Any) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        with self.platform.db.session() as s:
            ep = s.get(CartoonEpisode, run.meta.get("cartoon_episode_id"))
            show = s.get(CartoonShow, ep.show_id) if ep is not None else None
            if ep is None or show is None or ep.workspace_id != run.workspace_id or show.workspace_id != run.workspace_id:
                raise PermissionError("cartoon episode not found for this workspace")
            rows = s.execute(select(CartoonEpisode.title, CartoonEpisode.summary).where(
                CartoonEpisode.show_id == show.id, CartoonEpisode.id != ep.id, CartoonEpisode.summary.is_not(None)).order_by(CartoonEpisode.created_at))
            previous = [{"title": t or "Earlier episode", "summary": x} for t, x in rows if x]
            episode = {"id": ep.id, "description": ep.description, "title": ep.title or "", "scenes_text": ep.scenes_text or "", "length": ep.length}
            return dict(show.bible or {}), episode, previous

    def _backend(self, run: Any) -> tuple[Any, Any]:
        """The platform's metered script model as the showrunner's backend, or (None, None) to use the offline writer."""
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.llm import LLMClient, RunBudget

        from .jobs import FactoryPipelineEngine

        root = FactoryPipelineEngine(self.platform, self.repo_root).workspace_root(run.workspace_id, ai_visuals=False)
        budget = RunBudget(CARTOON_SCRIPT_BUDGET)
        try:
            client = LLMClient(load_settings(root), role="script", allow_paid=True, run_budget=budget)
        except Exception as exc:  # noqa: BLE001 - no model configured: the offline writer still makes the episode
            run.log(f"cartoon script model unavailable ({type(exc).__name__}); using the offline writer")
            return None, budget

        def call(system: str, prompt: str, max_tokens: int) -> str:
            return client.generate(system, prompt, purpose="cartoon_script", json_mode=True, max_tokens=min(int(max_tokens), 6000), temperature=0.8)
        return call, budget

    def run(self, run: Any) -> Any:
        from scripts.cartoon_studio import facefree as F, llm

        from .jobs import EngineOutput, NeedsAttention

        work = self._work(run)
        script_file, project_file = work / "script.json", work / "project.json"
        with run.stage("STARTING", repeatable=True):
            bible, episode, previous = self._load(run)
        # Always entered as a paid stage, even with the script already written by an earlier attempt: it reserves the episode from
        # the allowance (no-op when already reserved) and runs the platform/add-on spend guards before anything else happens.
        with run.stage("SCRIPTING", paid=True, repeatable=True):
            if project_file.is_file():
                run.record_cost("cartoon_script", 0.0)   # written (and its cost recorded) by an earlier attempt
            else:
                call, budget = self._backend(run)
                llm.BACKEND = call
                try:
                    if not bible.get("developed"):
                        bible, note = F.develop(bible)
                        if note:
                            run.log(note)
                        self._save_bible(run, bible)
                    script = F.write_episode(bible, episode, tuple(previous))
                finally:
                    llm.BACKEND = None
                    run.record_cost("cartoon_script", round(budget.spent_usd, 6) if budget is not None else 0.0)
                if script.get("note"):
                    run.log(script["note"])
                try:
                    project = F.valid(F.build_project(bible, script))
                except ValueError as exc:
                    raise NeedsAttention("The episode script needs a change", "The written script could not be animated. Try again, or "
                                         "describe the episode differently.", [str(exc)]) from None
                script_file.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
                project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
        script = json.loads(script_file.read_text(encoding="utf-8"))
        project = json.loads(project_file.read_text(encoding="utf-8"))
        out = work / "episode.mp4"
        with run.stage("RENDERING", repeatable=True):
            stop = threading.Event()
            last = {"pct": -10}

            def progress(pct: int, label: str) -> None:
                if pct - last["pct"] >= 10:
                    last["pct"] = pct
                    run.log(f"{pct}% {label}")
                    try:
                        run.touch()
                    except Exception:
                        stop.set()   # canceled: the renderer stops at the next frame; the stage re-raises below
                        raise
            cache = Path(self.platform.settings.work_root or "saas-work").resolve() / "cartoon-cache"
            meta = F.render(project, out, cache_dir=cache, progress=progress, stop=stop)
        md = F.metadata(bible, script, project)
        (work / "metadata.json").write_text(json.dumps(md, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.platform.db.session() as s:
            ep = s.get(CartoonEpisode, run.meta.get("cartoon_episode_id"))
            if ep is not None and ep.workspace_id == run.workspace_id:
                ep.title, ep.summary = project["title"][:120], (script.get("summary") or "")[:2000]
        return EngineOutput(out, out.with_suffix(".png") if out.with_suffix(".png").is_file() else None, float(meta["duration"]),
                            title=project["title"], metadata_path=work / "metadata.json")

    def _save_bible(self, run: Any, bible: dict[str, Any]) -> None:
        with self.platform.db.session() as s:
            show = s.get(CartoonShow, (run.meta or {}).get("cartoon_show_id"))
            if show is not None and show.workspace_id == run.workspace_id and show.deleted_at is None:
                show.bible = bible
                show.updated_at = self.platform.now()


STALE_WORK_DAYS = 30   # a failed episode's script stays this long so Retry never pays for it twice


def sweep_work(platform: Platform) -> dict[str, int]:
    """Worker housekeeping (only the worker mounts the work folder): removes the local files of deleted workspaces (all of
    tenants/<id>), and cartoon work folders whose job is finished, dropped, gone, or failed more than STALE_WORK_DAYS ago."""
    import re
    from datetime import timedelta, timezone

    from .models import Workspace

    base = Path(platform.settings.work_root or "saas-work").resolve() / "tenants"
    out = {"workspaces": 0, "episodes": 0}
    if not base.is_dir():
        return out
    cutoff = platform.now() - timedelta(days=STALE_WORK_DAYS)
    with platform.db.session() as s:
        for wdir in base.iterdir():
            if not (wdir.is_dir() and re.fullmatch(r"[0-9a-f-]{36}", wdir.name)):
                continue
            ws = s.get(Workspace, wdir.name)
            if ws is None or ws.status == "deleted":
                shutil.rmtree(wdir, ignore_errors=True)
                out["workspaces"] += 1
                continue
            cdir = wdir / "cartoons"
            for jdir in (cdir.iterdir() if cdir.is_dir() else []):
                if not re.fullmatch(r"[0-9a-f-]{36}", jdir.name):
                    continue
                job = s.get(GenerationJob, jdir.name)
                if job is not None and job.workspace_id != ws.id:
                    continue
                when = job.finished_at or job.updated_at if job is not None else None
                if when is not None and when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if (job is None or job.state in ("READY", "CANCELED")
                        or (job.state in ("FAILED", "NEEDS_ATTENTION") and when is not None and when < cutoff)):
                    shutil.rmtree(jdir, ignore_errors=True)
                    out["episodes"] += 1
    return out


def cleanup_work(platform: Platform, workspace_id: str, job_id: str) -> None:
    """Remove a finished job's work directory (the video is in storage by then)."""
    d = Path(platform.settings.work_root or "saas-work").resolve() / "tenants" / workspace_id / "cartoons" / job_id
    shutil.rmtree(d, ignore_errors=True)
