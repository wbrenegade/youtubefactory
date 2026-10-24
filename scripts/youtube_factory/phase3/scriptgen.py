"""Evidence-grounded long-form script generation (outline -> sections -> checks)."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..scenes_generic import ICONS
from .evidence import EvidencePack
from .schemas import LIMITS, validate_outline, validate_scene

log = logging.getLogger("ytf.script")
DEFAULT_WPM = 155.0


def measured_wpm(root: Path) -> tuple[float, str]:
    """Effective narration speed (words / total audio incl. pauses) from the newest Kokoro render manifest."""
    best: tuple[float, str] | None = None
    for manifest in sorted((root / "logs").glob("*_manifest.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("narration_engine") != "kokoro" or not data.get("scenes") or "fixture" in str(data.get("video_id", "")):
            continue
        words = sum(len(s["text"].split()) for sc in data["scenes"] for s in sc.get("sentences", []))
        total = float(data.get("duration_seconds") or 0)
        if words and total:
            best = (words / total * 60.0, manifest.name)
            break
    return best if best else (DEFAULT_WPM, "default (no Kokoro manifest found)")


def word_targets(root: Path, minutes: tuple[float, float] = (7.0, 9.0)) -> dict[str, Any]:
    wpm, source = measured_wpm(root)
    lo, hi = int(minutes[0] * wpm), int(minutes[1] * wpm)
    return {"wpm": round(wpm, 1), "wpm_source": source, "min": lo, "max": hi, "target": int((lo + hi) / 2), "minutes": list(minutes)}


def is_battery_topic(question: str) -> bool:
    q = question.lower()
    return any(w in q for w in ("battery", "alternator", "charging", "drain", "won't start", "dead"))


SYSTEM = (
    "You are the head writer for 'Before You Replace It', a faceless YouTube channel about automotive troubleshooting. "
    "Your scripts are accurate, practical and engaging, spoken by a calm American narrator. "
    "STRICT RULES: (1) Every technical fact, number, spec, cause or test MUST come from the numbered evidence claims provided, "
    "and the scene must list those claim ids in claim_ids. (2) Never invent numbers, specs, brands, statistics or sources. "
    "If evidence does not cover something, describe it qualitatively or leave it out. (3) Never give unsafe repair instructions; "
    "recommend a professional for airbags, fuel systems, and hybrid/EV high voltage. (4) No filler, no repeated sentences, "
    "no clickbait, no fake urgency. (5) Write numbers as digits. Output JSON only."
)


def _claims_block(pack: EvidencePack, only: set[str] | None = None) -> str:
    usable = [c for c in pack.claims if c.status in ("verified", "needs_review") and (only is None or c.id in only)]
    lines = [f"{c.id}: {c.text}" + ("" if c.status == "verified" else " [UNVERIFIED - avoid unless essential]") for c in usable]
    return "\n".join(lines) if lines else "(no evidence claims available)"


def visual_menu(battery: bool) -> str:
    icons = ", ".join(ICONS)
    menu = f"""Visual types (pick the one that best EXPLAINS the narration; vary them, never the same type 3 times in a row):
- bullet_list: {{"type":"bullet_list","tone":"info","items":[{{"text":"<= {LIMITS['item']} chars","icon":"<icon>","cue":"exact short phrase from narration"}}]}} 2-4 items
- comparison: {{"type":"comparison","left":{{"title":"<=24 chars","tone":"bad","items":["<=36 chars"]}},"right":{{"title":"<=24 chars","tone":"good","items":["<=36 chars"]}}}}
- checklist: {{"type":"checklist","steps":[{{"title":"<= {LIMITS['step_title']} chars","detail":"<= {LIMITS['step_detail']} chars","cue":"phrase from narration"}}]}} 2-5 steps
- flow: {{"type":"flow","nodes":[{{"text":"<= {LIMITS['item']} chars","cue":"phrase from narration"}}]}} 2-4 nodes, cause -> effect order
- callout: {{"type":"callout","statement":"<= {LIMITS['statement']} chars","detail":"<= {LIMITS['detail']} chars","icon":"<icon>","tone":"info|warn|bad|good"}}
- safety_warning: {{"type":"safety_warning","statement":"<= {LIMITS['statement']} chars","detail":"<= {LIMITS['detail']} chars"}}
Icons: {icons}"""
    if battery:
        menu += """
