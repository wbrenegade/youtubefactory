"""Render-only attachment of selected media to render content (never to the approved script or storyboard)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .models import AUTO_RIGHTS, load_policy, read_json, visuals_dir
from .visual_qc import compute


def attach_media(root: Path, project: Any, content: dict[str, Any]) -> dict[str, Any]:
    vdir = visuals_dir(project)
    plan, selection = read_json(vdir / "visual_plan.json"), read_json(vdir / "selection_report.json")
    report: dict[str, Any] = {"attached": [], "skipped": [], "qc": None}
    if not plan or not selection:
        return report
    sb = project.path("storyboard.json")
    sha = hashlib.sha256(sb.read_bytes()).hexdigest() if sb.exists() else None
    if selection.get("storyboard_sha256") != sha or plan.get("storyboard_sha256") != sha:
        from .youtube_clips import clips_enabled

        if not clips_enabled():
            report["skipped"].append("visual selection is stale (storyboard changed since gather-assets); rendering without media. Re-run visual-plan + gather-assets.")
            return report
        try:
            same_scenes = [s["id"] for s in json.loads(sb.read_text(encoding="utf-8"))["scenes"]] == [s["scene_id"] for s in selection["scenes"]]
        except Exception:  # noqa: BLE001
            same_scenes = False
        try:  # same scenes in the same order: the picks are still keyed to the right scene, so re-link them
            same_scenes = [s["id"] for s in json.loads(sb.read_text(encoding="utf-8"))["scenes"]] == [s["scene_id"] for s in selection["scenes"]]
        except Exception:  # noqa: BLE001
            same_scenes = False
        if not same_scenes:
            report["skipped"].append("visual selection is stale AND the scene list changed; rendering without media. Re-run visual-plan + gather-assets.")
            return report
        report["skipped"].append("visual selection predates the current storyboard (scene list unchanged); media re-attached by scene id.")
    qc = compute(plan, selection, load_policy(root))
    report["qc"] = {k: v for k, v in qc.items() if k != "rows"}
    if qc["errors"]:
        return report  # the caller blocks the render
    from .visual_review import load as load_review
    from .visual_review import status_for

    policy = load_policy(root)
    review = load_review(project)
    if (policy.get("review") or {}).get("require_package_approval", False):
        from .ai_plan import package_approved

        ok, why = package_approved(project, selection)
        if not ok:
            report["skipped"].append(why + "; rendering without media")
            return report
    from .shots import load as load_shots

    by_id = {s["scene_id"]: s for s in selection["scenes"]}
    durations = {s["scene_id"]: s.get("duration") for s in plan["scenes"]}
    extra = load_shots(project, selection)

    def usable(a: dict[str, Any], sid: str) -> bool:
        if a["rights"]["status"] not in AUTO_RIGHTS or not Path(a["selected_path"]).exists():
            return False
        vr = status_for(a, review, policy)
        if vr not in ("approved", "not_required"):
            report["skipped"].append(f"{sid}: asset not attached (human visual review: {vr})")
            return False
        return True

    def media_for(sel: dict[str, Any], sid: str) -> dict[str, Any]:
        media = {"kind": sel["media_type"], "path": sel["selected_path"], "sha256": sel["sha256"], "motion": sel.get("motion", "push_in"),
                 "focus": sel.get("focus"), "provider": sel["provider"], "origin": sel.get("origin", "web"), "rights": sel["rights"]["status"]}
        if sel["media_type"] == "video":
            media.update(clip_duration=float(sel.get("duration") or 0.0) or float(durations.get(sid) or 0.0), loop=bool(sel.get("loop_ok", False)),
                         frames_root=str(vdir / "cache" / "frames"))
        return media

    for sc in content.get("scenes", []):
        sid = sc.get("id")
        sel = (by_id.get(sid) or {}).get("selected")
        shots = []
        if sel and usable(sel, sid):
            media = media_for(sel, sid)
            anim = sel.get("animation")
            if anim and Path(anim["path"]).is_file():   # an AI clip made from this approved still: play it, then hold its last frame
                media.update(kind="video", path=anim["path"], sha256=anim["sha256"], clip_duration=float(anim["duration"]), loop=False, hold="push_in",
                             frames_root=str(vdir / "cache" / "frames"), animated_from=sel["sha256"], clip_model=anim.get("model"))
            shots.append(media)
        elif sel:
            continue   # the scene's own pick is not usable: no borrowed pictures either
        shots += [media_for(a, sid) for a in (extra.get(sid) or {}).get("shots") or [] if usable(a, sid)]
        if not shots:
            continue
        media = dict(shots[0])
        if len(shots) > 1:
            media["shots"] = shots   # compositor.py cuts between these; shot 1 is the scene's own pick (or its AI clip)
        sc["media"] = media
        report["attached"].append(sid)
    return report


def cover_photo(content: dict[str, Any], out_dir: Path) -> str | None:
    """A picture for the video's cover (2026-11-28): the first attached still that needs no credit line (rights "approved": AI images
    and free-licence stock), preferring the opening scenes; a clip gives its frame at 1 s. None when the video has no such picture."""
    import subprocess

    for scene in content.get("scenes", []):
        m = scene.get("media") or {}
        if m.get("rights") != "approved" or not m.get("path") or not Path(m["path"]).is_file():
            continue
        if m.get("kind") == "image":
            return str(m["path"])
        if m.get("kind") == "video":
            dest = Path(out_dir) / "cover_frame.jpg"
            dest.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(m["path"]), "-frames:v", "1", "-q:v", "3", str(dest)],
                               capture_output=True, timeout=60)
            if r.returncode == 0 and dest.is_file():
                return str(dest)
    return None
