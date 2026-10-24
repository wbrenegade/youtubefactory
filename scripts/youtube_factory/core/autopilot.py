"""Phase 9: idea queue + autopilot.

The queue (queue/ideas.json) holds ideas; each item is linked to at most one project. An item's status is DERIVED from
its project's real pipeline state every time (crash-safe: nothing depends on in-memory progress):

  queued -> running -> waiting_for_script_review -> [human: factory.py approve] -> running -> waiting_for_video_review
         -> [human: factory.py accept-render] -> completed
  failed / blocked (budget exhausted, coverage gate not met, blocking flags, ...) stop autopilot until a human acts.
  paused / removed are human choices.

Autopilot does ONE step per invocation and never: approves scripts, accepts videos, publishes, raises budgets, restarts
a project from scratch, or works on two projects at once (a lock file guards against concurrent autopilot processes,
and only one queue item may be active). Projects created before the queue (no queue record) still count as active if
they are mid-production, so autopilot never starts a new idea while one of them awaits a human gate.
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..phase3.project import ApprovalError, Project
from . import budget as B
from . import state as S

PRIORITIES = {"high": 0, "normal": 1, "low": 2}
ACTIVE = ("running", "waiting_for_script_review", "waiting_for_video_review")
STOPPING = ("failed", "blocked")
LOCK_MAX_AGE_HOURS = 6.0
LEGACY_ALIASES = {"pending": "queued", "project_created": "running", "skipped": "removed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- queue

class Queue:
    def __init__(self, root: Path):
        from .ideas import IdeaQueue

        self.root = root
        self.q = IdeaQueue(root)
        for rec in self.q.ideas:  # Phase 7 records: normalized in memory; written only when the queue is saved
            rec["status"] = LEGACY_ALIASES.get(rec.get("status"), rec.get("status", "queued"))
            rec.setdefault("priority", "normal")
            rec.setdefault("history", [])

    @property
    def items(self) -> list[dict[str, Any]]:
        return self.q.ideas

    def save(self) -> None:
        self.q.data["schema"] = 2
        self.q.save()

    def find(self, key: str) -> dict[str, Any]:
        for rec in self.items:
            if key in (rec["id"], rec.get("project_slug")):
                return rec
        raise ApprovalError(f"No queue item '{key}' (use an id like I3 or a project slug). See: factory.py ideas")

    def set_status(self, rec: dict[str, Any], status: str, **info: Any) -> None:
        if rec.get("status") != status or info:
            rec.setdefault("history", []).append({"at": _now(), "status": status, **info})
        rec["status"] = status
        rec["updated_at"] = _now()

    def add(self, idea: str, *, priority: str = "normal", allow_duplicate: str = "", domain: str | None = None, theme: str | None = None) -> dict[str, Any]:
        if priority not in PRIORITIES:
            raise ApprovalError(f"priority must be one of {list(PRIORITIES)}")
        next_id = f"I{max([int(r['id'][1:]) for r in self.items if r['id'][1:].isdigit()] + [0]) + 1}"
        rec = self.q.add(idea, allow_duplicate=allow_duplicate, domain=domain, theme=theme)
        rec["id"] = next_id
        rec.update({"status": "queued", "priority": priority, "history": [{"at": _now(), "status": "queued"}]})
        return rec

    def ordered(self, status: str = "queued") -> list[dict[str, Any]]:
        return sorted([r for r in self.items if r["status"] == status], key=lambda r: (PRIORITIES.get(r.get("priority", "normal"), 1), r.get("added_at", ""), r["id"]))


# ---------------------------------------------------------------- deriving status from the project itself

def accepted(project: Project) -> dict[str, Any] | None:
    return project.read("video_acceptance.json", None)


def approval_valid(project: Project) -> bool:
    try:
        project.check_render_allowed()
        return True
    except ApprovalError:
        return False


def derive_status(project: Project) -> tuple[str, str]:
    """(queue status, explanation) from the project's real state. Never writes."""
    if not project.exists():
        return "failed", "project directory is missing"
    pipe = S.pipeline(project)
    if not pipe:
        return "legacy", f"created before Phase 7 ({S.infer_legacy_state(project)}); managed with the Phase 3/5 commands"
    if accepted(project):
        return "completed", "video accepted by a human (accept-render)"
    st = pipe.get("state")
    if st == "uploaded":
        return "completed", "uploaded"
    if st == "failed":
        f = pipe.get("failed") or {}
        return "failed", f"stage '{f.get('stage')}' failed: {str(f.get('error', ''))[:160]}"
    if st == "ready_to_upload":
        return "waiting_for_video_review", "render passed QC; review ready_for_review/ then accept-render or invalidate-render"
    if st == "review":
        if approval_valid(project):
            return "running", "script approved; next step renders"
        return "waiting_for_script_review", "review review.md / final_narration_review.txt, then factory.py approve"
    if st == "scripted" and project.path("flags.json").exists() and any(f.severity == "block" for f in project.flags()):
        return "waiting_for_script_review", "script has blocking flags to fix before approval"
    return "running", f"in production (pipeline state '{st}')"