Animated battery diagrams (only when the narration matches what they show):
- overnight_failure: parked car at night, battery percentage falling, three suspects listed
- weak_battery: battery cutaway, voltmeter needle sagging when the starter engages
- parasitic_draw: ammeter in series on the negative cable, modules falling asleep, one stays awake
- charging_system: crank pulley, belt, alternator with regulator, cable to battery being flagged"""
    menu += """
If real video footage or photos would help, add "footage_suggestion": "<what>" to the scene. The renderer cannot produce footage, so it will be flagged for a human."""
    return menu


def generate_outline(llm: Any, topic: str, pack: EvidencePack, targets: dict[str, Any]) -> dict[str, Any]:
    known = {c.id for c in pack.claims}
    prompt = f"""Plan a {targets['minutes'][0]:.0f}-{targets['minutes'][1]:.0f} minute video answering: "{topic}"
Total narration target: {targets['target']} words ({targets['min']}-{targets['max']}).

Evidence claims you may use (cite by id):
{_claims_block(pack)}

Return JSON: {{"sections": [{{"id": "s1", "kind": "hook|symptoms|cause|diagnosis|safety|mistakes|ending", "title": "<= 40 chars", "goal": "what this section must accomplish", "claim_ids": ["C1"], "target_words": 150}}]}}
Requirements: 7-9 sections. First = hook (a specific, relatable situation and the question; promise a clear answer, no hype).
Include symptoms, ONE cause section for EACH distinct cause the evidence supports (for example battery condition, parasitic drain, charging system and connections), a safety section, a common mistakes / unnecessary expenses section, and last = ending that directly answers the opening question.
Assign each claim id to the ONE section where it fits best (a claim may appear in at most one section). Skip claims that are product promotion.
target_words must add up to about {targets['target']}; no section above 220 words."""
    data = llm.generate_json(SYSTEM, prompt, purpose="outline", max_tokens=2500, validator=lambda d: validate_outline(d, known))
    for i, sec in enumerate(data["sections"], start=1):
        sec["id"] = f"s{i}"
    return data


CITE_RE = re.compile(r"\[\s*(C\d+(?:\s*,\s*C\d+)*)\s*\]")


def clean_narration(text: str) -> str:
    """Deterministic cleanup of model prose: leftover bracket tokens, spacing before punctuation."""
    text = re.sub(r"\[[^\]]{0,40}\]", "", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def write_section_prose(llm: Any, topic: str, pack: EvidencePack, outline: dict[str, Any], index: int, prior_summary: str, extra: str = "", used: set[str] | None = None) -> tuple[list[tuple[str, list[str]]], list[str]]:
    """Plain-prose narration with inline [C#] citations. Returns sentences with their claim ids, plus citation problems.

    The section only sees the claims the outline assigned to it (minus claims used by earlier sections), which keeps
    a small model from walking the whole evidence list in every section.
    """
    section = outline["sections"][index]
    words = min(220, int(section.get("target_words", 150)))
    allowed = {c for c in section.get("claim_ids", []) if c not in (used or set())}
    titles = " | ".join(f"{s['kind']}: {s['title']}" for s in outline["sections"])
    prompt = f"""Video question: "{topic}"
Video outline (other sections are written separately; stay inside YOUR section): {titles}

YOUR section: {section['kind'].upper()} - "{section['title']}"
Goal: {section['goal']}
Covered earlier (do not repeat): {prior_summary or 'nothing yet'}
{extra}
Evidence claims for THIS section (the only facts you may state; cite them):
{_claims_block(pack, allowed) if allowed else '(none assigned: write connective, non-technical narration only, no facts or numbers)'}

Write ONLY the spoken narration for this section: about {words} words, in short clear sentences for a calm narrator.
After any sentence that states a technical fact, add the supporting claim id(s) in square brackets, e.g. "... after the engine is off. [C1]"
Explain in your own words; do not copy the claim sentences verbatim. Only cite ids from the list.
Do not state numbers or specs that are not in a cited claim. No headings, no bullet points, no stage directions."""
    system = SYSTEM.replace("Output JSON only.", "Output plain narration text only.")
    text = ""
    for attempt in range(3):
        text = llm.generate(system, prompt, purpose=f"prose:{section['id']}:{attempt}", json_mode=False, max_tokens=1200, temperature=0.5)
        text = re.sub(r"(?m)^\s*(#+|\*|-|\d+\.)\s*", "", text).replace("**", "").strip()
        n = len(CITE_RE.sub("", text).split())
        if max(40, words * 0.6) <= n <= words * 1.5:
            break
        prompt += f"\n\nYour last answer had {n} words. Write about {words} words." + (" Be more concise." if n > words * 1.5 else "")
    known = allowed or set()
    problems: list[str] = []
    sentences: list[tuple[str, list[str]]] = []
    for raw in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])|(?<=\])\s+", text):
        ids = [i.strip() for m in CITE_RE.findall(raw) for i in m.split(",")]
        sentence = clean_narration(CITE_RE.sub("", raw))
        bad = [i for i in ids if i not in known]
        if bad:
            problems.append(f"model cited claim id(s) {bad} that were not available to this section; citation removed: {sentence[:60]!r}")
        ids = [i for i in ids if i in known]
        if not sentence:
            if ids and sentences:  # a citation on its own belongs to the previous sentence
                sentences[-1] = (sentences[-1][0], sorted(set(sentences[-1][1]) | set(ids)))
            continue
        sentences.append((sentence, ids))
    total = sum(len(s.split()) for s, _ in sentences)
    if total > words * 1.3:  # deterministic trim at a sentence boundary (never adds text)
        kept, count = [], 0
        for sentence, ids in sentences:
            if kept and count + len(sentence.split()) > words * 1.25:
                break
            kept.append((sentence, ids))
            count += len(sentence.split())
        problems.append(f"section prose was {total} words for a {words}-word budget; trimmed to {count} words at a sentence boundary - check the ending flows")
        sentences = kept
    return sentences, problems


def _id_key(cid: str) -> int:
    return int(cid[1:]) if cid[1:].isdigit() else 0


def split_scenes(sentences: list[tuple[str, list[str]]], lo: int = 22, hi: int = 48) -> list[dict[str, Any]]:
    scenes: list[dict[str, Any]] = []
    cur: list[str] = []
    ids: list[str] = []
    for sentence, sids in sentences:
        n_cur = len(" ".join(cur).split())
        if cur and n_cur >= lo and n_cur + len(sentence.split()) > hi:
            scenes.append({"narration": " ".join(cur), "claim_ids": sorted(set(ids), key=_id_key)})
            cur, ids = [], []
        cur.append(sentence)
        ids += sids
    if cur:
        if scenes and len(" ".join(cur).split()) < 12:  # never leave a tiny trailing scene
            scenes[-1]["narration"] += " " + " ".join(cur)
            scenes[-1]["claim_ids"] = sorted(set(scenes[-1]["claim_ids"]) | set(ids), key=_id_key)
        else:
            scenes.append({"narration": " ".join(cur), "claim_ids": sorted(set(ids), key=_id_key)})
    return scenes


def design_scene(llm: Any, topic: str, section: dict[str, Any], scene: dict[str, Any], prev_types: list[str], battery: bool, known: set[str]) -> dict[str, Any]:
    """Ask for the on-screen package of ONE fixed narration chunk."""
    avoid = f"Do not use visual type '{prev_types[-1]}' (it was used for the previous scene)." if prev_types else ""
    prompt = f"""Video: "{topic}". Section: {section['kind']} - {section['title']}.
Narration for this scene (fixed, do not change it):
"{scene['narration']}"

Design what appears on screen while this is spoken. {avoid}
Return JSON:
{{"headline": "<= {LIMITS['headline']} chars", "subhead": "<= {LIMITS['subhead']} chars", "captions": ["<= {LIMITS['caption']} chars", "<= {LIMITS['caption']} chars"],
 "key_points": [{{"text": "<= {LIMITS['key_point']} chars", "cue": "short exact phrase from the narration"}}],
 "visual": {{...one visual object...}}}}
On-screen text must only restate the narration. No new facts or numbers.

{visual_menu(battery)}"""

    def validator(data: Any) -> list[str]:
        if not isinstance(data, dict):
            return ["must be a JSON object"]
        trial = dict(data, narration=scene["narration"], claim_ids=scene["claim_ids"])
        return validate_scene(trial, "scene", battery, known)

    try:
        data = llm.generate_json(SYSTEM, prompt, purpose=f"design:{section['id']}", max_tokens=900, validator=validator, repairs=3)
        out = {k: data[k] for k in ("headline", "subhead", "captions", "key_points", "visual") if k in data}
        if data.get("footage_suggestion"):
            out["footage_suggestion"] = data["footage_suggestion"]
    except ValueError as exc:
        log.warning("scene design failed, using flagged fallback: %s", exc)
        first = re.split(r"(?<=[.!?])\s", scene["narration"])[0]
        caption = first if len(first) <= LIMITS["caption"] else first[: LIMITS["caption"]].rsplit(" ", 1)[0]
        headline = section["title"][: LIMITS["headline"]]
        out = {"headline": headline, "subhead": section["title"][: LIMITS["subhead"]], "captions": [caption], "key_points": [],
               "visual": {"type": "callout", "statement": headline, "icon": "magnifier", "tone": "info"},
               "visual_fallback": f"model could not produce a valid visual: {str(exc)[:160]}"}
    if not out.get("subhead"):
        out["subhead"] = section["title"][: LIMITS["subhead"]]
    return {**scene, **out}


def generate_section(llm: Any, topic: str, pack: EvidencePack, outline: dict[str, Any], index: int, prior_summary: str, battery: bool, extra: str = "", progress: Any = None, used: set[str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    section = outline["sections"][index]
    known = {c.id for c in pack.claims}
    sentences, problems = write_section_prose(llm, topic, pack, outline, index, prior_summary, extra, used=used)
    scenes = []
    prev: list[str] = []
    chunks = split_scenes(sentences)
    for k, chunk in enumerate(chunks, start=1):
        if progress:
            progress(f"    scene {k}/{len(chunks)}")
        designed = design_scene(llm, topic, section, chunk, prev, battery, known)
        prev.append(designed["visual"]["type"])
        scenes.append(designed)
    return scenes, problems


def generate_script(llm: Any, topic: str, pack: EvidencePack, root: Path, minutes: tuple[float, float] = (7.0, 9.0), progress: Any = print) -> dict[str, Any]:
    if not pack.verified_claims():
        raise ValueError("No verified claims in the evidence pack. Run research first; scripts are only written from verified evidence.")
    targets = word_targets(root, minutes)
    battery = is_battery_topic(topic)
    progress(f"  target {targets['target']} words at {targets['wpm']} wpm ({targets['wpm_source']})")
    outline = generate_outline(llm, topic, pack, targets)
    progress(f"  outline: {len(outline['sections'])} sections")
    sections = []
    summary_parts: list[str] = []
    used: set[str] = set()
    for i, sec in enumerate(outline["sections"]):
        progress(f"  writing {sec['id']} {sec['kind']}: {sec['title']}")
        scenes, problems = generate_section(llm, topic, pack, outline, i, "; ".join(summary_parts[-6:]), battery, progress=progress, used=used)
        used |= {cid for sc in scenes for cid in sc.get("claim_ids", [])}
        sections.append({"id": sec["id"], "kind": sec["kind"], "title": sec["title"], "goal": sec["goal"], "scenes": scenes, "generation_problems": problems})
        summary_parts.append(f"{sec['title']}: " + " ".join(s["headline"] for s in scenes))
    script = {
        "topic": topic,
        "generated_by": llm.label,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "targets": targets,
        "sections": sections,
    }
    total = sum(len(s["narration"].split()) for sec in sections for s in sec["scenes"])
    rounds = 0
    while total < targets["min"] and rounds < 2:  # expand the thinnest sections with more evidence-backed detail
        rounds += 1
        thin = sorted(range(len(sections)), key=lambda k: sum(len(s["narration"].split()) for s in sections[k]["scenes"]))[:2]
        for k in thin:
            if sections[k]["kind"] in ("hook", "ending"):
                continue
            progress(f"  expanding {sections[k]['id']} (script is {total} words, minimum {targets['min']})")
            more, problems = generate_section(llm, topic, pack, outline, k, "", battery, used=set(), extra="This section ALREADY says (continue it with NEW, evidence-backed detail; do not repeat): " + " ".join(s["narration"] for s in sections[k]["scenes"]), progress=progress)
            sections[k]["scenes"].extend(more[:3])
            sections[k]["generation_problems"] += problems
        total = sum(len(s["narration"].split()) for sec in sections for s in sec["scenes"])
    script["word_count"] = total
    script["estimated_minutes"] = round(total / targets["wpm"], 2)
    return script
