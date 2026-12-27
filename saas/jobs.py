"""Generation jobs: enqueue -> claim -> run (existing factory engine) -> store outputs -> READY, with leases, attempts and credits.

Queue: the database (PostgreSQL in SaaS). Claiming is an atomic conditional UPDATE (state='QUEUED' -> 'STARTING') so two workers can
never take the same job; every later write is conditional on the claim's attempt_id, so a worker whose lease was recovered can no
longer change the job. Redis is NOT required (a Redis adapter is NOT IMPLEMENTED; the interface is DBJobQueue.claim/complete).

Idempotency / no double paid work:
  * paid_stage_in_flight is committed BEFORE a paid stage starts and cleared after it finishes. If a worker dies while it is set, the
    job goes to NEEDS_ATTENTION ("may have been charged") and is NEVER retried automatically.
  * infrastructure failures outside paid calls are retried automatically up to JOB_MAX_ATTEMPTS (the factory pipeline resumes at
    the failed stage and caches paid responses).
  * the per-workspace concurrency limit and maintenance mode are enforced at claim time; entitlements are re-checked before running.
"""

from __future__ import annotations

import json
import os
import socket
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import billing as BL
from .models import Channel, GenerationJob, JobEvent, Topic, UsageLedger, Video, WorkerHeartbeat, Workspace
from . import email as EM
from .platform import Platform, audit, notify
from .security import redact
from .storage import store_file
from .tenancy import TenantContext, get_owned

STAGES = ("STARTING", "RESEARCHING", "SCRIPTING", "NARRATION", "VISUALS", "RENDERING", "QC")
TERMINAL = ("READY", "FAILED", "CANCELED", "NEEDS_ATTENTION")
FRIENDLY = {"QUEUED": "Queued", "STARTING": "Preparing", "RESEARCHING": "Researching", "SCRIPTING": "Writing", "NARRATION": "Creating narration",
            "VISUALS": "Finding visuals", "RENDERING": "Rendering", "QC": "Checking quality", "READY": "Ready", "NEEDS_ATTENTION": "Needs your attention",
            "FAILED": "Failed", "CANCELED": "Canceled", "PUBLISHING": "Posting to YouTube"}


class JobCancelled(Exception):
    pass


class NeedsAttention(Exception):
    def __init__(self, title: str, message: str, reasons: list[str] | None = None, *, return_credit: bool = False):
        super().__init__(title)
        self.title, self.message, self.reasons = title, message, reasons or []
        self.return_credit = return_credit   # stopped before any script/voice/video work: the customer got nothing for it


class InfrastructureError(Exception):
    """Retryable failure that happened outside any paid provider call (storage hiccup, worker resource issue...)."""


class PlatformCapReached(Exception):
    """Internal platform cost cap reached: the job waits; the customer's credit is not touched."""


class LostLease(Exception):
    pass


# ---------------------------------------------------------------- enqueue / cancel / retry (API side)

def enqueue_generation(s: Session, platform: Platform, ctx: TenantContext, *, topic_id: str, channel_id: str | None, idempotency_key: str,
                       source: str = "manual", automation_profile_id: str | None = None, priority: int | None = None) -> GenerationJob:
    if not idempotency_key or len(idempotency_key) > 80:
        raise HTTPException(status_code=422, detail="A request id is required.")
    existing = s.scalar(select(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id, GenerationJob.idempotency_key == idempotency_key))
    if existing is not None:
        return existing  # the same click delivered twice never creates a second job
    topic = get_owned(s, Topic, topic_id, ctx)
    channel = None
    if channel_id:
        channel = get_owned(s, Channel, channel_id, ctx)
        if channel.status != "connected":
            raise HTTPException(status_code=409, detail="That channel is not connected. Reconnect it first.")
    BL.can_generate_video(s, platform, ctx.workspace_id).raise_if_denied()
    sub = BL.subscription_for(s, ctx.workspace_id)
    ent = BL.entitlements(platform, sub)
    open_jobs = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id,
                                                                              GenerationJob.state.in_(BL.OPEN_JOB_STATES), GenerationJob.kind != "character")) or 0
    unreserved_open = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == ctx.workspace_id,
                               GenerationJob.state.in_(BL.OPEN_JOB_STATES), GenerationJob.credit_state.in_(("none", "released")), GenerationJob.kind == "generate")) or 0
    if BL.credits_used(s, ctx.workspace_id, BL.period_key(sub, platform.now())) + unreserved_open >= int(ent.limits["videos_per_month"]) + BL.bonus_balance(s, ctx.workspace_id):
        raise HTTPException(status_code=403, detail={"code": "CREDITS", "message": "Your remaining video credits are already committed to queued videos."})
    if open_jobs >= BL.queued_limit(platform, sub):
        raise HTTPException(status_code=429, detail={"code": "QUEUE_FULL", "message": "You already have the maximum number of videos waiting. Try again when one finishes."})
    video = Video(workspace_id=ctx.workspace_id, topic_id=topic.id, channel_id=channel.id if channel else None, title=topic.title, status="generating")
    s.add(video)
    s.flush()
    job = GenerationJob(workspace_id=ctx.workspace_id, kind="generate", topic_id=topic.id, channel_id=channel.id if channel else None, video_id=video.id,
                        requested_by=ctx.user_id, source=source, automation_profile_id=automation_profile_id, idempotency_key=idempotency_key,
                        priority=priority if priority is not None else (10 if ent.features.get("priority_queue") else 0), queued_at=platform.now(),
                        updated_at=platform.now(), completed_stages=[])
    s.add(job)
    from scripts.youtube_factory.core.classify import customer_type, resolve_domain

    # a type that doesn't fit the title or the channel never stops a video: the right one is found and shown on the topic
    topic.domain = customer_type(resolve_domain(topic.domain, topic.title, channel.domain_profile if channel else None))
    topic.status = "in_production"
    s.flush()
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Queued"))
    audit(s, "job.enqueued", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="job", target_id=job.id, details={"source": source})
    return job


def cancel_job(s: Session, platform: Platform, ctx: TenantContext, job_id: str) -> GenerationJob:
    job = get_owned(s, GenerationJob, job_id, ctx)
    if job.state in TERMINAL:
        raise HTTPException(status_code=409, detail="This job has already finished.")
    if job.state == "QUEUED":
        _finish(s, platform, job, "CANCELED", "Canceled before it started.")
        BL.release_credit(s, platform, job, "canceled before start")
    else:
        job.cancel_requested = True   # best effort: honored at the next stage boundary; never mid paid call
        s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state=job.state, message="Cancellation requested"))
    audit(s, "job.cancel", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="job", target_id=job.id)
    return job


def retry_job(s: Session, platform: Platform, ctx: TenantContext, job_id: str) -> GenerationJob:
    job = get_owned(s, GenerationJob, job_id, ctx)
    if job.state not in ("NEEDS_ATTENTION", "FAILED"):
        raise HTTPException(status_code=409, detail="Only stopped jobs can be retried.")
    if job.kind == "publish":
        raise HTTPException(status_code=409, detail="Uploads with an uncertain result are never retried automatically. Check YouTube first.")
    if job.kind == "edit":
        raise HTTPException(status_code=409, detail="Open the video and save your scene changes again.")
    if job.credit_state not in ("reserved", "committed"):
        (BL.can_make_cartoon if job.kind == "cartoon" else BL.can_generate_video)(s, platform, ctx.workspace_id).raise_if_denied()
    job.state, job.lease_owner, job.lease_expires_at, job.paid_stage_in_flight = "QUEUED", None, None, None
    job.cancel_requested, job.public_message, job.finished_at, job.updated_at = False, None, None, platform.now()
    if job.video_id:
        v = s.get(Video, job.video_id)
        if v is not None:
            v.status = "generating"
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Retry requested"))
    return job


def drop_job(s: Session, platform: Platform, ctx: TenantContext, job_id: str) -> GenerationJob:
    """The customer gives up on a stopped video: its credit comes back (the provider cost already spent still counts toward the
    monthly spend cap) and the topic can be used again. Try again stays the way to keep the work done so far."""
    job = get_owned(s, GenerationJob, job_id, ctx)
    if job.kind not in ("generate", "cartoon") or job.state not in ("NEEDS_ATTENTION", "FAILED"):
        raise HTTPException(status_code=409, detail="Only a stopped video can be dropped.")
    pre = "CARTOON_EPISODE" if job.kind == "cartoon" else "VIDEO_GENERATION"
    if job.credit_state == "reserved":
        BL.release_credit(s, platform, job, "dropped by the customer after a stop")
    elif job.credit_state == "committed":
        BL.ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type=f"{pre}_RELEASED", idempotency_key=f"drop:{job.id}",
                  reason="dropped by the customer after a stop", pkey=BL.job_period(s, job.id, pre))
        job.credit_state = "released"
    _finish(s, platform, job, "CANCELED", "Dropped. Your cartoon episode was returned." if job.kind == "cartoon" else "Dropped. Your video credit was returned.")
    if job.topic_id:
        t = s.get(Topic, job.topic_id)
        if t is not None and t.workspace_id == job.workspace_id and t.status == "in_production":
            t.status = "ready"
    audit(s, "job.drop", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="job", target_id=job.id)
    return job