def managed_projects(root: Path) -> list[Project]:
    out = []
    for d in sorted((root / "projects").glob("*")):
        if not (d / "topic.json").exists():
            continue
        p = Project(root, d.name)
        if (p.read("topic.json") or {}).get("fixture"):
            continue
        out.append(p)
    return out


def overview(root: Path) -> dict[str, Any]:
    """Every queue item and every non-fixture project with its derived status (read-only)."""
    q = Queue(root)
    linked = {r.get("project_slug") for r in q.items if r.get("project_slug")}
    items = []
    for rec in q.items:
        status, why = rec["status"], ""
        if rec.get("project_slug") and rec["status"] not in ("paused", "removed"):
            derived, why = derive_status(Project(root, rec["project_slug"]))
            if not (rec["status"] == "blocked" and derived == "running"):  # a human must clear 'blocked'
                status = derived
        items.append({"id": rec["id"], "idea": rec["idea"], "priority": rec.get("priority", "normal"), "status": status, "stored_status": rec["status"],
                      "project": rec.get("project_slug"), "note": why or rec.get("note", ""), "added_at": rec.get("added_at")})
    unqueued = []
    for p in managed_projects(root):
        if p.slug in linked:
            continue
        status, why = derive_status(p)
        unqueued.append({"id": None, "idea": (p.read("topic.json") or {}).get("idea") or (p.read("topic.json") or {}).get("question"), "status": status,
                         "project": p.slug, "note": why})
    return {"items": items, "unqueued_projects": unqueued}


# ---------------------------------------------------------------- lock

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@dataclass
class Lock:
    path: Path
    replaced_stale: dict[str, Any] | None = None
    held: bool = False

    def info(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def stale(self, info: dict[str, Any] | None) -> tuple[bool, str]:
        if info is None:
            return True, "unreadable lock file"
        if not _pid_alive(int(info.get("pid", 0))):
            return True, f"process {info.get('pid')} is not running"
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(info["started_at"])).total_seconds() / 3600
        except (KeyError, ValueError):
            return True, "lock has no start time"
        if age > LOCK_MAX_AGE_HOURS:
            return True, f"lock is {age:.1f} h old (max {LOCK_MAX_AGE_HOURS} h)"
        return False, f"held by process {info.get('pid')} since {info.get('started_at')}"

    def acquire(self, command: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "started_at": _now(), "command": command})
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                info = self.info()
                is_stale, why = self.stale(info)
                if not is_stale:
                    raise ApprovalError(f"Another autopilot is running ({why}). Only one production project runs at a time.")
                self.replaced_stale = {"lock": info, "reason": why}
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            self.held = True
            return
        raise ApprovalError("Could not acquire the autopilot lock.")

    def release(self) -> None:
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False


def lock_for(root: Path) -> Lock:
    return Lock(root / "queue" / "autopilot.lock")


def log_event(root: Path, event: dict[str, Any]) -> None:
    path = root / "queue" / "autopilot_log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": _now(), **event}, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- autopilot

