"""Phase 3.4 visual plans: render-only scene compositions layered over an approved storyboard.

A plan may only choose a scene class (`type`), a screen `layout` and render parameters (`p34`).
It never changes narration, captions, headline, subhead or the approved visual payload, and every
word it adds to a stage must be a verbatim phrase (case-insensitive) of that scene's approved
text. Cue phrases must occur in the scene's narration. Violations raise before anything renders.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

from ..renderer_v2 import LAYOUTS
from ..scenes_generic import ICONS, TONES
from ..scenes_p34 import P34_TYPES

COMPOSITIONS = {
    "A": "full-screen diagram", "B": "close-up component", "C": "step flow", "D": "split comparison",
    "E": "meter connection schematic", "F": "vehicle electrical map", "G": "full-screen warning",
    "H": "minimal text", "CARD": "left title / right card (unchanged)",
}
P34_KEYS = {"mode", "icon", "icons", "art", "tone", "tones", "cues", "item_cues", "inspect_cues", "labels", "titles", "items", "inspect", "show_detail", "lead"}
TEXT_KEYS = ("labels", "titles", "items", "inspect")  # words drawn on the stage
CUE_KEYS = ("cues", "item_cues", "inspect_cues")  # narration phrases used only for timing
ART = {"", "battery_low", "battery_good_fail", "gauge_low", "gauge_high", "key_off", "engine_running", *ICONS}
MODES = {"charge_cycle", "voltage_scale", "cutaway", "charging", "grounds", "drain"}
THUMB_KEYS = {"line_1", "line_2", "tagline", "footer", "headline_max_px", "tagline_max_px"}
LOCKED = ("narration", "captions", "headline", "subhead", "kicker", "key_points", "chapter")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).replace("’", "'").replace("‘", "'")).strip().lower()


def _strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def scene_corpus(scene: dict[str, Any]) -> list[str]:
    """Approved viewer-facing text of one scene (each string kept separate so phrases never span two)."""
    out = [scene.get("narration", ""), scene.get("headline", ""), scene.get("subhead", "")]
    out += list(scene.get("captions", []))
    out += [str(p.get("text", "")) for p in scene.get("key_points", [])]
    visual = {k: v for k, v in (scene.get("visual") or {}).items() if k not in ("type", "tone", "icon", "p34")}
    out += list(_strings(visual))
    return [_norm(s) for s in out if str(s).strip()]


def fingerprint(scene: dict[str, Any]) -> str:
    """Hash of everything a plan must not change (approved text + approved visual payload)."""
    locked = {k: scene.get(k) for k in LOCKED}
    locked["visual"] = {k: v for k, v in (scene.get("visual") or {}).items() if k != "p34"}
    return hashlib.sha256(json.dumps(locked, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def validate_plan(plan: dict[str, Any], content: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    scenes = {s["id"]: s for s in content["scenes"]}
    for key in plan.get("thumbnail", {}):
        if key not in THUMB_KEYS:
            errors.append(f"thumbnail: unknown key '{key}'")
    for sid, entry in (plan.get("scenes") or {}).items():
        scene = scenes.get(sid)
        if scene is None:
            errors.append(f"{sid}: not a scene of this storyboard")
            continue
        comp = entry.get("composition")
        if comp not in COMPOSITIONS:
            errors.append(f"{sid}: composition '{comp}' is not one of {sorted(COMPOSITIONS)}")
        vtype = entry.get("type")
        if comp == "CARD":
            if vtype or entry.get("layout") or entry.get("p34"):
                errors.append(f"{sid}: CARD scenes keep their approved visual; remove type/layout/p34")
            continue
        if vtype not in P34_TYPES:
            errors.append(f"{sid}: type '{vtype}' is not a Phase 3.4 scene type")
        if entry.get("layout") and entry["layout"] not in LAYOUTS:
            errors.append(f"{sid}: unknown layout '{entry['layout']}'")
        p = entry.get("p34") or {}
        for key in p:
            if key not in P34_KEYS:
                errors.append(f"{sid}: p34 key '{key}' is not allowed")
        corpus = scene_corpus(scene)
        narration = _norm(scene.get("narration", ""))
        for key in TEXT_KEYS:
            for text in _strings(p.get(key)):
                if text.strip() and not any(_norm(text) in s for s in corpus):
                    errors.append(f"{sid}: on-screen text '{text}' ({key}) is not a verbatim phrase of this scene's approved text")
        for key in CUE_KEYS:
            for cue in _strings(p.get(key)):
                if cue.strip() and _norm(cue) not in narration:
                    errors.append(f"{sid}: cue '{cue}' does not occur in this scene's narration")
        for icon in [p.get("icon")] + list(p.get("icons") or []):
            if icon and icon not in ICONS:
                errors.append(f"{sid}: unknown icon '{icon}'")
        for art in p.get("art") or []:
            if art not in ART:
                errors.append(f"{sid}: unknown art '{art}'")
        for tone in [p.get("tone")] + list(p.get("tones") or []):
            if tone and tone not in TONES:
                errors.append(f"{sid}: unknown tone '{tone}'")
        if p.get("mode") and p["mode"] not in MODES:
            errors.append(f"{sid}: unknown mode '{p['mode']}'")
    return errors


def apply_plan(content: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """Apply a validated plan to render content in place. Returns a summary for the report."""
    errors = validate_plan(plan, content)
    if errors:
        raise ValueError("Visual plan rejected:\n  " + "\n  ".join(errors))
    before = {s["id"]: fingerprint(s) for s in content["scenes"]}
    entries = plan.get("scenes") or {}
    changed, comps = [], []
    for scene in content["scenes"]:
        entry = entries.get(scene["id"]) or {"composition": "CARD"}
        comps.append(entry["composition"])
        scene["composition"] = entry["composition"]
        if entry["composition"] == "CARD":
            continue
        scene["visual_type"] = entry["type"]
        scene["visual"] = {**copy.deepcopy(scene["visual"]), "p34": copy.deepcopy(entry.get("p34") or {})}
        if entry.get("layout"):
            scene["layout"] = entry["layout"]
        changed.append(scene["id"])
    after = {s["id"]: fingerprint(s) for s in content["scenes"]}
    drift = [sid for sid in before if before[sid] != after[sid]]
    if drift:
        raise ValueError(f"Visual plan changed approved scene content: {drift}")
    if plan.get("thumbnail"):
        content["thumbnail"] = {**content.get("thumbnail", {}), **plan["thumbnail"]}
    runs, run = [], 1
    for a, b in zip(comps, comps[1:]):
        run = run + 1 if a == b else 1
        runs.append(run)
    return {
        "scenes_changed": len(changed),
        "changed_ids": changed,
        "distribution": dict(sorted(Counter(comps).items())),
        "sequence": comps,
        "max_consecutive_same_composition": max([1] + runs),
        "approved_text_fingerprints_unchanged": True,
    }


def load_plan(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
