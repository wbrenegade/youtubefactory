"""Media coverage and rights QC (section 6). Coverage thresholds are WARNINGS (policy.coverage.warnings_only); rights/provenance
problems on a selected asset are ERRORS (they block the render, because unknown rights must never reach a video)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .downloader import sha256_file
from .models import AUTO_RIGHTS, MEDIA_CLASSES, NON_TEXT


def _active(chosen: dict[str, Any] | None, review: dict[str, Any] | None, policy: dict[str, Any] | None) -> dict[str, Any] | None:
    """A human-rejected selection is not an active selection: it contributes nothing to any coverage (Phase 10.4.1)."""
    if not chosen:
        return None
    if review is not None and policy is not None:
        from .visual_review import status_for

        return None if status_for(chosen, review, policy) == "rejected" else chosen
    return None if chosen.get("visual_review") == "rejected" else chosen


def scene_classes(plan: dict[str, Any], selection: dict[str, Any] | None, *, review: dict[str, Any] | None = None,
                  policy: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sel = {s["scene_id"]: s for s in (selection or {}).get("scenes", [])}
    out = []
    for s in plan["scenes"]:
        raw = (sel.get(s["scene_id"]) or {}).get("selected")
        chosen = _active(raw, review, policy)
        if chosen:
            cls = "real_video" if chosen["media_type"] == "video" else ("ai_image" if chosen.get("origin") == "ai_generated" else "real_image")
        else:
            cls = s["existing_visual"]["media_class"]
        out.append({"scene_id": s["scene_id"], "purpose": s["purpose"], "duration": float(s.get("duration") or 0.0), "media_class": cls,
                    "text_first_ok": s["allow_text_only"], "selected": chosen, "rejected_selected": bool(raw and not chosen),
                    "needs_replacement": bool(raw and not chosen) or (sel.get(s["scene_id"]) or {}).get("state") == "NEEDS_REPLACEMENT"})
    return out


def selection_floor(final: dict[str, Any], curation: dict[str, Any]) -> float:
    """The policy's selection floor for a scored candidate (flagged candidates must be otherwise excellent)."""
    floor = float(curation.get("min_select_score", 0.0))
    if set(final.get("flags", [])) & set(curation.get("flagged_min_score_flags", [])):
        floor = max(floor, float(curation.get("flagged_min_score", floor)))
    return floor


def viable_candidate(entry: dict[str, Any], rejected_keys: set[str], rejected_hashes: set[str], curation: dict[str, Any]) -> bool:
    """A cached, downloaded, scored candidate that could be selected under the selection floors (regardless of human review)."""
    f, d = entry.get("final"), entry.get("download") or {}
    return bool(f and not f.get("rejected") and f.get("score", 0) >= selection_floor(f, curation) and entry.get("rights", {}).get("status") in AUTO_RIGHTS
                and entry.get("key") not in rejected_keys and d.get("sha256") not in rejected_hashes)


