"""Replacement for human-rejected selections (Phase 10.4.1). Free: no AI, no render, no script/narration/evidence change.

A rejected asset vacates its scene (audit copy kept in rejected_history; the exact hash stays rejected forever) and the scene becomes
NEEDS_REPLACEMENT. Replacement priority per scene:
  1. an already-cached, downloaded, scored alternate real candidate that passes every curation rule (strict replacement filter below)
  2. ONE precise Pixabay search from the scene's visual goal (only with pixabay=True, only if that query is not cached yet; cached after)
  3. an AI candidate, when the scene has a concrete visual goal (planned by ai-visual-plan; generated only by generate-ai-visuals)
  4. the safe existing motion/text fallback
Never a broad new search; never the rejected file (by provider key or by content hash); never an asset already used by another scene.
Every replacement is selected as PENDING human review.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Callable

from . import licensing
from .models import AUTO_RIGHTS, Candidate, load_policy, now, read_json, visuals_dir, write_json
from .visual_qc import selection_floor
from .visual_review import NEEDS_REPLACEMENT, load, review_rejected_hashes, status_for, vacate_rejected

# any of these on a replacement candidate disqualifies it (rust/corrosion flags only when the narration does not mention rust)
BLOCKING_FLAGS = {"PROMINENT_LOGO", "PROMINENT_BRAND", "ENDORSEMENT_RISK", "PRODUCT_SHOWCAR", "ERA_MISMATCH", "MODIFIED_RACING_PART",
                  "VISIBLE_DAMAGE", "VISIBLE_EXTREME_WEAR"}
RUST_FLAGS = {"VISIBLE_RUST", "VISIBLE_CORROSION", "POSSIBLE_RUST_COLOR"}
WHEEL_WORDS = {"wheel", "wheels", "rim", "rims", "tire", "tires", "tyre", "tyres", "hubcap", "alloy"}
BRAKE_WORDS = {"brake", "brakes", "rotor", "disc", "disk", "caliper", "pad", "pads", "drum", "hub"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def disqualify(entry: dict[str, Any], scene: dict[str, Any], plan_scene: dict[str, Any], *, rejected_keys: set[str], rejected_hashes: set[str],
               used_keys: set[str], used_hashes: set[str], curation: dict[str, Any]) -> str | None:
    """Why a cached candidate cannot replace a rejected asset (None = acceptable)."""
    f, d = entry.get("final"), entry.get("download") or {}
    if not f or not d.get("path"):
        return "not downloaded/scored"
    if entry.get("key") in rejected_keys or d.get("sha256") in rejected_hashes:
        return "rejected by human review"
    if entry.get("key") in used_keys or d.get("sha256") in used_hashes:
        return "already used by another scene"
    if not Path(d["path"]).exists():
        return "file missing"
    if f.get("rejected"):
        return "rejected by curation"
    if (entry.get("rights") or {}).get("status") not in AUTO_RIGHTS:
        return f"rights {(entry.get('rights') or {}).get('status')}"
    if f["score"] < selection_floor(f, curation):
        return f"score {f['score']} below the selection floor"
    narr = (plan_scene.get("narration") or "").lower()
    flags = set(f.get("flags") or [])
    bad = flags & (BLOCKING_FLAGS | (set() if ("rust" in narr or "corros" in narr) else RUST_FLAGS))
    if bad:
        return "flag " + ",".join(sorted(bad))
    if "rust" not in narr and ("rust" in _words(entry.get("title", "")) or float(d.get("rust_fraction") or 0) >= float((curation.get("rust_color") or {}).get("threshold", 0.12))):
        return "possible rust (not narrated)"
    if float((f.get("parts") or {}).get("action_match") or 0) <= 0:
        return "no action/subject match with the narration"
    tw = _words(entry.get("title", ""))
    goal = _words(plan_scene.get("visual_goal", ""))
    if tw & WHEEL_WORDS and not tw & BRAKE_WORDS and not goal & WHEEL_WORDS:
        return "wheel-only image for a scene that is not about the wheel"
    for h in scene.get("rejected_history") or []:  # the same photo series as a rejected asset (same creator and title)
        if h.get("creator") == entry.get("creator") and (h.get("title") or "").strip().lower() == (entry.get("title") or "").strip().lower():
            return "same photo series as a rejected asset"
    return None


def _candidate_for(entry: dict[str, Any], scene: dict[str, Any], policy: dict[str, Any], cache_dir: Path) -> Candidate | None:
    """Rebuild the Candidate from the cached search results (cache only: no request)."""
    from .search import _cached_search, _limit

    stub = type("P", (), {"name": entry["provider"], "cfg": policy["providers"].get(entry["provider"], {})})()
    queries = list(scene.get("queries") or []) + ([scene["refined_query"]] if scene.get("refined_query") and "(" not in scene["refined_query"] else [])
    for q in dict.fromkeys([entry.get("query")] + queries):
        if not q:
            continue
        for media in (entry.get("media_type") or "image",):
            for c in _cached_search(stub, media, q, cache_dir, _limit(policy, entry["provider"]), offline=True):
                if f"{c.provider}:{c.provider_asset_id}" == entry["key"]:
                    return c
    return None


def _install(c: Candidate, entry: dict[str, Any], scene: dict[str, Any], plan_scene: dict[str, Any], policy: dict[str, Any], vdir: Path) -> dict[str, Any]:
    from .search import _selected_record

    info = entry["download"]
    dest = vdir / "selected" / scene["scene_id"] / Path(info["path"]).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(info["path"], dest)
    rec = _selected_record(c, licensing.classify(c, policy), info, entry["final"], dest, "push_in", plan_scene)
    rec.update(visual_review="pending", replacement_for=[h.get("sha256") for h in scene.get("rejected_history") or []],
               flags=list(rec.get("flags") or []) + ["REPLACEMENT_FOR_REJECTED"], high_quality=False)
    return rec


def targeted_search(settings: Any, policy: dict[str, Any], scene: dict[str, Any], plan_scene: dict[str, Any], vdir: Path, *, transport: Any = None,
                    searched: set[str], progress: Callable[[str], None]) -> list[dict[str, Any]]:
    """ONE precise Pixabay image search from the scene's visual goal (never a broad query). Returns scored entries."""
    from .downloader import fetch
    from .providers import providers_for
    from .search import _cached_search, _limit, _trust
    from .selector import score

    q = plan_scene.get("visual_goal_query") or ""
    if not q or q in searched or q in (scene.get("queries") or []) or q == scene.get("refined_query"):
        return []
    searched.add(q)
    pix = next((p for p in providers_for(settings.root, policy, web=False, local=False, pixabay=True, transport=transport) if p.name == "pixabay"), None)
    if pix is None or not pix.available()[0]:
        progress(f"  {scene['scene_id']}: Pixabay unavailable; no targeted search")
        return []
    progress(f"  {scene['scene_id']}: one targeted Pixabay search: {q!r}")
    out = []
    max_bytes = int(policy["quality"]["max_download_mb"] * 1e6)
    for c in _cached_search(pix, "image", q, vdir / "cache", _limit(policy, "pixabay"))[:3]:
        r = licensing.classify(c, policy)
        entry = {"key": f"{c.provider}:{c.provider_asset_id}", "provider": c.provider, "title": c.title, "media_type": c.media_type, "creator": c.creator,
                 "source_page_url": c.source_page_url, "license_name": c.license_name, "rights": r, "query": q, "targeted_replacement": True}
        try:
            info = fetch(pix, c, vdir / "candidates" / scene["scene_id"], max_bytes)
            entry.update(download=info, final=score(c, r, info, plan_scene, policy=policy, trust=_trust(c, policy), used={}, prev_hashes=[]))
        except Exception as exc:  # noqa: BLE001
            entry["download_error"] = str(exc)[:200]
        out.append(entry)
    scene["targeted_query"] = q
    return out


