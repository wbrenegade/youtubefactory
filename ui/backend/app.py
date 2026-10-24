from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator


ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "ui"
BACKEND_DATA = UI_DIR / "backend" / "data"
JOB_DIR = BACKEND_DATA / "jobs"
PUBLISH_DRAFT_DIR = BACKEND_DATA / "publish-overrides"
from .publish_history import history_path as _publish_history_path
from .publish_history import history_rows as _canonical_publish_history

PUBLISH_HISTORY_PATH = _publish_history_path(ROOT)
PUBLISH_ATTEMPTS_PATH = BACKEND_DATA / "publish-attempts.json"
FRONTEND_DIST = UI_DIR / "frontend" / "dist"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
DOMAIN_IDS = {"automotive", "technology", "science", "history", "home_repair", "personal_finance", "general_education"}
DOMAIN_LABELS = {
    "automotive": "Automotive", "technology": "Technology", "science": "Science", "history": "History",
    "home_repair": "Home Repair", "personal_finance": "Personal Finance", "general_education": "General Education",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def safe_slug(slug: str) -> str:
    if not SLUG_RE.fullmatch(slug):
        raise HTTPException(status_code=400, detail="Invalid project slug.")
    path = (ROOT / "projects" / slug).resolve()
    if not path.is_relative_to((ROOT / "projects").resolve()):
        raise HTTPException(status_code=400, detail="Invalid project slug.")
    if not (path / "topic.json").is_file():
        raise HTTPException(status_code=404, detail="Project not found.")
    return slug


def settings_obj():
    from scripts.youtube_factory.phase3.config import load_settings
    return load_settings(ROOT)


def _format_status(status: str) -> str:
    labels = {
        "queued": "Queued", "running": "In Progress", "paused": "Paused", "blocked": "Blocked",
        "failed": "Needs Attention", "waiting_for_script_review": "Waiting for Script Review",
        "waiting_for_video_review": "Needs Video Review", "completed": "Completed", "removed": "Removed",
        "legacy": "Imported Project", "ready_to_upload": "Ready to Upload", "review": "Script Review",
        "idea": "Idea", "classified": "Planning", "researching": "Researching", "evidence_ready": "Evidence Ready",
        "scripted": "Script Ready", "approved": "Approved", "rendering": "Rendering", "rendered": "Rendered",
        "qc_passed": "QC Passed", "uploaded": "Published",
    }
    return labels.get(status, status.replace("_", " ").title())


def _project_paths(slug: str) -> Path:
    slug = safe_slug(slug)
    return ROOT / "projects" / slug


def _project_status(slug: str) -> tuple[str, str]:
    from scripts.youtube_factory.core.autopilot import derive_status, overview
    from scripts.youtube_factory.phase3.project import Project
    ov = overview(ROOT)
    queue_row = next((x for x in ov["items"] if x.get("project") == slug), None)
    if queue_row:
        return queue_row["status"], queue_row.get("note", "")
    return derive_status(Project(ROOT, slug))


def _spend() -> float:
    from scripts.youtube_factory.phase3.llm import SpendLedger
    s = settings_obj()
    return float(SpendLedger(s.spend_ledger).total())


def _render_video_path(path: Path) -> Path | None:
    ready = path / "ready_for_review" / "video.mp4"
    if ready.is_file() and ready.resolve().is_relative_to(path.resolve()):
        return ready
    report = read_json(path / "render_report.json", {}) or {}
    raw = Path(report.get("video", ""))
    candidate = raw if raw.is_absolute() else (ROOT / raw)
    if candidate.is_file() and candidate.resolve().is_relative_to((ROOT / "videos").resolve()):
        return candidate
    return None


def _thumbnail_path(path: Path) -> Path | None:
    ready = path / "ready_for_review" / "thumbnail.png"
    if ready.is_file() and ready.resolve().is_relative_to(path.resolve()):
        return ready
    report = read_json(path / "render_report.json", {}) or {}
    raw = Path(report.get("thumbnail", ""))
    candidate = raw if raw.is_absolute() else (ROOT / raw)
    if candidate.is_file() and candidate.resolve().is_relative_to((ROOT / "thumbnails").resolve()):
        return candidate
    return None


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


PUBLISH_STORE_LOCK = threading.RLock()


def _publish_draft_path(slug: str) -> Path:
    return PUBLISH_DRAFT_DIR / f"{safe_slug(slug)}.json"


def _read_publish_draft(slug: str) -> dict[str, Any] | None:
    value = read_json(_publish_draft_path(slug))
    return value if isinstance(value, dict) else None


def _save_publish_draft(slug: str, draft: dict[str, Any]) -> None:
    with PUBLISH_STORE_LOCK:
        _atomic_json(_publish_draft_path(slug), {**draft, "updatedAt": now()})


def _publish_attempts() -> list[dict[str, Any]]:
    value = read_json(PUBLISH_ATTEMPTS_PATH, [])
    return value if isinstance(value, list) else []


def _save_publish_attempts(rows: list[dict[str, Any]]) -> None:
    with PUBLISH_STORE_LOCK:
        _atomic_json(PUBLISH_ATTEMPTS_PATH, rows)


def _latest_publish_attempt(slug: str) -> dict[str, Any] | None:
    rows = [x for x in _publish_attempts() if x.get("slug") == slug]
    rows.sort(key=lambda x: x.get("startedAt") or "")
    return dict(rows[-1]) if rows else None


def _update_publish_attempt(attempt_id: str, **values: Any) -> dict[str, Any] | None:
    with PUBLISH_STORE_LOCK:
        rows = _publish_attempts()
        for row in rows:
            if row.get("id") == attempt_id:
                row.update(values, updatedAt=now())
                _atomic_json(PUBLISH_ATTEMPTS_PATH, rows)
                return dict(row)
    return None


def _append_publish_history(record: dict[str, Any]) -> None:
    with PUBLISH_STORE_LOCK:
        rows = read_json(PUBLISH_HISTORY_PATH, [])
        if not isinstance(rows, list):
            rows = []
        if not any(x.get("videoId") == record.get("videoId") for x in rows):
            rows.append(record)
            _atomic_json(PUBLISH_HISTORY_PATH, rows)


def _normalise_publish_draft(payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "").strip()
    description = str(payload.get("description") or "")
    visibility = str(payload.get("visibility") or "private").lower()
    scheduled_local = str(payload.get("scheduledLocal") or "").strip()
    zone_name = str(payload.get("timezone") or "UTC").strip()
    if not title:
        raise HTTPException(status_code=422, detail="A video title is required.")
    if len(title) > 100:
        raise HTTPException(status_code=422, detail="YouTube titles must be 100 characters or fewer.")
    if len(description) > 5000:
        raise HTTPException(status_code=422, detail="YouTube descriptions must be 5,000 characters or fewer.")
    if visibility not in {"private", "unlisted", "public"}:
        raise HTTPException(status_code=422, detail="Choose Private, Unlisted, or Public visibility.")
    publish_at = None
    schedule_display = None
    if scheduled_local:
        if visibility != "public":
            raise HTTPException(status_code=422, detail="Scheduled videos become public at the scheduled time. Choose Public visibility to schedule.")
        try:
            local_time = datetime.fromisoformat(scheduled_local)
            zone = ZoneInfo(zone_name)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise HTTPException(status_code=422, detail="Enter a valid local date/time and IANA timezone.") from exc
        if local_time.tzinfo is not None:
            raise HTTPException(status_code=422, detail="Scheduled date/time must be local; choose its timezone separately.")
        first = local_time.replace(tzinfo=zone, fold=0)
        second = local_time.replace(tzinfo=zone, fold=1)
        if first.utcoffset() != second.utcoffset():
            raise HTTPException(status_code=422, detail="That local time is ambiguous because of a daylight-saving change. Choose another time.")
        round_trip = first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if round_trip != local_time:
            raise HTTPException(status_code=422, detail="That local time does not exist because of a daylight-saving change. Choose another time.")
        utc_time = first.astimezone(timezone.utc)
        if utc_time <= datetime.now(timezone.utc):
            raise HTTPException(status_code=422, detail="Scheduled publish time must be in the future.")
        publish_at = utc_time.isoformat(timespec="seconds").replace("+00:00", "Z")
        schedule_display = {"local": local_time.isoformat(timespec="minutes"), "timezone": zone_name, "utc": publish_at}
    return {"title": title, "description": description, "visibility": visibility,
            "scheduledLocal": scheduled_local, "timezone": zone_name, "publishAt": publish_at,
            "schedule": schedule_display}


def _publish_gate(slug: str, *, include_attempt: bool = True) -> dict[str, Any]:
    slug = safe_slug(slug)
    path = ROOT / "projects" / slug
    summary = _project_summary(slug)
    topic = read_json(path / "topic.json", {}) or {}
    meta = read_json(path / "metadata.json", {}) or {}
    blockers: list[str] = []
    if (topic.get("fixture") or (path / "ready_for_review" / "NON-PUBLISHABLE_TEST_FIXTURE.txt").exists()):
        blockers.append("Test fixture projects cannot be published.")
    if not summary["accepted"]:
        blockers.append("The render has not been accepted by a human.")
    if not summary["qcPassed"]:
        blockers.append("The latest render has not passed QC.")
    if not summary["videoAvailable"]:
        blockers.append("The accepted render file is not available.")

    from scripts.youtube_factory.core.publishing import profile_for_project, publish_blockers, publishing
    from scripts.youtube_factory.core.state import resume_point
    from scripts.youtube_factory.phase3.project import Project
    try:
        profile = profile_for_project(ROOT, topic)
        profile_publish = publishing(profile)
        profile_id = profile.get("id", topic.get("domain") or "automotive")
        blockers.extend(publish_blockers(ROOT, profile, topic=topic, meta=meta))
        project = Project(ROOT, slug)
        current_state = resume_point(project)
        if current_state != "ready_to_upload":
            blockers.append(f"Factory publishing state is '{current_state}', not ready_to_upload.")
        try:
            project.check_render_allowed()
        except Exception as exc:
            blockers.append(f"Factory render check: {exc}")
    except Exception as exc:
        profile_publish = {}
        profile_id = topic.get("domain") or "automotive"
        blockers.append(f"Publishing profile could not be checked: {exc}")

    if summary["published"]:
        blockers.append("This project already has a successful factory upload record.")
    attempt = _latest_publish_attempt(slug) if include_attempt else None
    if attempt and attempt.get("status") in {"preparing", "uploading", "unknown", "reconciliation_required", "completed"}:
        if attempt.get("status") != "completed" or not summary["published"]:
            blockers.append(attempt.get("message") or "A previous upload attempt must be reconciled before another upload.")
    if attempt and attempt.get("status") == "failed" and not attempt.get("retryAllowed", False):
        blockers.append(attempt.get("message") or "A previous upload attempt must be reconciled before another upload.")

    render_path = _render_video_path(path)
    thumb_path = _thumbnail_path(path)
    report = read_json(path / "render_report.json", {}) or {}
    qc = read_json(path / "render_qc.json", {}) or {}
    titles = meta.get("titles") or [summary["title"]]
    if not isinstance(titles, list) or not titles:
        titles = [summary["title"]]
    selected_title = (meta.get("selected") or {}).get("title", 0)
    if not isinstance(selected_title, int) or selected_title < 0 or selected_title >= len(titles):
        selected_title = 0
    publish_meta = meta.get("publish") or {}
    default_visibility = publish_meta.get("privacy") or profile_publish.get("publish_default_privacy") or "private"
    if default_visibility not in {"private", "unlisted", "public"}:
        default_visibility = "private"
    draft = _read_publish_draft(slug)
    if draft:
        try:
            draft = _normalise_publish_draft(draft)
            draft_error = None
        except HTTPException as exc:
            draft_error = str(exc.detail)
    else:
        draft_error = None
    shown_draft = draft or {"title": str(titles[selected_title])[:100],
                            "description": meta.get("description_full") or meta.get("description", ""),
                            "visibility": default_visibility, "scheduledLocal": "", "timezone": "",
                            "publishAt": None, "schedule": None}
    blockers = list(dict.fromkeys(blockers))
    return {
        "slug": slug, "title": summary["title"], "domain": summary["domain"], "domainLabel": summary["domainLabel"],
        "eligible": not blockers, "blockers": blockers,
        "channel": {"id": profile_publish.get("youtube_channel_id"),
                    "title": profile_publish.get("youtube_channel_title"), "profile": profile_id,
                    "productionReady": bool(profile_publish.get("production_ready"))},
        "categoryId": profile_publish.get("youtube_category_id"), "metadata": shown_draft, "draftSaved": bool(_read_publish_draft(slug)),
        "tags": meta.get("tags") or [], "durationSeconds": report.get("duration_seconds"),
        "sizeBytes": render_path.stat().st_size if render_path else None,
        "qcPassed": summary["qcPassed"], "qcWarnings": qc.get("warnings") or [],
        "renderedAt": report.get("rendered_at"), "thumbnailUrl": f"/api/projects/{slug}/render/thumbnail" if thumb_path else None,
        "thumbnailAvailable": bool(thumb_path), "draftError": draft_error,
        "attempt": attempt,
    }


def _publish_history_rows() -> list[dict[str, Any]]:
    """The canonical Phase 12 history (shared with Phase 13 topic duplicate checks): ui/backend/publish_history.py."""
    return _canonical_publish_history(ROOT)


def _pid_is_running(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return int(kernel.GetLastError()) != 87  # ERROR_INVALID_PARAMETER means the PID is gone.
            kernel.CloseHandle(handle)
            return True
        except Exception:
            return True  # On uncertainty, keep the retry lock.
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def _recover_publish_attempts(manager: "JobManager") -> None:
    changed = False
    with PUBLISH_STORE_LOCK:
        rows = _publish_attempts()
        for attempt in rows:
            if attempt.get("status") not in {"preparing", "uploading"}:
                continue
            job = manager.get(attempt.get("jobId", "")) if attempt.get("jobId") else None
            if job and job.get("status") == "running":
                continue
            pid_running = _pid_is_running(attempt.get("uploaderPid"))
            upload_started = bool(attempt.get("uploadStarted") or attempt.get("uploaderLaunching")) or pid_running
            attempt.update(status="unknown" if upload_started else "failed",
                           retryAllowed=not upload_started, updatedAt=now(), finishedAt=now(),
                           message=("The previous upload job was interrupted after upload began. Check YouTube and reconcile before retrying."
                                    if upload_started else "The previous job stopped before the uploader began sending the video; retry is safe."))
            changed = True
        if changed:
            _atomic_json(PUBLISH_ATTEMPTS_PATH, rows)


def _project_summary(slug: str) -> dict[str, Any]:
    path = _project_paths(slug)
    topic = read_json(path / "topic.json", {}) or {}
    status, note = _project_status(slug)
    script = read_json(path / "script.json", {}) or {}
    storyboard = read_json(path / "storyboard.json", {}) or {}
    report = read_json(path / "render_report.json", {}) or {}
    acceptance = read_json(path / "video_acceptance.json", {}) or {}
    budget = read_json(path / "budget.json", {}) or {}
    domain = topic.get("domain") or "automotive"
    title = topic.get("question") or topic.get("idea") or slug.replace("_", " ").title()
    if acceptance.get("decision") == "accepted":
        status = "completed"
    runtime = report.get("duration_seconds") or storyboard.get("estimated_seconds")
    qc = read_json(path / "render_qc.json", {}) or {}
    thumbnail = _thumbnail_path(path)
    from scripts.youtube_factory.core.autopilot import Queue
    queue_item = next((x for x in Queue(ROOT).items if x.get("project_slug") == slug), None)
    pipeline = (read_json(path / "status.json", {}) or {}).get("pipeline") or {}
    pipeline_state = pipeline.get("state")
    published = acceptance.get("published") is True or pipeline_state == "uploaded"
    stage_state = pipeline_state or _infer_stage(path, acceptance)
    return {
        "slug": slug, "title": title, "domain": domain, "domainLabel": DOMAIN_LABELS.get(domain, domain.title()),
        "status": status, "statusLabel": _format_status(status), "note": note,
        "pipelineState": pipeline_state or stage_state.lower().replace(" ", "_"),
        "stage": _format_status(stage_state),
        "wordCount": script.get("word_count") or 0, "estimatedSeconds": storyboard.get("estimated_seconds"),
        "durationSeconds": runtime, "projectSpend": round(sum((budget.get("spent") or {}).values()), 4),
        "budgetTotal": budget.get("total"), "qcPassed": bool(report.get("qc_passed") and qc.get("passed")),
        "accepted": acceptance.get("decision") == "accepted", "published": bool(published),
        "queueItemId": queue_item.get("id") if queue_item else None, "queueStatus": queue_item.get("status") if queue_item else None,
        "renderedAt": report.get("rendered_at"), "thumbnail": f"/api/projects/{slug}/render/thumbnail" if thumbnail else None,
        "videoAvailable": _render_video_path(path) is not None,
    }


def _infer_stage(path: Path, acceptance: dict[str, Any]) -> str:
    if acceptance.get("decision") == "accepted":
        return "Ready"
    if (path / "ready_for_review" / "video.mp4").is_file():
        return "Video Review"
    if (path / "render_report.json").is_file():
        return "Render"
    if (path / "visuals" / "visual_approval.json").is_file():
        return "Render"
    if (path / "visuals" / "selection_report.json").is_file():
        return "Visual Review"
    if (path / "script.json").is_file():
        return "Script Review" if not (path / "approval.json").is_file() else "Narration"
    if (path / "coverage_matrix.json").is_file() or (path / "evidence.json").is_file():
        return "Evidence"
    if (path / "research_plan.json").is_file():
        return "Research"
    return "Idea"


def _queue_data() -> list[dict[str, Any]]:
    from scripts.youtube_factory.core.autopilot import overview
    from scripts.youtube_factory.core.autopilot import Queue
    ov = overview(ROOT)
    records = {r["id"]: r for r in Queue(ROOT).items}
    rows = []
    for item in ov["items"]:
        slug = item.get("project")
        original = records.get(item["id"], {})
        stage = _project_summary(slug)["stage"] if slug and (ROOT / "projects" / slug / "topic.json").exists() else "Queued"
        rows.append({
            "id": item["id"], "idea": item["idea"], "domain": DOMAIN_LABELS.get(original.get("domain"), (original.get("domain") or "").title()),
            "domainId": original.get("domain"), "status": item["status"], "statusLabel": _format_status(item["status"]),
            "projectSlug": slug, "addedAt": item.get("added_at"), "stage": stage, "note": item.get("note", ""),
            "priority": item.get("priority", "normal"), "notes": original.get("notes", ""),
        })
    for item in ov["unqueued_projects"]:
        slug = item.get("project")
        summary = _project_summary(slug) if slug else {}
        rows.append({"id": slug, "idea": item["idea"], "domain": summary.get("domainLabel", "General Education"),
                     "domainId": summary.get("domain"), "status": item["status"], "statusLabel": _format_status(item["status"]),
                     "projectSlug": slug, "addedAt": None, "stage": summary.get("stage", "Imported Project"),
                     "note": item.get("note", ""), "priority": "normal", "unqueued": True})
    return rows


def _pipeline_progress(slug: str) -> list[dict[str, Any]]:
    path = _project_paths(slug)
    topic = read_json(path / "topic.json", {}) or {}
    status = read_json(path / "status.json", {}) or {}
    pstate = (status.get("pipeline") or {}).get("state", "idea")
    accepted = (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted"
    script_approved = bool((read_json(path / "approval.json", {}) or {}).get("approved_at"))
    visual_approved = bool(read_json(path / "visuals" / "visual_approval.json", {}))
    rendered = bool(read_json(path / "render_report.json", {}))
    research_done = bool((read_json(path / "coverage_matrix.json", {}) or {}).get("ready")) or (path / "evidence.json").is_file()
    checks = [
        ("Idea", (path / "topic.json").is_file(), False),
        ("Research", research_done, pstate == "researching"),
        ("Evidence", (path / "coverage_matrix.json").is_file() or (path / "evidence.json").is_file(), False),
        ("Script", (path / "script.json").is_file(), pstate == "scripted"),
        ("Script Review", script_approved, pstate == "review" and not script_approved),
        ("Narration", (path / "final_narration_review.txt").is_file() or (path / "narration.txt").is_file(), False),
        ("Visuals", (path / "visuals" / "selection_report.json").is_file(), pstate in ("approved", "rendering")),
        ("Visual Review", visual_approved, False),
        ("Render", rendered, pstate == "rendering"),
        ("Video Review", accepted or (path / "ready_for_review" / "video.mp4").is_file(), pstate == "ready_to_upload" and not accepted),
        ("Ready", accepted or bool((read_json(path / "video_acceptance.json", {}) or {}).get("published")), False),
    ]
    first_open = next((i for i, (label, done, _) in enumerate(checks) if not done), len(checks) - 1)
    if accepted:
        first_open = len(checks)
    out = []
    for i, (label, done, waiting) in enumerate(checks):
        out.append({"label": label, "state": "completed" if done else ("current" if i == first_open else "upcoming"),
                    "waiting": bool(waiting), "current": i == first_open and not done})
    return out


def _script_text(script: dict[str, Any]) -> str:
    lines = []
    for section in script.get("sections", []):
        if section.get("title"):
            lines.append(str(section["title"]))
        for scene in section.get("scenes", []):
            narration = scene.get("narration") or ""
            if narration:
                lines.append(narration.strip())
        lines.append("")
    return "\n\n".join(lines).strip()


def _flags(path: Path) -> list[dict[str, Any]]:
    data = read_json(path / "flags.json", []) or []
    return data if isinstance(data, list) else data.get("flags", [])


def _project_activity(path: Path) -> list[dict[str, Any]]:
    status = read_json(path / "status.json", {}) or {}
    history = (status.get("pipeline") or {}).get("history", [])
    labels = {
        "idea": "Idea added", "classified": "Domain selected", "researching": "Research started", "evidence_ready": "Evidence ready",
        "scripted": "Script generated", "review": "Script ready for review", "approved": "Script approved", "rendering": "Render started",
        "rendered": "Render completed", "qc_passed": "Quality checks passed", "ready_to_upload": "Ready for video review",
        "uploaded": "Published", "video_accepted": "Render accepted",
    }
    result = [{"at": row.get("at"), "label": labels.get(row.get("state"), _format_status(row.get("state", "Update"))),
               "details": row.get("reason") or row.get("note") or row.get("event", "")} for row in history]
    acceptance = read_json(path / "video_acceptance.json", {}) or {}
    if acceptance:
        result.append({"at": acceptance.get("accepted_at"), "label": "Render accepted", "details": f"Accepted by {acceptance.get('reviewer', 'reviewer')}. Not published."})
    result.sort(key=lambda x: x.get("at") or "")
    return result[-24:][::-1]


class IdeaIn(BaseModel):
    idea: str = Field(min_length=8, max_length=240)
    domain: str
    notes: str = Field(default="", max_length=1000)

    def model_post_init(self, __context: Any) -> None:
        available = {p.stem for p in (ROOT / "profiles").glob("*.json")}
        if self.domain not in (available or DOMAIN_IDS):
            raise ValueError("Choose a configured domain profile.")


HUMAN_OPERATOR = "Human Operator"  # safe fallback audit identity for human UI actions without an explicit reviewer name


class ReviewIn(BaseModel):
    reviewer: str = Field(default=HUMAN_OPERATOR, max_length=100)
    note: str = Field(default="", max_length=1000)

    @field_validator("reviewer", mode="before")
    @classmethod
    def _reviewer_or_operator(cls, value: Any) -> str:
        name = str(value or "").strip()
        if name in ("YouTubeFactory Automation", "YouTubeFactory Standard Generation"):
            raise ValueError("The automation identity cannot be used for a human review action.")
        return name or HUMAN_OPERATOR


class RejectRenderIn(ReviewIn):
    reason: str = Field(min_length=4, max_length=1000)


class PublishDraftIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    visibility: str = Field(default="private", max_length=20)
    scheduledLocal: str = Field(default="", max_length=32)
    timezone: str = Field(default="UTC", min_length=1, max_length=80)


class PublishConfirmIn(PublishDraftIn):
    confirmed: bool = False
    channelId: str = Field(default="", max_length=100)


class PublishReconcileIn(BaseModel):
    outcome: str
    confirmed: bool = False
    videoId: str = Field(default="", max_length=100)
    channelId: str = Field(default="", max_length=100)


class RequestChangesIn(ReviewIn):
    note: str = Field(min_length=4, max_length=2000)


class JobManager:
    """Single in-process heavy job with durable state and append-only output logs."""
    def __init__(self, root: Path):
        self.data = root / "ui" / "backend" / "data"
        self.logs = self.data / "jobs"
        self.state_path = self.data / "jobs.json"
        self.guard = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = read_json(self.state_path, {}) or {}
        self.active: str | None = None
        for job in self.jobs.values():
            if job.get("status") == "running":
                job.update(status="interrupted", finishedAt=now(), message="The UI server stopped while this job was running.")
        self._save()

    def _save(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def log(self, job_id: str, line: str) -> None:
        line = str(line).rstrip()
        if not line:
            return
        with self.guard:
            path = self.logs / f"{job_id}.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{now()}] {line}\n")
            if job_id in self.jobs:
                self.jobs[job_id]["latestLine"] = line[:500]
                self.jobs[job_id]["updatedAt"] = now()
                self._save()

    def start(self, kind: str, fn: Callable[[Callable[[str], None]], Any]) -> dict[str, Any]:
        with self.guard:
            if self.active:
                current = self.jobs.get(self.active, {})
                raise HTTPException(status_code=409, detail=f"A factory job is already running: {current.get('label', 'Factory task')}.")
            job_id = uuid.uuid4().hex[:12]
            job = {"id": job_id, "kind": kind, "label": {"run_one_step": "Running one factory step", "run_until_review": "Running until human review", "resume": "Resuming project", "replace_visuals": "Finding replacements for rejected visuals", "publish": "Uploading to YouTube", "generate": "Generating video"}.get(kind, kind),
                   "status": "running", "startedAt": now(), "updatedAt": now(), "finishedAt": None, "latestLine": "Starting…", "result": None, "error": None}
            self.jobs[job_id] = job
            self.active = job_id
            self._save()
        thread = threading.Thread(target=self._run, args=(job_id, fn), daemon=True, name=f"ytf-{job_id}")
        thread.start()
        return dict(job)

    def _run(self, job_id: str, fn: Callable[[Callable[[str], None]], Any]) -> None:
        try:
            result = fn(lambda line: self.log(job_id, line))
            with self.guard:
                self.jobs[job_id].update(status="completed", finishedAt=now(), updatedAt=now(), latestLine="Job finished.", result=result)
        except Exception as exc:
            self.log(job_id, f"ERROR: {exc}")
            with self.guard:
                self.jobs[job_id].update(status="failed", finishedAt=now(), updatedAt=now(), latestLine="Job failed.", error=str(exc)[:2000])
        finally:
            with self.guard:
                if self.active == job_id:
                    self.active = None
                self._save()

    def list(self) -> list[dict[str, Any]]:
        with self.guard:
            return sorted((dict(j) for j in self.jobs.values()), key=lambda j: j.get("startedAt", ""), reverse=True)[:50]

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.guard:
            job = self.jobs.get(job_id)
            return dict(job) if job else None

    def ensure_idle(self) -> None:
        with self.guard:
            if self.active:
                current = self.jobs.get(self.active, {})
                raise HTTPException(status_code=409, detail=f"A factory job is running: {current.get('label', 'Factory task')}. Wait for it to finish before changing review or queue state.")


@asynccontextmanager
async def _lifespan(application: FastAPI):
    """Automation runtime lifecycle. Configuration is explicit: application.state.automation = {"db_path": ..., "classification": ...,
    "start_scheduler": bool, "interval_seconds": float, "enabled": bool}. Without it, the production database is used (the real server).
    Importing this module never opens a database or starts a thread."""
    cfg = dict(getattr(application.state, "automation", None) or {})
    if cfg.get("enabled", True):
        start_automation_runtime(db_path=cfg.get("db_path"), classification=cfg.get("classification"),
                                 start_scheduler=cfg.get("start_scheduler", True), interval_seconds=float(cfg.get("interval_seconds", 30.0)),
                                 runtime_lock=cfg.get("runtime_lock"))
        _start_analytics_for(cfg)
    try:
        yield
    finally:
        from .creator import stop_analytics_runtime

        stop_analytics_runtime()
        stop_automation_runtime()


app = FastAPI(title="YouTubeFactory Control Center", version="1.0.0", lifespan=_lifespan)
jobs = JobManager(ROOT)
_recover_publish_attempts(jobs)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"app": "YouTubeFactory", "ok": True, "time": now(), "automation": automation_health()}


@app.middleware("http")
async def local_same_origin_mutations(request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        if origin and origin not in {"http://127.0.0.1:8765", "http://localhost:8765"}:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=403, content={"detail": "Cross-origin local UI requests are not allowed."})
    return await call_next(request)


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import overview
    s = settings_obj()
    ov = overview(ROOT)
    all_items = ov["items"] + ov["unqueued_projects"]
    counts = {
        "queue": sum(1 for x in all_items if x["status"] in ("queued", "paused")),
        "inProgress": sum(1 for x in all_items if x["status"] == "running"),
        "waitingReview": sum(1 for x in all_items if x["status"] in ("waiting_for_script_review", "waiting_for_video_review")),
        "ready": sum(1 for x in all_items if x["status"] == "waiting_for_video_review"),
        "completed": sum(1 for x in all_items if x["status"] == "completed"),
    }
    all_projects = [_project_summary(p.name) for p in (ROOT / "projects").iterdir() if p.is_dir() and (p / "topic.json").is_file()
                    and not (read_json(p / "topic.json", {}) or {}).get("fixture")]
    all_projects.sort(key=lambda x: x.get("renderedAt") or "", reverse=True)
    active = next((p for p in all_projects if p["status"] in ("running", "waiting_for_script_review", "waiting_for_video_review")), None)
    from scripts.youtube_factory.core.autopilot import _next_action
    return {
        "counts": counts, "spend": _spend(), "lifetimeCap": s.max_spend_usd,
        "remainingBudget": max(0.0, s.max_spend_usd - _spend()) if s.max_spend_usd else None,
        "activeProject": active, "projects": all_projects, "recentVideos": [p for p in all_projects if p["videoAvailable"]][:4],
        "recentActivity": sorted([a for p in all_projects for a in _project_activity(ROOT / "projects" / p["slug"])],
                                  key=lambda a: a.get("at") or "", reverse=True)[:8],
        "factory": {"healthy": True, "nextAction": _next_action(ROOT)["reason"], "job": next((j for j in jobs.list() if j["status"] == "running"), None)},
    }


@app.get("/api/projects")
def projects() -> list[dict[str, Any]]:
    from scripts.youtube_factory.core.autopilot import managed_projects
    return [_project_summary(p.slug) for p in managed_projects(ROOT)]


@app.get("/api/projects/{slug}")
def project_detail(slug: str) -> dict[str, Any]:
    path = _project_paths(slug)
    summary = _project_summary(slug)
    topic = read_json(path / "topic.json", {}) or {}
    script = read_json(path / "script.json", {}) or {}
    storyboard = read_json(path / "storyboard.json", {}) or {}
    report = read_json(path / "render_report.json", {}) or {}
    qc = read_json(path / "render_qc.json", {}) or {}
    matrix = read_json(path / "coverage_matrix.json", {}) or {}
    acceptance = read_json(path / "video_acceptance.json", {}) or {}
    budget = read_json(path / "budget.json", {}) or {}
    blocking = [f for f in _flags(path) if f.get("severity") == "block"]
    warnings = (qc.get("warnings") or []) + [f.get("message", "") for f in _flags(path) if f.get("severity") != "block"]
    next_action = {
        "waiting_for_script_review": "Review the generated script and approve it when it is ready.",
        "waiting_for_video_review": "Watch the rendered video, then accept it if it passes your review.",
        "completed": "This video has been accepted. Publishing remains a separate manual action.",
        "running": "Run the next factory step when you are ready.", "blocked": "Review the blocking issue, then resume the project.",
        "failed": "Review the failure details before resuming.", "queued": "Start this idea when it reaches the front of the queue.",
    }.get(summary["status"], "Review the project details and choose the next action.")
    return {
        **summary, "topic": topic, "progress": _pipeline_progress(slug), "script": {"text": _script_text(script), "wordCount": script.get("word_count", 0),
            "estimatedMinutes": script.get("estimated_minutes"), "sections": script.get("sections", [])},
        "research": {"report": (path / "research_report.md").read_text(encoding="utf-8", errors="replace") if (path / "research_report.md").is_file() else "",
                     "matrix": matrix, "evidenceReady": bool(matrix.get("ready"))},
        "storyboard": {"scenes": storyboard.get("scenes", []), "estimatedSeconds": storyboard.get("estimated_seconds")},
        "review": {"blocking": blocking, "warnings": warnings[:30], "qcPassed": qc.get("passed"), "evidenceReady": bool(matrix.get("ready"))},
        "cost": {"spent": round(sum((budget.get("spent") or {}).values()), 4), "cap": budget.get("total"), "breakdown": budget.get("spent", {})},
        "render": {"available": summary["videoAvailable"], "durationSeconds": report.get("duration_seconds"), "renderedAt": report.get("rendered_at"),
                   "qcPassed": qc.get("passed"), "resolution": (report.get("ffprobe", {}).get("streams") or [{}])[0].get("width"),
                   "acceptance": {k: acceptance.get(k) for k in ("reviewer", "accepted_at", "decision", "published")} if acceptance else {},
                   "url": f"/api/projects/{slug}/render/media" if summary["videoAvailable"] else None},
        "activity": _project_activity(path), "nextAction": next_action, "publish": _publish_gate(slug),
        "changeRequests": (read_json(BACKEND_DATA / "script_change_requests.json", {}) or {}).get(slug, []),
    }


@app.get("/api/projects/{slug}/script")
def script(slug: str) -> dict[str, Any]:
    detail = project_detail(slug)
    return {"script": detail["script"], "review": detail["review"], "status": detail["status"], "title": detail["title"]}


def _visual_rows(slug: str) -> list[dict[str, Any]]:
    path = _project_paths(slug)
    selection = read_json(path / "visuals" / "selection_report.json", {}) or {}
    plan = read_json(path / "visuals" / "visual_plan.json", {}) or {}
    review = read_json(path / "visuals" / "visual_review.json", {}) or {"decisions": {}}
    decisions = review.get("decisions", {})
    plan_by_id = {s.get("scene_id"): s for s in plan.get("scenes", [])}
    rows = []
    for scene in selection.get("scenes", []):
        asset = scene.get("selected") or {}
        sid = scene.get("scene_id")
        pscene = plan_by_id.get(sid, {})
        status = "not_required"
        if asset:
            status = "pending"
            decision = decisions.get(f"{asset.get('provider')}:{asset.get('provider_asset_id')}") or {}
            if decision.get("sha256") == asset.get("sha256"):
                status = decision.get("decision", "pending")
            if asset.get("origin") == "local":
                status = "not_required"
        elif scene.get("state") == "NEEDS_REPLACEMENT":
            status = "rejected"
        kind = "TEXT / MOTION"
        if asset:
            kind = "REAL VIDEO" if asset.get("media_type") == "video" else ("AI IMAGE" if asset.get("origin") == "ai_generated" else "REAL IMAGE")
        media_url = f"/api/projects/{slug}/visuals/{sid}/media" if asset and asset.get("selected_path") else None
        rows.append({
            "sceneId": sid, "number": int(str(sid).split("_")[-1]) if sid else 0, "status": status, "kind": kind,
            "narration": pscene.get("narration", ""), "visualGoal": scene.get("visual_goal") or pscene.get("visual_goal", ""),
            "duration": pscene.get("duration"), "title": asset.get("title", "Text / motion fallback"), "provider": asset.get("provider", ""),
            "creator": asset.get("creator", ""), "license": asset.get("license_name", ""), "source": asset.get("source_page_url", ""),
            "flags": [f for f in asset.get("flags", []) if f], "warnings": asset.get("notes", []), "rights": (asset.get("rights") or {}).get("status"),
            "mediaType": asset.get("media_type"), "mediaUrl": media_url, "selected": bool(asset),
        })
    return rows


@app.get("/api/projects/{slug}/visuals")
def visuals(slug: str) -> dict[str, Any]:
    path = _project_paths(slug)
    rows = _visual_rows(slug)
    package = read_json(path / "visuals" / "visual_approval.json", {}) or {}
    counts = {name: sum(1 for r in rows if r["status"] == name) for name in ("approved", "rejected", "pending", "not_required")}
    return {"scenes": rows, "counts": counts, "packageApproved": bool(package),
            "package": {"reviewer": package.get("reviewer"), "approvedAt": package.get("approved_at"), "assets": len(package.get("assets", {}))} if package else None,
            "allowPackageApproval": counts["pending"] == 0 and counts["rejected"] == 0 and not package}


@app.get("/api/projects/{slug}/visuals/{scene_id}/media")
def visual_media(slug: str, scene_id: str):
    path = _project_paths(slug)
    if not re.fullmatch(r"scene_\d{3}", scene_id):
        raise HTTPException(status_code=400, detail="Invalid scene id.")
    selection = read_json(path / "visuals" / "selection_report.json", {}) or {}
    scene = next((x for x in selection.get("scenes", []) if x.get("scene_id") == scene_id), None)
    asset = (scene or {}).get("selected") or {}
    media = Path(asset.get("selected_path") or "").resolve()
    visual_root = (path / "visuals").resolve()
    if not asset or not media.is_file() or not media.is_relative_to(visual_root):
        raise HTTPException(status_code=404, detail="Selected visual asset is unavailable.")
    return FileResponse(media, media_type=mimetypes.guess_type(media.name)[0] or "application/octet-stream")


@app.get("/api/projects/{slug}/render")
def render(slug: str) -> dict[str, Any]:
    summary = _project_summary(slug)
    path = _project_paths(slug)
    report = read_json(path / "render_report.json", {}) or {}
    qc = read_json(path / "render_qc.json", {}) or {}
    video = _render_video_path(path)
    streams = report.get("ffprobe", {}).get("streams") or []
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    resolution = f"{video_stream['width']} × {video_stream['height']}" if video_stream.get("width") and video_stream.get("height") else None
    return {"title": summary["title"], "durationSeconds": report.get("duration_seconds"), "resolution": resolution,
            "sizeBytes": video.stat().st_size if video and video.is_file() else None, "qcPassed": bool(qc.get("passed") and report.get("qc_passed")),
            "warnings": qc.get("warnings", []), "renderedAt": report.get("rendered_at"), "visualCoverage": (qc.get("visual_qc") or {}).get("nontext_share"),
            "thumbnail": f"/api/projects/{slug}/render/thumbnail" if _thumbnail_path(path) else None,
            "videoUrl": f"/api/projects/{slug}/render/media" if video and video.is_file() else None,
            "accepted": summary["accepted"], "published": summary["published"]}


@app.get("/api/projects/{slug}/render/media")
def render_media(slug: str):
    path = _project_paths(slug)
    video = _render_video_path(path)
    if not video or not video.is_file():
        raise HTTPException(status_code=404, detail="Rendered video is unavailable.")
    return FileResponse(video, media_type="video/mp4")


@app.get("/api/projects/{slug}/render/thumbnail")
def render_thumbnail(slug: str):
    path = _project_paths(slug)
    image = _thumbnail_path(path)
    if not image:
        raise HTTPException(status_code=404, detail="Thumbnail is unavailable.")
    return FileResponse(image, media_type="image/png")


@app.get("/api/projects/{slug}/logs")
def project_logs(slug: str) -> list[dict[str, str]]:
    path = _project_paths(slug) / "logs"
    rows = []
    if path.is_dir():
        for f in sorted(path.glob("*.log"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            text = f.read_text(encoding="utf-8", errors="replace")
            rows.append({"name": f.name, "text": text[-30000:]})
    return rows


@app.get("/api/queue")
def queue() -> list[dict[str, Any]]:
    return _queue_data()


@app.get("/api/domains")
def domains() -> list[dict[str, str]]:
    result = []
    for file in sorted((ROOT / "profiles").glob("*.json")):
        data = read_json(file, {}) or {}
        domain_id = data.get("id") or file.stem
        result.append({"id": domain_id, "label": data.get("label") or DOMAIN_LABELS.get(domain_id, domain_id.replace("_", " ").title())})
    return result


@app.post("/api/ideas", status_code=201)
def add_idea(body: IdeaIn) -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import Queue
    q = Queue(ROOT)
    rec = q.add(body.idea.strip(), domain=body.domain)
    if body.notes.strip():
        rec["notes"] = body.notes.strip()
    q.save()
    return {"id": rec["id"], "idea": rec["idea"], "domain": DOMAIN_LABELS.get(rec.get("domain"), body.domain), "status": "queued"}


def _queue_key(key: str) -> str:
    if not re.fullmatch(r"I\d+", key) and not SLUG_RE.fullmatch(key):
        raise HTTPException(status_code=400, detail="Invalid queue item.")
    return key


@app.post("/api/queue/{key}/pause")
def pause_queue(key: str) -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import pause
    jobs.ensure_idle()
    try:
        item = pause(ROOT, _queue_key(key))
        return {"id": item["id"], "status": item["status"]}
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/queue/{key}/resume")
def resume_queue(key: str) -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import resume_item
    jobs.ensure_idle()
    try:
        item = resume_item(ROOT, _queue_key(key))
        return {"id": item["id"], "status": item["status"]}
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/queue/{key}/remove")
def remove_queue(key: str) -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import remove
    jobs.ensure_idle()
    try:
        item = remove(ROOT, _queue_key(key))
        return {"id": item["id"], "status": item["status"]}
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _autopilot_target_matches(key: str | None = None, slug: str | None = None) -> None:
    from scripts.youtube_factory.core.autopilot import _next_action
    nxt = _next_action(ROOT)
    target = nxt.get("target") or {}
    if key and target.get("id") != key:
        raise HTTPException(status_code=409, detail=f"Queue order is preserved. The next factory item is {target.get('id') or nxt['kind']}; this item will not be moved ahead of it.")
    if slug and target.get("project") != slug:
        raise HTTPException(status_code=409, detail=f"Factory queue order is preserved. The active next action is for {target.get('project') or target.get('id') or nxt['kind']}.")


def _run_factory_step(log: Callable[[str], None], until_review: bool = False) -> dict[str, Any]:
    from scripts.youtube_factory.core.autopilot import autopilot
    log("Checking queue order and existing human gates…")
    last = None
    for _ in range(12 if until_review else 1):
        last = autopilot(settings_obj(), allow_paid=False, progress=log)
        log(f"Factory stopped: {last.stopped}")
        if last.action in ("stop", "idle") or last.status in ("waiting_for_script_review", "waiting_for_video_review", "completed", "failed", "blocked"):
            break
        if not until_review:
            break
        if "needs --allow-paid" in last.stopped or "budget:" in last.stopped:
            break
    return last.to_json() if last else {"action": "idle", "status": "idle"}


@app.post("/api/queue/{key}/start")
def start_queue_item(key: str) -> dict[str, Any]:
    key = _queue_key(key)
    _autopilot_target_matches(key=key)
    return jobs.start("run_one_step", lambda log: _run_factory_step(log, False))


@app.post("/api/jobs/run-one-step")
def run_one_step() -> dict[str, Any]:
    return jobs.start("run_one_step", lambda log: _run_factory_step(log, False))


@app.post("/api/jobs/run-until-human-review")
def run_until_review() -> dict[str, Any]:
    return jobs.start("run_until_review", lambda log: _run_factory_step(log, True))


@app.post("/api/projects/{slug}/resume")
def resume_project(slug: str) -> dict[str, Any]:
    slug = safe_slug(slug)
    summary = _project_summary(slug)
    if summary["accepted"]:
        raise HTTPException(status_code=409, detail="This accepted project is complete and cannot be resumed from the control center.")
    if summary["status"] == "running":
        _autopilot_target_matches(slug=slug)
        return jobs.start("resume", lambda log: _run_factory_step(log, False))
    from scripts.youtube_factory.core.autopilot import Queue, overview, resume_item
    q = Queue(ROOT)
    item = next((x for x in q.items if x.get("project_slug") == slug), None)
    if item and item.get("status") in ("paused", "blocked", "failed"):
        current = overview(ROOT)
        another_active = next((x for x in current["items"] if x.get("project") != slug and x.get("status") in ("running", "waiting_for_script_review", "waiting_for_video_review")), None)
        if another_active:
            raise HTTPException(status_code=409, detail=f"{another_active.get('project')} is the active factory project. Resume this item after that work reaches a gate.")
        resume_item(ROOT, item["id"])
    return jobs.start("resume", lambda log: _run_logged_cli(factory_argv("resume_project", slug), log, 21600))


@app.post("/api/projects/{slug}/render")
def render_project(slug: str) -> dict[str, Any]:
    return resume_project(slug)


@app.get("/api/jobs")
def get_jobs() -> list[dict[str, Any]]:
    return jobs.list()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{12}", job_id):
        raise HTTPException(status_code=400, detail="Invalid job id.")
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    log_path = JOB_DIR / f"{job_id}.log"
    job["log"] = log_path.read_text(encoding="utf-8", errors="replace")[-60000:] if log_path.exists() else ""
    return job


def factory_argv(operation: str, slug: str, reviewer: str = "", reason: str = "") -> list[str]:
    """Strict enum-to-argv adapter: no raw shell, no publish command, validated slug."""
    slug = safe_slug(slug)
    script_path = ROOT / "factory.py"
    if operation == "approve_script":
        return [sys.executable, str(script_path), "approve", slug, "--reviewer", reviewer.strip(), "--i-have-reviewed"]
    if operation == "reject_render":
        if not reason.strip():
            raise HTTPException(status_code=422, detail="A rejection reason is required.")
        return [sys.executable, str(script_path), "invalidate-render", slug, "--reviewer", reviewer.strip(), "--reason", reason.strip()]
    if operation == "replace_rejected_visuals":
        return [sys.executable, str(script_path), "replace-rejected", slug]
    if operation == "resume_project":
        return [sys.executable, str(script_path), "resume", slug]
    raise HTTPException(status_code=400, detail="Unsupported factory operation.")


def _run_cli(argv: list[str], timeout: int = 180) -> dict[str, Any]:
    proc = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=timeout, shell=False)
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode:
        raise HTTPException(status_code=409, detail=(err or out or "Factory command failed.")[-3000:])
    return {"ok": True, "output": out[-3000:]}


def _run_logged_cli(argv: list[str], log: Callable[[str], None], timeout: int = 900) -> dict[str, Any]:
    if len(argv) < 2 or argv[0] != sys.executable or Path(argv[1]).resolve() != (ROOT / "factory.py").resolve():
        raise RuntimeError("Unsupported factory command.")
    proc = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", shell=False)
    lines: list[str] = []
    started = time.monotonic()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if time.monotonic() - started > timeout:
                proc.kill()
                raise TimeoutError("Factory command timed out.")
            line = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[redacted]", line.rstrip())
            lines.append(line)
            log(line)
        code = proc.wait(timeout=max(1, timeout - int(time.monotonic() - started)))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    output = "\n".join(lines)[-3000:]
    if code:
        raise RuntimeError(output or f"Factory command failed with exit code {code}.")
    return {"ok": True, "output": output}


@app.post("/api/projects/{slug}/approve-script")
def approve_script(slug: str, body: ReviewIn) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    return _run_cli(factory_argv("approve_script", slug, body.reviewer))


@app.post("/api/projects/{slug}/request-script-changes")
def request_script_changes(slug: str, body: RequestChangesIn) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    status, _ = _project_status(slug)
    if status != "waiting_for_script_review":
        raise HTTPException(status_code=409, detail="This project is not waiting for script review.")
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    data = read_json(BACKEND_DATA / "script_change_requests.json", {}) or {}
    data.setdefault(slug, []).append({"at": now(), "reviewer": body.reviewer.strip(), "note": body.note.strip()})
    BACKEND_DATA.mkdir(parents=True, exist_ok=True)
    tmp = BACKEND_DATA / "script_change_requests.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(BACKEND_DATA / "script_change_requests.json")
    return {"recorded": True, "project": slug, "request": data[slug][-1]}


@app.post("/api/projects/{slug}/visuals/{scene_id}/approve")
def approve_visual(slug: str, scene_id: str, body: ReviewIn) -> dict[str, Any]:
    return _decide_visual(slug, scene_id, body, "approved")


@app.post("/api/projects/{slug}/visuals/{scene_id}/reject")
def reject_visual(slug: str, scene_id: str, body: ReviewIn) -> dict[str, Any]:
    return _decide_visual(slug, scene_id, body, "rejected")


def _decide_visual(slug: str, scene_id: str, body: ReviewIn, decision: str) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    if not re.fullmatch(r"scene_\d{3}", scene_id):
        raise HTTPException(status_code=400, detail="Invalid scene id.")
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    from scripts.youtube_factory.visuals.models import read_json as visual_json, visuals_dir
    from scripts.youtube_factory.visuals.visual_review import decide
    from scripts.youtube_factory.phase3.project import Project
    selection = visual_json(visuals_dir(Project(ROOT, slug)) / "selection_report.json")
    if not selection or not any(s.get("scene_id") == scene_id for s in selection.get("scenes", [])):
        raise HTTPException(status_code=404, detail="Scene is not in the selected visual package.")
    try:
        decide(Project(ROOT, slug), selection, approve=[scene_id] if decision == "approved" else [], reject=[scene_id] if decision == "rejected" else [],
               reviewer=body.reviewer, note=body.note)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"sceneId": scene_id, "status": decision, "visuals": visuals(slug)}


@app.post("/api/projects/{slug}/approve-visuals")
def approve_visuals(slug: str, body: ReviewIn) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    from scripts.youtube_factory.phase3.project import Project
    from scripts.youtube_factory.phase3.config import load_settings
    from scripts.youtube_factory.visuals.ai_plan import approve_package
    try:
        result = approve_package(load_settings(ROOT), Project(ROOT, slug), body.reviewer)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"approved": True, "package": result}


@app.post("/api/projects/{slug}/visuals/replace-rejected")
def replace_rejected_visuals(slug: str) -> dict[str, Any]:
    path = _project_paths(slug)
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    return jobs.start("replace_visuals", lambda log: _run_logged_cli(factory_argv("replace_rejected_visuals", slug), log, 900))


@app.post("/api/projects/{slug}/accept-render")
def accept_render(slug: str, body: ReviewIn) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="This render is already accepted.")
    from scripts.youtube_factory.core.autopilot import accept_render as factory_accept
    try:
        result = factory_accept(settings_obj(), slug, reviewer=body.reviewer)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {**result, "published": False}


