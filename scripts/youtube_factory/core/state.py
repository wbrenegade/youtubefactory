"""Master project state machine, stored in projects/<slug>/status.json under "pipeline" (the existing "stages" log is untouched).

idea -> classified -> researching -> evidence_ready -> scripted -> review -> [human approval] -> approved
     -> rendering -> rendered -> qc_passed -> ready_to_upload -> [human publish] -> uploaded
Any state may move to failed; a failed project resumes at the stage that failed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

STATES = ("idea", "classified", "researching", "evidence_ready", "scripted", "review", "approved", "rendering", "rendered",
          "qc_passed", "ready_to_upload", "uploaded", "failed")
ORDER = {s: i for i, s in enumerate(STATES[:-1])}
NEXT = {s: STATES[i + 1] for i, s in enumerate(STATES[:-2])}
HUMAN_GATES = {"review": "approve the script: factory.py approve <slug> --reviewer <name> --i-have-reviewed",
               "ready_to_upload": "review ready_for_review/ then publish: factory.py publish <slug> --confirm"}


class StateError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pipeline(project: Any) -> dict[str, Any]:
    status = project.read("status.json", {"stages": {}}) or {"stages": {}}
    return status.get("pipeline") or {}


def current(project: Any) -> str | None:
    return pipeline(project).get("state")


def _write(project: Any, pipe: dict[str, Any]) -> None:
    status = project.read("status.json", {"stages": {}}) or {"stages": {}}
    status["pipeline"] = pipe
    status["updated_at"] = _now()
    project.write("status.json", status)


def init(project: Any, state: str = "idea", **info: Any) -> dict[str, Any]:
    pipe = {"state": state, "history": [{"at": _now(), "state": state, **info}], "failed": None}
    _write(project, pipe)
    return pipe


def advance(project: Any, new_state: str, **info: Any) -> dict[str, Any]:
    if new_state not in STATES:
        raise StateError(f"unknown state {new_state}")
    pipe = pipeline(project) or {"state": "idea", "history": [], "failed": None}
    cur = pipe.get("state", "idea")
    if cur == "failed":
        cur = (pipe.get("failed") or {}).get("from_state", "idea")
    if new_state != "failed" and ORDER[new_state] < ORDER[cur]:
        raise StateError(f"cannot move backwards from {cur} to {new_state}")
    if new_state != "failed" and ORDER[new_state] > ORDER[cur] + 1 and not info.get("skip_ok"):
        raise StateError(f"cannot skip from {cur} to {new_state}")
    info.pop("skip_ok", None)
    pipe["state"] = new_state
    pipe["failed"] = None
    pipe.setdefault("history", []).append({"at": _now(), "state": new_state, **info})
    _write(project, pipe)
    return pipe


def fail(project: Any, stage: str, error: str) -> dict[str, Any]:
    pipe = pipeline(project) or {"state": "idea", "history": []}
    from_state = pipe.get("state") if pipe.get("state") != "failed" else (pipe.get("failed") or {}).get("from_state", "idea")
    pipe["failed"] = {"at": _now(), "stage": stage, "from_state": from_state, "error": str(error)[:500]}
    pipe["state"] = "failed"
    pipe.setdefault("history", []).append({"at": _now(), "state": "failed", "stage": stage, "error": str(error)[:200]})
    _write(project, pipe)
    return pipe


def clear_failure(project: Any, note: str) -> dict[str, Any]:
    """Return a failed project to the state it failed from WITHOUT erasing history: the failure entry stays in history and is
    copied to `cleared_failures` with the reason it was cleared. Does not advance or skip any stage."""
    pipe = pipeline(project)
    if not pipe or pipe.get("state") != "failed":
        raise StateError("project is not in the failed state")
    failed = dict(pipe.get("failed") or {})
    back = failed.get("from_state", "idea")
    pipe.setdefault("cleared_failures", []).append({**failed, "cleared_at": _now(), "note": note})
    pipe["state"] = back
    pipe["failed"] = None
    pipe.setdefault("history", []).append({"at": _now(), "state": back, "cleared_failure": failed.get("error", ""), "note": note})
    _write(project, pipe)
    return pipe


RENDERED_STATES = ("rendering", "rendered", "qc_passed", "ready_to_upload")


def invalidate_render(project: Any, *, reason: str, affected: list[str] | None = None, reviewer: str = "human", force: bool = False) -> dict[str, Any]:
    """A human rejected a finished render (e.g. visual defects). Return the project to 'approved' so the next resume re-renders,
    WITHOUT erasing history: a human_review_failed event is recorded, and the caller archives the old package. The script
    approval is not touched (approval.json and the approved files stay as they are). Never used after 'uploaded'."""
    pipe = pipeline(project)
    cur = pipe.get("state")
    if cur == "failed":
        cur = (pipe.get("failed") or {}).get("from_state")
    stages = (project.read("status.json", {}) or {}).get("stages", {})
    direct_rendered = cur == "approved" and "rendered" in stages and (
        not pipe.get("render_rejections") or stages["rendered"].get("at", "") > pipe["render_rejections"][-1].get("at", "")
    )
    if cur not in RENDERED_STATES and not direct_rendered:
        raise StateError(f"invalidate-render needs a rendered project (state is {pipe.get('state')}); uploaded videos are never invalidated here")
    if pipe.get("state") == "rendering" and not force:
        raise StateError("a render is in progress (state is 'rendering'); invalidate-render would pull the state out from under it. Wait for it to finish. Use --force only if no render process is running (e.g. a crashed render left the state stuck).")
    event = {"at": _now(), "state": "approved", "event": "human_review_failed", "previous_state": pipe.get("state"), "reviewer": reviewer,
             "reason": reason, "affected_scenes": list(affected or []), **({"forced_while_rendering": True} if force and pipe.get("state") == "rendering" else {})}
    pipe.setdefault("render_rejections", []).append(event)
    pipe["state"] = "approved"
    pipe["failed"] = None
    pipe.setdefault("history", []).append(event)
    _write(project, pipe)
    return pipe


def record_event(project: Any, event: str, **info: Any) -> dict[str, Any]:
    """Append a human/audit event to the pipeline history WITHOUT changing the state (e.g. video_accepted)."""
    pipe = pipeline(project) or {"state": "idea", "history": [], "failed": None}
    pipe.setdefault("history", []).append({"at": _now(), "state": pipe.get("state"), "event": event, **info})
    pipe.setdefault("events", []).append({"at": _now(), "event": event, **info})
    _write(project, pipe)
    return pipe


def resume_point(project: Any) -> str:
    """The state the project is effectively in (a failed project resumes from the state before the failure)."""
    pipe = pipeline(project)
    if not pipe:
        return infer_legacy_state(project)
    if pipe.get("state") == "failed":
        return (pipe.get("failed") or {}).get("from_state", "idea")
    return pipe["state"]


def infer_legacy_state(project: Any) -> str:
    """Read-only state for projects created before Phase 7 (e.g. the battery and P0420 projects)."""
    stages = (project.read("status.json", {}) or {}).get("stages", {})
    if project.path("approval.json").exists():
        return "rendered" if any(k.startswith("rendered") for k in stages) else "approved"
    if "checked" in stages or "onscreen" in stages:
        return "review"
    if "script" in stages:
        return "scripted"
    if any(k in stages for k in ("research", "find_sources", "close_gaps")):
        return "researching"
    return "classified" if project.path("topic.json").exists() else "idea"