def compute(plan: dict[str, Any], selection: dict[str, Any] | None, policy: dict[str, Any], *, check_files: bool = True,
            review: dict[str, Any] | None = None) -> dict[str, Any]:
    cov = policy["coverage"]
    rows = scene_classes(plan, selection, review=review, policy=policy)
    counts = {c: sum(1 for r in rows if r["media_class"] == c) for c in MEDIA_CLASSES}
    total = sum(r["duration"] for r in rows) or 1.0
    nontext = sum(r["duration"] for r in rows if r["media_class"] in NON_TEXT)
    text_rows = [r for r in rows if r["media_class"] == "text_fallback"]
    text_share = sum(r["duration"] for r in text_rows) / total
    warnings, errors = [], []
    if nontext / total < cov["target_nontext_share"]:
        warnings.append(f"non-text visuals cover {nontext / total:.0%} of the duration (target {cov['target_nontext_share']:.0%})")
    if text_share > cov["max_text_share"]:
        warnings.append(f"text-only scenes cover {text_share:.0%} of the duration (max {cov['max_text_share']:.0%})")
    run, worst, start = 0, (0, ""), ""
    for r in rows:
        if r["media_class"] == "text_fallback" and not r["text_first_ok"]:
            run += 1
            start = start or r["scene_id"]
            worst = max(worst, (run, start))
        else:
            run, start = 0, ""
    if worst[0] > cov["max_consecutive_text"]:
        warnings.append(f"{worst[0]} consecutive primarily-text scenes starting at {worst[1]} (max {cov['max_consecutive_text']})")
    rights = {"approved": 0, "needs_attribution": 0, "human_review": 0, "rejected": 0}
    for s in (selection or {}).get("scenes", []):
        for c in s.get("candidates", []):
            rights[c["rights"]["status"]] = rights.get(c["rights"]["status"], 0) + 1
    for r in rows:
        a = r["selected"]
        if not a:
            continue
        if a["rights"]["status"] not in AUTO_RIGHTS:
            errors.append(f"{r['scene_id']}: selected asset has rights '{a['rights']['status']}'")
        if a["rights"]["status"] == "needs_attribution" and not all(a.get(k) for k in ("creator", "title", "license_name")):
            errors.append(f"{r['scene_id']}: attribution record incomplete (creator/title/license)")
        if a.get("origin") == "web" and not a.get("source_page_url"):
            errors.append(f"{r['scene_id']}: web asset without a source page (no provenance)")
        if check_files:
            p = Path(a.get("selected_path", ""))
            if not p.exists():
                errors.append(f"{r['scene_id']}: selected file missing ({p})")
            elif a.get("sha256") and sha256_file(p) != a["sha256"]:
                errors.append(f"{r['scene_id']}: selected file changed since selection (sha256 mismatch)")
    from .visual_review import status_for

    states = {"approved": 0, "pending": 0, "rejected": 0, "not_required": 0}
    for r in rows:
        if r["selected"]:
            st = status_for(r["selected"], review or {"decisions": {}}, policy) if review is not None else r["selected"].get("visual_review", "pending")
            states[st] = states.get(st, 0) + 1
    from .visual_review import review_rejected_hashes

    rkeys = {k for k, d in (review or {}).get("decisions", {}).items() if d.get("decision") == "rejected"}
    rhashes = review_rejected_hashes(review or {"decisions": {}})
    scenes_by_id = {s["scene_id"]: s for s in (selection or {}).get("scenes", [])}
    active_dur = sum(r["duration"] for r in rows if r["selected"])
    cand_dur = sum(r["duration"] for r in rows if r["selected"] or any(
        viable_candidate(c, rkeys, rhashes, policy.get("curation") or {}) for c in (scenes_by_id.get(r["scene_id"]) or {}).get("candidates", [])))
    pending_dur = sum(r["duration"] for r in rows if r["selected"] and review is not None and status_for(r["selected"], review, policy) == "pending")
    hq = sum(r["duration"] for r in rows if r["selected"] and r["selected"].get("high_quality"))
    approved_dur = sum(r["duration"] for r in rows if r["selected"] and review is not None and status_for(r["selected"], review, policy) in ("approved", "not_required"))
    # existing diagram / motion-graphic fallbacks are reported separately: they are not media assets and not part of production coverage
    graphic_dur = sum(r["duration"] for r in rows if not r["selected"] and r["media_class"] in ("diagram", "motion_graphic"))
    rep = (policy.get("curation") or {}).get("repetition") or {}
    run, worst, prev = 0, (0, ""), None
    for r in rows:
        subj = ((r["selected"] or {}).get("tags") or [None])[:2]
        fam = r["selected"] and any(f in (r["selected"].get("flags") or []) for f in ("SAME_PHOTO_FAMILY", "REPEATED_COMPOSITION"))
        run = run + 1 if fam else 0
        worst = max(worst, (run + 1 if run else 0, r["scene_id"]))
    if worst[0] >= int(rep.get("warn_consecutive_same_subject", 3)):
        warnings.append(f"visual repetition: {worst[0]} consecutive scenes with near-identical composition or the same photo family (ending {worst[1]})")
    active_ids = {r["scene_id"] for r in rows if r["selected"]}
    ai_cands = [s["scene_id"] for s in (selection or {}).get("scenes", []) if s.get("ai_fallback_candidate") and s["scene_id"] not in active_ids]
    pending = [r["scene_id"] for r in rows if r["selected"] and (status_for(r["selected"], review, policy) if review is not None else r["selected"].get("visual_review")) == "pending"]
    if pending:
        warnings.append(f"{len(pending)} selected asset(s) await human visual review and will not be rendered until approved (factory.py visual-review)")
    if not cov.get("warnings_only", True):
        errors += warnings
    return {"scenes": len(rows), "counts": counts, "nontext_share": round(nontext / total, 3), "text_share": round(text_share, 3),
            "high_quality_nontext_share": round(hq / total, 3), "review_states": states, "ai_fallback_candidates": ai_cands,
            "approved_nontext_share": round(approved_dur / total, 3),
            "candidate_nontext_share": round(cand_dur / total, 3), "active_nontext_share": round(active_dur / total, 3),
            "production_nontext_share": round(approved_dur / total, 3), "pending_nontext_share": round(pending_dur / total, 3),
            "graphic_fallback_share": round(graphic_dur / total, 3),
            "needs_replacement": [r["scene_id"] for r in rows if r["needs_replacement"] and not r["selected"]],
            "rights": rights, "missing_visual": sum(1 for s in plan["scenes"] if s["scene_id"] not in {x["scene_id"] for x in (selection or {}).get("scenes", [])}) if selection else len(rows),
            "warnings": warnings, "errors": errors, "passed": not errors, "rows": rows}