def public_job(job: GenerationJob, title: str | None = None) -> dict[str, Any]:
    """`title` is the topic's title, so the customer can tell their jobs apart (None when the topic was deleted)."""
    stages = list(STAGES[1:])
    done = set(job.completed_stages or [])
    return {"id": job.id, "kind": job.kind, "state": job.state, "label": FRIENDLY.get(job.state, job.state.title()), "title": title, "videoId": job.video_id,
            "topicId": job.topic_id, "channelId": job.channel_id, "source": job.source, "queuedAt": job.queued_at, "startedAt": job.started_at,
            "finishedAt": job.finished_at, "message": job.public_message, "cancelRequested": job.cancel_requested,
            "steps": [{"key": st, "label": FRIENDLY[st], "state": "done" if st in done else ("active" if st == job.state else "pending")} for st in stages]}


# ---------------------------------------------------------------- engine interface

@dataclass
class EngineOutput:
    video_path: Path
    thumbnail_path: Path | None
    duration_seconds: float | None
    title: str | None = None
    costs: dict[str, float | None] = field(default_factory=dict)   # internal estimate; None = unknown
    metadata_path: Path | None = None   # factory metadata.json (titles, description with chapters/sources, tags) for the download package
    captions_path: Path | None = None   # captions.srt timed from the narration (2026-11-18)
    shorts: list[tuple[Path, str]] = field(default_factory=list)   # (vertical mp4, title) cut from the video (2026-11-19)
    scenes_path: Path | None = None   # the scene list Edit Scene shows (2026-12-19, scene_edits.scene_list)


class Engine(Protocol):
    def run(self, run: "JobRun") -> EngineOutput: ...


class JobRun:
    """What an engine sees: tenant-bound job data plus stage/cancel/lease/cost hooks. Every DB write is conditional on attempt_id."""

    def __init__(self, platform: Platform, job_id: str, attempt_id: str, worker_id: str):
        self.platform, self.job_id, self.attempt_id, self.worker_id = platform, job_id, attempt_id, worker_id
        with platform.db.session() as s:
            job = s.get(GenerationJob, job_id)
            topic = s.get(Topic, job.topic_id) if job.topic_id else None
            channel = s.get(Channel, job.channel_id) if job.channel_id else None
            if topic is not None and topic.workspace_id != job.workspace_id or channel is not None and channel.workspace_id != job.workspace_id:
                raise PermissionError("cross-tenant job data blocked")
            self.workspace_id = job.workspace_id
            self.topic_title = topic.title if topic else ""
            self.topic_notes = topic.notes if topic else ""
            from scripts.youtube_factory.core.classify import resolve_domain

            # "Automotive" means car repair to the factory; other car topics (records, how it works, history) use the "cars" profile
            self.domain = resolve_domain(topic.domain if topic else None, self.topic_title, channel.domain_profile if channel else None)
            self.meta: dict[str, Any] = dict((job.cost_estimate or {}).get("meta") or {})
            self.completed = set(job.completed_stages or [])
            self.ai_visuals_allowed = BL.can_use_ai_visuals(s, platform, job.workspace_id).ok
            from .characters import character_for_job

            self.character = character_for_job(platform, s, job.workspace_id, topic.character_id if topic else None) if self.ai_visuals_allowed else None
            self.clip_model = (topic.clip_model if topic else None) or None
            ws = s.get(Workspace, job.workspace_id)
            self.style = (topic.style if topic else None) or None   # NULL: FaceFree picks a look the workspace has not used lately
            self.design = (topic.design if topic else None) or None   # the customer's own colours, fonts and layout on top of it
            if not self.style and not self.design:   # nothing picked for this video: the workspace's default design, if it has one
                saved = (ws.designs if ws else None) or {}
                mine = next((d for d in saved.get("saved") or [] if d.get("id") == saved.get("defaultId")), None)
                if mine:
                    self.style, self.design = mine.get("style") or None, mine.get("design") or None
            self.voice = (topic.voice if topic else None) or (ws.voice if ws else None) or None   # NULL: the default narrator
            self.pace = (topic.pace if topic else None) or (ws.pace if ws else None) or None
            from scripts.youtube_factory.core.voices import PREMIUM_DEFAULT, PREMIUM_STORY_DEFAULT, is_premium

            self.premium_voice = BL.can_use_premium_voice(s, platform, job.workspace_id).ok
            if is_premium(self.voice) and not self.premium_voice:
                self.voice = None   # plan changed since the voice was picked: the standard narrator, never a charge outside the plan
            from scripts.youtube_factory.core.formats import effective_format, normalize

            from .footage import footage_for_topic

            # 2026-11-28: the video type the customer picked, or the one the title asks for; commentary needs their footage
            self.footage_ids = [f.id for f in footage_for_topic(s, job.workspace_id, topic.id)] if topic else []
            self.requested_format = normalize(topic.format if topic else None, self.topic_title)
            self.format = effective_format(self.requested_format, has_footage=bool(self.footage_ids))
            # 2026-12-17: the customer's clips in a normal video: "both" (theirs + FaceFree's picks) or "mine"; uploads alone mean "both"
            self.clip_source = ((topic.clip_source if topic else None) or "both") if self.footage_ids and self.format != "commentary" else None
            if self.clip_source and not BL.can_upload_footage(s, platform, job.workspace_id).ok:
                self.clip_source = None   # plan changed since the clips were uploaded: FaceFree picks every clip, as for everyone else
            if self.format == "story" and not (topic and topic.voice):   # a story sounds best told slowly by the storyteller narrator
                self.voice = self.voice if (ws and ws.voice) else (PREMIUM_STORY_DEFAULT if self.premium_voice else "kokoro:bm_fable")
                self.pace = (topic.pace if topic else None) or "relaxed"
            if not self.voice and self.premium_voice:   # paid plans sound like a real narrator unless the customer picked otherwise
                self.voice = PREMIUM_DEFAULT
            # 2026-12-11: background music: the topic's pick, else the workspace default, else "auto" (by video type)
            self.music = (topic.music if topic else None) or (ws.music if ws else None) or None
        self.costs: dict[str, float | None] = {}
        self.logs: list[str] = []

    def _job(self, s: Session) -> GenerationJob:
        job = s.get(GenerationJob, self.job_id)
        if job is None or job.attempt_id != self.attempt_id or job.lease_owner != self.worker_id:
            raise LostLease("this worker no longer owns the job")
        return job

    def narration_for(self, root: Path, project: Any) -> dict[str, Any]:
        """topic.json "narration" for this video: the chosen narrator and pace; a cloned voice's sample is copied into the tenant work dir."""
        from scripts.youtube_factory.core.voices import narration_override

        from .voices import sample_for_job

        with self.platform.db.session() as s:
            sample = sample_for_job(s, self.platform, self.workspace_id, self.voice, root / "voices")
        if str(self.voice or "").startswith("clone:") and sample is None:
            self.log("Your own voice isn't available for this video (deleted, or not in your plan), so the standard narrator is used")
        out = narration_override(self.voice, self.pace, clone_sample=str(sample) if sample else None)
        if out.get("engine") in ("fal_chatterbox", "fal_elevenlabs"):
            out["spend_file"] = str(project.dir / VOICE_SPEND_FILE)
        return out

    def with_music(self, topic_json: dict[str, Any]) -> dict[str, Any]:
        """topic.json with this video's "music" (music.music_spec), or without the key for no music. Chosen when the video is made, so a
        retried video uses the current setting."""
        from scripts.youtube_factory.music import music_spec

        out = {k: v for k, v in topic_json.items() if k != "music"}
        spec = music_spec(self.music, fmt=self.format, domain=self.domain)
        if spec:
            out["music"] = spec
        return out

    def prepare_footage(self, settings: Any, project: Any) -> dict[str, Any]:
        """Commentary videos: the topic's uploaded footage copied to the work dir, its highlights found and described (footage.py)."""
        from scripts.youtube_factory.footage import prepare_commentary

        from .footage import fetch_for_job

        root = Path(settings.root)
        with self.platform.db.session() as s:
            files = fetch_for_job(s, self.platform, self.workspace_id, self.footage_ids, root / "footage" / project.slug)
        if not files:
            raise NeedsAttention("Footage missing", "The footage for this topic was deleted before the video was made. Upload it again, "
                                 "then try again.", ["no footage files"], return_credit=True)
        llm = None
        try:
            from dataclasses import replace

            from scripts.youtube_factory.phase3.llm import LLMClient, RunBudget

            st = settings
            if st.llm_provider in ("", "none") and st.script_provider == "openai_compatible":
                st = replace(st, llm_provider="openai_compatible", llm_model=st.research_model)
            if st.llm_provider == "openai_compatible":
                llm = LLMClient(st, audit_dir=project.dir / "logs", allow_paid=True, run_budget=RunBudget(cap_usd=0.25))
        except Exception as exc:  # noqa: BLE001 - without descriptions the writer comments on timings only
            self.log(f"footage descriptions unavailable ({type(exc).__name__})")
        try:
            data = prepare_commentary(project, files, llm=llm, progress=self.log)
        except ValueError as exc:
            raise NeedsAttention("Footage can't be used", "FaceFree couldn't read usable video from your upload. Try an MP4 recording.",
                                 [str(exc)], return_credit=True) from exc
        self.log(f"Watching your footage: {len(data['highlights'])} highlight(s) picked")
        return data

    def prepare_user_clips(self, settings: Any, project: Any) -> None:
        """Normal videos with the customer's own clips: the files copied to the work dir and footage/clips.json written (user_clips.py).
        Without clips (none uploaded, deleted, or no longer in the plan) any clips.json from an earlier attempt is removed."""
        from scripts.youtube_factory.user_clips import prepare_clips

        from .footage import fetch_clips_for_job

        pairs = []
        if self.clip_source:
            with self.platform.db.session() as s:
                pairs = [{"file": str(path), "label": f.label, "name": f.name}
                         for f, path in fetch_clips_for_job(s, self.platform, self.workspace_id, self.footage_ids, Path(settings.root) / "footage" / project.slug)]
            if not pairs:
                self.log("Your clips for this topic were deleted, so FaceFree picks every clip")
        data = prepare_clips(project, pairs, self.clip_source or "both", progress=self.log)
        if not data:
            self.clip_source = None

    def character_for(self, root: Path) -> dict[str, Any] | None:
        """The topic's recurring character with its reference image copied into the tenant work dir (Pro), or None."""
        if not self.character:
            return None
        from .characters import fetch_reference

        return {**self.character, "reference": fetch_reference(self.platform, self.character, root / "characters")}

    def clip_plan(self, policy: dict[str, Any]) -> dict[str, Any]:
        """{"model", "max_clips", "budget"} for this video's AI clips, or {"skip": reason}. Read when clips are about to run (the
        allowance and the daily cap move while a video is made): plan entitlement, the topic's choice, the monthly allowance,
        the platform's daily clip cap and the customer's monthly spend cap all bound it."""
        from scripts.youtube_factory.visuals.ai_clips import MAX_CLIPS_PER_VIDEO, clip_cfg, clip_cost

        cfg = clip_cfg(policy)
        model = self.clip_model or cfg.get("default_model") or "kling"
        if model == "none":
            return {"skip": "the topic has AI clips turned off"}
        m = (cfg.get("models") or {}).get(model)
        if not m:
            return {"skip": f"unknown clip model {model!r}"}
        with self.platform.db.session() as s:
            ok = BL.can_use_ai_clips(s, self.platform, self.workspace_id)
            if not ok.ok:
                return {"skip": ok.reason}
            allowance = BL.clip_allowance(s, self.platform, self.workspace_id)
            today = BL.ai_clip_budget_today(s, self.platform)
            sub = BL.subscription_for(s, self.workspace_id)
            cap = float(BL.entitlements(self.platform, sub).limits.get("max_spend_usd_per_month") or 0)
            left = cap - BL.conservative_spend(s, self.platform, BL._period_start(sub, self.platform.now()), self.workspace_id) if cap else float("inf")
        price, units = clip_cost(m), int(m.get("units_per_clip", 1))
        n = min(MAX_CLIPS_PER_VIDEO, allowance["remaining"] // max(1, units))
        budget = round(min(n * price, today, max(0.0, left)), 4)
        n = min(n, int((budget + 1e-9) // price) if price > 0 else 0)
        if n <= 0:
            why = ("no AI clips left this billing period" if allowance["remaining"] < units else
                   "the daily AI clip limit is reached" if today < price else "the monthly spend limit is reached")
            return {"skip": why}
        return {"model": model, "max_clips": n, "budget": budget, "units_per_clip": units}

    def record_clips(self, model: str, units: int, usd: float) -> None:
        """Clips count against the allowance and the spend caps as soon as they were submitted, even if the video stops later."""
        if units <= 0 and usd <= 0:
            return
        with self.platform.db.session() as s:
            job = self._job(s)
            BL.ledger(s, self.platform, workspace_id=job.workspace_id, job_id=job.id, event_type="AI_CLIP_UNITS", unit="clip", quantity=units,
                      idempotency_key=f"clips:{job.id}:{self.attempt_id}", reason=f"{model} AI clips")
            key = f"clipcost:{job.id}:{self.attempt_id}"
            if BL.ledger(s, self.platform, workspace_id=job.workspace_id, job_id=job.id, event_type="PLATFORM_COST", unit="usd", quantity=usd, cost_usd=usd,
                         idempotency_key=key, reason=f"{model} AI clips (configured price)"):
                s.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == key)).cost_breakdown = {"ai_clip": usd}

    def alert(self, kind: str, detail: str, key: str) -> None:
        with self.platform.db.session() as s:
            EM.operator_alert(s, self.platform, kind, detail, key=key)

    def log(self, line: str) -> None:
        self.logs.append(str(redact(str(line)))[:500])

    def touch(self) -> None:
        with self.platform.db.session() as s:
            job = self._job(s)
            job.lease_expires_at = self.platform.now() + timedelta(seconds=self.platform.settings.job_lease_seconds)
            if job.cancel_requested:
                raise JobCancelled()

    def save_meta(self, **values: Any) -> None:
        self.meta.update(values)
        with self.platform.db.session() as s:
            job = self._job(s)
            job.cost_estimate = {**(job.cost_estimate or {}), "meta": self.meta}

    @contextmanager
    def stage(self, name: str, *, paid: bool = False, repeatable: bool = False) -> Iterator[bool]:
        if name not in STAGES:
            raise ValueError(name)
        if name in self.completed and not repeatable:
            yield False
            return
        with self.platform.db.session() as s:
            job = self._job(s)
            if job.cancel_requested:
                raise JobCancelled()
            if paid:
                blocked = BL.paid_work_blocked(s, self.platform, job)
                if blocked:
                    raise PlatformCapReached(blocked)
                BL.reserve_credit(s, self.platform, job)    # credit is consumed only when paid production actually starts
                job.paid_stage_in_flight = name
            job.state, job.updated_at = name, self.platform.now()
            job.lease_expires_at = self.platform.now() + timedelta(seconds=self.platform.settings.job_lease_seconds)
            s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state=name, message=FRIENDLY[name], attempt_id=self.attempt_id, worker_id=self.worker_id))
        yield True
        with self.platform.db.session() as s:
            job = self._job(s)
            done = list(job.completed_stages or [])
            if name not in done:
                done.append(name)
            job.completed_stages = done
            job.paid_stage_in_flight = None
            self.completed.add(name)

    def record_cost(self, kind: str, usd: float | None) -> None:
        """Internal cost estimate. None means UNKNOWN and stays unknown (never replaced by a guess)."""
        if usd is None or (kind in self.costs and self.costs[kind] is None):
            self.costs[kind] = None
        else:
            self.costs[kind] = round((self.costs.get(kind) or 0.0) + float(usd), 6)


