"""Extra shots (2026-11-27): several pictures per scene instead of one held for 15-25 s, and pictures for scenes that had none.

A scene of `duration` seconds wants about one shot per SHOT_SECONDS (at most MAX_SHOTS). The primary pick (selection_report.json,
approved by the visual gate) stays shot 1; the extras come from the same scene's already downloaded and scored stock candidates.
A scene with no pick can borrow unused candidates from neighbouring scenes of the same section. Every extra must pass the same
rules as the automatic visual gate (licence, provenance, file hash, no warning flags, narration match) AND a positive vision
check (ok is True) when a checker is given; a check that could not run never lets an extra in. Nothing here costs money except the
vision checks, which share the checker's per-video cap.

Writes visuals/extra_shots.json ({scene_id: {"shots": [...], "fill": bool}}), records an automatic review decision for each extra
(so attach.py's per-file review check passes for exactly these files), and rewrites the manifest/ATTRIBUTION with the extras.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any, Callable

from . import motion
from .downloader import hamming, sha256_file
from .models import AUTO_RIGHTS, Candidate, load_policy, now, read_json, visuals_dir, write_json

SHOT_SECONDS = 6.0     # about one picture per this many seconds of narration
MAX_SHOTS = 4          # per scene, including the primary pick
MIN_SHOT_SECONDS = 3.5  # never cut faster than this
FILE = "extra_shots.json"
REVIEWER = "FaceFree extra-shot check"
SAME_PICTURE_DISTANCE = 12   # dHash distance at or below which two stills count as the same composition


def wanted(duration: float) -> int:
    """Shots for a scene of `duration` seconds (the primary pick included)."""
    d = float(duration or 0.0)
    return max(1, min(MAX_SHOTS, int(round(d / SHOT_SECONDS)), int(d // MIN_SHOT_SECONDS) or 1))


def _blocking_flags(flags: list[str]) -> list[str]:
    from .visual_review import WARN_FLAGS

    return [f for f in flags or [] if f in WARN_FLAGS or "CONFUSER" in f or "SAFETY" in f or "RISK" in f]


def _eligible(entry: dict[str, Any], floor: float) -> str:
    """'' when a scored candidate may be an extra shot, else why not."""
    final, info, asset = entry.get("final") or {}, entry.get("download") or {}, entry.get("asset")
    if not asset or not info.get("path") or not final:
        return "not downloaded and scored"
    if final.get("rejected"):
        return "rejected by scoring"
    if float(final.get("score") or 0) < floor:
        return "score below the selection floor"
    if (entry.get("rights") or {}).get("status") not in AUTO_RIGHTS:
        return "licence not eligible"
    if not asset.get("provider") or not asset.get("license_name"):
        return "missing provenance"
    if _blocking_flags(final.get("flags") or []):
        return "warning flags"
    if (final.get("parts") or {}).get("action_match") == 0.0:
        return "weak narration match"
    if (entry.get("vision") or {}).get("ok") is False:
        return "vision check said no"
    p = Path(info["path"])
    if not p.is_file() or sha256_file(p) != info.get("sha256"):
        return "file missing or changed"
    return ""


def _record(entry: dict[str, Any], scene_id: str, dest: Path, move: str, source_scene: str) -> dict[str, Any]:
    c, info, final = entry["asset"], entry["download"], entry["final"]
    rec = {**c, "rights": entry["rights"], "score": final.get("score"), "flags": final.get("flags", []), "sha256": info["sha256"],
           "phash": info.get("phash"), "candidate_path": info["path"], "selected_path": str(dest), "motion": move if c.get("media_type") == "image" else "none",
           "focus": (c.get("raw_metadata") or {}).get("focus"), "shot_of": scene_id, "found_for": source_scene, "selected_at": now()}
    if c.get("media_type") == "video":
        rec.update(loop_ok=False, original_duration=(c.get("raw_metadata") or {}).get("original_duration", c.get("duration")))
    return rec


def pick(settings: Any, project: Any, *, verify: Callable[[dict[str, Any], Any, dict[str, Any]], dict[str, Any]] | None = None,
         progress: Callable[[str], None] = print) -> dict[str, Any]:
    """Choose extra shots for an approved visual package. Returns {"scenes": {...}, "extras": n, "filled": [scene ids]}."""
    from .manifest import write_manifest
    from .visual_review import asset_key
    from .visual_review import load as load_review
    from .visual_review import status_for

    policy = load_policy(settings.root)
    vdir = visuals_dir(project)
    plan, selection = read_json(vdir / "visual_plan.json"), read_json(vdir / "selection_report.json")
    out: dict[str, Any] = {"generated_at": now(), "storyboard_sha256": (selection or {}).get("storyboard_sha256"), "scenes": {}}
    if not plan or not selection:
        return {"scenes": {}, "extras": 0, "filled": []}
    sb = project.path("storyboard.json")
    if selection.get("storyboard_sha256") != (hashlib.sha256(sb.read_bytes()).hexdigest() if sb.exists() else None):
        return {"scenes": {}, "extras": 0, "filled": []}
    floor = float((policy.get("curation") or {}).get("min_select_score", 0.0))
    review = load_review(project)
    plan_by = {s["scene_id"]: s for s in plan["scenes"]}
    scenes = selection["scenes"]
    used_keys: set[str] = set()
    used_sha: set[str] = set()
    used_ph: list[str] = []

    def take(a: dict[str, Any]) -> None:
        used_keys.add(asset_key(a))
        used_sha.add(str(a.get("sha256")))
        if (a.get("phash") or {}).get("dhash"):
            used_ph.append(a["phash"]["dhash"])

    for s in scenes:
        if s.get("selected"):
            take(s["selected"])
            anim = s["selected"].get("animation") or {}
            if anim.get("sha256"):
                used_sha.add(anim["sha256"])

    def fresh(entry: dict[str, Any]) -> bool:
        a, info = entry["asset"], entry["download"]
        if f"{a.get('provider')}:{a.get('provider_asset_id')}" in used_keys or info.get("sha256") in used_sha:
            return False
        dh = (info.get("phash") or {}).get("dhash")
        return not (dh and any(hamming(dh, x) <= SAME_PICTURE_DISTANCE for x in used_ph))

    def checked(scene_plan: dict[str, Any], entry: dict[str, Any]) -> bool:
        if verify is None:
            return True   # no checker configured (local CLI runs): the gate's metadata rules alone decide, as for the primary pick
        v = entry.get("vision") if entry.get("found_for") == scene_plan["scene_id"] else None
        if not (v and v.get("ok") is True):
            try:
                v = verify(scene_plan, Candidate.from_json(entry["asset"]), entry["download"])
            except Exception as exc:  # noqa: BLE001
                v = {"ok": None, "reason": f"check failed: {exc}"[:200]}
        return bool(v and v.get("ok") is True)   # only a positive check lets an extra in

    by_section: dict[str, list[int]] = {}
    for i, s in enumerate(scenes):
        by_section.setdefault(str((plan_by.get(s["scene_id"]) or {}).get("section_id") or ""), []).append(i)
    moves_prev: str | None = None
    extras = 0
    filled: list[str] = []
    for i, s in enumerate(scenes):
        sid = s["scene_id"]
        sp = plan_by.get(sid)
        if not sp or s.get("state") == "NEEDS_REPLACEMENT":
            continue
        primary = s.get("selected")
        if primary and status_for(primary, review, policy) not in ("approved", "not_required"):
            continue   # only scenes the gate approved get more pictures
        if not primary and (sp.get("allow_text_only") and (sp.get("preferred_media") or [""])[0] in ("motion_graphic", "text_fallback")):
            continue   # a planned text or graphic card stays one
        if not primary and (sp.get("existing_visual") or {}).get("media_class") == "diagram":
            continue
        need = wanted(float(sp.get("duration") or 0)) - (1 if primary else 0)
        if need <= 0:
            continue
        pool = [dict(e, found_for=sid) for e in s.get("candidates") or []]
        if not primary:   # borrow from the neighbours in the same section (their narration is about the same thing)
            near = sorted(by_section.get(str(sp.get("section_id") or ""), []), key=lambda j: abs(j - i))
            for j in near:
                if j != i:
                    pool += [dict(e, found_for=scenes[j]["scene_id"]) for e in scenes[j].get("candidates") or []]
        pool = [e for e in pool if not _eligible(e, floor)]
        pool.sort(key=lambda e: (e["found_for"] != sid, -float(e["final"].get("score") or 0)))
        shots: list[dict[str, Any]] = []
        prev_move = (primary or {}).get("motion") or moves_prev
        for e in pool:
            if len(shots) >= need:
                break
            if not fresh(e) or not checked(sp, e):
                continue
            move = motion.choose(f"{sid}#{len(shots) + 1}", prev_move, sp.get("purpose", ""))
            src = Path(e["download"]["path"])
            dest = vdir / "selected" / sid / "shots" / src.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            rec = _record(e, sid, dest, move, e["found_for"])
            shots.append(rec)
            take(rec)
            prev_move = move
        if not shots:
            continue
        if not primary:
            filled.append(sid)
        extras += len(shots)
        out["scenes"][sid] = {"shots": shots, "fill": not primary}
        moves_prev = shots[-1]["motion"]
        for rec in shots:   # the automatic decision for exactly this file, so the render's per-file review check accepts it
            review["decisions"][asset_key(rec)] = {"decision": "approved", "scene_id": sid, "sha256": rec["sha256"], "title": rec.get("title"),
                                                   "reviewer": REVIEWER, "at": now(), "note": "extra shot: same gate rules + positive vision check"}
    write_json(vdir / "visual_review.json", review)
    write_json(vdir / FILE, out)
    write_manifest(project, selection)
    progress(f"extra shots: {extras} more picture(s) across {len(out['scenes'])} scene(s); {len(filled)} scene(s) that had none now have pictures")
    return {"scenes": out["scenes"], "extras": extras, "filled": filled}


def load(project: Any, selection: dict[str, Any] | None) -> dict[str, Any]:
    """The extra shots for this exact storyboard ({} when none or stale)."""
    data = read_json(visuals_dir(project) / FILE) or {}
    if not selection or data.get("storyboard_sha256") != selection.get("storyboard_sha256"):
        return {}
    return data.get("scenes") or {}
