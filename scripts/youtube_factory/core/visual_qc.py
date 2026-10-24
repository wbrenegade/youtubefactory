"""Phase 8 deterministic visual QC on top of the render pipeline's own QC (resolution, codecs, audio, duration,
blank frames, silence, text fit/safe areas/overlap are already checked there).

Adds: unresolved placeholders, missing captions, layout diversity (REVIEW metric), automotive art/engine leaks
into non-automotive profiles, and wrong-profile brand names.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from ..phase3.checks import visual_strings

MAX_LAYOUT_SHARE = 0.5
AUTOMOTIVE_ICONS = {"battery", "car", "key", "relay"}
AUTOMOTIVE_PHRASES = ("before you replace anything", "key-off drain test", "engine-running checks", "before you replace it")


# required payload (key, item text key) per layout class: a missing/empty key renders an empty card
REQUIRED_PAYLOAD = {"BulletList": ("items", "text"), "Checklist": ("steps", "title"), "Flow": ("nodes", "text"), "Comparison": ("left", None),
                    "Callout": ("statement", None), "Warning": ("statement", None), "Timeline": ("events", "text"), "QuoteCard": ("quote", None),
                    "StatisticCard": ("value", None), "IconGrid": ("items", "text"), "SimpleChart": ("bars", "label"), "FullscreenHeadline": ("statement", None),
                    "Hierarchy": ("children", None), "LabeledDiagram": ("labels", None), "MapCallout": ("place", None),
                    "ConceptIllustration": ("statement", None), "ImagePlaceholder": ("description", None)}


STRUCTURAL_ONLY = re.compile(r"^\s*(key point|main idea|takeaway|point \d+)\s*$", re.I)


def payload_problems(spec: dict[str, Any]) -> list[str]:
    """Content-card invariant: a scene meant to show a card shows real content. Icons, decorative/structural labels,
    brand text and captions never satisfy it."""
    out = []
    for i, sc in enumerate(spec.get("scenes", [])):
        vis = sc.get("visual") or {}
        layout = layout_of(vis.get("type", "callout"))
        need = REQUIRED_PAYLOAD.get(layout)
        if not need:
            continue
        if layout in ("Callout", "Warning") and STRUCTURAL_ONLY.match(str(vis.get("statement", ""))) and not str(vis.get("detail", "")).strip():
            out.append(f"{sc.get('id', i)}: {vis.get('type')} shows only a structural label '{vis.get('statement')}' without content")
            continue
        key, item_key = need
        val = vis.get(key)
        empty = not val or (isinstance(val, list) and item_key and not any(isinstance(it, dict) and str(it.get(item_key, "")).strip() for it in val))
        if empty:
            out.append(f"{sc.get('id', i)}: {vis.get('type')} needs a non-empty '{key}'" + (f" with '{item_key}' entries" if item_key else ""))
    return out


def truncated_titles(spec: dict[str, Any]) -> list[str]:
    """A displayed headline whose title part is a strict word-prefix of its section title (words dropped) never passes."""
    out = []
    for i, sc in enumerate(spec.get("scenes", [])):
        title = str((sc.get("chapter") or {}).get("title", "")).strip()
        base = re.split(r"\s*\u00b7\s*\d+/\d+\s*$", str(sc.get("headline", "")).strip())[0].strip()
        if title and base and base != title and title.lower().startswith(base.lower()) and title[len(base):len(base) + 1] == " ":
            out.append(f"{sc.get('id', i)}: '{base}' (section title '{title}')")
    return out


def layout_of(visual_type: str) -> str:
    from ..scenes_v2 import scene_class

    return scene_class(visual_type).__name__


def layout_diversity(spec: dict[str, Any]) -> dict[str, Any]:
    layouts = [layout_of((sc.get("visual") or {}).get("type", "callout")) for sc in spec.get("scenes", [])]
    counts = Counter(layouts)
    top, n = counts.most_common(1)[0] if counts else ("", 0)
    share = n / max(1, len(layouts))
    justified = bool(spec.get("layout_justification"))
    return {"scenes": len(layouts), "distinct_layouts": len(counts), "counts": dict(counts), "top_layout": top, "top_share": round(share, 3),
            "max_allowed_share": MAX_LAYOUT_SHARE, "ok": share <= MAX_LAYOUT_SHARE or justified, "justification": spec.get("layout_justification")}


def visual_qc(spec: dict[str, Any], pipeline_qc: dict[str, Any], *, profile_id: str, brand_label: str, all_brand_labels: dict[str, str],
              fixture_mode: bool) -> dict[str, Any]:
    from ..pipeline_v2 import unresolved_placeholders
    from ..scenes_v2 import SCENE_TYPES

    errors: list[str] = [f"render: {e}" for e in pipeline_qc.get("errors", [])]
    warnings: list[str] = [f"render: {w}" for w in pipeline_qc.get("warnings", [])]
    checks: dict[str, Any] = {}

    video = (pipeline_qc.get("checks") or {}).get("video", {})
    checks["video"] = {k: video.get(k) for k in ("width", "height", "video_codec", "audio_codec", "duration", "silence", "blank_frames") if k in video} or video
    pending = unresolved_placeholders(spec)
    checks["placeholders"] = pending
    if pending:
        (warnings if fixture_mode else errors).append(f"unresolved placeholders in scenes {pending}" + (" (TEST placeholder allowed in fixture mode only)" if fixture_mode else ""))
    no_caps = [str(sc.get("id", i)) for i, sc in enumerate(spec.get("scenes", [])) if not [c for c in sc.get("captions", []) if str(c).strip()]]
    checks["missing_captions"] = no_caps
    if no_caps:
        errors.append(f"scenes without captions: {no_caps}")
    truncated = truncated_titles(spec)
    checks["truncated_titles"] = truncated
    if truncated:
        errors.append(f"section titles cut mid-phrase: {truncated}")
    empty = payload_problems(spec)
    checks["empty_visuals"] = empty
    if empty:
        errors.append(f"visual payloads that render empty: {empty}")
    div = layout_diversity(spec)
    checks["layout_diversity"] = div
    if not div["ok"]:
        warnings.append(f"layout overuse (review): {div['top_layout']} is {div['top_share']:.0%} of scenes (max {MAX_LAYOUT_SHARE:.0%} unless justified)")

    if profile_id != "automotive":
        legacy = [sc.get("visual", {}).get("type") for sc in spec.get("scenes", []) if (sc.get("visual") or {}).get("type") in SCENE_TYPES]
        icons = sorted({ic for sc in spec.get("scenes", []) for ic in _icons(sc.get("visual") or {}) if ic in AUTOMOTIVE_ICONS})
        thumb_engine = ((pipeline_qc.get("checks") or {}).get("thumbnail") or {}).get("engine")
        checks["automotive_leaks"] = {"legacy_scene_types": legacy, "automotive_icons": icons, "thumbnail_engine": thumb_engine}
        if legacy:
            errors.append(f"automotive Phase 2 scene art used in a {profile_id} project: {legacy}")
        if thumb_engine != "generic":
            errors.append(f"thumbnail engine is '{thumb_engine}', expected the generic engine (battery/car thumbnail art must not leak)")
        scene_text = " | ".join(str(x) for sc in spec.get("scenes", []) for x in [sc.get("headline", ""), sc.get("subhead", ""), sc.get("kicker", "")]
                                + list(sc.get("captions", [])) + visual_strings(sc.get("visual") or {})).lower()
        phrases = [ph for ph in AUTOMOTIVE_PHRASES if ph in scene_text or ph in str(spec.get("series", "")).lower()]
        checks["automotive_leaks"]["automotive_phrases"] = phrases
        if phrases:
            errors.append(f"automotive channel text in a {profile_id} project: {phrases}")
        if icons:
            warnings.append(f"automotive-style icons in a {profile_id} project: {icons}")

    checks["brand"] = {"series": spec.get("series"), "expected": brand_label}
    if spec.get("series") != brand_label:
        errors.append(f"brand label is '{spec.get('series')}', expected '{brand_label}' for profile {profile_id}")
    visible = [spec.get("title", "")] + [str(x) for sc in spec.get("scenes", []) for x in
               [sc.get("headline", ""), sc.get("subhead", "")] + list(sc.get("captions", [])) + visual_strings(sc.get("visual") or {})]
    visible += [str(v) for v in (spec.get("thumbnail") or {}).values()]
    blob = " | ".join(visible).upper()
    others = [lab for pid, lab in all_brand_labels.items() if pid != profile_id and len(lab.split()) >= 2 and lab.upper() not in brand_label.upper()]
    leaked = [lab for lab in others if lab.upper() in blob]
    checks["brand"]["other_brands_found"] = leaked
    if leaked:
        errors.append(f"another profile's brand name appears in visible text: {leaked}")
    return {"passed": not errors, "errors": errors, "warnings": warnings, "checks": checks, "profile": profile_id, "fixture_mode": fixture_mode,
            "pipeline_qc_passed": pipeline_qc.get("passed")}


def production_visual_qc(spec: dict[str, Any], pipeline_qc: dict[str, Any], *, root: Any, profile_id: str, brand_label: str,
                         target_minutes: list[float] | None = None, duration_seconds: float | None = None) -> dict[str, Any]:
    """Phase 8.5: the extended visual QC on a production render (or before rendering). ERRORS block; WARNINGS are for review."""
    from .branding import all_brand_labels

    out = visual_qc(spec, pipeline_qc, profile_id=profile_id, brand_label=brand_label, all_brand_labels=all_brand_labels(root), fixture_mode=False)
    if target_minutes and duration_seconds:
        lo, hi = float(target_minutes[0]) * 60, float(target_minutes[-1]) * 60
        if duration_seconds > hi or duration_seconds < lo:
            out["warnings"].append(f"duration {duration_seconds:.1f}s is outside the {target_minutes[0]:g}-{target_minutes[-1]:g} min target "
                                   f"({'+' if duration_seconds > hi else '-'}{abs(duration_seconds - (hi if duration_seconds > hi else lo)):.1f}s); review only")
    out["stage"] = "post-render" if pipeline_qc.get("checks", {}).get("video") else "pre-render"
    return out


def _icons(visual: dict[str, Any]) -> list[str]:
    out = [str(visual.get("icon", ""))] + [str(i) for i in visual.get("icons", []) or []]
    for key in ("items", "steps", "nodes", "labels", "children", "events"):
        for it in visual.get(key, []) or []:
            if isinstance(it, dict) and it.get("icon"):
                out.append(str(it["icon"]))
    return [i for i in out if i]