# ---------------------------------------------------------------- queue + worker

PINNED_KINDS = ("generate", "cartoon", "edit")   # these keep or use work files (project folders, half-made episodes) on the server that ran them


def pinned_host(job: GenerationJob) -> str | None:
    """The render server holding this job's work files, or None when it can start anywhere. Jobs from before multi-server
    (attempt > 0, no work_host recorded) ran on the original server, "main"."""
    if job.kind not in PINNED_KINDS:
        return None
    meta = (job.cost_estimate or {}).get("meta") or {}
    return meta.get("work_host") or ("main" if (job.attempt or 0) > 0 else None)


def live_hosts(s: Session, platform: Platform, minutes: int) -> set[str]:
    """Render servers with a worker heartbeat in the last `minutes`."""
    cutoff = platform.now() - timedelta(minutes=minutes)
    out = set()
    for hb in s.scalars(select(WorkerHeartbeat).where(WorkerHeartbeat.kind == "worker")):
        seen = hb.last_seen if hb.last_seen.tzinfo else hb.last_seen.replace(tzinfo=cutoff.tzinfo)
        if seen > cutoff:
            out.add(((hb.info or {}).get("host")) or "main")
    return out


class DBJobQueue:
    def __init__(self, platform: Platform):
        self.platform = platform

    def claim(self, worker_id: str, host: str | None = None, kinds: list[str] | None = None) -> tuple[str, str] | None:
        """Claims the next QUEUED job this worker may run. A job whose work files live on another render server waits for that
        server, unless the server has been silent for WORK_HOST_TAKEOVER_MINUTES: then it starts over here (nothing on the silent
        server can be reached, so research, script and visuals are made again; the credit is still used only once)."""
        p = self.platform
        host = host or p.settings.worker_host
        kinds = kinds if kinds is not None else p.settings.worker_job_kinds
        with p.db.session() as s:
            if p.maintenance(s).get("enabled"):
                return None   # maintenance: running jobs finish, queued jobs wait
            cap = p.settings.beta_max_concurrent_jobs
            if cap and (s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.state.in_(BL.ACTIVE_JOB_STATES))) or 0) >= cap:
                return None   # private-beta capacity cap (all workspaces together)
            now = p.now()
            q = select(GenerationJob).where(
                GenerationJob.state == "QUEUED", GenerationJob.cancel_requested.is_(False),
                (GenerationJob.not_before.is_(None)) | (GenerationJob.not_before <= now))
            if kinds:
                q = q.where(GenerationJob.kind.in_(kinds))
            cands = s.scalars(q.order_by(GenerationJob.priority.desc(), GenerationJob.queued_at).limit(25)).all()
            cartoons_running = None
            alive = None
            for job in cands:
                job_id, ws, kind = job.id, job.workspace_id, job.kind
                pin = pinned_host(job)
                takeover = False
                if pin and pin != host:
                    if alive is None:
                        alive = live_hosts(s, p, p.settings.work_host_takeover_minutes)
                    if pin in alive:
                        continue          # its files are on a working server: let that server finish it
                    takeover = True
                if not BL.can_start_job(s, p, ws).ok:
                    continue
                if kind == "cartoon":   # CPU-heavy renders on the shared worker: at most platform_max_concurrent_cartoons at once
                    if cartoons_running is None:
                        cartoons_running = s.scalar(select(func.count()).select_from(GenerationJob).where(
                            GenerationJob.kind == "cartoon", GenerationJob.state.in_(BL.ACTIVE_JOB_STATES))) or 0
                    if cartoons_running >= p.settings.platform_max_concurrent_cartoons:
                        continue
                attempt_id = str(uuid.uuid4())
                res = s.execute(update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.state == "QUEUED").values(
                    state="STARTING", lease_owner=worker_id, attempt_id=attempt_id, attempt=GenerationJob.attempt + 1,
                    lease_expires_at=now + timedelta(seconds=p.settings.job_lease_seconds), started_at=func.coalesce(GenerationJob.started_at, now),
                    updated_at=now))
                if res.rowcount == 1:
                    if kind in PINNED_KINDS:
                        s.refresh(job)
                        meta = dict((job.cost_estimate or {}).get("meta") or {})
                        if takeover and kind != "edit":   # the old server's files can't be reached: begin this video again from the start
                            meta = {k: v for k, v in meta.items() if k == "cartoon_episode_id"}
                            job.completed_stages = []
                            s.add(JobEvent(job_id=job_id, workspace_id=ws, state="STARTING", attempt_id=attempt_id, worker_id=worker_id,
                                           message="Moved to another render server; starting over"))
                        meta["work_host"] = host
                        job.cost_estimate = {**(job.cost_estimate or {}), "meta": meta}
                    s.add(JobEvent(job_id=job_id, workspace_id=ws, state="STARTING", message="Preparing", attempt_id=attempt_id, worker_id=worker_id))
                    return job_id, attempt_id
        return None


