"""Phase 14: Simple Creator Mode backend.

A thin product layer over the EXISTING factory. Nothing here re-implements pipeline, review, budget, publishing or scheduler logic:
  * topics come from the existing queue (queue/ideas.json), project folders, Phase 4 discovery output and curated topics;
  * "Generate Video" (Standard Generation) creates/continues a queue item + project with the existing new_idea/run_pipeline, runs
    as ONE JobManager heavy job (so the automation scheduler defers), and passes the script and visual gates only through the
    existing deterministic Phase 13 evaluators under its own audit identity ("YouTubeFactory Standard Generation"). AI images
    always stop for human technical review. Render acceptance and publishing ALWAYS stay human (Video Ready -> Post to Channel);
  * posting uses the existing Phase 12 publish endpoints (accept-render + publish preview/confirm); there is no second uploader;
  * analytics routes wrap ui/backend/analytics.py.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import analytics as A

STANDARD_REVIEWER = "YouTubeFactory Standard Generation"
STANDARD_MODE = "standard_generation"
DEFAULT_CREATOR_SETTINGS = {"standardBudgetPerVideo": 0.75, "notifyWhenReady": True}
MAX_GENERATION_ROUNDS = 8
PIPELINE_STAGES: Any = None  # tests replace this with fake pipeline Stages (no network, no paid calls)

router = APIRouter(prefix="/api/creator")
analytics_router = APIRouter(prefix="/api/analytics")
_GEN_LOCK = threading.RLock()


def B():  # the app module, imported lazily (it imports this module at the end of its own import)
    from . import app as backend

    return backend


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _data_dir() -> Path:
    return Path(B().ROOT) / "ui" / "backend" / "data"


def _read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- creator settings

def creator_settings() -> dict[str, Any]:
    return {**DEFAULT_CREATOR_SETTINGS, **(_read(_data_dir() / "creator_settings.json", {}) or {})}


class CreatorSettingsIn(BaseModel):
    standardBudgetPerVideo: float | None = Field(default=None, ge=0.05, le=5.0)
    notifyWhenReady: bool | None = None
    usePerformanceFeedback: bool | None = None


@router.get("/settings")
def get_creator_settings() -> dict[str, Any]:
    store = analytics_store_or_none()
    return {**creator_settings(), "usePerformanceFeedback": bool(store.settings().get("usePerformanceFeedback")) if store else False,
            "lifetimeCap": B().settings_obj().max_spend_usd}


@router.post("/settings")
def save_creator_settings(body: CreatorSettingsIn) -> dict[str, Any]:
    cur = creator_settings()
    if body.standardBudgetPerVideo is not None:
        cur["standardBudgetPerVideo"] = round(float(body.standardBudgetPerVideo), 2)
    if body.notifyWhenReady is not None:
        cur["notifyWhenReady"] = bool(body.notifyWhenReady)
    _write(_data_dir() / "creator_settings.json", {k: cur[k] for k in DEFAULT_CREATOR_SETTINGS})
    if body.usePerformanceFeedback is not None:
        _analytics_required().update_settings(usePerformanceFeedback=bool(body.usePerformanceFeedback))
    return get_creator_settings()


# ---------------------------------------------------------------- channels

def channel_list() -> list[dict[str, Any]]:
    return A.configured_channels(B().ROOT)


def channel_for_domain(domain: str) -> dict[str, Any] | None:
    return next((c for c in channel_list() if domain in c["domains"]), None)


def _channel(channel_id: str) -> dict[str, Any]:
    ch = next((c for c in channel_list() if c["channelId"] == channel_id), None)
    if not ch:
        raise HTTPException(status_code=404, detail="That channel is not connected to any publishing profile.")
    return ch


# ---------------------------------------------------------------- topic library

STATUS_LABELS = {"ready": "Ready", "queued": "Ready", "in_production": "In Production", "needs_attention": "Needs Attention",
                 "paused": "Paused", "generated": "Generated", "completed": "Completed", "published": "Published", "legacy": "Already Used"}
USED_STATUSES = ("generated", "completed", "published", "legacy")


def _project_topic_status(slug: str) -> tuple[str, dict[str, Any]]:
    summary = B()._project_summary(slug)
    if summary["published"]:
        status = "published"
    elif summary["accepted"]:
        status = "completed"
    elif summary["status"] == "legacy":
        status = "legacy"  # made before the current pipeline: counts as an already-used topic
    elif summary["videoAvailable"]:
        status = "generated"
    elif summary["status"] in ("failed", "blocked"):
        status = "needs_attention"
    elif summary["status"] == "paused":
        status = "paused"
    else:
        status = "in_production"
    return status, summary


def topic_concept(text: str, domain: str | None) -> str | None:
    """Deterministic concept id from the Phase 4 problem taxonomy ("Car shakes when braking" and "Why does my car shake when
    braking?" are the same concept). Used to stop duplicate videos that plain text similarity misses."""
    if (domain or "automotive") != "automotive" or not text:
        return None
    try:
        from scripts.youtube_factory.phase4.taxonomy import classify

        m = classify(text)
        return m.concept.id if m else None
    except Exception:  # noqa: BLE001
        return None


def _published_slugs() -> dict[str, dict[str, Any]]:
    return {str(r.get("slug")): r for r in B()._publish_history_rows() if r.get("slug")}


def topic_library() -> list[dict[str, Any]]:
    from scripts.youtube_factory.core.autopilot import Queue, managed_projects
    from scripts.youtube_factory.phase3.topics import existing_topics, find_duplicates

    backend = B()
    root = Path(backend.ROOT)
    labels = backend.DOMAIN_LABELS
    cards: list[dict[str, Any]] = []
    published = _published_slugs()
    queue = Queue(root)
    linked: set[str] = set()
    corpus: list[tuple[str, str]] = list(existing_topics(root))
    for rec in queue.items:
        if rec.get("status") == "removed":
            continue
        corpus.append((f"queue/{rec['id']}", str(rec.get("idea") or "")))
        slug = rec.get("project_slug")
        notes = str(rec.get("notes") or "")
        source = "discovered" if notes.startswith("Auto-discovered") or notes.startswith("Chosen from discovered") else "manual"
        card = {"id": f"queue:{rec['id']}", "queueId": rec["id"], "title": rec.get("idea"), "question": rec.get("idea"),
                "domain": rec.get("domain") or "automotive", "notes": notes, "createdAt": rec.get("added_at"), "projectSlug": slug,
                "source": source, "opportunityScore": None}
        if slug and (root / "projects" / slug / "topic.json").is_file():
            linked.add(slug)
            card["status"], summary = _project_topic_status(slug)
            card["thumbnail"] = summary.get("thumbnail")
            if slug in published:
                card["status"] = "published"
        else:
            card["status"] = "paused" if rec.get("status") == "paused" else "queued"
        cards.append(card)
    for proj in managed_projects(root):
        if proj.slug in linked:
            continue
        topic = proj.read("topic.json") or {}
        status, summary = _project_topic_status(proj.slug)
        if proj.slug in published:
            status = "published"
        cards.append({"id": f"project:{proj.slug}", "title": topic.get("question") or topic.get("idea") or proj.slug,
                      "question": topic.get("question") or topic.get("idea"), "domain": topic.get("domain") or "automotive",
                      "status": status, "source": "imported", "projectSlug": proj.slug, "createdAt": topic.get("created_at"),
                      "notes": "", "opportunityScore": None, "thumbnail": summary.get("thumbnail")})
    corpus.extend(A_published_corpus(root))
    taken: dict[str, dict[str, Any]] = {}
    for c in cards:
        cid = topic_concept(c.get("question") or c.get("title") or "", c.get("domain"))
        c["concept"] = cid
        if cid and (cid not in taken or c["status"] in USED_STATUSES):
            taken[cid] = c
    for c in cards:  # a saved idea that is the same problem as a different, already-used topic carries a warning
        other = taken.get(c.get("concept") or "")
        if other and other is not c and other["status"] in USED_STATUSES:
            c["similarTo"] = {"id": other["id"], "title": other["title"], "status": other["status"]}
    disc = _read(root / "data" / "topic_candidates.json", {}) or {}
    for cand in disc.get("candidates") or []:
        if not cand.get("eligible"):
            continue
        q = str(cand.get("question") or "")
        if not q or find_duplicates(q, corpus) or find_duplicates(str(cand.get("working_title") or ""), corpus):
            continue
        cid = cand.get("topic_id") or topic_concept(q, "automotive")
        if cid in taken or topic_concept(q, "automotive") in taken:
            continue
        taken[cid] = {"status": "ready"}  # a curated topic below must not repeat a discovered one
        cards.append({"id": f"candidate:{cand.get('topic_id')}", "title": cand.get("working_title") or q, "question": q, "domain": "automotive",
                      "status": "ready", "source": "discovered", "opportunityScore": cand.get("score"), "createdAt": disc.get("generated_at"),
                      "notes": "; ".join(cand.get("reasons") or [])[:400] if isinstance(cand.get("reasons"), list) else "",
                      "projectSlug": None, "category": cand.get("category"), "kind": cand.get("kind")})
    curated = _read(root / "data" / "curated_topics.json", {}) or {}
    for i, t in enumerate(curated.get("topics") or []):
        q = str(t.get("question") or "")
        if not q or find_duplicates(q, corpus) or topic_concept(q, "automotive") in taken:
            continue
        cards.append({"id": f"curated:{i}", "title": q, "question": q, "domain": "automotive", "status": "ready", "source": "curated",
                      "opportunityScore": round(float(t.get("usefulness") or 0) * 60, 1), "createdAt": None, "notes": "",
                      "projectSlug": None})
    store = analytics_store_or_none()
    for c in cards:
        c["domainLabel"] = labels.get(c["domain"], str(c["domain"]).replace("_", " ").title())
        c["statusLabel"] = STATUS_LABELS.get(c["status"], c["status"].replace("_", " ").title())
        if c["status"] in ("completed", "legacy"):
            c["statusLabel"] = "Already Used"
        c["used"] = c["status"] in USED_STATUSES
        c["sourceLabel"] = {"manual": "Your idea", "discovered": "Discovered", "imported": "Existing project", "curated": "Curated list"}[c["source"]]
        ch = channel_for_domain(c["domain"])
        c["channelId"], c["channelTitle"] = (ch["channelId"], ch["title"]) if ch else (None, None)
        lift = A.feedback_adjustment(store, c["channelId"], c.get("question") or c.get("title") or "", domain=c["domain"]) if store and c["channelId"] else 0.0
        base = float(c.get("opportunityScore") or 0.0)
        c["rankScore"] = round(base * (1 + lift), 2)
        c["performanceLift"] = lift
    return cards


def A_published_corpus(root: Path) -> list[tuple[str, str]]:
    from .publish_history import published_topic_corpus

    return published_topic_corpus(root)


@router.get("/topics")
def get_topics() -> list[dict[str, Any]]:
    return topic_library()


class TopicIn(BaseModel):
    idea: str = Field(min_length=8, max_length=240)
    channelId: str = Field(default="", max_length=100)
    domain: str = Field(default="", max_length=60)
    notes: str = Field(default="", max_length=1000)
    allowDuplicateReason: str = Field(default="", max_length=300)


def _domain_for(channel_id: str, domain: str) -> str:
    available = {p.stem for p in (Path(B().ROOT) / "profiles").glob("*.json")}
    if domain:
        if domain not in available:
            raise HTTPException(status_code=422, detail="Choose a configured domain profile.")
        if channel_id and domain not in _channel(channel_id)["domains"]:
            raise HTTPException(status_code=422, detail=f"The {domain.replace('_', ' ')} profile is not connected to that channel.")
        return domain
    if channel_id:
        return _channel(channel_id)["domains"][0]
    return "automotive"


def _add_queue_topic(idea: str, domain: str, notes: str = "", allow_duplicate: str = "") -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import Queue
    from scripts.youtube_factory.phase3.project import ApprovalError

    q = Queue(Path(B().ROOT))
    try:
        rec = q.add(" ".join(idea.split()), domain=domain, allow_duplicate=allow_duplicate)
    except ApprovalError as exc:
        raise HTTPException(status_code=409, detail={"code": "DUPLICATE", "message": "This looks like a topic you already have.", "technical": str(exc)}) from exc
    if notes.strip():
        rec["notes"] = notes.strip()
    q.save()
    return rec


@router.post("/topics", status_code=201)
def create_topic(body: TopicIn) -> dict[str, Any]:
    domain = _domain_for(body.channelId, body.domain)
    cid = topic_concept(body.idea, domain)
    if cid and not body.allowDuplicateReason.strip():
        same = next((c for c in topic_library() if c.get("concept") == cid and c["source"] in ("manual", "imported")), None)
        if same:
            raise HTTPException(status_code=409, detail={"code": "DUPLICATE", "message": f"This looks like the same problem as “{same['title']}” "
                                f"({same['statusLabel']}).", "similarTo": {"id": same["id"], "title": same["title"]}})
    rec = _add_queue_topic(body.idea, domain, body.notes, body.allowDuplicateReason.strip())
    card = next((c for c in topic_library() if c["id"] == f"queue:{rec['id']}"), None)
    return card or {"id": f"queue:{rec['id']}", "title": rec["idea"], "status": "queued"}


# ---------------------------------------------------------------- Standard Generation records

def _gen_path() -> Path:
    return _data_dir() / "generations.json"


def _generations() -> list[dict[str, Any]]:
    rows = _read(_gen_path(), [])
    return rows if isinstance(rows, list) else []


def _save_generation(rec: dict[str, Any]) -> dict[str, Any]:
    with _GEN_LOCK:
        rows = [r for r in _generations() if r.get("id") != rec["id"]]
        rec["updatedAt"] = _now()
        rows.append(rec)
        _write(_gen_path(), rows[-100:])
    return rec


def _get_generation(gen_id: str) -> dict[str, Any] | None:
    return next((dict(r) for r in _generations() if r.get("id") == gen_id), None)


def _update_generation(gen_id: str, **values: Any) -> dict[str, Any]:
    with _GEN_LOCK:
        rec = _get_generation(gen_id) or {"id": gen_id}
        rec.update(values)
        return _save_generation(rec)


class GenerateIn(BaseModel):
    topicId: str = Field(min_length=3, max_length=200)
    channelId: str = Field(default="", max_length=100)
    confirmDuplicate: bool = False
    duplicateReason: str = Field(default="", max_length=300)


def _automation_busy() -> str | None:
    """None when no automation work is running. Holds the scheduler lock only for the instant of the check."""
    backend = B()
    engine = getattr(backend, "automation_engine", None)
    if engine is None:
        return None
    busy, why = engine.heavy_job_state()
    if busy:
        return why
    lock = getattr(engine, "_lock", None)
    if lock is not None:
        if not lock.acquire(blocking=False):
            return "Scheduled automation is working right now."
        lock.release()
    return None


def _resolve_topic(body: GenerateIn) -> dict[str, Any]:
    card = next((c for c in topic_library() if c["id"] == body.topicId), None)
    if not card:
        raise HTTPException(status_code=404, detail="That topic is no longer in the library. Refresh and pick it again.")
    return card


def _friendly_attention(stopped: str, state: str) -> dict[str, Any]:
    s = (stopped or "").lower()
    if s.startswith("budget:") or "budget" in s and "exceed" in s:
        return {"kind": "budget", "title": "Budget limit reached", "message": "This video reached its spending limit before it finished. "
                "Budgets are never raised automatically; raise the per-video budget in Settings, then try again."}
    if "coverage gate not met" in s:
        return {"kind": "evidence", "title": "Research could not verify enough evidence", "message": "The factory could not find enough "
                "trustworthy sources to support the script. Try a more specific topic, or open the details to see what is missing."}
    if "blocking flag" in s:
        return {"kind": "script", "title": "Script failed the evidence check", "message": "Some statements in the script are not supported "
                "by the collected evidence. Review the script before continuing."}
    if "render qc failed" in s or "stage 'qc'" in s:
        return {"kind": "qc", "title": "Render quality check failed", "message": "The rendered video did not pass the automatic quality check."}
    if "paid api calls are disabled" in s or "llmunavailable" in s or "api key" in s:
        return {"kind": "setup", "title": "AI access is not configured", "message": "The factory could not reach its AI provider. Check Settings."}
    stage = re.search(r"stage '([a-z_]+)' failed", s)
    if stage:
        names = {"research": "Research", "script": "Script writing", "render": "Rendering", "checks": "Script checks", "package": "Packaging"}
        return {"kind": "failed", "title": f"{names.get(stage.group(1), 'A production step')} stopped with an error",
                "message": "The factory recorded the error. You can try again; it resumes from the step that stopped."}
    return {"kind": "stopped", "title": "Generation stopped", "message": "The factory stopped before the video was ready."}


class _GenerationEvents:
    """Stand-in for the automation store's log_event when the Phase 13 evaluators run for Standard Generation."""

    def __init__(self, log: Callable[[str], None]):
        self.log = log
        self.events: list[dict[str, Any]] = []

    def log_event(self, event_type: str, message: str, **kwargs: Any) -> None:
        self.events.append({"at": _now(), "type": event_type, "message": message})
        self.log(message)


def _policy(domain: str) -> dict[str, Any]:
    """Standard Generation policy: continue through deterministic checks; AI images, safety/conflict flags, missing evidence and
    blocking flags always stop for a human. Unresolved script WARNING flags also stop: the factory's render check
    (Project.check_render_allowed) refuses to render while any flag is unresolved, and that invariant is not weakened here.
    Render QC warnings do not stop generation. Render acceptance and publishing are never automatic."""
    return {"id": "standard-generation", "name": "Standard Generation", "mode": "FULL_AUTOMATION", "domain": domain,
            "gates": {"auto_script_approval": True, "stop_on_warning": True, "auto_visual_approval": True, "auto_ai_visual_approval": False,
                      "auto_render_acceptance": False, "auto_publish": False},
            "visual_permissions": {"allow_web_visuals": True, "allow_ai_visuals": True}}


def run_standard_generation(gen_id: str, log: Callable[[str], None]) -> dict[str, Any]:
    from scripts.youtube_factory.core import budget as Bud
    from scripts.youtube_factory.core import state as S
    from scripts.youtube_factory.core.autopilot import Queue, _map_result
    from scripts.youtube_factory.core.ideas import new_idea
    from scripts.youtube_factory.core.pipeline import run_pipeline
    from scripts.youtube_factory.phase3.project import Project

    from .automation import evaluate_auto_script_approval, evaluate_auto_visual_approval

    backend = B()
    root = Path(backend.ROOT)
    gen = _get_generation(gen_id) or {}
    settings = backend.settings_obj()
    budget = float(gen.get("budget") or creator_settings()["standardBudgetPerVideo"])
    events = _GenerationEvents(log)
    q = Queue(root)
    rec = next((r for r in q.items if r["id"] == gen.get("queueId")), None) if gen.get("queueId") else None
    slug = gen.get("projectSlug") or (rec or {}).get("project_slug")

    def finish(status: str, **values: Any) -> dict[str, Any]:
        _update_generation(gen_id, status=status, finishedAt=_now(), projectSlug=slug, events=events.events[-40:], **values)
        return {"status": status, "project": slug, **{k: v for k, v in values.items() if k != "technical"}}

    def sync_queue(result: Any) -> None:
        nonlocal rec
        if rec is None:
            return
        qq = Queue(root)
        r = next((x for x in qq.items if x["id"] == rec["id"]), None)
        if r is not None:
            status, why = _map_result(result)
            qq.set_status(r, status, note=why[:300], pipeline_state=result.state, by=STANDARD_REVIEWER)
            qq.save()

    log("Preparing topic…")
    if not slug:
        if rec is None:
            raise RuntimeError("The selected topic has no queue item.")
        project = new_idea(root, rec["idea"], domain=rec.get("domain"), theme=rec.get("theme"),
                           allow_duplicate=gen.get("allowDuplicate") or rec.get("allow_duplicate_reason") or "", exclude={f"queue/{rec['id']}"})
        slug = project.slug
        rec.update({"project_slug": slug, "created_project_at": _now()})
        q.set_status(rec, "running", project=slug, by=STANDARD_REVIEWER, requested_by=backend.HUMAN_OPERATOR)
        q.save()
        _update_generation(gen_id, projectSlug=slug)
        log(f"Created project {slug}.")
    project = Project(root, slug)
    if S.pipeline(project) and Bud.load(project) is None:
        Bud.set_budget(project, budget)
        log(f"Per-video budget set: ${budget:.2f}")
    policy = _policy((project.read("topic.json") or {}).get("domain") or "automotive")
    last_state = None
    for round_no in range(MAX_GENERATION_ROUNDS):
        result = run_pipeline(settings, project, allow_paid=True, progress=log, stages=PIPELINE_STAGES)
        sync_queue(result)
        state = S.resume_point(project) if S.pipeline(project) else result.state
        if result.state == "failed" or state == "failed" or (S.pipeline(project) or {}).get("state") == "failed":
            return finish("needs_attention", attention=_friendly_attention(result.stopped, state), technical=result.stopped)
        if result.stopped.startswith("budget:") or result.stopped.startswith("coverage gate not met") or "blocking flag" in result.stopped:
            return finish("needs_attention", attention=_friendly_attention(result.stopped, state), technical=result.stopped)
        if state == "ready_to_upload":
            log("Video ready for your review.")
            return finish("ready", attention=None, technical=result.stopped)
        if state == "review":
            try:
                project.check_render_allowed()
                approved = True
            except Exception:  # noqa: BLE001 - not approved yet
                approved = False
            if not approved:
                gate = evaluate_auto_script_approval(root, slug, policy, events, reviewer=STANDARD_REVIEWER, approval_mode=STANDARD_MODE)
                if not gate.get("approved"):
                    return finish("needs_attention", attention={"kind": "script_review", "title": "Script needs your review",
                                  "message": "The script did not pass every automatic check, so it needs a human decision.",
                                  "reasons": _reasons(gate.get("reason"))}, technical=gate.get("reason"))
                log("Script passed the automatic checks.")
        vdir = project.dir / "visuals"
        if (vdir / "selection_report.json").is_file() and not (vdir / "visual_approval.json").is_file():
            vgate = evaluate_auto_visual_approval(root, slug, policy, events, reviewer=STANDARD_REVIEWER, approval_mode=STANDARD_MODE)
            if not vgate.get("approved"):
                return finish("needs_attention", attention={"kind": "visual_review", "title": "Visual asset requires technical review",
                              "message": "One or more visuals need a human check before rendering (for example AI images or flagged assets).",
                              "reasons": (vgate.get("reasons") or _reasons(vgate.get("reason")))[:8]}, technical=vgate.get("reason"))
            log("Visuals passed the automatic checks.")
        if state == last_state and not result.actions:
            return finish("needs_attention", attention=_friendly_attention(result.stopped, state), technical=result.stopped)
        last_state = state
    return finish("needs_attention", attention={"kind": "stopped", "title": "Generation stopped", "message": "The factory needed more steps than expected."},
                  technical="round limit reached")


def _reasons(text: str | None) -> list[str]:
    if not text:
        return []
    body = text.split(":", 1)[1] if ":" in text else text
    return [x.strip() for x in body.split(";") if x.strip()][:8]


def _run_generation_job(gen_id: str, log: Callable[[str], None]) -> dict[str, Any]:
    try:
        return run_standard_generation(gen_id, log)
    except Exception as exc:
        _update_generation(gen_id, status="needs_attention", finishedAt=_now(),
                           attention={"kind": "error", "title": "Generation stopped with an error",
                                      "message": "Something unexpected stopped the factory. The details are saved for troubleshooting."},
                           technical=f"{type(exc).__name__}: {exc}"[:2000])
        raise


@router.post("/generate")
def generate(body: GenerateIn) -> dict[str, Any]:
    backend = B()
    if backend.jobs.active:
        current = backend.jobs.get(backend.jobs.active) or {}
        raise HTTPException(status_code=409, detail=f"The factory is busy: {current.get('label') or 'another job'} is running. Try again when it finishes.")
    card = _resolve_topic(body)
    channel_id = body.channelId or card.get("channelId") or ""
    if channel_id:
        ch = _channel(channel_id)
        if card["domain"] not in ch["domains"]:
            raise HTTPException(status_code=409, detail=f"This topic is a {card['domainLabel']} topic, which is not connected to {ch['title']}.")
    if card.get("similarTo") and card["status"] not in USED_STATUSES and not body.confirmDuplicate:
        raise HTTPException(status_code=409, detail={"code": "SIMILAR_TOPIC", "message": f"“{card['title']}” looks like the same problem as "
                            f"“{card['similarTo']['title']}”, which already has a video."})
    if card.get("similarTo") and card["status"] not in USED_STATUSES and len(body.duplicateReason.strip()) < 4:
        raise HTTPException(status_code=422, detail="Say briefly why this video is different (for the duplicate-topic record).")
    if card["status"] in USED_STATUSES and not body.confirmDuplicate:
        raise HTTPException(status_code=409, detail={"code": "ALREADY_USED", "message": f"“{card['title']}” was already "
                            f"{'published' if card['status'] == 'published' else 'made into a video'}. Generating it again creates a second video on the same topic."})
    if card["status"] in USED_STATUSES and len(body.duplicateReason.strip()) < 4:
        raise HTTPException(status_code=422, detail="Say briefly why a second video on this topic is different (for the duplicate-topic record).")
    s = backend.settings_obj()
    budget = float(creator_settings()["standardBudgetPerVideo"])
    if s.max_spend_usd:
        remaining = float(s.max_spend_usd) - float(backend._spend())
        if remaining < budget:
            raise HTTPException(status_code=409, detail={"code": "BUDGET", "message": f"Budget limit reached: ${remaining:.2f} remains of the "
                                f"${float(s.max_spend_usd):.2f} lifetime cap, and Standard Generation reserves ${budget:.2f} per video."})
    why = _automation_busy()
    if why:
        raise HTTPException(status_code=409, detail=f"The factory is busy: {why} Try again when it finishes.")
    gen_id = uuid.uuid4().hex[:12]
    queue_id, slug, allow_dup = card.get("queueId"), card.get("projectSlug"), ""
    if card.get("similarTo") and card["status"] not in USED_STATUSES:
        allow_dup = f"Human Operator confirmed this differs from '{card['similarTo']['title']}': {body.duplicateReason.strip()}"
    if card["status"] in USED_STATUSES:  # confirmed second video: a NEW queue item and project, recorded as an allowed duplicate
        allow_dup = f"Human Operator confirmed a second video on this topic: {body.duplicateReason.strip()}"
        rec = _add_queue_topic(card["question"] or card["title"], card["domain"], f"Second video (confirmed): {body.duplicateReason.strip()}", allow_dup)
        queue_id, slug = rec["id"], None
    elif card["source"] in ("discovered", "curated") and not queue_id:
        note = f"Chosen from discovered topics by Human Operator (score {card.get('opportunityScore')})"
        rec = _add_queue_topic(card["question"], card["domain"], note)
        queue_id = rec["id"]
    if slug:
        from scripts.youtube_factory.core.autopilot import Queue, resume_item

        q = Queue(Path(backend.ROOT))
        item = next((x for x in q.items if x.get("project_slug") == slug), None)
        if item and item.get("status") in ("paused", "blocked", "failed"):
            resume_item(Path(backend.ROOT), item["id"])  # the human chose to continue this topic
    rec = _save_generation({"id": gen_id, "topicId": body.topicId, "title": card["title"], "queueId": queue_id, "projectSlug": slug,
                            "channelId": channel_id or None, "channelTitle": (card.get("channelTitle") if not channel_id else _channel(channel_id)["title"]),
                            "domain": card["domain"], "status": "running", "startedAt": _now(), "finishedAt": None, "budget": budget,
                            "allowDuplicate": allow_dup, "requestedBy": backend.HUMAN_OPERATOR, "attention": None, "jobId": None})
    engine = getattr(backend, "automation_engine", None)
    lock = getattr(engine, "_lock", None) if engine is not None else None
    if lock is not None and not lock.acquire(blocking=False):
        _update_generation(gen_id, status="cancelled", finishedAt=_now())
        raise HTTPException(status_code=409, detail="Scheduled automation just started working. Try again when it finishes.")
    try:
        job = backend.jobs.start("generate", lambda log: _run_generation_job(gen_id, log))  # sets jobs.active: the scheduler defers
    except HTTPException:
        _update_generation(gen_id, status="cancelled", finishedAt=_now())
        raise
    finally:
        if lock is not None:
            lock.release()
    return _update_generation(gen_id, jobId=job["id"])


def generation_steps(slug: str | None, status: str, attention: dict[str, Any] | None) -> list[dict[str, Any]]:
    root = Path(B().ROOT)
    p = root / "projects" / slug if slug else None

    def has(name: str) -> bool:
        return bool(p and (p / name).exists())

    matrix = _read(p / "coverage_matrix.json", {}) if p else {}
    pstate = ((_read(p / "status.json", {}) or {}).get("pipeline") or {}).get("state") if p else None
    report = _read(p / "render_report.json", {}) if p else {}
    done = [
        ("topic", "Preparing topic", has("topic.json")),
        ("research", "Researching", bool((matrix or {}).get("ready")) or pstate in ("evidence_ready", "scripted", "review", "approved", "rendering", "rendered", "qc_passed", "ready_to_upload", "uploaded")),
        ("script", "Writing script", has("script.json") and pstate not in (None, "idea", "classified", "researching", "evidence_ready")),
        ("narration", "Creating narration", has("final_narration_review.txt") and has("approval.json")),
        ("visuals", "Finding visuals", has("visuals/visual_approval.json") or bool(report)),
        ("render", "Rendering video", bool(report)),
        ("qc", "Quality check", has("ready_for_review/video.mp4") and bool((report or {}).get("qc_passed"))),
    ]
    first_open = next((i for i, (_k, _l, d) in enumerate(done) if not d), len(done))
    out = []
    for i, (key, label, ok) in enumerate(done):
        if ok:
            st = "done"
        elif i == first_open:
            st = "attention" if status == "needs_attention" else ("active" if status == "running" else "pending")
        else:
            st = "pending"
        out.append({"key": key, "label": label, "state": st})
    return out


def _decorate(gen: dict[str, Any] | None) -> dict[str, Any] | None:
    if not gen:
        return None
    backend = B()
    if gen.get("status") == "running":
        job = backend.jobs.get(gen.get("jobId") or "") if gen.get("jobId") else None
        if job and job.get("status") in ("failed", "interrupted"):
            gen = _update_generation(gen["id"], status="needs_attention", finishedAt=job.get("finishedAt") or _now(),
                                     attention=gen.get("attention") or {"kind": "interrupted", "title": "Generation was interrupted",
                                                                          "message": "The app stopped while the video was being made. Try again to resume where it stopped."},
                                     technical=job.get("error") or job.get("message"))
        elif job is None and gen.get("jobId"):
            gen = _update_generation(gen["id"], status="needs_attention", finishedAt=_now(),
                                     attention={"kind": "interrupted", "title": "Generation was interrupted",
                                                "message": "The app restarted while the video was being made. Try again to resume where it stopped."})
    job = backend.jobs.get(gen.get("jobId") or "") if gen.get("jobId") else None
    out = dict(gen)
    out.pop("technical", None)
    out["steps"] = generation_steps(gen.get("projectSlug"), gen.get("status", ""), gen.get("attention"))
    out["latest"] = (job or {}).get("latestLine") if gen.get("status") == "running" else None
    out["hasTechnicalDetails"] = bool(gen.get("technical") or gen.get("jobId"))
    if gen.get("projectSlug") and gen.get("status") == "ready":
        try:
            summary = backend._project_summary(gen["projectSlug"])
            out["video"] = {"slug": summary["slug"], "title": summary["title"], "thumbnail": summary["thumbnail"], "durationSeconds": summary["durationSeconds"]}
        except HTTPException:
            out["video"] = None
    return out


@router.get("/generation/current")
def current_generation() -> dict[str, Any]:
    rows = sorted(_generations(), key=lambda r: r.get("startedAt") or "")
    rows = [r for r in rows if r.get("status") != "dismissed" and r.get("status") != "cancelled"]
    return {"generation": _decorate(rows[-1]) if rows else None}


@router.get("/generation/{gen_id}")
def generation_detail(gen_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{12}", gen_id):
        raise HTTPException(status_code=400, detail="Invalid generation id.")
    gen = _get_generation(gen_id)
    if not gen:
        raise HTTPException(status_code=404, detail="Generation not found.")
    out = _decorate(gen) or {}
    job = B().jobs.get(gen.get("jobId") or "") if gen.get("jobId") else None
    log_path = Path(B().JOB_DIR) / f"{gen.get('jobId')}.log"
    out["technical"] = {"summary": gen.get("technical"), "events": gen.get("events") or [], "job": job,
                        "log": log_path.read_text(encoding="utf-8", errors="replace")[-40000:] if gen.get("jobId") and log_path.is_file() else ""}
    return out


@router.post("/generation/{gen_id}/retry")
def retry_generation(gen_id: str) -> dict[str, Any]:
    gen = _get_generation(gen_id)
    if not gen:
        raise HTTPException(status_code=404, detail="Generation not found.")
    if gen.get("status") == "running":
        raise HTTPException(status_code=409, detail="This video is still being generated.")
    slug = gen.get("projectSlug")
    topic_id = f"project:{slug}" if slug and not gen.get("queueId") else gen.get("topicId")
    if gen.get("queueId"):
        topic_id = f"queue:{gen['queueId']}"
    return generate(GenerateIn(topicId=topic_id, channelId=gen.get("channelId") or ""))


@router.post("/generation/{gen_id}/dismiss")
def dismiss_generation(gen_id: str) -> dict[str, Any]:
    gen = _get_generation(gen_id)
    if not gen:
        raise HTTPException(status_code=404, detail="Generation not found.")
    if gen.get("status") == "running":
        raise HTTPException(status_code=409, detail="A running generation cannot be dismissed.")
    return _update_generation(gen_id, status="dismissed", previousStatus=gen.get("status"))


# ---------------------------------------------------------------- videos / home / channels

def _stats_for(slug: str, published_row: dict[str, Any] | None) -> dict[str, Any] | None:
    store = analytics_store_or_none()
    vid = (published_row or {}).get("videoId")
    if not store or not vid:
        return None
    v = store.video(str(vid))
    if not v:
        return None
    m = A.video_metrics(store, v)
    return {"videoId": vid, "views": v.get("view_count"), "likes": v.get("like_count"), "comments": v.get("comment_count"),
            "statsFetchedAt": v.get("stats_fetched_at"), "watchHours": m.get("hoursWatched"), "avgViewDuration": m.get("avgViewDuration"),
            "processedDays": m.get("days")}


def video_cards() -> dict[str, list[dict[str, Any]]]:
    from scripts.youtube_factory.core.autopilot import managed_projects

    backend = B()
    root = Path(backend.ROOT)
    published = _published_slugs()
    gen = current_generation()["generation"]
    running_slug = gen.get("projectSlug") if gen and gen.get("status") == "running" else None
    groups: dict[str, list[dict[str, Any]]] = {"generating": [], "ready": [], "scheduled": [], "published": [], "failed": []}
    now = datetime.now(timezone.utc)
    for proj in managed_projects(root):
        s = backend._project_summary(proj.slug)
        ch = channel_for_domain(s["domain"])
        row = published.get(proj.slug)
        if s["status"] == "legacy" and not row:
            continue  # made before the current pipeline: shown under Advanced -> Projects
        card = {"slug": s["slug"], "title": s["title"], "thumbnail": s["thumbnail"], "durationSeconds": s["durationSeconds"],
                "domainLabel": s["domainLabel"], "channelTitle": (row or {}).get("channelTitle") or (ch or {}).get("title"),
                "channelId": (row or {}).get("channelId") or (ch or {}).get("channelId"), "accepted": s["accepted"], "published": s["published"] or bool(row),
                "date": (row or {}).get("uploadedAt") or s.get("renderedAt"), "status": s["status"], "statusLabel": s["statusLabel"],
                "videoAvailable": s["videoAvailable"], "qcPassed": s["qcPassed"]}
        if row:
            card.update(videoId=row.get("videoId"), watchUrl=row.get("watchUrl"), visibility=row.get("visibility"), scheduledAt=row.get("scheduledAt"),
                        stats=_stats_for(proj.slug, row))
            sched = A.parse_dt(row.get("scheduledAt"))
            if sched and sched > now:
                card.update(status="scheduled", statusLabel="Scheduled", date=row.get("scheduledAt"))
                groups["scheduled"].append(card)
            else:
                card.update(status="published", statusLabel="Published")
                groups["published"].append(card)
        elif s["published"]:
            card.update(status="published", statusLabel="Published")
            groups["published"].append(card)
        elif s["videoAvailable"]:
            if s["accepted"]:
                gate = backend._publish_gate(proj.slug)
                card.update(status="ready", publishEligible=gate["eligible"], publishBlockers=gate["blockers"],
                            statusLabel="Ready to Post" if gate["eligible"] else ("No Channel Connected" if not ch else "Can't Post Yet"))
            else:
                card.update(status="ready", statusLabel="Ready to Review")
            groups["ready"].append(card)
        elif s["status"] in ("failed", "blocked"):
            card.update(statusLabel="Needs Attention")
            groups["failed"].append(card)
        elif proj.slug == running_slug or s["status"] in ("running", "waiting_for_script_review"):
            card.update(statusLabel="Generating" if proj.slug == running_slug else ("Needs Your Review" if s["status"] == "waiting_for_script_review" else "In Progress"))
            groups["generating"].append(card)
    if gen and gen.get("status") == "needs_attention" and gen.get("projectSlug") and not any(c["slug"] == gen["projectSlug"] for c in groups["failed"]):
        for key in ("generating",):
            groups[key] = [c for c in groups[key] if c["slug"] != gen["projectSlug"]]
        try:
            s = backend._project_summary(gen["projectSlug"])
            if not s["videoAvailable"]:
                groups["failed"].append({"slug": s["slug"], "title": s["title"], "thumbnail": s["thumbnail"], "durationSeconds": None,
                                         "channelTitle": gen.get("channelTitle"), "status": "needs_attention", "statusLabel": "Needs Attention",
                                         "date": gen.get("finishedAt"), "attention": gen.get("attention"), "generationId": gen["id"]})
        except HTTPException:
            pass
    if gen and gen.get("status") == "running" and not gen.get("projectSlug"):
        groups["generating"].insert(0, {"slug": None, "title": gen.get("title"), "status": "running", "statusLabel": "Generating",
                                        "channelTitle": gen.get("channelTitle"), "date": gen.get("startedAt"), "generationId": gen["id"]})
    for key in groups:
        groups[key].sort(key=lambda c: c.get("date") or "", reverse=True)
    return groups


@router.get("/videos")
def get_videos() -> dict[str, Any]:
    return video_cards()


@router.get("/videos/{slug}")
def get_video(slug: str) -> dict[str, Any]:
    backend = B()
    slug = backend.safe_slug(slug)
    s = backend._project_summary(slug)
    render = backend.render(slug)
    gate = backend._publish_gate(slug)
    row = _published_slugs().get(slug)
    ch = channel_for_domain(s["domain"])
    return {**s, "videoUrl": render.get("videoUrl"), "resolution": render.get("resolution"), "qcWarnings": render.get("warnings") or [],
            "channel": gate.get("channel") or ({"id": ch["channelId"], "title": ch["title"]} if ch else None),
            "publishEligible": gate["eligible"], "publishBlockers": gate["blockers"], "attempt": gate.get("attempt"),
            "publishedRecord": row, "stats": _stats_for(slug, row), "canAccept": s["status"] == "waiting_for_video_review" and not s["accepted"]}


class RegenerateIn(BaseModel):
    reason: str = Field(min_length=4, max_length=1000)


@router.post("/videos/{slug}/regenerate")
def regenerate_video(slug: str, body: RegenerateIn) -> dict[str, Any]:
    """Regenerate / Fix: the existing human reject-render (archives the review package, never deletes it), then Standard Generation
    resumes the same project. Accepted or published videos are locked."""
    backend = B()
    slug = backend.safe_slug(slug)
    s = backend._project_summary(slug)
    if s["accepted"] or s["published"]:
        raise HTTPException(status_code=409, detail="This video was already approved or posted and is locked.")
    if s["status"] != "waiting_for_video_review":
        raise HTTPException(status_code=409, detail="Only a finished video waiting for your review can be re-rendered here.")
    backend.reject_render(slug, backend.RejectRenderIn(reviewer="", reason=body.reason))
    card = next((c for c in topic_library() if c.get("projectSlug") == slug), None)
    if not card:
        raise HTTPException(status_code=404, detail="The render was archived, but its topic could not be found to restart generation.")
    return generate(GenerateIn(topicId=card["id"], channelId=card.get("channelId") or ""))


def _automation_summary() -> dict[str, Any]:
    backend = B()
    engine = getattr(backend, "automation_engine", None)
    if engine is None:
        return {"available": False, "status": "UNAVAILABLE", "profiles": []}
    try:
        ov = engine.overview()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "status": "ERROR", "error": str(exc)[:200], "profiles": []}
    profiles = ov.get("profiles") or []
    enabled = [p for p in profiles if p.get("enabled")]
    weekly_cap = sum(float((p.get("budgets") or {}).get("max_spend_per_week") or 0) for p in enabled)
    return {"available": True, "status": ov.get("status"), "nextProductionRun": ov.get("nextProductionRun"), "nextPublishSlot": ov.get("nextPublishSlot"),
            "nextAction": ov.get("nextAction"), "weeklySpend": ov.get("weeklySpend"), "weeklyCap": round(weekly_cap, 2),
            "profiles": [{"id": p["id"], "name": p["name"], "enabled": p.get("enabled"), "paused": p.get("paused"), "mode": p.get("mode"),
                          "channelId": p.get("channel_id"), "channelTitle": p.get("channel_title"), "statusReason": p.get("status_reason")} for p in profiles]}


def _channel_perf(channel_id: str) -> dict[str, Any]:
    store = analytics_store_or_none()
    out: dict[str, Any] = {"synced": False}
    if not store:
        return out
    ch = store.get_channel(channel_id)
    st = store.sync_state(channel_id)
    today = datetime.now(timezone.utc).date()
    rows = store.daily("channel_daily", "channel_id", channel_id, (today - timedelta(days=28)).isoformat())
    summ = A.summarize_rows(rows)
    vids = store.videos(channel_id)
    return {"synced": bool(ch), "subscribers": (ch or {}).get("subscriber_count"), "totalViews": (ch or {}).get("view_count"),
            "views28d": summ["views"], "watchHours28d": summ["hoursWatched"], "subsNet28d": summ["subsNet"],
            "statsFetchedAt": (ch or {}).get("fetched_at"), "processedThrough": st.get("processedThrough"),
            "lastPublished": ({"videoId": vids[0]["video_id"], "title": vids[0]["title"], "publishedAt": vids[0]["published_at"],
                               "views": vids[0].get("view_count")} if vids else None),
            "lastSync": st.get("lastPublicSync") or st.get("lastProcessedSync"), "syncError": st.get("lastError")}


def _next_slot_for(profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    engine = getattr(B(), "automation_engine", None)
    if engine is None or not profiles:
        return None
    now = datetime.now(timezone.utc).isoformat()
    slots = []
    for p in profiles:
        try:
            slots += [s for s in engine.store.list_slots(p["id"]) if s.get("status") in ("PLANNED", "PRODUCTION_QUEUED", "IN_PRODUCTION",
                      "WAITING_FOR_REVIEW", "READY", "WAITING_FOR_PUBLISH") and (s.get("scheduled_publish_utc") or "") >= now[:19]]
        except Exception:  # noqa: BLE001
            continue
    return min(slots, key=lambda s: s.get("scheduled_publish_utc") or "") if slots else None


def _default_visibility(domains: list[str]) -> str | None:
    for dom in domains:
        prof = _read(Path(B().ROOT) / "profiles" / f"{dom}.json", {}) or {}
        vis = (prof.get("publishing") or {}).get("publish_default_privacy")
        if vis:
            return vis
    return None


def channel_cards() -> list[dict[str, Any]]:
    backend = B()
    auto = _automation_summary()
    published = backend._publish_history_rows()
    out = []
    for ch in channel_list():
        auth = A.auth_status(backend.ROOT, ch)
        try:
            from scripts.youtube_factory.core.publishing import profile_status

            blockers = profile_status(Path(backend.ROOT), ch["domains"][0]).get("publish_blockers", [])
        except Exception as exc:  # noqa: BLE001
            blockers = [str(exc)]
        profs = [p for p in auto.get("profiles", []) if p.get("channelId") == ch["channelId"]]
        on = [p for p in profs if p.get("enabled") and not p.get("paused")]
        nxt = _next_slot_for(on)  # this channel's own automation slots only (never another channel's schedule)
        last = next((r for r in published if r.get("channelId") == ch["channelId"]), None)
        from .channels import channel_meta

        meta = channel_meta(ch["channelId"])
        store = analytics_store_or_none()
        yt = (store.get_channel(ch["channelId"]) if store else None) or {}
        out.append({"channelId": ch["channelId"], "title": ch["title"], "domains": ch["domains"], "domainLabels": ch["domainLabels"],
                    "handle": yt.get("handle") or meta.get("handle"), "thumbnail": yt.get("thumbnail") or meta.get("thumbnail"),
                    "credentialsProfile": ch.get("credentialsProfile"), "source": meta.get("source") or "existing configuration",
                    "videosPublished": sum(1 for r in published if r.get("channelId") == ch["channelId"]),
                    "youtubeUrl": f"https://www.youtube.com/channel/{ch['channelId']}",
                    "studioUrl": f"https://studio.youtube.com/channel/{ch['channelId']}",
                    "defaultVisibility": _default_visibility(ch["domains"]),
                    "connected": auth["uploadToken"]["exists"], "publishingReady": ch["productionReady"] and not blockers, "publishBlockers": blockers,
                    "automationOn": bool(on), "automationProfiles": profs,
                    "nextScheduled": ({"publishAt": nxt.get("scheduled_publish_utc"), "productionAt": nxt.get("production_start_utc"),
                                       "local": nxt.get("scheduled_publish_local")} if isinstance(nxt, dict) else None),
                    "lastPublishedRecord": last, "analytics": {**_channel_perf(ch["channelId"]), "authorized": auth["analyticsAuthorized"]}})
    return out


@router.get("/themes")
def get_themes() -> dict[str, Any]:
    return {"themes": sorted(p.stem for p in (Path(B().ROOT) / "themes").glob("*.json"))}


@router.get("/channels")
def get_channels() -> list[dict[str, Any]]:
    return channel_cards()


@router.get("/channels/{channel_id}")
def get_channel_detail(channel_id: str) -> dict[str, Any]:
    card = next((c for c in channel_cards() if c["channelId"] == channel_id), None)
    if not card:
        raise HTTPException(status_code=404, detail="Channel not found.")
    vids = video_cards()
    mine = {k: [v for v in rows if v.get("channelId") == channel_id] for k, rows in vids.items()}
    return {**card, "videos": mine, "auth": A.auth_status(B().ROOT, _channel(channel_id))}


@router.get("/home")
def home() -> dict[str, Any]:
    backend = B()
    s = backend.settings_obj()
    spend = float(backend._spend())
    vids = video_cards()
    auto = _automation_summary()
    channels = channel_cards()
    return {
        "generation": current_generation()["generation"],
        "readyToPost": vids["ready"][:6], "recentPublished": (vids["published"] + vids["scheduled"])[:6],
        "automation": auto, "channels": channels,
        "budget": {"spent": round(spend, 4), "cap": s.max_spend_usd, "remaining": round(max(0.0, s.max_spend_usd - spend), 4) if s.max_spend_usd else None,
                   "automationWeeklyCap": auto.get("weeklyCap"), "automationWeeklySpend": auto.get("weeklySpend"),
                   "standardBudgetPerVideo": creator_settings()["standardBudgetPerVideo"]},
        "factoryBusy": bool(backend.jobs.active),
    }


# ---------------------------------------------------------------- analytics runtime + routes

_ANALYTICS: dict[str, Any] = {"store": None, "engine": None, "connect": None}


def start_analytics_runtime(db_path: Path, *, root: Path, background: bool, client_factory: Any = None,
                            interval_seconds: float = 900.0) -> None:
    store = A.AnalyticsStore(db_path)
    engine = A.AnalyticsSyncEngine(root, store, client_factory=client_factory)
    _ANALYTICS.update(store=store, engine=engine, connect=A.ConnectManager(root))
    if background:
        engine.start_background(interval_seconds)  # does nothing for a channel until the user's first manual sync


def stop_analytics_runtime() -> None:
    engine = _ANALYTICS.get("engine")
    if engine is not None:
        engine.stop_background()
    _ANALYTICS.update(store=None, engine=None, connect=None)


def analytics_store_or_none() -> A.AnalyticsStore | None:
    return _ANALYTICS.get("store")


def _analytics_required() -> A.AnalyticsStore:
    store = _ANALYTICS.get("store")
    if store is None:
        raise HTTPException(status_code=503, detail="Analytics is not started.")
    return store


def _engine_required() -> A.AnalyticsSyncEngine:
    engine = _ANALYTICS.get("engine")
    if engine is None:
        raise HTTPException(status_code=503, detail="Analytics is not started.")
    return engine


def _default_channel_id(channel_id: str | None) -> str:
    if channel_id:
        _channel(channel_id)
        return channel_id
    chans = channel_list()
    if not chans:
        raise HTTPException(status_code=404, detail="No channel is configured.")
    return chans[0]["channelId"]


@analytics_router.get("/status")
def analytics_status(channel: str | None = None) -> dict[str, Any]:
    store = _analytics_required()
    cid = _default_channel_id(channel)
    ch = _channel(cid)
    engine = _engine_required()
    connect = _ANALYTICS.get("connect")
    return {"channel": {"channelId": cid, "title": ch["title"]}, "auth": A.auth_status(B().ROOT, ch), "sync": store.sync_state(cid),
            "syncRunning": engine.running_channel == cid, "connect": connect.status() if connect else {"status": "idle"},
            "settings": store.settings(), "latencyNote": A.LATENCY_NOTE,
            "schedule": {"publicEveryHours": A.PUBLIC_SYNC_HOURS, "processedEveryHours": A.PROCESSED_SYNC_HOURS},
            "recentSyncs": store.sync_log(cid, limit=8)}


class ChannelIn(BaseModel):
    channelId: str = Field(default="", max_length=100)


class SyncIn(ChannelIn):
    kind: str = Field(default="all", max_length=12)


@analytics_router.post("/connect")
def analytics_connect(body: ChannelIn) -> dict[str, Any]:
    _analytics_required()
    ch = _channel(_default_channel_id(body.channelId))
    connect: A.ConnectManager = _ANALYTICS["connect"]
    try:
        return connect.start(ch)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@analytics_router.post("/sync")
def analytics_sync(body: SyncIn) -> dict[str, Any]:
    engine = _engine_required()
    cid = _default_channel_id(body.channelId)
    ch = _channel(cid)
    if not A.auth_status(B().ROOT, ch)["analyticsAuthorized"]:
        raise HTTPException(status_code=409, detail="Connect analytics first. Syncing needs the read-only analytics permission.")
    if engine.running_channel:
        raise HTTPException(status_code=409, detail="An analytics sync is already running.")
    if body.kind not in ("public", "processed", "all"):
        raise HTTPException(status_code=422, detail="kind must be public, processed or all.")
    threading.Thread(target=lambda: engine.sync(cid, body.kind, trigger="manual"), daemon=True, name="ytf-analytics-manual-sync").start()
    return {"started": True, "channelId": cid, "kind": body.kind}


@analytics_router.get("/overview")
def analytics_overview(channel: str | None = None, range: str = "28") -> dict[str, Any]:  # noqa: A002 - query parameter name
    store = _analytics_required()
    cid = _default_channel_id(channel)
    now = datetime.now(timezone.utc)
    today = now.date()
    start = A.range_start(range, today)
    rows = store.daily("channel_daily", "channel_id", cid, start)
    summary = A.summarize_rows(rows)
    vids = store.videos(cid)
    in_range = [v for v in vids if not start or (v.get("published_at") or "")[:10] >= start]
    ch = store.get_channel(cid)
    public_vids = [v for v in vids if v.get("privacy_status") in (None, "public")]
    recent = []
    for v in vids[:25]:
        m = A.video_metrics(store, v)
        perf = A.classify_performance(store, v, public_vids, now=now)
        recent.append({"videoId": v["video_id"], "title": v["title"], "publishedAt": v["published_at"], "durationSeconds": v["duration_seconds"],
                       "privacy": v["privacy_status"], "views": v["view_count"], "likes": v["like_count"], "comments": v["comment_count"],
                       "watchHours": m["hoursWatched"], "avgViewDuration": m["avgViewDuration"], "avgViewPct": m["avgViewPct"],
                       "label": perf["label"], "labelReason": perf["reason"], "topicType": A.TOPIC_TYPES.get(v.get("topic_type") or "", None),
                       "projectSlug": v.get("project_slug")})
    series = [{"day": r["day"], "views": r["views"], "minutesWatched": r["minutes_watched"], "subsNet": ((r["subs_gained"] or 0) - (r["subs_lost"] or 0))
               if r["subs_gained"] is not None or r["subs_lost"] is not None else None, "avgViewDuration": r["avg_view_duration"],
               "provisional": bool(r["provisional"])} for r in rows]
    st = store.sync_state(cid)
    return {"channelId": cid, "range": range, "latencyNote": A.LATENCY_NOTE,
            "live": {"subscribers": (ch or {}).get("subscriber_count"), "totalViews": (ch or {}).get("view_count"), "videoCount": (ch or {}).get("video_count"),
                     "fetchedAt": (ch or {}).get("fetched_at"),
                     "publicViewsAllVideos": sum(v.get("view_count") or 0 for v in vids) if vids else None},
            "processed": {**summary, "processedThrough": st.get("processedThrough"), "videosPublished": len(in_range)},
            "series": series, "videos": recent, "insights": store.insights(cid), "alerts": store.alerts(cid),
            "signals": A.topic_signals(store, cid, now=now), "settings": store.settings(), "sync": st,
            "hasData": bool(ch or rows)}


@analytics_router.get("/videos/{video_id}")
def analytics_video(video_id: str) -> dict[str, Any]:
    store = _analytics_required()
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
        raise HTTPException(status_code=400, detail="Invalid video id.")
    v = store.video(video_id)
    if not v:
        raise HTTPException(status_code=404, detail="This video has no analytics yet. Run a sync first.")
    now = datetime.now(timezone.utc)
    vids = store.videos(v["channel_id"])
    public_vids = [x for x in vids if x.get("privacy_status") in (None, "public")]
    rows = store.daily("video_daily", "video_id", video_id)
    m = A.summarize_rows(rows)
    age = A.video_age_days(v, now)
    perf = A.classify_performance(store, v, public_vids, now=now)

    def avg_of(group: list[dict[str, Any]]) -> dict[str, Any] | None:
        mets = [A.summarize_rows([r for r in A.first_days(store, g, 28) if not r.get("provisional")]) for g in group if g["video_id"] != video_id]
        mets = [x for x in mets if x["days"]]
        if not mets:
            return None
        def mean(key: str) -> float | None:
            vals = [x[key] for x in mets if x.get(key) is not None]
            return sum(vals) / len(vals) if vals else None
        return {"videos": len(mets), "views": mean("views"), "watchHours": mean("hoursWatched"), "avgViewDuration": mean("avgViewDuration"),
                "avgViewPct": mean("avgViewPct"), "subsNet": mean("subsNet")}

    own28 = A.summarize_rows([r for r in A.first_days(store, v, 28) if not r.get("provisional")])
    similar = [x for x in public_vids if x.get("topic_family") == v.get("topic_family") and v.get("topic_family") not in (None, "other")] or \
              [x for x in public_vids if x.get("topic_type") == v.get("topic_type")]
    cumulative, total = [], 0.0
    for r in rows:
        total += r.get("views") or 0
        cumulative.append({"day": r["day"], "views": r["views"], "cumulativeViews": total, "avgViewDuration": r["avg_view_duration"],
                           "provisional": bool(r["provisional"])})
    return {"video": {"videoId": video_id, "title": v["title"], "publishedAt": v["published_at"], "durationSeconds": v["duration_seconds"],
                      "privacy": v["privacy_status"], "projectSlug": v.get("project_slug"), "watchUrl": f"https://youtu.be/{video_id}",
                      "topicType": A.TOPIC_TYPES.get(v.get("topic_type") or "", None), "topicFamily": v.get("topic_family"), "ageDays": age},
            "live": {"views": v["view_count"], "likes": v["like_count"], "comments": v["comment_count"], "fetchedAt": v["stats_fetched_at"],
                     "snapshots": store.stat_snapshots(video_id)[-60:]},
            "processed": m, "first28": own28, "label": perf, "series": cumulative,
            "compare": {"channelAverage": avg_of(public_vids), "recent10": avg_of(public_vids[:11]), "similarTopic": avg_of(similar)},
            "latencyNote": A.LATENCY_NOTE}


@analytics_router.get("/signals")
def analytics_signals(channel: str | None = None) -> dict[str, Any]:
    store = _analytics_required()
    cid = _default_channel_id(channel)
    sig = A.topic_signals(store, cid)
    best = next((s for s in sig if s["kind"] == "family" and s["lift"] > 0), None)
    worst = next((s for s in reversed(sig) if s["kind"] == "family" and s["lift"] < 0), None)
    return {"channelId": cid, "enabled": bool(store.settings().get("usePerformanceFeedback")), "signals": sig, "insights": store.insights(cid),
            "best": best, "weakest": worst, "maxLift": A.FEEDBACK_MAX_LIFT}


class AnalyticsSettingsIn(BaseModel):
    usePerformanceFeedback: bool


@analytics_router.post("/settings")
def analytics_settings(body: AnalyticsSettingsIn) -> dict[str, Any]:
    return _analytics_required().update_settings(usePerformanceFeedback=bool(body.usePerformanceFeedback))


@analytics_router.post("/alerts/{alert_id}/dismiss")
def dismiss_alert(alert_id: int) -> dict[str, Any]:
    return {"dismissed": _analytics_required().dismiss_alert(alert_id)}