@dataclass
class AutopilotResult:
    action: str
    stopped: str
    item: str | None = None
    project: str | None = None
    status: str | None = None
    details: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _map_result(r: Any) -> tuple[str, str]:
    """Queue status after one pipeline run (from the RunResult the existing pipeline already returns)."""
    stopped = r.stopped or ""
    if r.state in ("failed",):
        return "failed", stopped
    if r.state == "uploaded" or stopped.startswith("done"):
        return "completed", stopped
    if r.state == "ready_to_upload":
        return "waiting_for_video_review", stopped
    if r.state == "review" or "blocking flag" in stopped:
        return "waiting_for_script_review", stopped
    if stopped.startswith("budget:"):
        return "blocked", stopped + " (budgets are never raised automatically)"
    if stopped.startswith("coverage gate not met") or stopped == "step limit reached":
        return "blocked", stopped
    if "needs --allow-paid" in stopped:
        return "running", stopped
    return "running", stopped


def _next_action(root: Path) -> dict[str, Any]:
    """What autopilot would do now (pure; shared by the real run and --dry-run)."""
    ov = overview(root)
    everything = ov["items"] + ov["unqueued_projects"]
    stop = [x for x in everything if x["status"] in STOPPING]
    if stop:
        x = stop[0]
        return {"kind": "stop", "reason": f"{x['status']}: {x['project'] or x['id']} - {x['note']}",
                "hint": f"inspect projects/{x['project']}, fix the cause, then: factory.py resume-idea {x['id'] or x['project']}", "target": x}
    active = [x for x in everything if x["status"] in ACTIVE]
    if active:
        x = active[0]
        if x["status"] == "waiting_for_video_review":
            return {"kind": "stop", "reason": f"waiting for video review: {x['project']}",
                    "hint": f"review ready_for_review/, then factory.py accept-render {x['project']} --reviewer <name> (or invalidate-render)", "target": x}
        if x["status"] == "waiting_for_script_review":
            return {"kind": "stop", "reason": f"waiting for script review: {x['project']} ({x['note']})",
                    "hint": f"review the script, then factory.py approve {x['project']} --reviewer <name> --i-have-reviewed", "target": x}
        return {"kind": "resume", "reason": f"continue {x['project']} ({x['note']})", "target": x}
    nxt = Queue(root).ordered()
    if nxt:
        rec = nxt[0]
        return {"kind": "start", "reason": f"start {rec['id']} ({rec.get('priority', 'normal')} priority): {rec['idea']}", "target": {"id": rec["id"], "idea": rec["idea"]}}
    return {"kind": "idle", "reason": "queue is empty (factory.py add-idea \"<idea>\")", "target": None}