def _finish(s: Session, platform: Platform, job: GenerationJob, state: str, message: str, internal: str | None = None) -> None:
    job.state, job.public_message, job.finished_at, job.updated_at = state, message[:500], platform.now(), platform.now()
    job.lease_owner, job.lease_expires_at = None, None
    if internal:
        job.internal_error = str(redact(internal))[:4000]
    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state=state, message=message[:500], attempt_id=job.attempt_id))
    if job.video_id:
        v = s.get(Video, job.video_id)
        if v is not None and job.kind in ("generate", "cartoon"):
            v.status = {"READY": "ready", "NEEDS_ATTENTION": "needs_attention", "FAILED": "failed", "CANCELED": "failed"}.get(state, v.status)


@contextmanager
def lease_keeper(platform: Platform, job_id: str, attempt_id: str, worker_id: str, interval: float | None = None) -> Iterator[None]:
    """Extends the job lease in the background while a long stage (a render can take many minutes) runs, so stale-job recovery never
    mistakes a live job for a crashed one. Every extension is conditional on this attempt still owning the job."""
    import threading

    stop = threading.Event()
    every = interval if interval is not None else max(5.0, platform.settings.job_lease_seconds / 3)

    def beat() -> None:
        while not stop.wait(every):
            try:
                with platform.db.session() as s:
                    s.execute(update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.attempt_id == attempt_id,
                                                          GenerationJob.lease_owner == worker_id).values(
                        lease_expires_at=platform.now() + timedelta(seconds=platform.settings.job_lease_seconds)))
                    hb = s.get(WorkerHeartbeat, worker_id)
                    if hb is not None:
                        hb.last_seen = platform.now()
            except Exception:  # noqa: BLE001 - a missed beat is recovered by the next one
                pass

    t = threading.Thread(target=beat, daemon=True, name=f"ytf-lease-{job_id[:8]}")
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(timeout=5)


