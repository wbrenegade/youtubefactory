"""Deterministic visual plan (sections 3-6, 11, 12, 19): one entry per storyboard scene. No model, no network, $0.

The plan never introduces a factual claim: it only re-uses words already in the approved scene narration, the profile's visual
vocabulary and fixed composition templates. Visuals that could themselves make a claim are marked evidence_sensitive, and failure
words that the narration negates (or that a human editorial rule forbids) are put in must_not_show and kept out of every query.

Countdown entries (format kind "entry") are planned as clip_entry: the subject is the named person or thing in the narration, and
the queries ask for footage of that moment rather than a generic close-up.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .models import now, visuals_dir, write_json

PURPOSES = ("symptom_example", "physical_component", "mechanical_explanation", "diagnostic_action", "comparison", "misconception", "process",
            "environment", "historical_context", "scientific_concept", "technology_concept", "location", "data/statistic", "summary", "warning",
            "transition", "clip_entry")
KIND_PURPOSE = {  # generic defaults; profiles override with visual_media.kind_purpose
    "hook": "environment", "context": "environment", "symptoms": "symptom_example", "answer": "summary", "explanation": "process",
    "mechanism": "mechanical_explanation", "cause": "process", "distinguish": "comparison", "evidence": "data/statistic",
    "misconception": "misconception", "mistakes": "misconception", "caveat": "comparison", "diagnosis": "diagnostic_action",
    "professional": "diagnostic_action", "steps": "process", "safety": "warning", "ending": "summary",
    # 2026-11-28 format kinds (core/formats.py): a countdown entry shows the item; news, story and commentary beats prefer moving pictures
    "entry": "clip_entry", "confirmed": "environment", "reported": "environment", "setup": "environment", "scene": "environment",
    "twist": "environment", "climax": "environment", "highlight": "environment",
}
PREFERRED = {
    "symptom_example": ["video", "image", "ai_image", "motion_graphic", "text_fallback"],
    "physical_component": ["image", "video", "diagram", "ai_image", "motion_graphic", "text_fallback"],
    "mechanical_explanation": ["diagram", "video", "image", "ai_image", "motion_graphic", "text_fallback"],
    "diagnostic_action": ["video", "image", "ai_image", "diagram", "motion_graphic", "text_fallback"],
    "comparison": ["diagram", "image", "motion_graphic", "ai_image", "text_fallback"],
    "misconception": ["image", "diagram", "ai_image", "motion_graphic", "text_fallback"],
    "process": ["video", "diagram", "image", "ai_image", "motion_graphic", "text_fallback"],
    "environment": ["video", "image", "ai_image", "motion_graphic", "text_fallback"],
    "location": ["video", "image", "ai_image", "motion_graphic", "text_fallback"],
    "historical_context": ["image", "diagram", "ai_image", "motion_graphic", "text_fallback"],
    "scientific_concept": ["diagram", "ai_image", "image", "video", "motion_graphic", "text_fallback"],
    "technology_concept": ["diagram", "image", "ai_image", "video", "motion_graphic", "text_fallback"],
    "data/statistic": ["diagram", "motion_graphic", "text_fallback"],
    "summary": ["motion_graphic", "image", "video", "text_fallback"],
    "warning": ["image", "motion_graphic", "ai_image", "text_fallback"],
    "transition": ["video", "image", "motion_graphic", "text_fallback"],
    # a countdown entry: real footage of the moment first, a still second, never a diagram
    "clip_entry": ["video", "image", "ai_image", "motion_graphic", "text_fallback"],
}
EVIDENCE_SENSITIVE = {"physical_component", "mechanical_explanation", "diagnostic_action", "comparison", "misconception", "scientific_concept",
                      "historical_context", "warning", "data/statistic"}
TEXT_FIRST = {"summary", "transition"}
FAILURE_WORDS = ("warped", "warping", "cracked", "damaged", "broken", "failed", "failing", "burnt", "burned", "worn out", "corroded", "rusty",
                 "rusted", "leaking", "blown", "fried", "dead", "shattered", "exploded", "seized", "injured", "infected")
NEGATION_CONTEXT = re.compile(r"\b(not|n['’]t|never|no|misdiagnos\w*|misconception|mistaken\w*|automatically means|does not mean|doesn['’]t mean|myth)\b", re.I)
STAT_RE = re.compile(r"\d[\d.,]*\s*(%|percent)|\bpercent\b|\bstatistic|\bsurvey\b", re.I)
DIAG_RE = re.compile(r"\b(measur\w*|inspect\w*|check\w*|test\w*|diagnos\w*|evaluat\w*|dial indicator|micrometer)\b", re.I)
COMPARE_RE = re.compile(r"\b(compared|versus|vs\.?|whereas|rather than|different from|differs?|distinguish\w*|separate\w*)\b", re.I)
WARN_RE = re.compile(r"\b(danger\w*|warning|caution|hazard\w*|never drive|unsafe)\b", re.I)
STOP = set("""a an the and or but if then so of to in on at by for with from into onto as is are was were be been being it its this that these those
there their they them you your we our can may might will would should could does do did not no than also just only even very more most less
when while where which what why how because about after before over under through each every any all some such same other another one two
three can't don't doesn't isn't""".split())

DEFAULT_STYLE = "realistic documentary photography, natural light"

NAME_STOP = {"The", "This", "That", "He", "She", "They", "It", "And", "But", "Then", "One", "Two", "Top", "Why", "How", "When", "What"}


def profile_visuals(profile: dict[str, Any] | None) -> dict[str, Any]:
    return dict((profile or {}).get("visual_media") or {})


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _vocab_hits(text: str, vocab: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = []
    low = text.lower()
    for v in vocab:
        pos = min((m.start() for t in [v["term"], *v.get("aliases", [])] for m in re.finditer(r"(?<![a-z])" + re.escape(t.lower()) + r"s?(?![a-z])", low)),
                  default=None)
        if pos is not None:
            hits.append((pos, v))
    seen, out = set(), []
    rank = {"part": 0, "tool": 0, "person": 0, "activity": 1, "place": 2, "concept": 2, "system": 3}
    for _, v in sorted(hits, key=lambda x: (rank.get(x[1].get("kind", "part"), 1), x[0])):  # specific parts/tools/people before systems
        if v["term"] not in seen:
            seen.add(v["term"])
            out.append(v)
    return out


def _proper_names(text: str) -> list[str]:
    """Capitalised name runs that are not sentence openers ('Jimmy Fallon', 'Oprah'). Sentence openers are skipped because a
    sentence-initial capital is not evidence of a name."""
    out: list[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", text or ""):
        body = " ".join(sent.split()[1:])
        for run in re.findall(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\b", body):
            if run.split()[0] not in NAME_STOP and len(run) > 2:
                out.append(run)
    return list(dict.fromkeys(out))[:2]


def _fallback_subjects(text: str, limit: int = 2) -> list[str]:
    words = [w for w in re.findall(r"[a-z][a-z-]+", text.lower()) if w not in STOP and len(w) > 2]
    counts: dict[str, int] = {}
    for a, b in zip(words, words[1:]):
        counts[f"{a} {b}"] = counts.get(f"{a} {b}", 0) + 1
    best = sorted(counts.items(), key=lambda kv: (-kv[1], words.index(kv[0].split()[0])))
    return [k for k, _ in best[:limit]]


def classify_purpose(scene: dict[str, Any], kind: str, kind_map: dict[str, str], position: int, section_len: int) -> tuple[str, str]:
    text = scene.get("narration", "")
    if kind == "entry":  # a countdown entry is always the moment itself, even when it quotes a number
        return "clip_entry", "countdown entry"
    if STAT_RE.search(text):
        return "data/statistic", "statistic wording in narration"
    if WARN_RE.search(text):
        return "warning", "warning wording in narration"
    base = kind_map.get(kind) or KIND_PURPOSE.get(kind, "process")
    if base not in ("misconception", "summary") and DIAG_RE.search(text) and kind in ("diagnosis", "professional", "steps", "evidence"):
        return "diagnostic_action", f"section kind '{kind}' + inspection/measurement wording"
    if base not in ("misconception", "summary", "comparison") and COMPARE_RE.search(text):
        return "comparison", "comparison wording in narration"
    if kind == "ending" and position == 0 and text.strip().endswith("?"):
        return "transition", "closing question"
    return base, f"section kind '{kind}'"


def _avoid_terms(text: str, guidance: list[str], purpose: str) -> list[str]:
    avoid = set()
    for g in guidance:
        for w in FAILURE_WORDS:
            if re.search(r"\b" + re.escape(w) + r"\b", g, re.I):
                avoid.add(w)
    for sent in re.split(r"(?<=[.!?])\s+", text):
        for w in FAILURE_WORDS:
            if re.search(r"\b" + re.escape(w) + r"\b", sent, re.I) and (purpose == "misconception" or NEGATION_CONTEXT.search(sent)):
                avoid.add(w)
    if "warped" in avoid:
        avoid.add("warping")
    return sorted(avoid)


def _queries(subjects: list[dict[str, Any]], fallback: list[str], purpose: str, ctx_word: str, avoid: list[str], text: str) -> list[str]:
    names = [s.get("query") or s["term"] for s in subjects[:2]] or fallback[:2]
    with_ctx = lambda s: s if (not ctx_word or ctx_word in s.split()) else f"{ctx_word} {s}"  # noqa: E731
    q: list[str] = []
    for i, s in enumerate(names):
        if purpose == "clip_entry":
            name = subjects[i]["term"] if i < len(subjects) else s
            q += [f"{name} interview", f"{name} interview funny moment"]
        elif purpose in ("physical_component", "misconception", "mechanical_explanation"):
            q += [f"{with_ctx(s)} close up", f"{s} detail"]
        elif purpose == "diagnostic_action" and i < len(subjects) and subjects[i].get("kind") in ("place", "system", "concept", "activity"):
            q += [with_ctx(s)]
        elif purpose == "diagnostic_action":
            tool = next((t["term"] for t in subjects if t.get("kind") == "tool"), "")
            q += [f"mechanic inspecting {s}" if ctx_word == "car" else f"inspecting {s}", f"{s} {tool}".strip() if tool and tool != s else f"{with_ctx(s)} inspection"]
        elif purpose in ("symptom_example", "environment", "location", "transition"):
            q += [with_ctx(s), f"{s} everyday"]
        elif purpose == "comparison":
            q += [with_ctx(s), f"{s} side by side"]
        else:
            q += [with_ctx(s), f"{s} close up"]
    if names:  # always at least 2 queries from the same subject (2-5 per scene)
        q += [f"{with_ctx(names[0])} close up", f"{names[0]} detail"]
    out = []
    for x in q:
        x = " ".join(x.split()[:7])
        if x and x not in out and not any(re.search(r"\b" + re.escape(a) + r"\b", x, re.I) for a in avoid):
            out.append(x)
    return out[:5]


def _action(text: str, pv: dict[str, Any], purpose: str) -> dict[str, Any]:
    """Scene-action cues from the profile: what this narration is DOING (pedal feel, runout measurement, hub surface...), so the visual
    matches the action and not just any brake part. The first matching cue gives the visual goal and its precise search query."""
    hits = []
    for order, c in enumerate(pv.get("action_cues", [])):
        m = re.search(c["narration"], text, re.I)
        if m:
            hits.append((m.start(), order, c))
    cues = [c for _, _, c in sorted(hits, key=lambda x: (x[0], x[1]))]  # primary = the action the narration mentions first
    if purpose == "misconception":  # neutral inspection imagery beats a visibly damaged part
        cues = [c for c in pv.get("action_cues", []) if c["id"] == "inspection"] + [c for c in cues if c["id"] != "inspection"]
    prefer = list(dict.fromkeys(p for c in cues for p in c.get("prefer", [])))
    goal = cues[0] if cues else None
    return {"action_cues": [c["id"] for c in cues], "action_prefer": prefer, "action_primary_prefer": list(goal.get("prefer", [])) if goal else [],
            "visual_goal": goal["goal"] if goal else "", "visual_goal_query": goal["query"] if goal else ""}


def _ai_prompt(subject: str, purpose: str, style: str, avoid: list[str], sensitive: bool) -> str:
    comp = {
        "physical_component": "close-up of the component, sharp focus on it, neutral clean background",
        "mechanical_explanation": "clear three-quarter view that shows how the parts sit together",
        "diagnostic_action": "a technician's hands working on it, tool and part clearly visible, no face",
        "symptom_example": "everyday scene from a normal person's perspective",
        "environment": "wide establishing shot",
        "comparison": "two clearly separated views side by side",
        "misconception": "neutral, undamaged view of the part",
        "warning": "calm, neutral view; no injury or drama",
        "clip_entry": "the moment itself, mid-action, from a television-interview viewpoint",
    }.get(purpose, "clear, uncluttered view of the subject")
    dont = ["text", "letters or numbers", "logos or brand names", "watermarks"] + [f"anything {a}" for a in avoid]
    facts = ("Do not depict damage, failure, wear or a specific faulty part; show generic, non-branded, undamaged parts. " if sensitive else "")
    return (f"{style.capitalize()}: {subject}, {comp}. Camera: eye-level, natural perspective, realistic proportions. 16:9 landscape composition "
            f"with open space at the top for a small title. {facts}Do not show: {', '.join(dont)}.")


def build_plan(root: Path, project: Any) -> dict[str, Any]:
    from ..core.profiles import load_profile
    from ..phase5.conflicts import script_guidance

    topic = project.read("topic.json") or {}
    profile = load_profile(root, topic["domain"]) if topic.get("domain") else None
    pv = profile_visuals(profile)
    vocab = list(pv.get("vocabulary", []))
    kind_map = dict(pv.get("kind_purpose", {}))
    ctx_word = pv.get("context_word", "")
    style = pv.get("style", DEFAULT_STYLE)
    guidance = script_guidance(project.dir)
    board = project.read("storyboard.json") or {}
    script = project.read("script.json") or {}
    kinds = {}
    for sec in script.get("sections", []):
        kinds[sec.get("title", "")] = sec.get("kind", "")
    approval_ok = True
    try:
        project.check_render_allowed()
    except Exception:  # noqa: BLE001
        approval_ok = False
    scenes_out = []
    by_section: dict[str, list[dict[str, Any]]] = {}
    for sc in board.get("scenes", []):
        title = (sc.get("chapter") or {}).get("title", "")
        by_section.setdefault(title, []).append(sc)
    for n, sc in enumerate(board.get("scenes", []), start=1):
        chapter = sc.get("chapter") or {}
        kind = chapter.get("kind") or kinds.get(chapter.get("title", ""), "")
        sec_scenes = by_section.get(chapter.get("title", ""), [sc])
        position = next((i for i, x in enumerate(sec_scenes) if x.get("id") == sc.get("id")), 0)
        text = sc.get("narration", "")
        purpose, why = classify_purpose(sc, kind, kind_map, position, len(sec_scenes))
        subjects = _vocab_hits(text, vocab)
        subject_source = "scene narration"
        if not subjects and not vocab:  # generic profiles: a named person or thing beats a narration word pair
            names = _proper_names(text) or _proper_names(chapter.get("title", "")) or _proper_names(topic.get("idea") or topic.get("question", ""))
            if names:
                subjects = [{"term": nm, "kind": "person", "aliases": [nm, f"{nm} interview"]} for nm in names]
                subject_source = "named person in narration"
        if not subjects and vocab:  # no vocabulary term in this scene: section title, then the topic (never invented subjects)
            subjects = _vocab_hits(chapter.get("title", ""), vocab)
            subject_source = "section title"
            if not subjects:
                subjects = _vocab_hits(topic.get("idea") or topic.get("question", ""), vocab)
                subject_source = "topic"
        fallback = [] if subjects else _fallback_subjects(text)
        if fallback:
            subject_source = "narration word pairs (no profile vocabulary match)"
        avoid = _avoid_terms(text, guidance, purpose)
        sensitive = purpose in EVIDENCE_SENSITIVE or any(re.search(r"\b" + re.escape(w) + r"\b", text, re.I) for w in FAILURE_WORDS)
        names = [s["term"] for s in subjects] or fallback
        main = names[0] if names else (topic.get("idea") or topic.get("question", "the topic"))
        existing = (sc.get("visual") or {}).get("type") or sc.get("visual_type", "")
        scenes_out.append({
            "scene_id": sc.get("id") or f"scene_{n:03d}",
            "section_id": f"s{chapter.get('index', 0) + 1}" if chapter else "",
            "section_title": chapter.get("title", ""),
            "section_kind": kind,
            "narration": text,
            "duration": float(sc.get("estimated_seconds") or 0.0),
            "duration_source": "storyboard estimate (narration not yet synthesized)",
            "purpose": purpose,
            "purpose_reason": why,
            "preferred_media": list(PREFERRED.get(purpose, PREFERRED["process"])),
            "subjects": names[:4],
            "subject_source": subject_source,
            "subject_kinds": {s["term"]: s.get("kind", "subject") for s in subjects},
            "subject_aliases": {s["term"]: [s["term"], *s.get("aliases", []), *([s["query"]] if s.get("query") else [])] for s in subjects} or {f: [f] for f in fallback},
            "visual_concepts": [f"{x} ({purpose.replace('_', ' ')})" for x in names[:2]],
            "search_queries": _queries(subjects, fallback, purpose, ctx_word, avoid, text),
            "ai_prompt": _ai_prompt(main, purpose, style, avoid, sensitive),
            "must_show": names[:1] if purpose in ("physical_component", "diagnostic_action", "mechanical_explanation") and names else [],
            "must_not_show": avoid + (["visible damage or failure not stated in the narration"] if sensitive else []),
            "allow_text_only": purpose in TEXT_FIRST,
            "exclude_terms": list(pv.get("exclude_terms", [])),
            "context_anchors": list(pv.get("context_anchors", [])),
            "subject_confusers": {k: v for k, v in (pv.get("subject_confusers") or {}).items() if k in names},
            **_action(text, pv, purpose),
            "claim_ids": list(sc.get("claim_ids", [])),
            "evidence_sensitive": sensitive,
            "existing_visual": {"type": existing, "media_class": existing_media_class(existing)},
        })
    plan = {
        "generated_at": now(), "slug": project.slug, "engine": "visual-planner (Phase 10, deterministic, no model)",
        "profile": (profile or {}).get("id"), "topic": topic.get("idea") or topic.get("question"),
        "storyboard_sha256": _sha(project.path("storyboard.json")), "script_sha256": _sha(project.path("script.json")),
        "script_approved": approval_ok, "editorial_rules": guidance,
        "note": "Downstream of approval and render-only: the approved script/storyboard is not modified. Plans whose storyboard hash no longer matches are ignored at render.",
        "scenes": scenes_out,
    }
    return plan


TEXT_TYPES = {"callout", "bullet_list", "checklist", "headline", "quote", "title", "text", "key_points", "definition", "statement", "summary"}
GRAPHIC_TYPES = {"flow", "comparison", "process", "timeline", "steps", "stat", "number", "split", "chart", "bar_chart", "cycle"}


def existing_media_class(visual_type: str) -> str:
    t = (visual_type or "").lower()
    if t in TEXT_TYPES or not t:
        return "text_fallback"
    if t in GRAPHIC_TYPES:
        return "motion_graphic"
    return "diagram"  # legacy illustrated diagrams (scenes_v2 / scenes_p34 drawings)


def write_plan(root: Path, project: Any) -> dict[str, Any]:
    plan = build_plan(root, project)
    write_json(visuals_dir(project) / "visual_plan.json", plan)
    return plan


def plan_summary(plan: dict[str, Any]) -> str:
    lines = [f"VISUAL PLAN: {plan['slug']}  ({len(plan['scenes'])} scenes; script approved: {plan['script_approved']})"]
    counts: dict[str, int] = {}
    for s in plan["scenes"]:
        counts[s["purpose"]] = counts.get(s["purpose"], 0) + 1
    lines.append("purposes: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))
    if plan["editorial_rules"]:
        lines.append(f"editorial rules applied: {len(plan['editorial_rules'])}")
    for s in plan["scenes"]:
        flags = ("E" if s["evidence_sensitive"] else "-") + ("T" if s["allow_text_only"] else "-")
        lines.append(f"  {s['scene_id']} [{s['purpose']:<22}] {flags} {s['duration']:5.1f}s  subjects={', '.join(s['subjects'][:3]) or '-'}")
        lines.append(f"      queries: {' | '.join(s['search_queries']) or '-'}")
        if s["must_not_show"]:
            lines.append(f"      must not show: {', '.join(s['must_not_show'])}")
    lines.append("flags: E = evidence-sensitive visual, T = text-first allowed")
    return "\n".join(lines)


def load_plan(project: Any) -> dict[str, Any] | None:
    p = visuals_dir(project) / "visual_plan.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None