def autopilot(settings: Any, *, allow_paid: bool = False, budget_per_project: float | None = None, dry_run: bool = False,
              stages: Any = None, progress: Callable[[str], None] = print) -> AutopilotResult:
    root = settings.root
    if allow_paid and not budget_per_project:
        raise ApprovalError("--allow-paid needs --budget-per-project <USD> (used only for new projects; existing budgets are never raised).")
    plan = _next_action(root)
    if dry_run:
        details = [plan.get("hint", "")] if plan.get("hint") else []
        lk = lock_for(root)
        info = lk.info() if lk.path.exists() else None
        if info:
            is_stale, why = lk.stale(info)
            details.append(f"lock: {'stale (would be replaced)' if is_stale else 'ACTIVE - a real run would refuse'}: {why}")
        tgt = plan.get("target") or {}
        if plan["kind"] in ("resume", "start"):
            if plan["kind"] == "resume":
                p = Project(root, tgt["project"])
                nxt = S.resume_point(p)
                b = B.load(p)
                details.append(f"pipeline resume point: {nxt}; budget: " + (f"${b['total']:.2f} (spent ${sum(b['spent'].values()):.4f})" if b else "none set"))
            else:
                details.append(f"would create a project for {tgt['id']} and run free stages" + (f"; paid stages with a ${budget_per_project:.2f} budget" if allow_paid else "; paid stages need --allow-paid --budget-per-project"))
        return AutopilotResult(plan["kind"], plan["reason"], tgt.get("id"), tgt.get("project"), tgt.get("status"), details, dry_run=True)

    lk = lock_for(root)
    lk.acquire(f"autopilot allow_paid={allow_paid} budget_per_project={budget_per_project}")
    try:
        if lk.replaced_stale:
            log_event(root, {"event": "stale_lock_replaced", **lk.replaced_stale})
            progress(f"note: replaced a stale autopilot lock ({lk.replaced_stale['reason']})")
        plan = _next_action(root)  # re-evaluate under the lock
        log_event(root, {"event": "plan", "kind": plan["kind"], "reason": plan["reason"]})
        if plan["kind"] in ("stop", "idle"):
            tgt = plan.get("target") or {}
            return AutopilotResult(plan["kind"], plan["reason"] + (f". Next: {plan['hint']}" if plan.get("hint") else ""), tgt.get("id"), tgt.get("project"), tgt.get("status"))
        from .ideas import new_idea
        from .pipeline import run_pipeline

        q = Queue(root)
        tgt = plan["target"]
        if plan["kind"] == "start":
            rec = q.find(tgt["id"])
            project = new_idea(root, rec["idea"], domain=rec.get("domain"), theme=rec.get("theme"), allow_duplicate=rec.get("allow_duplicate_reason") or "",
                               exclude={f"queue/{rec['id']}"})
            rec.update({"project_slug": project.slug, "created_project_at": _now()})
            q.set_status(rec, "running", project=project.slug)
            q.save()
            progress(f"{rec['id']}: created projects/{project.slug}")
        else:
            project = Project(root, tgt["project"])
            rec = next((r for r in q.items if r.get("project_slug") == project.slug), None)
        if allow_paid and B.load(project) is None and S.pipeline(project):
            B.set_budget(project, float(budget_per_project))
            progress(f"budget set for new paid work: ${float(budget_per_project):.2f}")
        elif allow_paid and B.load(project) is not None and budget_per_project and abs(B.load(project)["total"] - float(budget_per_project)) > 1e-9:
            progress(f"existing project budget ${B.load(project)['total']:.2f} kept (never changed automatically)")
        r = run_pipeline(settings, project, allow_paid=allow_paid, progress=progress, stages=stages)
        status, why = _map_result(r)
        if rec is not None:
            q = Queue(root)
            rec = q.find(rec["id"])
            q.set_status(rec, status, note=why[:300], pipeline_state=r.state)
            if status == "blocked":
                rec["note"] = why[:300]
            q.save()
        log_event(root, {"event": "ran", "item": rec["id"] if rec else None, "project": project.slug, "pipeline_state": r.state, "status": status, "stopped": why[:300]})
        return AutopilotResult("ran", why, rec["id"] if rec else None, project.slug, status, list(r.actions))
    finally:
        lk.release()


# ---------------------------------------------------------------- human commands