class Worker:
    def __init__(self, platform: Platform, worker_id: str | None = None):
        self.platform = platform
        self.host = platform.settings.worker_host
        self.worker_id = worker_id or f"worker-{self.host}-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"[:80]
        self.queue = DBJobQueue(platform)

    def heartbeat(self, job_id: str | None = None) -> None:
        with self.platform.db.session() as s:
            hb = s.get(WorkerHeartbeat, self.worker_id)
            info = {"host": self.host, "kinds": list(self.platform.settings.worker_job_kinds) or ["all"]}
            if hb is None:
                s.add(WorkerHeartbeat(worker_id=self.worker_id, kind="worker", last_seen=self.platform.now(), current_job_id=job_id, info=info))
            else:
                hb.last_seen, hb.current_job_id, hb.info = self.platform.now(), job_id, info

    def recover_stale(self) -> list[str]:
        """Jobs whose lease expired (worker crashed / was killed)."""
        p = self.platform
        out = []
        with p.db.session() as s:
            stale = s.scalars(select(GenerationJob).where(GenerationJob.state.in_(BL.ACTIVE_JOB_STATES), GenerationJob.lease_expires_at.is_not(None),
                                                          GenerationJob.lease_expires_at < p.now())).all()
            for job in stale:
                out.append(job.id)
                if job.kind == "publish":
                    from .publishing import attempt_for_job, mark_interrupted

                    if job.paid_stage_in_flight == "UPLOAD":
                        _finish(s, p, job, "NEEDS_ATTENTION", "The upload was interrupted and its result is uncertain. Reconcile it before trying again.",
                                "worker lease expired during upload")
                        mark_interrupted(s, p, job)
                        v = s.get(Video, job.video_id) if job.video_id else None
                        if v is not None:
                            v.status = "publish_unknown"
                    else:   # nothing was sent yet (validation only): safe to run again
                        job.state, job.lease_owner, job.lease_expires_at = "QUEUED", None, None
                        att = attempt_for_job(s, job)
                        if att is not None and att.state == "VALIDATING":
                            att.state = "QUEUED"
                    continue
                if job.kind == "character":   # never redrawn automatically: the image request may already have been billed
                    from .characters import mark_failed

                    _finish(s, p, job, "FAILED", "Drawing the character was interrupted. You can try again.", "worker lease expired")
                    mark_failed(s, job, "Drawing was interrupted. Try again.")
                    continue
                if job.paid_stage_in_flight:
                    _finish(s, p, job, "NEEDS_ATTENTION", "The video stopped during a paid step. It was not restarted automatically so nothing is charged twice. "
                            "Your credit was returned. You can try again.", f"lease expired during paid stage {job.paid_stage_in_flight}")
                    BL.return_credit(s, p, job, "stopped: paid stage interrupted")
                    job.paid_stage_in_flight = None
                elif job.attempt >= p.settings.job_max_attempts:
                    _finish(s, p, job, "FAILED", "We could not finish this video because of a temporary problem on our side. Your credit was returned.",
                            "max attempts after worker interruptions")
                    BL.release_credit(s, p, job, "infrastructure failure")
                else:
                    job.state, job.lease_owner, job.lease_expires_at, job.updated_at = "QUEUED", None, None, p.now()
                    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Restarting after an interruption"))
        return out

    def run_once(self) -> str | None:
        self.recover_stale()
        claimed = self.queue.claim(self.worker_id, self.host, self.platform.settings.worker_job_kinds)
        self.heartbeat(claimed[0] if claimed else None)
        if not claimed:
            return None
        job_id, attempt_id = claimed
        with self.platform.db.session() as s:
            kind = s.get(GenerationJob, job_id).kind
        try:
            with lease_keeper(self.platform, job_id, attempt_id, self.worker_id):
                if kind == "publish":
                    from .publishing import execute_publish

                    execute_publish(self.platform, job_id, attempt_id, self.worker_id)
                elif kind == "character":
                    from .characters import execute_character_job

                    execute_character_job(self.platform, job_id, attempt_id, self.worker_id)
                elif kind == "edit":   # Edit Scene: render a finished video again with the customer's changes (saas/scene_edit.py)
                    from .scene_edit import execute_edit

                    execute_edit(self.platform, job_id, attempt_id, self.worker_id)
                elif kind == "cartoon":
                    from .cartoons import CartoonEngine

                    factory = self.platform.cartoon_engine_factory
                    self.execute(job_id, attempt_id, engine=factory() if factory else CartoonEngine(self.platform))
                    with self.platform.db.session() as s:
                        done = s.get(GenerationJob, job_id)
                        if done is not None and done.state == "READY":   # the episode is in storage now; drop its work files
                            from .cartoons import cleanup_work

                            cleanup_work(self.platform, done.workspace_id, job_id)
                else:
                    self.execute(job_id, attempt_id)
        finally:
            from . import quota

            quota.flush(self.platform)
        self.heartbeat(None)
        return job_id

    def _precheck(self, s: Session, job: GenerationJob) -> str | None:
        ws = s.get(Workspace, job.workspace_id)
        if ws is None or ws.status != "active":
            return "This workspace is no longer active."
        unpaid = job.credit_state not in ("reserved", "committed")
        if ws.generation_disabled and unpaid:
            return "Video generation is disabled for this workspace."
        sub = BL.subscription_for(s, job.workspace_id)
        acc = BL.access_state(self.platform, sub)
        if not acc["canGenerate"] and unpaid:
            return acc["reason"]
        if job.kind == "cartoon" and unpaid:
            d = BL.can_use_cartoons(s, self.platform, job.workspace_id)
            if not d.ok:
                return d.reason
        if job.source == "automation":
            d = BL.can_run_automation(s, self.platform, job.workspace_id)
            if not d.ok and unpaid:
                return d.reason
        if job.channel_id:
            ch = s.get(Channel, job.channel_id)
            if ch is None or ch.workspace_id != job.workspace_id or ch.status != "connected":
                return "The channel for this video is no longer connected."
        return None

    def execute(self, job_id: str, attempt_id: str, engine: Any = None) -> None:
        p = self.platform
        with p.db.session() as s:
            job = s.get(GenerationJob, job_id)
            why = self._precheck(s, job)
            if why:
                _finish(s, p, job, "CANCELED", why)
                BL.release_credit(s, p, job, "pre-run check failed")
                return
            kind = job.kind
        try:
            from . import series as SR

            plan_usd = SR.plan_episode(p, job_id) if kind == "generate" else None   # a series episode gets its topic first
            run = JobRun(p, job_id, attempt_id, self.worker_id)
            if plan_usd is not None:
                run.record_cost("series_plan", plan_usd)
            out = (engine or p.engine_factory()).run(run)
            with p.db.session() as s:
                job = run._job(s)
                if not out.video_path or not Path(out.video_path).is_file():
                    raise InfrastructureError("engine returned no video file")
                vid = store_file(s, p.storage, workspace_id=job.workspace_id, kind="video", src=Path(out.video_path), content_type="video/mp4", ext=".mp4", video_id=job.video_id)
                thumb = None
                if out.thumbnail_path and Path(out.thumbnail_path).is_file():
                    thumb = store_file(s, p.storage, workspace_id=job.workspace_id, kind="thumbnail", src=Path(out.thumbnail_path), content_type="image/png", ext=".png", video_id=job.video_id)
                if out.metadata_path and Path(out.metadata_path).is_file():
                    store_file(s, p.storage, workspace_id=job.workspace_id, kind="metadata", src=Path(out.metadata_path), content_type="application/json", ext=".json", video_id=job.video_id)
                if out.captions_path and Path(out.captions_path).is_file():
                    store_file(s, p.storage, workspace_id=job.workspace_id, kind="captions", src=Path(out.captions_path), content_type="application/x-subrip", ext=".srt", video_id=job.video_id)
                for short_path, short_title in out.shorts or []:
                    if Path(short_path).is_file():
                        a = store_file(s, p.storage, workspace_id=job.workspace_id, kind="short", src=Path(short_path), content_type="video/mp4", ext=".mp4", video_id=job.video_id)
                        a.original_name = (short_title or "")[:200] or None
                if out.scenes_path and Path(out.scenes_path).is_file():
                    store_file(s, p.storage, workspace_id=job.workspace_id, kind="scenes", src=Path(out.scenes_path), content_type="application/json", ext=".json", video_id=job.video_id)
                v = s.get(Video, job.video_id)
                v.video_asset_id, v.thumbnail_asset_id = vid.id, thumb.id if thumb else None
                v.duration_seconds, v.status = out.duration_seconds, "ready"
                if out.title:
                    v.title = out.title[:240]
                if job.source == "automation":
                    from . import series as SR

                    SR.apply_overrides(s, p, job, v)   # the customer's own title pattern / description / cover for series episodes
                costs = {**run.costs, **(out.costs or {})}
                job.cost_estimate = {**(job.cost_estimate or {}), "meta": run.meta, "costs": costs,
                                     "total_usd": None if any(c is None for c in costs.values()) or not costs else round(sum(costs.values()), 4)}
                if costs:   # recorded as measured; an unknown total stays NULL (never replaced by a guess)
                    total = job.cost_estimate["total_usd"]
                    BL.ledger(s, p, workspace_id=job.workspace_id, job_id=job.id, event_type="PLATFORM_COST", unit="usd", quantity=total or 0, cost_usd=total,
                              idempotency_key=f"cost:{job.id}:{attempt_id}", reason="provider cost (measured)" if total is not None else "provider cost UNKNOWN")
                    row = s.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == f"cost:{job.id}:{attempt_id}"))
                    if row is not None:
                        row.cost_breakdown = costs
                BL.reserve_credit(s, p, job)   # a retry that skipped every paid stage still uses its one credit when it finishes
                BL.commit_credit(s, p, job, "video ready")
                _finish(s, p, job, "READY", "Your video is ready. Nothing is posted until you choose to.")
                if job.topic_id:
                    t = s.get(Topic, job.topic_id)
                    if t is not None:
                        t.status = "used"
                scheduled_msg = None
                if job.automation_profile_id:
                    from . import autopost as AP

                    scheduled_msg = AP.on_ready(s, p, v)
                    if scheduled_msg:
                        job.public_message = scheduled_msg[:500]
                notify(s, job.workspace_id, "video_ready", "Your video is ready", scheduled_msg or f"“{v.title}” is ready for your review.",
                       link=f"/app/videos/{v.id}", dedupe_key=f"ready:{job.id}")
                EM.send_video_ready(s, p, job.workspace_id, title=v.title, link=f"{p.settings.public_base_url}/app/videos/{v.id}")
        except LostLease:
            return  # another worker/recovery owns the job now; never write
        except JobCancelled:
            with p.db.session() as s:
                job = s.get(GenerationJob, job_id)
                _finish(s, p, job, "CANCELED", "Canceled.")
                if job.credit_state == "reserved" and any(st in (job.completed_stages or []) for st in ("RESEARCHING", "SCRIPTING", "VISUALS")):
                    BL.commit_credit(s, p, job, "canceled after paid production")
                else:
                    BL.release_credit(s, p, job, "canceled before paid production")
        except PlatformCapReached as exc:
            with p.db.session() as s:
                job = s.get(GenerationJob, job_id)
                EM.operator_alert(s, p, "spend cap reached", f"Paid video work is paused: {exc}. Videos wait in the queue and retry every 30 minutes "
                                  "until the cap allows them (raise it in .env.production if this is expected).", key=f"cap:{exc}:{p.now():%Y-%m-%d}")
                job.state, job.lease_owner, job.lease_expires_at, job.paid_stage_in_flight = "QUEUED", None, None, None
                job.not_before, job.public_message = p.now() + timedelta(minutes=30), "High demand: your video will start shortly."
                s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Waiting for capacity"))
        except NeedsAttention as exc:
            with p.db.session() as s:
                job = s.get(GenerationJob, job_id)
                job.paid_stage_in_flight = None
                _finish(s, p, job, "NEEDS_ATTENTION", f"{exc.title}: {exc.message}", "; ".join(exc.reasons))
                EM.operator_alert(s, p, "a video stopped", f"Job {job.id} (workspace {job.workspace_id}) stopped: {exc.title}.\n\n"
                                  + "\n".join(str(r)[:300] for r in exc.reasons[:5]), key=f"job:{job.id}:{job.attempt_id}")
                # a stopped video never uses a credit; the provider cost spent still counts toward the monthly AI spend cap
                BL.return_credit(s, p, job, "stopped at research" if exc.return_credit else "needs attention")
                if notify(s, job.workspace_id, "needs_review", exc.title, exc.message, link=f"/app/videos/{job.video_id}", dedupe_key=f"attention:{job.id}:{job.attempt_id}"):
                    EM.send_needs_attention(s, p, job.workspace_id, title=exc.title, reason=exc.message, link=f"{p.settings.public_base_url}/app/videos/{job.video_id}")
        except (InfrastructureError, OSError) as exc:
            with p.db.session() as s:
                job = s.get(GenerationJob, job_id)
                if job.paid_stage_in_flight:
                    _finish(s, p, job, "NEEDS_ATTENTION", "The video stopped during a paid step and was not restarted automatically. "
                            "Your credit was returned. You can try again.",
                            traceback.format_exc())
                    EM.operator_alert(s, p, "a video stopped", f"Job {job.id} stopped during a paid step: {type(exc).__name__}: {str(exc)[:300]}",
                                      key=f"job:{job.id}:{job.attempt_id}")
                    BL.return_credit(s, p, job, "stopped: paid stage uncertain")
                    job.paid_stage_in_flight = None
                elif job.attempt < p.settings.job_max_attempts:
                    job.state, job.lease_owner, job.lease_expires_at, job.not_before = "QUEUED", None, None, p.now() + timedelta(seconds=30 * job.attempt)
                    job.internal_error = str(redact(str(exc)))[:2000]
                    s.add(JobEvent(job_id=job.id, workspace_id=job.workspace_id, state="QUEUED", message="Retrying after a temporary problem"))
                else:
                    _finish(s, p, job, "FAILED", "We could not finish this video because of a temporary problem on our side. Your credit was returned.",
                            traceback.format_exc())
                    BL.release_credit(s, p, job, "infrastructure failure")
        except Exception as exc:  # noqa: BLE001 - unexpected: never shown raw to the customer
            with p.db.session() as s:
                job = s.get(GenerationJob, job_id)
                paid_ran = job.paid_stage_in_flight or any(st in (job.completed_stages or []) for st in ("RESEARCHING", "SCRIPTING", "VISUALS"))
                job.paid_stage_in_flight = None
                _finish(s, p, job, "NEEDS_ATTENTION" if paid_ran else "FAILED",
                        "Something went wrong while making this video. Our team can see the details. Your credit was returned.",
                        f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
                EM.operator_alert(s, p, "a video hit an unexpected error", f"Job {job.id}: {type(exc).__name__}: {str(exc)[:300]}", key=f"job:{job.id}:{job.attempt_id}")
                BL.return_credit(s, p, job, "unexpected error")


# ---------------------------------------------------------------- engines

class FakeEngine:
    """Deterministic engine for development/tests: no network, no AI, no FFmpeg. Writes tiny placeholder files."""

    def __init__(self, work_dir: Path, *, fail_at: str | None = None, error: Exception | None = None, crash_in_paid: str | None = None,
                 on_stage: Callable[[str], None] | None = None, cost_per_paid_stage: float | None = 0.05):
        self.work_dir, self.fail_at, self.error, self.crash_in_paid = Path(work_dir), fail_at, error, crash_in_paid
        self.on_stage, self.cost = on_stage, cost_per_paid_stage
        self.paid_calls: list[str] = []
        self.write_metadata = True
        self.write_shorts = 0   # how many placeholder Shorts to return

    def run(self, run: JobRun) -> EngineOutput:
        for name, paid in (("RESEARCHING", True), ("SCRIPTING", True), ("NARRATION", False), ("VISUALS", True), ("RENDERING", False), ("QC", False)):
            with run.stage(name, paid=paid) as todo:
                if not todo:
                    continue
                if self.on_stage:
                    self.on_stage(name)
                if self.crash_in_paid == name:
                    raise SystemExit("simulated worker crash during a paid call")  # the process dies; lease recovery handles it
                if self.fail_at == name:
                    raise self.error or InfrastructureError(f"fake failure at {name}")
                if paid:
                    self.paid_calls.append(f"{run.job_id}:{name}")
                    run.record_cost(name.lower(), self.cost)
        out = self.work_dir / run.workspace_id / f"{run.job_id}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-video")
        thumb = out.with_suffix(".png")
        thumb.write_bytes(b"\x89PNG\r\n\x1a\nfake-thumb")
        meta = out.with_suffix(".json") if self.write_metadata else None
        if meta:
            meta.write_text(json.dumps({"titles": [run.topic_title], "selected": {"title": 0}, "tags": ["fake", "test"],
                                        "description_full": f"About {run.topic_title}.\n\nChapters\n0:00 Intro\n1:00 Details"}), encoding="utf-8")
        srt = out.with_suffix(".srt")
        srt.write_text(f"1\n00:00:00,000 --> 00:00:03,000\n{run.topic_title}\n\n", encoding="utf-8")
        shorts = []
        for n in range(1, self.write_shorts + 1):
            sp = out.with_name(f"{run.job_id}_short_{n}.mp4")
            sp.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-short")
            shorts.append((sp, f"Part {n} of {run.topic_title}"))
        return EngineOutput(out, thumb, 420.0, title=run.topic_title, metadata_path=meta, captions_path=srt, shorts=shorts)