def replace_rejected(settings: Any, project: Any, *, pixabay: bool = False, transport: Any = None, progress: Callable[[str], None] = print) -> dict[str, Any]:
    from .manifest import write_manifest

    policy = load_policy(settings.root)
    curation = policy.get("curation") or {}
    vdir = visuals_dir(project)
    plan, selection = read_json(vdir / "visual_plan.json"), read_json(vdir / "selection_report.json")
    if not plan or not selection:
        raise ValueError("no visual plan/selection: run visual-plan and gather-assets first")
    pscenes = {s["scene_id"]: s for s in plan["scenes"]}
    vacated = vacate_rejected(project, selection, policy)
    review = load(project)
    rkeys = {k for k, d in review["decisions"].items() if d.get("decision") == "rejected"}
    rhashes = review_rejected_hashes(review)
    report, searched = [], set()
    for s in selection["scenes"]:
        if s.get("state") != NEEDS_REPLACEMENT or s.get("selected"):
            continue
        ps = pscenes.get(s["scene_id"]) or {}
        used = [x["selected"] for x in selection["scenes"] if x.get("selected")]
        used_keys = {f"{a.get('provider')}:{a.get('provider_asset_id')}" for a in used}
        used_hashes = {a.get("sha256") for a in used}
        why: dict[str, tuple[float, str]] = {}
        best = None
        pool = list(s.get("candidates") or [])
        for attempt in ("cached", "targeted"):
            if attempt == "targeted":
                if not pixabay:
                    break
                extra = targeted_search(settings, policy, s, ps, vdir, transport=transport, searched=searched, progress=progress)
                s["candidates"] = list(s.get("candidates") or []) + extra
                pool = extra
            for e in pool:
                w = disqualify(e, s, ps, rejected_keys=rkeys, rejected_hashes=rhashes, used_keys=used_keys, used_hashes=used_hashes, curation=curation)
                if w:
                    why[e.get("key", "?")] = (float((e.get("final") or {}).get("score") or -1), w)
                elif best is None or e["final"]["score"] > best[0]["final"]["score"]:
                    best = (e, attempt)
            if best:
                break
        row = {"scene_id": s["scene_id"], "visual_goal": ps.get("visual_goal", ""), "rejected": [h.get("title") for h in s.get("rejected_history") or []]}
        c = _candidate_for(best[0], s, policy, vdir / "cache") if best else None
        if best and c is not None:
            rec = _install(c, best[0], s, ps, policy, vdir)
            if status_for(rec, review, policy) == "rejected":  # belt and braces: never reselect a rejected file
                rec = None
            if rec:
                s["selected"], s["state"], s["fallback"] = rec, "REPLACEMENT_PENDING_REVIEW", None
                row.update(strategy=f"real replacement ({best[1]})", asset=best[0]["key"], title=best[0]["title"], score=best[0]["final"]["score"])
        if not s.get("selected"):
            goal = bool(ps.get("visual_goal"))
            row.update(strategy="AI replacement candidate (ai-visual-plan)" if goal else "existing motion/text fallback",
                       closest=[(k, f"{w} (score {sc:.2f})") for k, (sc, w) in sorted(why.items(), key=lambda kv: (-kv[1][0], kv[0])) if sc >= 0][:5],
                       unscored=sum(1 for sc, _w in why.values() if sc < 0))
            s["replacement_strategy"] = "ai" if goal else "fallback"
            s["fallback"] = ("needs replacement: AI candidate (concrete visual goal)" if goal else
                             f"needs replacement: existing {ps.get('existing_visual', {}).get('media_class', 'text_fallback')} fallback")
        report.append(row)
    selection["replacement_run"] = {"at": now(), "vacated": vacated, "pixabay_targeted": bool(pixabay), "scenes": report}
    write_json(vdir / "selection_report.json", selection)
    write_manifest(project, selection)
    return {"vacated": vacated, "scenes": report}