def accept_render(settings: Any, slug: str, *, reviewer: str) -> dict[str, Any]:
    """Human video acceptance. Requires ready_to_upload, passed QC (media + visual), the package and a valid script approval.
    Records hashes of every delivered file. Never publishes and never modifies the render."""
    import hashlib

    root = settings.root
    if not reviewer.strip():
        raise ApprovalError("--reviewer is required.")
    project = Project(root, slug)
    if not project.exists():
        raise ApprovalError(f"No project '{slug}'.")
    if accepted(project):
        a = accepted(project)
        raise ApprovalError(f"{slug} was already accepted by {a['reviewer']} at {a['accepted_at']}.")
    if S.current(project) != "ready_to_upload":
        raise ApprovalError(f"{slug} is at '{S.current(project)}', not ready_to_upload (a passed render waiting in ready_for_review/).")
    try:
        approval = project.check_render_allowed()
    except ApprovalError as exc:
        raise ApprovalError(f"script approval is not valid: {exc}") from exc
    report = project.read("render_report.json", None)
    if not report or not report.get("qc_passed"):
        raise ApprovalError("render_report.json is missing or its QC did not pass.")
    qc_path = Path(report.get("qc_report") or "")
    qc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.exists() else None
    if not qc or not qc.get("passed") or (qc.get("visual_qc") is not None and not qc["visual_qc"].get("passed")):
        raise ApprovalError(f"the QC report {qc_path} is missing or did not pass (media + visual QC).")
    rfr = project.path("ready_for_review")
    if not (rfr / "video.mp4").exists():
        raise ApprovalError("ready_for_review/video.mp4 is missing.")

    def sha(p: Path) -> str:
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    files = {str(f.relative_to(project.dir)).replace("\\", "/"): sha(f) for f in sorted(rfr.rglob("*")) if f.is_file()}
    video, thumb = Path(report["video"]), Path(report["thumbnail"])
    if video.exists() and sha(video) != files.get("ready_for_review/video.mp4"):
        raise ApprovalError("videos/ copy and ready_for_review/video.mp4 differ; the package does not match the render report.")
    record = {"reviewer": reviewer, "accepted_at": _now(), "decision": "accepted", "published": False,
              "note": "Human video acceptance (Phase 9). Publishing remains a separate, manual step (factory.py publish).",
              "script_approval": {"reviewer": approval.get("reviewer"), "approved_at": approval.get("approved_at")},
              "render": {"rendered_at": report.get("rendered_at"), "duration_seconds": report.get("duration_seconds"),
                         "video": str(video), "video_sha256": sha(video) if video.exists() else None,
                         "thumbnail": str(thumb), "thumbnail_sha256": sha(thumb) if thumb.exists() else None,
                         "qc_report": str(qc_path), "qc_report_sha256": sha(qc_path), "qc_warnings": qc.get("warnings", [])},
              "ready_for_review_sha256": files}
    project.write("video_acceptance.json", record)
    S.record_event(project, "video_accepted", reviewer=reviewer)
    project.set_stage("video_accepted", reviewer=reviewer)
    q = Queue(root)
    rec = next((r for r in q.items if r.get("project_slug") == slug), None)
    if rec is None:  # projects made before the queue get a completed record so the dashboard and history are complete
        rec = {"id": f"I{max([int(r['id'][1:]) for r in q.items if r['id'][1:].isdigit()] + [0]) + 1}", "idea": (project.read("topic.json") or {}).get("idea"),
               "added_at": (project.read("topic.json") or {}).get("created_at"), "priority": "normal", "domain": (project.read("topic.json") or {}).get("domain"),
               "project_slug": slug, "origin": "pre-queue project (registered by accept-render)", "history": []}
        q.items.append(rec)
    q.set_status(rec, "completed", reviewer=reviewer, event="video_accepted")
    q.save()
    log_event(root, {"event": "video_accepted", "project": slug, "reviewer": reviewer})
    return {"project": slug, "item": rec["id"], "status": "completed", "files_hashed": len(files), "published": False}


def pause(root: Path, key: str) -> dict[str, Any]:
    q = Queue(root)
    rec = q.find(key)
    if rec["status"] in ("completed", "removed"):
        raise ApprovalError(f"{rec['id']} is {rec['status']}; nothing to pause.")
    q.set_status(rec, "paused", previous=rec["status"])
    q.save()
    return rec


def resume_item(root: Path, key: str) -> dict[str, Any]:
    """Un-pause, or clear failed/blocked after a human fixed the cause (the project itself resumes where it stopped)."""
    q = Queue(root)
    rec = q.find(key)
    if rec["status"] not in ("paused", "failed", "blocked"):
        raise ApprovalError(f"{rec['id']} is {rec['status']}; resume-idea applies to paused, failed or blocked items.")
    slug = rec.get("project_slug")
    if slug and rec["status"] == "failed":
        from ..phase3.project import Project
        project = Project(root, slug)
        if (S.pipeline(project) or {}).get("state") == "failed":
            S.clear_failure(project, note="resume-idea: a human fixed the cause")  # failure stays in history + cleared_failures
    q.set_status(rec, "running" if slug else "queued", resumed_from=rec["status"])
    rec.pop("note", None)
    q.save()
    return rec