STATE_TO_STAGE = {"idea": "STARTING", "classified": "RESEARCHING", "researching": "RESEARCHING", "evidence_ready": "SCRIPTING", "scripted": "SCRIPTING",
                  "review": "SCRIPTING", "approved": "RENDERING", "rendering": "RENDERING", "rendered": "QC", "qc_passed": "QC", "ready_to_upload": "QC"}
PAID_STATES = ("classified", "researching", "evidence_ready", "approved", "rendering")


class FactoryPipelineEngine:
    """Runs the EXISTING factory pipeline (scripts/youtube_factory) for one job inside a per-workspace work directory.

    Isolation: each workspace gets  WORK_ROOT/tenants/<workspace_id>/factory/  seeded only with configuration (profiles, themes,
    policies). No other customer's projects, tokens or local desktop data are ever visible to it. Script/visual gates use the
    Phase 13/14 deterministic evaluators under the 'YouTubeFactory Standard Generation' identity; AI images and flagged content stop
    for the customer (NeedsAttention). Paid stages run with a per-video budget = min(plan budget, platform cap)."""

    CONFIG_DIRS = ("profiles", "themes", "data/research_policies", "data/narration", "data/policies")  # keep in step with .dockerignore
    CONFIG_FILES = ("data/visual_policy.json", "data/source_policy.json", "data/safety_rules.json", "data/model_prices.json",
                    "data/curated_topics.json")

    def __init__(self, platform: Platform, repo_root: Path | None = None):
        from .config import REPO_ROOT

        self.platform = platform
        self.repo_root = Path(repo_root or REPO_ROOT)

    def workspace_root(self, workspace_id: str, *, ai_visuals: bool) -> Path:
        import re
        import shutil

        if not re.fullmatch(r"[0-9a-f-]{36}", workspace_id):
            raise PermissionError("invalid workspace id")
        root = Path(self.platform.settings.work_root or "saas-work").resolve() / "tenants" / workspace_id / "factory"
        for d in self.CONFIG_DIRS:
            if (self.repo_root / d).is_dir():
                shutil.copytree(self.repo_root / d, root / d, dirs_exist_ok=True)
        for f in self.CONFIG_FILES:
            src = self.repo_root / f
            if src.is_file():
                (root / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, root / f)
        pol = root / "data" / "visual_policy.json"
        if pol.is_file():
            data = json.loads(pol.read_text(encoding="utf-8"))
            ai = data.setdefault("providers", {}).setdefault("ai_image", {})
            ai["enabled"] = bool(ai_visuals and ai.get("enabled"))
            if ai_visuals:   # room for max_images at the budget reservation; actual spend is reconciled per image
                ai["max_cost_per_project"] = SAAS_AI_VISUAL_BUDGET
                data.setdefault("ai_visual_plan", {})["project_hard_budget"] = SAAS_AI_VISUAL_BUDGET
            pol.write_text(json.dumps(data, indent=2), encoding="utf-8")
        for d in ("projects", "queue", "logs"):
            (root / d).mkdir(parents=True, exist_ok=True)
        cap = min(self.platform.settings.platform_max_cost_per_video_usd, 5.0)
        (root / ".env").write_text(f"YTF_MAX_SPEND_USD={cap * 1000:.2f}\n", encoding="utf-8")  # per-tenant ledger; real caps enforced below
        return root

    def run(self, run: JobRun) -> EngineOutput:
        from scripts.youtube_factory.core import budget as Bud
        from scripts.youtube_factory.core import state as S
        from scripts.youtube_factory.core.ideas import new_idea
        from scripts.youtube_factory.core.pipeline import Stages, run_pipeline
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.llm import SpendLedger
        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.phase3.workflow import check_and_storyboard, drop_blocking_sentences, repair_blocking_flags
        from ui.backend.automation import evaluate_auto_script_approval, evaluate_auto_visual_approval

        root = self.workspace_root(run.workspace_id, ai_visuals=run.ai_visuals_allowed)
        settings = load_settings(root)
        budget = float(self.platform.settings.platform_max_cost_per_video_usd)
        with run.stage("STARTING", repeatable=True):
            slug = run.meta.get("project")
            if slug and not Project(root, slug).path("topic.json").exists():
                run.log(f"The working files for {slug} are not on this render server; starting this video again from the start")
                slug = None
                run.completed.clear()   # every stage must run again here (the old files can't be reached)
            if slug and (Project(root, slug).read("topic.json") or {}).get("domain") not in (None, run.domain) \
                    and not Project(root, slug).path("script.json").exists():
                run.log(f"Starting research again with the {run.domain} profile (this topic was first researched as "
                        f"{Project(root, slug).read('topic.json').get('domain')})")
                slug = None   # e.g. a car-record topic first run with the repair profile: its research can never pass, so begin again
            if not slug:
                from scripts.youtube_factory.core.themes import rotate_theme

                look = run.style if run.style and (root / "themes" / f"{run.style}.json").is_file() else rotate_theme(root, seed=run.job_id)
                if run.requested_format == "commentary" and run.format != "commentary":
                    run.log("No footage was uploaded for this topic, so it is made as an \"everything we know\" video. Upload your own "
                            "gameplay or recording to the topic to get a commentary video over it.")
                project = new_idea(root, run.topic_title, domain=run.domain, theme=look, allow_duplicate=f"saas job {run.job_id}", fmt=run.format)
                slug = project.slug
                # customers can't clear script flags: every profile's writer must avoid narration about "the evidence"
                project.write("topic.json", {**project.read("topic.json"), "no_meta_narration": True})
                Bud.set_budget(project, budget)
                run.save_meta(project=slug)
        project = Project(root, slug)
        # the narrator is chosen when the video is made, so a retried video uses the current voice settings
        project.write("topic.json", {**project.read("topic.json"), "narration": run.narration_for(root, project)})
        project.write("topic.json", run.with_music(project.read("topic.json")))
        project.write("topic.json", {**project.read("topic.json"), "design": run.design,   # kept with the project: Edit Scene renders with it too
                                     **({"theme": run.style} if run.style and (root / "themes" / f"{run.style}.json").is_file() else {})})
        if run.format == "commentary" and not project.path("script.json").exists():
            with run.stage("RESEARCHING", paid=True, repeatable=True):   # the "research" of a commentary video: watch the footage
                run.prepare_footage(settings, project)
        if run.format != "commentary":
            run.prepare_user_clips(settings, project)
        events = _EventSink(run.log)
        policy = {"id": "saas-standard", "mode": "FULL_AUTOMATION", "domain": run.domain,
                  "gates": {"auto_script_approval": True, "stop_on_warning": True, "auto_visual_approval": True, "auto_ai_visual_approval": run.ai_visuals_allowed,
                            "auto_render_acceptance": False, "auto_publish": False},
                  "visual_permissions": {"allow_web_visuals": True, "allow_ai_visuals": run.ai_visuals_allowed}}
        ledger = SpendLedger(settings.spend_ledger)
        spent_before = float(ledger.total())

        def render_with_visuals(settings_: Any, project_: Any, progress: Callable[[str], None]) -> dict[str, Any]:
            vdir = project_.dir / "visuals"
            if run.format == "commentary":   # every scene plays the customer's own footage (footage.attach_footage at render time)
                return Stages().render(settings_, project_, progress)
            if run.clip_source == "mine":   # only the customer's clips (user_clips.attach_user_clips): no stock or AI search, no AI spend
                return Stages().render(settings_, project_, progress)
            if not (vdir / "visual_approval.json").is_file() and not vdir.with_name("visuals_unused").exists():
                with run.stage("VISUALS", paid=run.ai_visuals_allowed, repeatable=True):
                    produce_visuals(settings_, project_, policy, events, ai_budget=SAAS_AI_VISUAL_BUDGET if run.ai_visuals_allowed else 0.0,
                                    approve=evaluate_auto_visual_approval, progress=progress, character=run.character_for(root),
                                    clips=run.clip_plan if run.ai_visuals_allowed else None, on_clips=run.record_clips, on_alert=run.alert)
            return Stages().render(settings_, project_, progress)

        stages = Stages(render=render_with_visuals)
        repaired: set[str] = set()   # the script repair runs at most once per video
        conflict_rounds = 0          # research reruns can turn up new conflicts; each round only leaves out pairs not yet resolved
        for _ in range(10):
            cur = S.resume_point(project)
            stage = STATE_TO_STAGE.get(cur, "RENDERING")
            if cur == "ready_to_upload":
                break
            with run.stage(stage, paid=cur in PAID_STATES, repeatable=True):
                result = run_pipeline(settings, project, allow_paid=True, progress=run.log, stages=stages)
            cur = S.resume_point(project)
            if result.state == "failed" or (S.pipeline(project) or {}).get("state") == "failed":
                raise NeedsAttention("A production step stopped", "The factory could not finish a step for this topic.", [result.stopped])
            if result.stopped.startswith("coverage gate not met") and "conflicting claim" in result.stopped and conflict_rounds < MAX_CONFLICT_ROUNDS:
                conflict_rounds += 1
                if exclude_research_conflicts(settings, project, run.log):
                    continue
            if "blocking flag" in result.stopped and "script" not in repaired:
                repaired.add("script")
                with run.stage("SCRIPTING", paid=True, repeatable=True):
                    fix = repair_blocking_flags(settings, project, allow_paid=True, run_cap=SAAS_SCRIPT_REPAIR_BUDGET, progress=run.log)
                if fix["findings"]:
                    continue
            if "blocking flag" in result.stopped and "drop" not in repaired:
                # 2026-11-15: the paid repair failed or left blockers; take the flagged sentences out (no model) instead of stopping
                repaired.add("drop")
                with run.stage("SCRIPTING", paid=False, repeatable=True):
                    cut = drop_blocking_sentences(settings, project, progress=run.log)
                if cut["dropped"]:
                    continue
            if result.stopped.startswith("coverage gate not met"):
                raise NeedsAttention("Not enough verified facts", "Research couldn't verify enough facts for this topic, so no script was written and "
                                     "your credit was returned. Try again to search once more, or rephrase the topic.", [result.stopped], return_credit=True)
            if result.stopped.startswith("budget:") or "blocking flag" in result.stopped:
                raise NeedsAttention("Needs your attention", "Research or script checks need a human decision for this topic.", [result.stopped])
            if cur == "review":
                try:
                    project.check_render_allowed()
                except Exception:  # noqa: BLE001
                    waive_advisory_flags(project)
                    gate = evaluate_auto_script_approval(root, slug, policy, events, reviewer="YouTubeFactory Standard Generation", approval_mode="saas_standard")
                    if not gate.get("approved") and "hidden" not in repaired and any(f.kind in CUT_REVIEW_FLAG_KINDS for f in project.unresolved()):
                        # 2026-11-28 (job 78ae7c22): customers can't clear review flags, so a sentence that may state an unsourced fact is
                        # cut once (no model) and the script checked again, instead of the video stopping for a review nobody can do
                        repaired.add("hidden")
                        with run.stage("SCRIPTING", paid=False, repeatable=True):
                            cut = drop_blocking_sentences(settings, project, progress=run.log, kinds=CUT_REVIEW_FLAG_KINDS)
                            if cut["dropped"]:
                                check_and_storyboard(settings, project)
                        if cut["dropped"]:
                            continue
                    if not gate.get("approved"):
                        raise NeedsAttention("Script needs your review", "The script did not pass every automatic check.", [gate.get("reason", "")])
        else:
            raise NeedsAttention("Generation stopped", "The factory needed more steps than expected.")
        ai_spend = sum(float((json.loads(f.read_text(encoding="utf-8")) or {}).get("total_usd") or 0)
                       for f in (project.dir / d / "ai_spend.json" for d in ("visuals", "visuals_unused")) if f.is_file())
        run.record_cost("ai_image", round(ai_spend, 6))   # its own line: the platform's daily AI-image guard reads it
        run.record_cost("providers", round(float(ledger.total()) - spent_before - ai_spend, 6))
        voice = project.read(VOICE_SPEND_FILE) or {}
        if voice.get("total_usd"):   # cloned or premium voice (fal.ai), recorded before each request: counts toward the spend caps
            run.record_cost("voice_clone", round(float(voice["total_usd"]), 6))
        rfr = project.path("ready_for_review")
        report = project.read("render_report.json") or {}
        scenes = None
        try:   # what Edit Scene shows; a failure here never stops the video
            from scripts.youtube_factory.scene_edits import scene_list

            scenes = project.write("ready_for_review/scenes.json", scene_list(project, root))
        except Exception as exc:  # noqa: BLE001
            run.log(f"scene list skipped: {str(exc)[:160]}")
        return EngineOutput(rfr / "video.mp4", rfr / "thumbnail.png" if (rfr / "thumbnail.png").is_file() else None, report.get("duration_seconds"),
                            title=(project.read("topic.json") or {}).get("question"), metadata_path=rfr / "metadata.json",
                            captions_path=rfr / "captions.srt", shorts=factory_shorts(rfr / "shorts"), scenes_path=scenes)


