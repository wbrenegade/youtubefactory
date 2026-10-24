"""Validation for model output and project artifacts. Validators return a list of error strings."""

from __future__ import annotations

from typing import Any

from ..scenes_generic import ICONS

SECTION_KINDS = ("hook", "symptoms", "cause", "diagnosis", "safety", "mistakes", "ending")
DATA_VISUALS = ("bullet_list", "comparison", "checklist", "flow", "callout", "safety_warning")
BATTERY_DIAGRAMS = ("overnight_failure", "weak_battery", "parasitic_draw", "charging_system")
TONES = ("bad", "warn", "good", "info", "neutral")
LIMITS = {"headline": 32, "subhead": 70, "caption": 64, "key_point": 40, "item": 40, "statement": 72, "detail": 90, "step_title": 26, "step_detail": 52}
SCENE_WORDS = (12, 70)


def _s(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _len_check(errors: list[str], where: str, value: Any, limit: int, required: bool = True) -> None:
    text = _s(value)
    if required and not text:
        errors.append(f"{where} is missing")
    elif len(text) > limit:
        errors.append(f"{where} is {len(text)} characters (max {limit}): {text[:50]!r}")


def validate_visual(visual: Any, where: str, allow_battery: bool) -> list[str]:
    errors: list[str] = []
    if not isinstance(visual, dict):
        return [f"{where}.visual must be an object"]
    vtype = visual.get("type")
    allowed = DATA_VISUALS + (BATTERY_DIAGRAMS if allow_battery else ())
    if vtype not in allowed:
        return [f"{where}.visual.type {vtype!r} is not one of {list(allowed)}"]
    if "tone" in visual and visual["tone"] not in TONES:
        errors.append(f"{where}.visual.tone must be one of {list(TONES)}")
    if vtype == "bullet_list":
        items = visual.get("items")
        if not isinstance(items, list) or not 2 <= len(items) <= 4:
            errors.append(f"{where}.visual.items needs 2-4 entries")
        else:
            for i, it in enumerate(items):
                if not isinstance(it, dict):
                    errors.append(f"{where}.visual.items[{i}] must be an object")
                    continue
                _len_check(errors, f"{where}.visual.items[{i}].text", it.get("text"), LIMITS["item"])
                if it.get("icon") and it["icon"] not in ICONS:
                    errors.append(f"{where}.visual.items[{i}].icon {it['icon']!r} not in {list(ICONS)}")
    elif vtype == "comparison":
        for side in ("left", "right"):
            col = visual.get(side)
            if not isinstance(col, dict):
                errors.append(f"{where}.visual.{side} must be an object")
                continue
            _len_check(errors, f"{where}.visual.{side}.title", col.get("title"), 24)
            items = col.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 4:
                errors.append(f"{where}.visual.{side}.items needs 1-4 entries")
            else:
                for i, it in enumerate(items):
                    _len_check(errors, f"{where}.visual.{side}.items[{i}]", it.get("text") if isinstance(it, dict) else it, 36)
    elif vtype == "checklist":
        steps = visual.get("steps")
        if not isinstance(steps, list) or not 2 <= len(steps) <= 5:
            errors.append(f"{where}.visual.steps needs 2-5 entries")
        else:
            for i, st in enumerate(steps):
                if not isinstance(st, dict):
                    errors.append(f"{where}.visual.steps[{i}] must be an object")
                    continue
                _len_check(errors, f"{where}.visual.steps[{i}].title", st.get("title"), LIMITS["step_title"])
                _len_check(errors, f"{where}.visual.steps[{i}].detail", st.get("detail"), LIMITS["step_detail"], required=False)
    elif vtype == "flow":
        nodes = visual.get("nodes")
        if not isinstance(nodes, list) or not 2 <= len(nodes) <= 4:
            errors.append(f"{where}.visual.nodes needs 2-4 entries")
        else:
            for i, nd in enumerate(nodes):
                _len_check(errors, f"{where}.visual.nodes[{i}].text", nd.get("text") if isinstance(nd, dict) else None, LIMITS["item"])
    elif vtype in ("callout", "safety_warning"):
        _len_check(errors, f"{where}.visual.statement", visual.get("statement"), LIMITS["statement"])
        _len_check(errors, f"{where}.visual.detail", visual.get("detail"), LIMITS["detail"], required=False)
        if visual.get("icon") and visual["icon"] not in ICONS:
            errors.append(f"{where}.visual.icon {visual['icon']!r} not in {list(ICONS)}")
    return errors


def validate_scene(scene: Any, where: str, allow_battery: bool, known_claims: set[str]) -> list[str]:
    if not isinstance(scene, dict):
        return [f"{where} must be an object"]
    errors: list[str] = []
    narration = _s(scene.get("narration"))
    words = len(narration.split())
    if not SCENE_WORDS[0] <= words <= SCENE_WORDS[1]:
        errors.append(f"{where}.narration has {words} words (needs {SCENE_WORDS[0]}-{SCENE_WORDS[1]})")
    _len_check(errors, f"{where}.headline", scene.get("headline"), LIMITS["headline"])
    _len_check(errors, f"{where}.subhead", scene.get("subhead"), LIMITS["subhead"])
    caps = scene.get("captions")
    if not isinstance(caps, list) or not 1 <= len(caps) <= 3:
        errors.append(f"{where}.captions needs 1-3 short lines")
    else:
        for i, cap in enumerate(caps):
            _len_check(errors, f"{where}.captions[{i}]", cap, LIMITS["caption"])
    kps = scene.get("key_points", [])
    if not isinstance(kps, list) or len(kps) > 3:
        errors.append(f"{where}.key_points must be a list of at most 3")
    else:
        for i, kp in enumerate(kps):
            _len_check(errors, f"{where}.key_points[{i}].text", kp.get("text") if isinstance(kp, dict) else None, LIMITS["key_point"])
    ids = scene.get("claim_ids", [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        errors.append(f"{where}.claim_ids must be a list of claim id strings")
    else:
        unknown = [i for i in ids if i not in known_claims]
        if unknown:
            errors.append(f"{where}.claim_ids cites unknown claims {unknown}; only cite ids from the evidence list")
    errors += validate_visual(scene.get("visual"), where, allow_battery)
    return errors


def validate_section(data: Any, allow_battery: bool, known_claims: set[str]) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list) or not data["scenes"]:
        return ['response must be {"scenes": [...]} with at least one scene']
    errors: list[str] = []
    for i, scene in enumerate(data["scenes"]):
        errors += validate_scene(scene, f"scenes[{i}]", allow_battery, known_claims)
    return errors


def validate_outline(data: Any, known_claims: set[str]) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        return ['response must be {"sections": [...]}']
    secs = data["sections"]
    errors: list[str] = []
    if not 6 <= len(secs) <= 10:
        errors.append(f"outline needs 6-10 sections, got {len(secs)}")
    kinds = [s.get("kind") for s in secs if isinstance(s, dict)]
    for required in ("hook", "safety", "mistakes", "ending"):
        if required not in kinds:
            errors.append(f"outline is missing a '{required}' section")
    if kinds and kinds[0] != "hook":
        errors.append("first section must be the hook")
    if kinds and kinds[-1] != "ending":
        errors.append("last section must be the ending")
    for i, s in enumerate(secs):
        if not isinstance(s, dict):
            errors.append(f"sections[{i}] must be an object")
            continue
        if s.get("kind") not in SECTION_KINDS:
            errors.append(f"sections[{i}].kind must be one of {list(SECTION_KINDS)}")
        _len_check(errors, f"sections[{i}].title", s.get("title"), 40)
        if not _s(s.get("goal")):
            errors.append(f"sections[{i}].goal is missing")
        unknown = [c for c in s.get("claim_ids", []) if c not in known_claims]
        if unknown:
            errors.append(f"sections[{i}].claim_ids cites unknown claims {unknown}")
    return errors


def validate_metadata(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["metadata must be an object"]
    titles = data.get("titles")
    if not isinstance(titles, list) or len(titles) != 3:
        errors.append("titles must contain exactly 3 candidates")
    else:
        for i, t in enumerate(titles):
            _len_check(errors, f"titles[{i}]", t, 70)
    thumbs = data.get("thumbnail_headlines")
    if not isinstance(thumbs, list) or len(thumbs) != 3:
        errors.append("thumbnail_headlines must contain exactly 3 candidates")
    else:
        for i, t in enumerate(thumbs):
            if not isinstance(t, dict):
                errors.append(f"thumbnail_headlines[{i}] must be an object with line_1, line_2, tagline")
                continue
            _len_check(errors, f"thumbnail_headlines[{i}].line_1", t.get("line_1"), 16)
            _len_check(errors, f"thumbnail_headlines[{i}].line_2", t.get("line_2"), 16)
            _len_check(errors, f"thumbnail_headlines[{i}].tagline", t.get("tagline"), 32)
    desc = _s(data.get("description"))
    if not 200 <= len(desc) <= 3000:
        errors.append(f"description must be 200-3000 characters, got {len(desc)}")
    if "http" in desc:
        errors.append("description must not contain URLs; real source URLs are appended automatically")
    cats = data.get("affiliate_categories", [])
    if not isinstance(cats, list) or len(cats) > 6:
        errors.append("affiliate_categories must be a list of at most 6 product categories")
    elif any("http" in str(c) or "amazon" in str(c).lower() for c in cats):
        errors.append("affiliate_categories must be generic categories without links or store names")
    return errors