def remove(root: Path, key: str) -> dict[str, Any]:
    q = Queue(root)
    rec = q.find(key)
    if rec.get("project_slug"):
        raise ApprovalError(f"{rec['id']} already has projects/{rec['project_slug']}; projects are never deleted. Pause it instead.")
    q.set_status(rec, "removed")
    q.save()
    return rec


# ---------------------------------------------------------------- views

def dashboard(settings: Any) -> str:
    from ..phase3.llm import SpendLedger

    root = settings.root
    ov = overview(root)
    allx = ov["items"] + ov["unqueued_projects"]
    by = lambda s: [x for x in allx if x["status"] == s]  # noqa: E731
    nxt = Queue(root).ordered()
    lk = lock_for(root)
    info = lk.info() if lk.path.exists() else None
    spent = SpendLedger(settings.spend_ledger).total()
    lines = ["YOUTUBE FACTORY", ""]
    lines += ["ACTIVE:"] + ([f"  {x['project']} ({x['note']})" for x in by("running")] or ["  none"])
    if info:
        is_stale, why = lk.stale(info)
        lines.append(f"  autopilot lock: {'STALE' if is_stale else 'running'} - {why}")
    for label, st in (("WAITING FOR SCRIPT REVIEW", "waiting_for_script_review"), ("WAITING FOR VIDEO REVIEW", "waiting_for_video_review")):
        lines += ["", f"{label}:", f"  {len(by(st))}"] + [f"    {x['project']}" for x in by(st)]
    lines += ["", "QUEUED:", f"  {len(by('queued'))}"]
    if by("paused"):
        lines += ["", "PAUSED:", f"  {len(by('paused'))}"]
    lines += ["", "FAILED:", f"  {len(by('failed')) + len(by('blocked'))}"] + [f"    {x['project'] or x['id']}: {x['note'][:90]}" for x in by("failed") + by("blocked")]
    lines += ["", "COMPLETED:", f"  {len(by('completed'))}"]
    legacy = [x for x in allx if x["status"] == "legacy"]
    if legacy:
        lines += ["", "LEGACY (not managed by autopilot):", f"  {len(legacy)}"]
    cap = settings.max_spend_usd
    lines += ["", "LIFETIME SPEND:", f"  ${spent:.2f} / ${cap:.2f}" if cap else f"  ${spent:.2f}"]
    lines += ["", "NEXT IDEA:", f"  {nxt[0]['idea']}" if nxt else "  none queued"]
    return "\n".join(lines)


def reconcile(root: Path, *, apply: bool = False) -> list[dict[str, Any]]:
    """How existing projects map into the queue. Read-only unless apply=True (which only adds queue records)."""
    q = Queue(root)
    linked = {r.get("project_slug"): r for r in q.items if r.get("project_slug")}
    rows = []
    for d in sorted((root / "projects").glob("*")):
        if not (d / "topic.json").exists():
            continue
        p = Project(root, d.name)
        topic = p.read("topic.json") or {}
        if topic.get("fixture"):
            rows.append({"project": p.slug, "status": "fixture (never queued)", "pipeline": None, "queue_item": None, "action": "none"})
            continue
        status, why = derive_status(p)
        rec = linked.get(p.slug)
        action = "none" if rec or status == "legacy" else "would add a queue record"
        rows.append({"project": p.slug, "status": status, "pipeline": (S.pipeline(p) or {}).get("state"), "queue_item": rec["id"] if rec else None,
                     "note": why, "action": action})
        if apply and action != "none":
            new = {"id": f"I{max([int(r['id'][1:]) for r in q.items if r['id'][1:].isdigit()] + [0]) + 1}", "idea": topic.get("idea") or topic.get("question"),
                   "added_at": topic.get("created_at"), "priority": "normal", "domain": topic.get("domain"), "project_slug": p.slug,
                   "origin": "reconciled pre-queue project", "history": []}
            q.items.append(new)
            q.set_status(new, status, event="reconciled")
            rows[-1]["queue_item"], rows[-1]["action"] = new["id"], "added"
    if apply:
        q.save()
    return rows