@app.post("/api/projects/{slug}/reject-render")
def reject_render(slug: str, body: RejectRenderIn) -> dict[str, Any]:
    jobs.ensure_idle()
    path = _project_paths(slug)
    if (read_json(path / "video_acceptance.json", {}) or {}).get("decision") == "accepted":
        raise HTTPException(status_code=409, detail="Accepted projects are locked in the control center.")
    return _run_cli(factory_argv("reject_render", slug, body.reviewer, body.reason), timeout=240)


def _record_upload_result(slug: str, attempt_id: str, draft: dict[str, Any], gate: dict[str, Any], result: dict[str, Any], output: list[str]) -> dict[str, Any]:
    video_id = str(result.get("video_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,}", video_id):
        raise RuntimeError("The factory uploader returned an invalid YouTube video ID.")
    thumbnail_result = "set" if any(x.startswith("Thumbnail set:") for x in output) else ("not configured" if not gate.get("thumbnailAvailable") else "completed by uploader")
    record = {
        "slug": slug, "title": draft["title"], "channelId": gate["channel"].get("id"), "channelTitle": gate["channel"].get("title"),
        "videoId": video_id, "watchUrl": f"https://youtu.be/{video_id}",
        "visibility": "Scheduled" if draft.get("publishAt") else draft["visibility"].title(),
        "uploadedAt": now(), "scheduledAt": draft.get("publishAt"), "status": "completed",
        "thumbnailResult": thumbnail_result,
        "metadataUsed": {"title": draft["title"], "description": draft["description"], "tags": gate.get("tags") or []},
        "factoryResult": {"uploaded": True, "videoId": video_id},
    }
    _append_publish_history(record)
    _update_publish_attempt(attempt_id, status="completed", retryAllowed=False, finishedAt=now(), videoId=video_id,
                            watchUrl=record["watchUrl"], visibility=record["visibility"], scheduledAt=record["scheduledAt"],
                            thumbnailResult=thumbnail_result, message="Upload completed.", result=record["factoryResult"])
    return record


def _run_publish_job(slug: str, draft: dict[str, Any], attempt_id: str, log: Callable[[str], None]) -> dict[str, Any]:
    from scripts.youtube_factory.core.pipeline import publish as factory_publish

    output: list[str] = []
    upload_started = False
    observed_video_id: str | None = None
    gate = _publish_gate(slug, include_attempt=False)
    if not gate["eligible"]:
        raise RuntimeError("Publishing preflight stopped: " + "; ".join(gate["blockers"]))
    log("Running publishing preflight: profile, channel, accepted render, QC, and factory state.")
    log("Preparing upload with the existing factory publisher.")

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal upload_started, observed_video_id
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        _update_publish_attempt(attempt_id, status="uploading", uploaderLaunching=True, retryAllowed=False)
        try:
            proc = subprocess.Popen(argv, cwd=kwargs.get("cwd", ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, shell=False, env=env)
        except Exception:
            _update_publish_attempt(attempt_id, uploaderLaunching=False)
            raise
        _update_publish_attempt(attempt_id, uploaderPid=proc.pid, uploaderLaunching=False)
        lines: list[str] = []
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            lines.append(line)
            output.append(line)
            if line.startswith("Uploading:"):
                upload_started = True
                _update_publish_attempt(attempt_id, status="uploading", uploadStarted=True, retryAllowed=False, message="YouTube upload is in progress.")
            elif line.startswith("Upload complete"):
                log("Finalizing YouTube metadata and thumbnail.")
            match = re.search(r"Video ID:\s*([A-Za-z0-9_-]{6,})", line)
            if match:
                observed_video_id = match.group(1)
                _update_publish_attempt(attempt_id, videoId=observed_video_id)
            log(line)
        returncode = proc.wait()
        return subprocess.CompletedProcess(argv, returncode, "\n".join(lines), "")

    def progress(message: str) -> None:
        log(message)

    metadata_overrides = {"title": draft["title"], "description": draft["description"],
                          "visibility": "private" if draft.get("publishAt") else draft["visibility"],
                          "publish_at": draft.get("publishAt")}
    try:
        result = factory_publish(settings_obj(), slug, confirm=True, runner=runner, progress=progress,
                                 metadata_overrides=metadata_overrides)
        if not result.get("uploaded"):
            raise RuntimeError("The factory publisher did not confirm an upload.")
        record = _record_upload_result(slug, attempt_id, draft, gate, result, output)
        log("Upload complete. Factory state and publish history were recorded.")
        return record
    except Exception as exc:
        if observed_video_id:
            _update_publish_attempt(attempt_id, status="reconciliation_required", retryAllowed=False, finishedAt=now(),
                                    videoId=observed_video_id, watchUrl=f"https://youtu.be/{observed_video_id}", uploadStarted=True,
                                    message="YouTube returned a video ID, but final factory verification failed. Check the video before retrying.")
        elif upload_started:
            _update_publish_attempt(attempt_id, status="unknown", retryAllowed=False, finishedAt=now(), uploadStarted=True,
                                    message="The upload began but no final video ID was confirmed. Check YouTube and reconcile before retrying.")
        else:
            _update_publish_attempt(attempt_id, status="failed", retryAllowed=True, finishedAt=now(), uploaderLaunching=False,
                                    message="The previous job stopped before the video upload began. You may retry after reviewing the error.")
        log(f"Publish job failed: {exc}")
        raise


@app.get("/api/videos")
def videos() -> list[dict[str, Any]]:
    from scripts.youtube_factory.core.autopilot import managed_projects
    rows = []
    for project in managed_projects(ROOT):
        item = _project_summary(project.slug)
        if not item["videoAvailable"]:
            continue
        gate = _publish_gate(project.slug, include_attempt=False)
        item["publishEligible"] = gate["eligible"]
        item["publishBlockers"] = gate["blockers"]
        item["videoStatus"] = "Published" if item["published"] else ("Ready to Upload" if item["accepted"] and gate["eligible"] else ("Accepted" if item["accepted"] else ("Needs Review" if item["status"] == "waiting_for_video_review" else "Ready to Upload")))
        rows.append(item)
    return sorted(rows, key=lambda x: x.get("renderedAt") or "", reverse=True)


@app.get("/api/projects/{slug}/publish/preview")
def publish_preview(slug: str) -> dict[str, Any]:
    return _publish_gate(safe_slug(slug))


@app.post("/api/projects/{slug}/publish/preview")
def save_publish_preview(slug: str, body: PublishDraftIn) -> dict[str, Any]:
    slug = safe_slug(slug)
    draft = _normalise_publish_draft(body.model_dump())
    _save_publish_draft(slug, draft)
    return _publish_gate(slug)


@app.post("/api/projects/{slug}/publish")
def start_publish(slug: str, body: PublishConfirmIn) -> dict[str, Any]:
    slug = safe_slug(slug)
    if not body.confirmed:
        raise HTTPException(status_code=400, detail="Final upload confirmation is required.")
    gate = _publish_gate(slug)
    if not gate["eligible"]:
        raise HTTPException(status_code=409, detail="Publishing is blocked: " + "; ".join(gate["blockers"]))
    if not body.channelId or body.channelId != gate["channel"].get("id"):
        raise HTTPException(status_code=409, detail="The confirmed channel no longer matches the project's publishing profile.")
    draft = _normalise_publish_draft(body.model_dump())
    _save_publish_draft(slug, draft)
    with jobs.guard:
        jobs.ensure_idle()
        latest = _latest_publish_attempt(slug)
        if latest and latest.get("status") in {"preparing", "uploading", "unknown", "reconciliation_required", "completed"}:
            raise HTTPException(status_code=409, detail=latest.get("message") or "A previous upload attempt must be reconciled before retrying.")
        if latest and latest.get("status") == "failed" and not latest.get("retryAllowed", False):
            raise HTTPException(status_code=409, detail=latest.get("message") or "Retry is blocked until the previous attempt is reconciled.")
        attempt_id = uuid.uuid4().hex[:12]
        attempt = {"id": attempt_id, "slug": slug, "status": "preparing", "startedAt": now(), "updatedAt": now(),
                   "finishedAt": None, "uploadStarted": False, "retryAllowed": False,
                   "channelId": gate["channel"].get("id"), "channelTitle": gate["channel"].get("title"), "title": draft["title"],
                   "visibility": "Scheduled" if draft.get("publishAt") else draft["visibility"].title(),
                   "scheduledAt": draft.get("publishAt"), "metadataUsed": {"title": draft["title"], "description": draft["description"], "tags": gate.get("tags") or []}}
        with PUBLISH_STORE_LOCK:
            attempts = _publish_attempts()
            attempts.append(attempt)
            _atomic_json(PUBLISH_ATTEMPTS_PATH, attempts)
        try:
            job = jobs.start("publish", lambda log: _run_publish_job(slug, draft, attempt_id, log))
            _update_publish_attempt(attempt_id, jobId=job["id"])
            return job
        except Exception:
            _update_publish_attempt(attempt_id, status="failed", retryAllowed=True, finishedAt=now(),
                                    message="The job did not start; no uploader process was launched.")
            raise


@app.post("/api/projects/{slug}/publish/reconcile")
def reconcile_publish(slug: str, body: PublishReconcileIn) -> dict[str, Any]:
    slug = safe_slug(slug)
    if not body.confirmed:
        raise HTTPException(status_code=400, detail="Human reconciliation confirmation is required.")
    attempt = _latest_publish_attempt(slug)
    if not attempt or attempt.get("status") not in {"unknown", "reconciliation_required"}:
        raise HTTPException(status_code=409, detail="There is no unresolved upload attempt to reconcile.")
    if _pid_is_running(attempt.get("uploaderPid")):
        raise HTTPException(status_code=409, detail="The prior uploader process is still running. Wait for it to stop before reconciling.")
    if body.channelId != attempt.get("channelId"):
        raise HTTPException(status_code=409, detail="Confirm the same channel used by the unresolved upload attempt.")
    if body.outcome == "not_uploaded":
        _update_publish_attempt(attempt["id"], status="failed", retryAllowed=True, finishedAt=now(), uploadStarted=False,
                                message="A human checked the channel and confirmed no video was created. Retry is now allowed.")
        return {"status": "failed", "retryAllowed": True, "message": "Previous attempt reconciled. A retry is available."}
    if body.outcome != "uploaded":
        raise HTTPException(status_code=422, detail="Choose whether the prior attempt uploaded a video or did not upload.")
    video_id = body.videoId.strip() or str(attempt.get("videoId") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,}", video_id):
        raise HTTPException(status_code=422, detail="Enter the YouTube video ID you verified on the configured channel.")
    if attempt.get("videoId") and video_id != attempt["videoId"]:
        raise HTTPException(status_code=409, detail="The entered video ID differs from the ID returned by the factory uploader.")
    from scripts.youtube_factory.core.state import advance, resume_point
    from scripts.youtube_factory.phase3.project import Project
    project = Project(ROOT, slug)
    if resume_point(project) != "uploaded":
        advance(project, "uploaded", video_id=video_id, reconciled_by="human")
        project.set_stage("uploaded", video_id=video_id, reconciled_by="human")
    watch_url = f"https://youtu.be/{video_id}"
    metadata = attempt.get("metadataUsed") or {"title": attempt.get("title", ""), "description": "", "tags": []}
    record = {"slug": slug, "title": metadata.get("title") or attempt.get("title"), "channelId": attempt.get("channelId"),
              "channelTitle": attempt.get("channelTitle"), "videoId": video_id, "watchUrl": watch_url,
              "visibility": attempt.get("visibility"), "uploadedAt": now(), "scheduledAt": attempt.get("scheduledAt"),
              "status": "completed", "thumbnailResult": "verified manually", "metadataUsed": metadata,
              "factoryResult": {"uploaded": True, "videoId": video_id, "reconciledBy": "human"}}
    _append_publish_history(record)
    _update_publish_attempt(attempt["id"], status="completed", retryAllowed=False, finishedAt=now(), videoId=video_id,
                            watchUrl=watch_url, message="Upload verified by a human and recorded in the factory.", result=record["factoryResult"])
    return record


@app.get("/api/publish/history")
def publish_history() -> list[dict[str, Any]]:
    return _publish_history_rows()


def _masked_settings() -> dict[str, Any]:
    from scripts.youtube_factory.phase3.config import load_dotenv
    from scripts.youtube_factory.core.profiles import load_profile
    from scripts.youtube_factory.core.publishing import profile_status
    s = settings_obj()
    env = load_dotenv(ROOT / ".env")
    env.update(os.environ)
    policy = read_json(ROOT / "data" / "visual_policy.json", {}) or {}
    ai = policy.get("providers", {}).get("ai_image", {})
    yt_profile = profile_status(ROOT, "automotive")
    pub = (yt_profile.get("publishing") or {})
    from scripts.youtube_factory.core.publishing import credentials_registry
    credentials = credentials_registry(ROOT).get(pub.get("youtube_credentials_profile"), {})
    token_path = ROOT / credentials["token"] if credentials.get("token") else None
    def secret(name: str) -> dict[str, Any]:
        return {"configured": bool(env.get(name)), "display": "••••••••••" if env.get(name) else "Not configured"}
    return {
        "general": {"root": str(ROOT), "host": "127.0.0.1", "port": 8765},
        "ai": {"provider": s.llm_provider, "model": s.llm_model, "scriptProvider": s.script_provider or s.llm_provider,
               "scriptModel": s.script_model or s.llm_model, "researchModel": s.research_model, "paidApiEnabled": s.paid_api_enabled,
               "openAiKey": secret("OPENAI_API_KEY"), "anthropicKey": secret("ANTHROPIC_API_KEY"),
               "aiImageEnabled": bool(ai.get("enabled")), "aiImageModel": ai.get("model"), "aiImageApiKey": secret(ai.get("api_key_env", "OPENAI_API_KEY"))},
        "visualMedia": {"pixabayKey": secret("PIXABAY_API_KEY"), "pexelsKey": secret("PEXELS_API_KEY"), "providers": sorted((policy.get("providers") or {}).keys())},
        "youtube": {"apiKey": secret("YOUTUBE_API_KEY"), "channelTitle": pub.get("youtube_channel_title"), "channelId": pub.get("youtube_channel_id"),
                    "profile": "Automotive", "profileId": "automotive", "configured": bool(pub.get("youtube_channel_id")),
                    "productionReady": bool(yt_profile.get("publish_ready")), "status": "Connected" if token_path and token_path.is_file() else "Not connected",
                    "credentialsProfile": pub.get("youtube_credentials_profile"), "publishingProfile": yt_profile.get("profile"),
                    "publishBlockers": yt_profile.get("publish_blockers", [])},
        "budget": {"lifetimeSpend": _spend(), "lifetimeCap": s.max_spend_usd,
                   "remaining": max(0.0, s.max_spend_usd - _spend()) if s.max_spend_usd else None},
        "advanced": {"paidApiEnabled": s.paid_api_enabled, "researchCacheDays": s.research_cache_days, "reasoningEffort": s.reasoning_effort},
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return _masked_settings()


@app.get("/api/channels")
def channels() -> list[dict[str, Any]]:
    """Every channel bound to a domain profile (Phase 15: more than one channel). One row per channel and domain profile."""
    from scripts.youtube_factory.core.publishing import profile_status
    from .analytics import configured_channels

    rows = []
    for ch in configured_channels(ROOT):
        token = Path(ch["tokenPath"]) if ch.get("tokenPath") else None
        for domain in ch["domains"]:
            st = profile_status(ROOT, domain)
            rows.append({"id": ch["channelId"], "title": ch["title"], "profile": DOMAIN_LABELS.get(domain, domain.replace("_", " ").title()),
                         "profileId": domain, "publishingProfile": st.get("profile"),
                         "status": "Connected" if token and token.is_file() else "Not connected", "productionReady": bool(st.get("publish_ready")),
                         "publishBlockers": st.get("publish_blockers", [])})
    return rows


@app.get("/api/setup")
def setup() -> dict[str, Any]:
    data = _masked_settings()
    api_ready = data["ai"]["provider"] != "none" and (data["ai"]["provider"] in ("ollama",) or
        data["ai"]["openAiKey"]["configured"] or data["ai"]["anthropicKey"]["configured"])
    channel_ready = data["youtube"]["configured"] and data["youtube"]["status"] == "Connected"
    steps = [
        {"id": "welcome", "title": "Welcome", "complete": True},
        {"id": "api", "title": "API Configuration", "complete": api_ready},
        {"id": "youtube", "title": "YouTube Connection", "complete": channel_ready},
        {"id": "channel", "title": "Channel", "complete": bool(data["youtube"]["channelId"])},
        {"id": "budget", "title": "Budget", "complete": data["budget"]["lifetimeCap"] > 0},
        {"id": "ready", "title": "Ready", "complete": api_ready and channel_ready and bool(data["youtube"]["channelId"])},
    ]
    return {"complete": all(x["complete"] for x in steps), "steps": steps, "settings": data}


@app.get("/api/activity")
def activity() -> list[dict[str, Any]]:
    rows = []
    for item in projects():
        rows.extend({**row, "project": item["slug"], "title": item["title"]} for row in _project_activity(ROOT / "projects" / item["slug"]))
    return sorted(rows, key=lambda x: x.get("at") or "", reverse=True)[:80]


# ---------------------------------------------------------------- Phase 13: Scheduled Full Automation

from .automation import (
    HUMAN_OPERATOR as _AUTOMATION_HUMAN,
    SCHEDULER_THREAD_NAME,
    AUTO_PUBLISH_CONFIRMATION_TEXT,
    AUTOMATION_REVIEWER,
    AutomationEngine,
    AutomationStore,
    compute_upcoming_slots,
    configure_windows_startup,
    windows_startup_status,
    default_profile_payload,
    get_windows_startup_status,
    iso_utc,
    validate_and_normalize_profile,
)

AUTOMATION_DB_PATH = BACKEND_DATA / "automation.db"

from .runtime_lock import PRODUCTION_IDENTITY, RuntimeLock, RuntimeLockHeld, production_lock  # noqa: E402
from .windows_startup import SchtasksAdapter  # noqa: E402


def _create_automation_publish_attempt(
    slug: str,
    draft: dict[str, Any],
    gate: dict[str, Any],
    *,
    job_id: str,
    attempt_id: str,
) -> dict[str, Any]:
    attempt = {
        "id": attempt_id,
        "slug": slug,
        "jobId": job_id,
        "status": "preparing",
        "startedAt": now(),
        "updatedAt": now(),
        "finishedAt": None,
        "uploadStarted": False,
        "retryAllowed": False,
        "channelId": gate["channel"].get("id"),
        "channelTitle": gate["channel"].get("title"),
        "title": draft["title"],
        "visibility": "Scheduled" if draft.get("publishAt") else draft["visibility"].title(),
        "scheduledAt": draft.get("publishAt"),
        "metadataUsed": {"title": draft["title"], "description": draft["description"], "tags": gate.get("tags") or []},
        "actor": AUTOMATION_REVIEWER,
    }
    with PUBLISH_STORE_LOCK:
        attempts = _publish_attempts()
        attempts.append(attempt)
        _atomic_json(PUBLISH_ATTEMPTS_PATH, attempts)
    return attempt


# Automation runtime: created ONLY by start_automation_runtime() (FastAPI lifespan), never at import.
automation_store: AutomationStore | None = None
automation_engine: AutomationEngine | None = None
_AUTOMATION_RUNTIME: dict[str, Any] = {"db_path": None, "classification": None, "lock": None}
WINDOWS_TASKS = SchtasksAdapter()  # the only object that runs schtasks; tests replace it with a fake
_AUTOMATION_RUNTIME_LOCK = threading.RLock()


def classify_automation_db(path: Path | None, label: str | None = None) -> str:
    """UI-safe description of the automation database (no filesystem details): Production / Test / Temporary."""
    if path is None:
        return "Not started"
    if label:
        return label
    p = Path(path).resolve()
    if p == AUTOMATION_DB_PATH.resolve():
        return "Production"
    import tempfile

    try:
        if p.is_relative_to(Path(tempfile.gettempdir()).resolve()):
            return "Temporary"
    except (OSError, ValueError):
        pass
    return "Test"


def _runtime_lock_for(path: Path, classification: str, cfg: dict[str, Any] | None) -> RuntimeLock | None:
    """Production DB -> the production singleton lock. Test/temporary runtimes take no lock unless they configure their own
    isolated identity (they never block, and are never blocked by, production)."""
    if cfg:
        return RuntimeLock(str(cfg.get("identity") or "test"), Path(cfg["lock_dir"]))
    if classification == "Production":
        return production_lock(BACKEND_DATA)
    return None


def start_automation_runtime(*, db_path: Path | str | None = None, classification: str | None = None, start_scheduler: bool = True,
                             interval_seconds: float = 30.0, runtime_lock: dict[str, Any] | None = None) -> AutomationEngine:
    """Acquire the runtime lock (production: cross-process singleton), open the configured automation DB, reconcile, and start the
    scheduler thread ONCE (idempotent within a process). Raises RuntimeLockHeld if another live backend owns the lock."""
    global automation_store, automation_engine
    with _AUTOMATION_RUNTIME_LOCK:
        if automation_engine is not None and _AUTOMATION_RUNTIME.get("db_path") is not None:
            return automation_engine
        path = Path(db_path) if db_path else AUTOMATION_DB_PATH
        label = classify_automation_db(path, classification)
        lock = _runtime_lock_for(path, label, runtime_lock)
        if lock is not None:
            try:
                lock.acquire()
            except RuntimeLockHeld as exc:
                print(f"[YouTubeFactory] {exc}", file=sys.stderr, flush=True)
                raise
        try:
            store = AutomationStore(path)
            engine = AutomationEngine(
                ROOT,
                store,
                jobs,
                publish_gate_fn=_publish_gate,
                normalise_draft_fn=_normalise_publish_draft,
                save_draft_fn=_save_publish_draft,
                create_attempt_fn=_create_automation_publish_attempt,
                run_publish_job_fn=_run_publish_job,
                latest_attempt_fn=_latest_publish_attempt,
            )
            engine.recover_on_startup()
            if start_scheduler:
                engine.start_background_scheduler(interval_seconds=interval_seconds)
        except BaseException:
            if lock is not None:
                lock.release()
            raise
        automation_store, automation_engine = store, engine
        _AUTOMATION_RUNTIME.update(db_path=path, classification=label, lock=lock)
        return engine


def stop_automation_runtime(timeout: float = 10.0) -> bool:
    """Signal the scheduler, join its thread, release the runtime. Returns True when no scheduler thread is left."""
    global automation_store, automation_engine
    with _AUTOMATION_RUNTIME_LOCK:
        engine = automation_engine
        stopped = engine.stop_background_scheduler(join=True, timeout=timeout) if engine is not None else True
        automation_store, automation_engine = None, None
        lock = _AUTOMATION_RUNTIME.get("lock")
        if lock is not None and stopped:
            lock.release()  # only after the scheduler thread is gone
        _AUTOMATION_RUNTIME.update(db_path=None, classification=None, lock=None if stopped else lock)
        return stopped


def _start_analytics_for(cfg: dict[str, Any]) -> None:
    """Phase 14 analytics store next to the automation DB in use (a test runtime never touches the production analytics DB).
    The background sync thread runs only for the Production runtime and syncs nothing until the user's first manual sync."""
    from .creator import start_analytics_runtime

    if cfg.get("analytics_db_path"):
        path = Path(cfg["analytics_db_path"])
    elif cfg.get("db_path"):
        path = Path(cfg["db_path"]).parent / "analytics.db"
    else:
        path = BACKEND_DATA / "analytics.db"
    production = _AUTOMATION_RUNTIME.get("classification") == "Production" and path.resolve() == (BACKEND_DATA / "analytics.db").resolve()
    start_analytics_runtime(path, root=ROOT, background=bool(cfg.get("analytics_background", production)),
                            client_factory=cfg.get("analytics_client_factory"))


def scheduler_thread_count() -> int:
    return sum(1 for t in threading.enumerate() if t.name == SCHEDULER_THREAD_NAME and t.is_alive())


def automation_health() -> dict[str, Any]:
    engine = automation_engine
    return {
        "backend_running": True,
        "scheduler_running": bool(engine is not None and engine.scheduler_running and engine.scheduler_alive()),
        "scheduler_thread_count": scheduler_thread_count(),
        "automation_db_path_classification": _AUTOMATION_RUNTIME.get("classification") or ("Injected" if engine is not None else "Not started"),
        "production_runtime_lock": _production_lock_status(),
    }


def _production_lock_status() -> dict[str, Any]:
    """held / owner_status (self|other|none) / stale_recovered. No pids, hosts or paths. Non-production runtimes never probe the
    production lock (tests must not touch production state)."""
    lock = _AUTOMATION_RUNTIME.get("lock")
    if lock is not None and lock.identity == PRODUCTION_IDENTITY:
        return {**lock.status(), "scope": "Production"}
    scope = _AUTOMATION_RUNTIME.get("classification") or "Not started"
    if lock is not None:
        return {"held": False, "owner_status": "none", "stale_recovered": False, "scope": scope, "isolated_lock": lock.status()}
    return {"held": False, "owner_status": "none", "stale_recovered": False, "scope": scope}


def _store() -> AutomationStore:
    if automation_store is None:
        raise HTTPException(status_code=503, detail="Automation runtime is not started.")
    return automation_store


def _engine() -> AutomationEngine:
    if automation_engine is None:
        raise HTTPException(status_code=503, detail="Automation runtime is not started.")
    return automation_engine


class WindowsStartupIn(BaseModel):
    startWithWindows: bool = False
    runMinimized: bool = False
    applyOsTask: bool = False  # True only from the explicit Enable/Disable Start With Windows buttons
    wakeForAutomation: bool = False  # optional, default OFF: never enabled silently
    wakeTime: str = Field(default="07:30", max_length=5)


_STATE_KEYS = ("enabled", "paused", "pause_after_current", "archived_at", "created_at", "updated_at")


def _require_profile(profile_id: str) -> dict[str, Any]:
    prof = _store().get_profile(profile_id)
    if not prof or prof.get("archived_at"):
        raise HTTPException(status_code=404, detail=f"Automation profile '{profile_id}' not found.")
    return prof


def _require_enabled(prof: dict[str, Any], *, allow_paused: bool = True) -> None:
    if not prof.get("enabled"):
        raise HTTPException(status_code=409, detail="Profile is disabled. Use Enable to turn it on.")
    if prof.get("paused") and not allow_paused:
        raise HTTPException(status_code=409, detail="Profile is paused. Resume it first.")


@app.get("/api/automation")
def get_automation_overview() -> dict[str, Any]:
    ov = _engine().overview()
    health = automation_health()
    ov.setdefault("runtime", {}).update(automationDb=health["automation_db_path_classification"],
                                        schedulerThreadCount=health["scheduler_thread_count"])
    return ov


@app.get("/api/automation/profiles")
def get_automation_profiles(include_archived: bool = False) -> list[dict[str, Any]]:
    return _store().list_profiles(include_archived=include_archived)


@app.post("/api/automation/profiles", status_code=201)
def create_automation_profile(payload: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in (payload or {}).items() if k not in _STATE_KEYS}
    try:
        normalized = validate_and_normalize_profile(clean)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    normalized.update(enabled=False, paused=False, pause_after_current=False, status_reason="Automation is off.")  # Enable is a separate action
    saved = _store().save_profile(normalized, is_new=True)
    _store().log_event(
        "profile_created",
        f"Created automation profile '{saved['name']}' ({saved['mode']}).",
        status="completed",
        profile_id=saved["id"],
        actor="Human Operator",
        details={"mode": saved["mode"], "schedule": saved["schedule"]},
    )
    return saved


@app.patch("/api/automation/profiles/{profile_id}")
def update_automation_profile(profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    existing = _require_profile(profile_id)
    clean = {k: v for k, v in (payload or {}).items() if k not in _STATE_KEYS}  # state changes only through enable/pause/resume/disable
    try:
        normalized = validate_and_normalize_profile({**clean, "id": profile_id}, existing=existing)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    normalized.update({k: existing[k] for k in ("enabled", "paused", "pause_after_current")})
    saved = _store().save_profile(normalized)
    if saved.get("enabled") and not saved.get("paused"):
        _engine().sync_profile_slots(saved)
    _store().log_event(
        "profile_updated",
        f"Updated automation profile '{saved['name']}' ({saved['mode']}).",
        status="completed",
        profile_id=saved["id"],
        actor="Human Operator",
        details={"mode": saved["mode"], "schedule": saved["schedule"], "gates": saved["gates"]},
    )
    return saved


@app.post("/api/automation/profiles/{profile_id}/enable")
def enable_automation_profile(profile_id: str) -> dict[str, Any]:
    prof = _require_profile(profile_id)
    prof["enabled"] = True
    prof["paused"] = False
    prof["pause_after_current"] = False
    prof["status_reason"] = "Automation enabled and waiting for scheduled slot."
    saved = _store().save_profile(prof)
    slots = _engine().sync_profile_slots(saved)
    _store().log_event(
        "profile_enabled",
        f"Enabled automation profile '{saved['name']}' ({len(slots)} upcoming slots scheduled).",
        status="completed",
        profile_id=saved["id"],
        actor="Human Operator",
    )
    return {"profile": saved, "upcomingSlots": slots[:10]}


@app.post("/api/automation/profiles/{profile_id}/pause")
def pause_automation_profile(profile_id: str) -> dict[str, Any]:
    prof = _require_profile(profile_id)
    _require_enabled(prof)
    prof["paused"] = True
    prof["status_reason"] = "Paused by user."
    saved = _store().save_profile(prof)
    _store().log_event(
        "profile_paused",
        f"Paused automation profile '{saved['name']}'.",
        status="paused",
        profile_id=saved["id"],
        actor="Human Operator",
    )
    return saved


@app.post("/api/automation/profiles/{profile_id}/resume")
def resume_automation_profile(profile_id: str) -> dict[str, Any]:
    """RESUME only clears paused on an ENABLED profile. It never turns a disabled profile on (that is Enable)."""
    prof = _require_profile(profile_id)
    _require_enabled(prof)
    prof["paused"] = False
    prof["pause_after_current"] = False
    prof["status_reason"] = "Resumed by user."
    saved = _store().save_profile(prof)
    _engine().sync_profile_slots(saved)
    _store().log_event(
        "profile_resumed",
        f"Resumed automation profile '{saved['name']}'.",
        status="completed",
        profile_id=saved["id"],
        actor="Human Operator",
    )
    return saved


@app.post("/api/automation/profiles/{profile_id}/run-now")
def run_now_automation_profile(profile_id: str) -> dict[str, Any]:
    """Run Now only for an ENABLED, unpaused profile, and only when the heavy-job lock is verifiably free."""
    prof = _require_profile(profile_id)
    _require_enabled(prof, allow_paused=False)
    busy, why = _engine().heavy_job_state()
    if busy:
        raise HTTPException(status_code=409, detail=f"Automation deferred: {why} Wait for it to finish before an immediate automation run.")
    slots = _engine().sync_profile_slots(prof)
    _store().log_event(
        "manual_run_now",
        f"Triggered immediate automation evaluation for profile '{prof['name']}'.",
        status="running",
        profile_id=prof["id"],
        actor="Human Operator",
    )
    result = _engine().tick(force_profile_id=profile_id)
    return {"profile": _store().get_profile(profile_id), "result": result, "slots": slots[:10]}


@app.post("/api/automation/profiles/{profile_id}/skip-next")
def skip_next_automation_slot(profile_id: str) -> dict[str, Any]:
    prof = _require_profile(profile_id)
    _require_enabled(prof)
    _engine().sync_profile_slots(prof)
    slots = _store().list_slots(profile_id)
    next_slot = next(
        (s for s in slots if s["status"] in ("PLANNED", "PRODUCTION_QUEUED", "WAITING_FOR_REVIEW", "READY", "WAITING_FOR_PUBLISH")),
        None,
    )
    if not next_slot:
        raise HTTPException(status_code=409, detail="No upcoming slot available to skip.")
    updated = _store().update_slot(
        next_slot["id"],
        status="SKIPPED",
        assigned_project=None,
        completed_at=iso_utc(),
        reason="Skipped manually by operator.",
    )
    _store().log_event(
        "slot_skipped",
        f"Skipped upcoming slot {next_slot['id']} ({next_slot['scheduled_publish_local']}).",
        status="skipped",
        profile_id=profile_id,
        slot_id=next_slot["id"],
        actor="Human Operator",
    )
    return {"skippedSlot": updated}


@app.post("/api/automation/profiles/{profile_id}/pause-after-current")
def pause_after_current_automation(profile_id: str) -> dict[str, Any]:
    prof = _require_profile(profile_id)
    _require_enabled(prof)
    prof["pause_after_current"] = True
    prof["status_reason"] = "Will pause after the current job finishes."
    saved = _store().save_profile(prof)
    _store().log_event(
        "pause_after_current_set",
        f"Profile '{saved['name']}' set to pause after the current job completes.",
        status="info",
        profile_id=profile_id,
        actor="Human Operator",
    )
    return saved


@app.post("/api/automation/profiles/{profile_id}/disable")
@app.post("/api/automation/profiles/{profile_id}/stop")
def stop_automation_profile(profile_id: str) -> dict[str, Any]:
    prof = _require_profile(profile_id)
    prof["enabled"] = False
    prof["paused"] = False
    prof["pause_after_current"] = False
    prof["status_reason"] = "Automation stopped by user."
    saved = _store().save_profile(prof)
    _store().log_event(
        "profile_stopped",
        f"Stopped and disabled automation profile '{saved['name']}'.",
        status="stopped",
        profile_id=profile_id,
        actor="Human Operator",
    )
    return saved


@app.get("/api/automation/slots")
def get_automation_slots(profile_id: str | None = None) -> list[dict[str, Any]]:
    """Read-only: persisted slots (materialized by the scheduler/Enable for enabled profiles only)."""
    return _store().list_slots(profile_id=profile_id, limit=200)


@app.get("/api/automation/calendar")
def get_automation_calendar(profile_id: str | None = None) -> dict[str, Any]:
    """Read-only: persisted slots plus in-memory previews (preview: true, never stored) for profiles that are not running."""
    profiles = _store().list_profiles()
    slots = list(_store().list_slots(profile_id=profile_id, limit=200))
    for p in profiles:
        if (not profile_id or p["id"] == profile_id) and (not p.get("enabled") or p.get("paused")):
            known = {s["id"] for s in slots}
            slots.extend(x for x in _engine().preview_slots(p) if x["id"] not in known)
    by_profile = {p["id"]: p for p in profiles}
    enriched = []
    for s in slots:
        prof = by_profile.get(s["profile_id"], {})
        enriched.append(
            {
                **s,
                "profileName": prof.get("name") or s["profile_id"],
                "channelTitle": prof.get("channel_title") or "",
                "mode": prof.get("mode") or "ASSISTED",
            }
        )
    return {"slots": enriched, "profiles": profiles}


@app.delete("/api/automation/profiles/{profile_id}")
def archive_automation_profile(profile_id: str) -> dict[str, Any]:
    """Delete = ARCHIVE (soft delete). Projects, videos, publish history and queue items are never touched; the profile, its slots
    and its events remain for audit. Refused while a heavy job runs, a slot is in production/publishing, or an upload is ambiguous."""
    _require_profile(profile_id)
    try:
        archived = _engine().archive_profile(profile_id, actor=_AUTOMATION_HUMAN)
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"archived": True, "profile": archived}


@app.get("/api/automation/log")
def get_automation_log(profile_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    return _store().list_events(limit=min(max(1, limit), 500), profile_id=profile_id)


@app.get("/api/automation/windows-startup")
def get_automation_windows_startup() -> dict[str, Any]:
    """Saved preference AND the verified Windows task state (read-only query), plus backend/scheduler/lock status."""
    status = windows_startup_status(ROOT, _store(), WINDOWS_TASKS)
    return {**status, "runtime": automation_health()}


@app.post("/api/automation/windows-startup")
def set_automation_windows_startup(body: WindowsStartupIn) -> dict[str, Any]:
    try:
        status = configure_windows_startup(
            ROOT,
            _store(),
            start_with_windows=body.startWithWindows,
            run_minimized=body.runMinimized,
            apply_os_task=body.applyOsTask,
            wake_for_automation=body.wakeForAutomation,
            wake_time=body.wakeTime,
            adapter=WINDOWS_TASKS,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**status, "runtime": automation_health()}


# ---------------------------------------------------------------- Phase 14: Simple Creator Mode + analytics

from .creator import analytics_router as _creator_analytics_router  # noqa: E402
from .creator import router as _creator_router  # noqa: E402

app.include_router(_creator_router)
app.include_router(_creator_analytics_router)

from .channels import router as _channel_setup_router  # noqa: E402  (Phase 15: create / connect channels)

app.include_router(_channel_setup_router)


if FRONTEND_DIST.is_dir():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}", response_class=HTMLResponse)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API route not found.")
        index = FRONTEND_DIST / "index.html"
        return HTMLResponse(index.read_text(encoding="utf-8"))

