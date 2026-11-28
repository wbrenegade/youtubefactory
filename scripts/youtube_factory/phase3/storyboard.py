"""Script -> storyboard (renderer scene schema) -> Phase 2 content JSON."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from ..scenes_v2 import supported_visual_types
from .schemas import LIMITS

MAX_SCENE_WORDS = 55
KIND_LABEL = {"hook": "THE QUESTION", "symptoms": "SYMPTOMS", "cause": "CAUSE", "diagnosis": "DIAGNOSIS", "safety": "SAFETY FIRST", "mistakes": "AVOID THIS", "ending": "THE ANSWER"}
# 2026-11-28 format kinds (core/formats.py): countdown entries, confirmed vs reported news, story chapters
FORMAT_KIND_LABEL = {"entry": "COUNTDOWN", "confirmed": "CONFIRMED", "reported": "UNCONFIRMED", "setup": "CHAPTER", "scene": "CHAPTER",
                     "twist": "CHAPTER", "climax": "CHAPTER", "highlight": "HIGHLIGHT"}
RANK_RE = re.compile(r"^\s*#?\s*(\d{1,2})\b")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def describe_visual(visual: dict[str, Any]) -> str:
    """Human-readable instruction for review (the renderer reads the structured payload)."""
    vtype = visual.get("type", "?")
    if vtype == "bullet_list":
        return "Reveal list, one row per narration cue: " + "; ".join(f"[{i.get('icon', 'dot')}] {i.get('text', '')}" for i in visual.get("items", []))
    if vtype == "comparison":
        left, right = visual.get("left", {}), visual.get("right", {})
        return f"Two-column comparison: '{left.get('title', '')}' vs '{right.get('title', '')}', items reveal in order."
    if vtype == "checklist":
        return "Numbered test sequence that checks off as narrated: " + " -> ".join(s.get("title", "") for s in visual.get("steps", []))
    if vtype == "flow":
        return "Cause-and-effect flow, arrows draw between nodes: " + " -> ".join(n.get("text", "") for n in visual.get("nodes", []))
    if vtype in ("callout", "safety_warning"):
        return f"{'Safety warning card' if vtype == 'safety_warning' else 'Large callout'}: \"{visual.get('statement', '')}\" with icon {visual.get('icon', 'default')}."
    if vtype == "timeline":
        return "Timeline: " + " -> ".join(f"{e.get('label', '')}: {e.get('text', '')}" for e in visual.get("events", []))
    if vtype in ("process_flow", "cause_effect", "sequence"):
        return f"{vtype.replace('_', ' ').title()} (flow layout): " + " -> ".join(n.get("text", "") for n in visual.get("nodes", []))
    if vtype == "before_after":
        return f"Before/after (comparison layout): {visual.get('left', {}).get('title', '')} | {visual.get('right', {}).get('title', '')}"
    if vtype == "quote_card":
        return f"Quote card: \"{visual.get('quote', '')}\" - {visual.get('attribution', '')}"
    if vtype == "statistic_card":
        return f"Statistic card: {visual.get('value', '')} - {visual.get('label', '')}"
    if vtype == "simple_chart":
        return "Bar chart: " + ", ".join(f"{b.get('label', '')}={b.get('value', '')}" for b in visual.get("bars", []))
    if vtype in ("icon_grid", "hierarchy", "labeled_diagram", "map_callout", "concept_illustration", "fullscreen_headline"):
        return f"{vtype.replace('_', ' ').title()}: " + json.dumps({k: v for k, v in visual.items() if k != "type"})[:200]
    if vtype == "image_placeholder":
        return f"PLACEHOLDER (needs licensed footage/imagery before render): {visual.get('description', '')}"
    return f"Animated diagram '{vtype}' (Phase 2 scene)."


def build_storyboard(script: dict[str, Any], wpm: float) -> dict[str, Any]:
    supported = set(supported_visual_types())
    scenes: list[dict[str, Any]] = []
    unsupported: list[dict[str, str]] = []
    warnings: list[str] = []
    sections = script.get("sections", [])
    chapter_count = len(sections)
    for ci, section in enumerate(sections):
        chapter_scenes: list[dict[str, Any]] = []
        for raw in section.get("scenes", []):
            scene = copy.deepcopy(raw)
            visual = dict(scene.get("visual") or {})
            vtype = visual.get("type")
            if vtype not in supported:
                unsupported.append({"scene_headline": scene.get("headline", ""), "requested": json.dumps(visual)[:200], "fallback": "callout"})
                visual = {"type": "callout", "statement": scene.get("headline", "")[: LIMITS["statement"]], "detail": scene.get("subhead", "")[: LIMITS["detail"]], "icon": "magnifier", "tone": "info"}
            if scene.get("footage_suggestion"):
                unsupported.append({"scene_headline": scene.get("headline", ""), "requested": f"footage: {scene['footage_suggestion']}"[:200], "fallback": visual["type"] + " (original diagram)"})
            scene["visual"] = visual
            sentences = _sentences(scene.get("narration", ""))
            if len(scene.get("narration", "").split()) > MAX_SCENE_WORDS and len(sentences) > 1:
                half = (len(sentences) + 1) // 2
                first = dict(scene, narration=" ".join(sentences[:half]), captions=scene.get("captions", [])[:1] or [scene.get("headline", "")])
                follow_caption = (scene.get("captions", [])[1:] or scene.get("captions", [])[:1] or [scene.get("subhead", "")])
                tone = visual.get("tone") if visual.get("tone") in ("bad", "warn", "good", "info", "neutral") else "info"
                statement = (scene.get("subhead") or scene.get("headline", ""))[: LIMITS["statement"]]
                second = dict(scene, narration=" ".join(sentences[half:]), captions=follow_caption, key_points=[], auto_split=True,
                              visual={"type": "callout", "statement": statement, "icon": "magnifier", "tone": tone})
                chapter_scenes += [first, second]
            else:
                chapter_scenes.append(scene)
        words = [max(1, len(s.get("narration", "").split())) for s in chapter_scenes]
        total = sum(words)
        cursor = 0
        for scene, w in zip(chapter_scenes, words):
            scene["chapter"] = {"index": ci, "count": chapter_count, "title": section.get("title", ""), "kind": section.get("kind", ""), "start": round(cursor / total, 4), "end": round((cursor + w) / total, 4)}
            cursor += w
            label = KIND_LABEL.get(section.get("kind", ""), "") or FORMAT_KIND_LABEL.get(section.get("kind", ""), "")
            scene["kicker"] = f"{label} · {ci + 1}/{chapter_count}" if label else f"PART {ci + 1}"
            if section.get("kind") == "entry" and RANK_RE.match(str(section.get("title", ""))):
                scene["rank"] = int(RANK_RE.match(str(section["title"])).group(1))   # the renderer draws a big "#7" badge
                scene["kicker"] = f"NUMBER {scene['rank']}"
            elif section.get("kind") in ("confirmed", "reported"):
                scene["tag"] = section["kind"]   # the renderer colours the chip: confirmed green, reported amber
            scenes.append(scene)

    for i, scene in enumerate(scenes, start=1):
        scene["id"] = f"scene_{i:03d}"
        scene["visual_type"] = scene["visual"]["type"]
        scene["visual_instructions"] = describe_visual(scene["visual"])
        scene["estimated_seconds"] = round(len(scene.get("narration", "").split()) / wpm * 60, 1)
        scene.setdefault("key_points", [])
        if not scene.get("captions"):
            scene["captions"] = [scene.get("headline", "")]
    run = 1
    for a, b in zip(scenes, scenes[1:]):
        run = run + 1 if a["visual_type"] == b["visual_type"] else 1
        if run == 3:
            warnings.append(f"{b['id']}: third consecutive '{b['visual_type']}' scene; consider varying the visual")
    long_scenes = [s["id"] for s in scenes if s["estimated_seconds"] > 20]
    if long_scenes:
        warnings.append(f"scenes longer than 20s (visual may feel static): {long_scenes}")
    est = sum(s["estimated_seconds"] for s in scenes)
    return {
        "topic": script.get("topic", ""),
        "scene_count": len(scenes),
        "estimated_seconds": round(est, 1),
        "average_scene_seconds": round(est / max(1, len(scenes)), 1),
        "chapters": [{"index": i, "title": s.get("title", ""), "kind": s.get("kind", "")} for i, s in enumerate(sections)],
        "unsupported_visuals": unsupported,
        "warnings": warnings,
        "renderer_supported_types": sorted(supported),
        "scenes": scenes,
    }


CALLOUT_VARIANTS = ("A", "B", "C", "D")
NEUTRAL_ICONS = ("magnifier", "bulb", "clock", "chip")  # carry no factual meaning; warning/check/cross keep their semantic role
HEADLINE_RE = re.compile(r"^(?P<base>.*?)\s*\u00b7\s*(?P<suffix>\d+/\d+)\s*$")


def full_section_headline(headline: str, chapter_title: str) -> str:
    """'Why night changes the · 1/3' + chapter 'Why night changes the network' -> 'Why night changes the network · 1/3'.
    Only a word-for-word prefix of the chapter title is restored; any other headline is left exactly as approved."""
    m = HEADLINE_RE.match(headline or "")
    if not m or not chapter_title:
        return headline
    base, title = m.group("base").strip(), chapter_title.strip()
    if base and base != title and title.lower().startswith(base.lower()) and title[len(base):len(base) + 1] == " ":
        return f"{title} \u00b7 {m.group('suffix')}"
    return headline


def apply_presentation(scenes: list[dict[str, Any]]) -> None:
    """Deterministic render-only presentation for generic scenes. No text is added or changed except restoring the
    complete section title in a headline; card text stays verbatim."""
    k = 0
    for sc in scenes:
        sc["headline"] = full_section_headline(sc.get("headline", ""), (sc.get("chapter") or {}).get("title", ""))
        vis = sc.get("visual") or {}
        if vis.get("type") != "callout":
            continue
        variant = CALLOUT_VARIANTS[k % len(CALLOUT_VARIANTS)]  # consecutive callouts never share a variant
        vis = dict(vis, variant=variant)
        if vis.get("icon") in NEUTRAL_ICONS:  # only neutral icons rotate; semantic ones (warning/check/cross) are kept
            vis["icon"] = NEUTRAL_ICONS[k % 2]  # magnifier / bulb alternate (variants B-D show no icon at all)
        sc["visual"] = vis
        k += 1


def to_render_content(storyboard: dict[str, Any], *, video_id: str, title: str, thumbnail: dict[str, str], series: str, root: Path,
                      audio_settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """audio_settings (Phase 8.1, from core.narration_config.render_audio_settings): profile voice/pauses/loudness.
    Without it (legacy/automotive) the narration block comes from content/video_001_v2.json exactly as before."""
    keep = ("id", "kicker", "headline", "subhead", "visual_type", "visual_instructions", "narration", "captions", "key_points", "visual", "chapter",
            "rank", "tag")
    if audio_settings is not None:
        scenes, last = [], None
        for s in storyboard["scenes"]:
            sc = {k: s[k] for k in keep if k in s}
            sc["safe_text"] = True  # Phase 8.4: render-only flag: text stays inside its box in every reveal state
            if (sc.get("visual") or {}).get("type") == "callout" and not str(sc["visual"].get("statement", "")).strip():
                from ..core.cards import repair_empty_callout

                sents = [x["text"] for x in s.get("sentences", [])] or [x for x in re.split(r"(?<=[.!?])\s+", s.get("narration", "").strip()) if x]
                sc["visual"] = repair_empty_callout(dict(sc["visual"]), sents)  # Phase 8.5: never render an empty card
            title_now = (s.get("chapter") or {}).get("title")
            if scenes and title_now != last:
                sc["section_start"] = True
            last = title_now
            scenes.append(sc)
        apply_presentation(scenes)  # Phase 8.6: full section titles, callout layout variants, icon variety (render-only)
        return {"id": video_id, "title": title, "description": f"Render of '{storyboard.get('topic', '')}'.", "series": series,
                "width": 1920, "height": 1080, "fps": 30, "style": {"name": series}, "tts": audio_settings["tts"], "audio": audio_settings["audio"],
                "layout_probe": "all_states",  # Phase 8.4: layout QC samples every reveal animation state, not only a 0.1 s grid
                "thumbnail": thumbnail, "scenes": scenes}
    base = json.loads((root / "content" / "video_001_v2.json").read_text(encoding="utf-8"))
    return {
        "id": video_id,
        "title": title,
        "description": f"Phase 3 render of '{storyboard.get('topic', '')}'.",
        "series": series,
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "style": base.get("style", {}),
        "tts": base["tts"],
        "thumbnail": thumbnail,
        "scenes": [{k: s[k] for k in keep if k in s} for s in storyboard["scenes"]],
    }