def factory_shorts(folder: Path) -> list[tuple[Path, str]]:
    try:
        listed = json.loads((folder / "shorts.json").read_text(encoding="utf-8")).get("shorts") or []
    except (OSError, ValueError):
        return []
    return [(folder / str(x["file"]), str(x.get("title") or "")) for x in listed if isinstance(x, dict) and x.get("file") and (folder / str(x["file"])).is_file()]


# Per-video AI image budget on plans with AI visuals: 13 images at the $0.105 reservation (data/visual_policy.json).
SAAS_AI_VISUAL_BUDGET = 1.40
VOICE_SPEND_FILE = "voice_spend.json"   # the cloned/premium voice's fal.ai spend for this video (narration.FalChatterboxEngine)
MAX_CONFLICT_ROUNDS = 3
SAAS_SCRIPT_REPAIR_BUDGET = 0.75   # one revision pass + its one JSON fix-up (each worst case ~$0.36 on the script model; a full script ~$0.80)
VISUALS_REVIEWER = "FaceFree Standard Generation"


def produce_visuals(settings: Any, project: Any, policy: dict[str, Any], events: Any, *, ai_budget: float, approve: Callable[..., dict[str, Any]],
                    progress: Callable[[str], None], transport: Any = None, ai_transport: Any = None, character: dict[str, Any] | None = None,
                    clips: Callable[[dict[str, Any]], dict[str, Any]] | None = None, on_clips: Callable[[str, int, float], None] | None = None,
                    clip_client: Any = None, on_alert: Callable[[str, str, str], None] | None = None, vision_client: Any = None) -> dict[str, Any]:
    """Stock images/clips for every scene (Pixabay, Wikimedia), then AI stills for the gaps when ai_budget > 0 (with the customer's
    recurring character in the scenes that suit one, when `character` is given), then the automatic
    visual gate. A scene whose asset the gate will not pass falls back to its text card instead of stopping the video; if the package
    still cannot be approved, the video renders without media. Once approved, `clips(visual policy)` may return a plan to animate
    approved AI stills into AI video clips (Creator/Pro); on_clips(model, units, usd) records them. A clip problem never stops the video."""
    import shutil

    from scripts.youtube_factory.visuals.ai_plan import generate
    from scripts.youtube_factory.visuals.director import direct
    from scripts.youtube_factory.visuals.planner import write_plan
    from scripts.youtube_factory.visuals.manifest import write_manifest
    from scripts.youtube_factory.visuals.models import read_json as vread, visuals_dir, write_json as vwrite
    from scripts.youtube_factory.visuals.search import gather

    vdir = visuals_dir(project)

    def give_up(why: str) -> dict[str, Any]:
        progress(f"{why}; rendering with text cards only")
        if vdir.exists():
            shutil.move(str(vdir), str(vdir.with_name("visuals_unused")))
        else:
            vdir.with_name("visuals_unused").mkdir(parents=True, exist_ok=True)
        return {"approved": False, "dropped": dropped}

    dropped: list[str] = []
    try:
        plan = write_plan(settings.root, project)
        directed = direct(settings, project, plan)
        progress(f"visual director: {len(directed['directed'])} scene(s) given search terms (${directed['usd']:.4f})")
    except Exception as exc:  # noqa: BLE001 - the deterministic plan still works, just with weaker queries
        progress(f"visual director skipped ({type(exc).__name__}: {exc})")
    checker = None
    try:   # 2026-11-17: look at each stock pick before using it (wrong car, watermark, unrelated); a failure here only skips the check
        from scripts.youtube_factory.visuals.vision_check import VisionChecker

        topic = project.read("topic.json") or {}
        checker = VisionChecker(settings, project, client=vision_client, topic=str(topic.get("question") or topic.get("title") or ""))
    except Exception as exc:  # noqa: BLE001
        progress(f"vision check unavailable ({type(exc).__name__}: {exc})")
    try:
        # 2026-11-28: a story (fiction) is illustrated with AI pictures when the plan has them; stock photos of real places don't fit it
        stock = not ((project.read("topic.json") or {}).get("format") == "story" and ai_budget > 0)
        if not stock:
            progress("story: illustrating every scene with AI pictures instead of stock photos")
        gather(settings, project, images=True, videos=True, web=stock, local=False, pixabay=stock, transport=transport, progress=progress, verify=checker)
    except Exception as exc:  # noqa: BLE001 - a stock search outage never stops the video
        return give_up(f"stock visuals unavailable ({type(exc).__name__}: {exc})")
    if checker is not None:
        summary = checker.summary()
        if summary["usd_this_run"]:
            from scripts.youtube_factory.core import budget as B

            B.record(project, "visual_vision_check", summary["usd_this_run"], f"{summary['calls_this_run']} stock picture check(s)")
        progress(f"vision check: {summary['calls_this_run']} picture(s) looked at, {summary['rejected']} rejected (${summary['usd_this_run']:.4f})"
                 + (f"; {summary['disabled']}" if summary["disabled"] else ""))
    if ai_budget > 0:
        try:
            generate(settings, project, budget=ai_budget, allow_paid=True, transport=ai_transport, progress=progress, character=character)
        except Exception as exc:  # noqa: BLE001 - refused or failed AI images leave those scenes on stock/text (spend is recorded by generate)
            progress(f"AI images skipped: {type(exc).__name__}: {exc}")
    for _ in range(2):
        gate = approve(settings.root, project.slug, policy, events, reviewer=VISUALS_REVIEWER, approval_mode="saas_standard")
        if gate.get("approved"):
            if clips is not None:
                animate_clips(settings, project, clips, on_clips, progress, clip_client, on_alert)
            add_extra_shots(settings, project, checker, progress)
            return {"approved": True, "dropped": dropped}
        selection = vread(vdir / "selection_report.json") or {"scenes": []}
        by_id = {s["scene_id"]: s for s in selection["scenes"]}
        blocked = {r.split(":", 1)[0]: r.split(":", 1)[1].strip() for r in gate.get("reasons") or [] if r.split(":", 1)[0] in by_id}
        if not blocked:
            break
        for sid, why in blocked.items():
            by_id[sid].update(selected=None, fallback=f"text fallback ({VISUALS_REVIEWER}: {why})")
            by_id[sid].pop("state", None)
            dropped.append(sid)
        vwrite(vdir / "selection_report.json", selection)
        write_manifest(project, selection)
    return give_up(f"visuals not approved ({gate.get('reason', '')})")


