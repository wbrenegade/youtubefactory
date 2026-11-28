"""asset_manifest.json, ATTRIBUTION.txt and the visual-status text (sections 10, 25)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .models import now, read_json, visuals_dir, write_json


def attribution_record(a: dict[str, Any]) -> dict[str, Any]:
    return {"scene_id": a.get("scene_id"), "creator": a.get("creator", ""), "creator_profile": (a.get("raw_metadata") or {}).get("contributor_profile_url", ""),
            "title": a.get("title", ""), "provider": a.get("provider", ""), "policy_snapshot": (a.get("raw_metadata") or {}).get("policy_snapshot", ""),
            "source_page": a.get("source_page_url", ""), "license": a.get("license_name", ""), "license_url": a.get("license_url", ""),
            "attribution_required": bool(a.get("rights", {}).get("attribution_required")), "origin": a.get("origin", "web")}


def write_manifest(project: Any, selection: dict[str, Any]) -> dict[str, Any]:
    vdir = visuals_dir(project)
    selected = [dict(s["selected"], scene_id=s["scene_id"]) for s in selection["scenes"] if s.get("selected")]
    from .shots import load as load_shots

    for sid, row in load_shots(project, selection).items():   # extra shots: every picture shown is credited
        selected += [dict(a, scene_id=sid) for a in row.get("shots") or []]
    manifest = {"generated_at": now(), "slug": project.slug, "storyboard_sha256": selection.get("storyboard_sha256"),
                "assets": selected, "attribution": [attribution_record(a) for a in selected if a.get("origin") != "local" or a.get("rights", {}).get("attribution_required")],
                "ai_generated": [a for a in selected if a.get("origin") == "ai_generated"],
                "ai_spend_usd": round(sum(float((a.get("raw_metadata") or {}).get("cost_usd") or 0) for a in selected if a.get("origin") == "ai_generated"), 4),
                "note": "Every selected asset has provenance (provider, source page, license, creator, content hash). Unknown/contradictory rights are never selected."}
    write_json(vdir / "asset_manifest.json", manifest)
    lines = ["ATTRIBUTION — visual media used in this video", f"Project: {project.slug}", f"Generated: {manifest['generated_at']}", ""]
    req = [r for r in manifest["attribution"] if r["attribution_required"]]
    other = [r for r in manifest["attribution"] if not r["attribution_required"]]
    for title, rows in (("Attribution required:", req), ("Provenance (no attribution required):", other)):
        if rows:
            lines.append(title)
            for r in rows:
                if r["provider"] == "pixabay":  # attribution is optional under the Pixabay Content License; preserved anyway
                    lines.append(f"- Media by {r['creator'] or 'unknown'} via Pixabay  [{r['scene_id']}]")
                    lines.append(f"  {r['source_page']}")
                    continue
                lines.append(f'- "{r["title"]}" by {r["creator"] or "unknown"} ({r["provider"]}), {r["license"]}' + (f" <{r['license_url']}>" if r["license_url"] else "")
                             + (f" — {r['source_page']}" if r["source_page"] else "") + f"  [{r['scene_id']}]")
            lines.append("")
    if manifest["ai_generated"]:
        lines.append(f"AI-generated images: {len(manifest['ai_generated'])} (origin=ai_generated; disclosure rules apply when publishing)")
    (vdir / "ATTRIBUTION.txt").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return manifest


def status_text(project: Any, qc: dict[str, Any], manifest: dict[str, Any] | None, providers: list[dict[str, Any]] | None = None,
                ai_cfg: dict[str, Any] | None = None) -> str:
    c = qc["counts"]
    lines = ["VISUAL MEDIA STATUS", "", f"Scenes: {qc['scenes']}", "",
             f"Real video:      {c['real_video']:3d}", f"Real image:      {c['real_image']:3d}", f"AI image:        {c['ai_image']:3d}",
             f"Diagram:         {c['diagram']:3d}", f"Motion graphic:  {c['motion_graphic']:3d}", f"Text fallback:   {c['text_fallback']:3d}", "",
             "Media coverage (share of narration time):",
             f"  Candidate (any viable candidate, regardless of review): {qc.get('candidate_nontext_share', qc['nontext_share']):.0%}",
             f"  Active selected (not rejected; includes pending):       {qc.get('active_nontext_share', qc['nontext_share']):.0%}",
             f"  Production-approved (exact-hash approved + local):      {qc.get('approved_nontext_share', 0):.0%}",
             f"  Pending review:                                         {qc.get('pending_nontext_share', 0):.0%}",
             f"  Existing motion graphic/diagram fallback (not media):   {qc.get('graphic_fallback_share', 0):.0%}",
             f"  Needs replacement (rejected asset vacated): {', '.join(qc.get('needs_replacement') or []) or 'none'}", "",
             "Rights eligibility (all candidates; license only, NOT a human approval):",
             f"  License eligible:        {qc['rights'].get('approved', 0) + qc['rights'].get('needs_attribution', 0):4d}"
             + (f"  (of which attribution required: {qc['rights'].get('needs_attribution', 0)})" if qc['rights'].get('needs_attribution') else ""),
             f"  License needs review:    {qc['rights'].get('human_review', 0):4d}", f"  License rejected:        {qc['rights'].get('rejected', 0):4d}", "",
             "Selected production assets (human visual review):",
             f"  Human approved:          {(qc.get('review_states') or {}).get('approved', 0):4d}",
             f"  Pending review:          {(qc.get('review_states') or {}).get('pending', 0):4d}",
             f"  Rejected:                {(qc.get('review_states') or {}).get('rejected', 0):4d}",
             f"  Review not required:     {(qc.get('review_states') or {}).get('not_required', 0):4d}  (owner's local library)", "",
             "AI fallback candidates:", f"{', '.join(qc.get('ai_fallback_candidates') or []) or 'none'}", "",
             "Missing visual:", f"{qc['missing_visual']}", "", "AI spend:", f"${(manifest or {}).get('ai_spend_usd', 0.0):.2f}"]
    if providers:
        rows = [p for p in providers if not (ai_cfg is not None and p["name"] == "ai_image")]
        lines += ["", "Providers (as of the last gather):"] + [f"  {p['name']:10s} {'available' if p['available'] else 'unavailable: ' + p['why']}" for p in rows]
    if ai_cfg is not None:
        from .ai_fallback import generation_status

        lines += [""] + generation_status(ai_cfg)
    if qc["warnings"]:
        lines += ["", "Warnings (review):"] + [f"  - {w}" for w in qc["warnings"]]
    if qc["errors"]:
        lines += ["", "ERRORS (block render):"] + [f"  - {e}" for e in qc["errors"]]
    return "\n".join(lines)


def load(project: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    v = visuals_dir(project)
    return read_json(v / "visual_plan.json"), read_json(v / "selection_report.json"), read_json(v / "asset_manifest.json")