def add_extra_shots(settings: Any, project: Any, checker: Any, progress: Callable[[str], None]) -> dict[str, Any] | None:
    """Several pictures per scene, and pictures for scenes that had none (visuals/shots.py). Free stock only; the vision checks it
    makes share the checker's per-video cap and are recorded like the others. A problem here never stops the video."""
    from scripts.youtube_factory.visuals.shots import pick

    if checker is None or getattr(checker, "disabled", ""):
        progress("extra shots skipped: they need the vision check, which is not available for this video")
        return None
    before = checker.summary()
    try:
        res = pick(settings, project, verify=checker, progress=progress)
    except Exception as exc:  # noqa: BLE001 - the approved one-picture-per-scene package still renders
        progress(f"extra shots skipped: {type(exc).__name__}: {exc}")
        return None
    if checker is not None and before is not None:
        after = checker.summary()
        usd = after["usd_this_run"] - before["usd_this_run"]
        if usd > 0:
            from scripts.youtube_factory.core import budget as B

            B.record(project, "visual_vision_check", round(usd, 6), f"{after['calls_this_run'] - before['calls_this_run']} extra-shot check(s)")
    return res


def animate_clips(settings: Any, project: Any, clips: Callable[[dict[str, Any]], dict[str, Any]], on_clips: Callable[[str, int, float], None] | None,
                  progress: Callable[[str], None], client: Any = None, on_alert: Callable[[str, str, str], None] | None = None) -> dict[str, Any] | None:
    from scripts.youtube_factory.visuals.ai_clips import animate, is_balance_lock
    from scripts.youtube_factory.visuals.models import load_policy

    try:
        plan = clips(load_policy(settings.root))
        if plan.get("skip"):
            progress(f"AI clips skipped: {plan['skip']}")
            return None
        res = animate(settings, project, model=plan["model"], max_clips=plan["max_clips"], budget=plan["budget"], client=client, progress=progress)
    except Exception as exc:  # noqa: BLE001 - the approved stills still render
        progress(f"AI clips skipped: {type(exc).__name__}: {exc}")
        return None
    if on_clips is not None:
        on_clips(res["model"], int(res["units"]), float(res["spent"]))
    refused = str((res.get("refused") or {}).get("reason") or "")
    if on_alert is not None and is_balance_lock(refused):
        on_alert("fal.ai is out of balance", f"fal refused AI clips for {project.slug}: {refused[:300]}\n\nTop up at https://fal.ai/dashboard/billing. "
                 f"{len(res['clips'])} clip(s) were made; the other scenes kept their still images.", "fal-balance")
    return res


# Script notes that never stop Standard Generation: the customer still watches and approves the finished video before download.
# Blocking flags cannot be waived (Project.resolve refuses), and every other kind (conflicts, safety, hidden facts...) still stops.
CUT_REVIEW_FLAG_KINDS = ("possible_hidden_fact",)   # review flags whose sentence is cut rather than waived
ADVISORY_FLAG_KINDS = ("coverage", "repetition", "missing_evidence", "length")   # length: word count outside the target range, a pacing note


def exclude_research_conflicts(settings: Any, project: Any, log: Callable[[str], None]) -> bool:
    """Customers can't settle conflicting facts: leave BOTH claims of every conflicting pair out of the script (the factory's
    Auto-Resolve Research Conflicts rule), then rebuild the evidence and coverage gate locally ($0). False when there was nothing to resolve."""
    from scripts.youtube_factory.phase3.project import now
    from scripts.youtube_factory.phase5.conflicts import exclude_conflicting_pairs
    from scripts.youtube_factory.phase5.gaps import rebuild_local

    pairs = exclude_conflicting_pairs(project.dir, reviewer=VISUALS_REVIEWER, decided_at=now(),
                                      reason="FaceFree Standard Generation: conflicting facts are left out of the script (no human review)")
    if not pairs:
        return False
    log(f"Left {len(pairs)} conflicting fact pair(s) out of the script: " + ", ".join(f"{a} vs {b}" for a, b in pairs))
    rebuild_local(settings, project, progress=log)
    return True


def waive_advisory_flags(project: Any) -> list[str]:
    """Record a Standard Generation resolution for each unresolved advisory flag; returns the waived flag ids."""
    waived = []
    for f in project.unresolved():
        if f.severity != "block" and f.kind in ADVISORY_FLAG_KINDS:
            project.resolve(f.id, "FaceFree Standard Generation", f"advisory {f.kind} note; the customer reviews the finished video before download")
            waived.append(f.id)
    return waived


class _EventSink:
    def __init__(self, log: Callable[[str], None]):
        self.log = log

    def log_event(self, event_type: str, message: str, **kw: Any) -> None:
        self.log(f"{event_type}: {message}")
