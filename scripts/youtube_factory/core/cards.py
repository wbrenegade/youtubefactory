"""Deterministic on-screen cards for idea projects (no model).

Every card string is a verbatim clause of the scene's own narration, so it is grounded by construction
(the on-screen checks still verify it). The visual type follows the profile's preferred types and simple,
explainable content signals. Clauses are never cut mid-clause: a clause too long for a card is skipped.
"""

from __future__ import annotations

import re
from typing import Any

YEAR = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")
STAT = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|percent|times|million|billion|thousand|degrees|miles|kilometers|km|mph|hours|minutes|seconds|years|dollars)\b", re.I)
IMPERATIVE = re.compile(r"^(check|test|turn|unplug|restart|reset|move|update|measure|look|verify|compare|call|read|use|set|try|clean|replace|inspect|confirm)\b", re.I)
SPLIT = re.compile(r"(?<=[.;:!?])\s+|,\s+(?=(?:and|but|or|while|because|which|so|then)\b)|\s+[—–]\s+|;\s+")
ICON_BY_KIND = {"hook": "bulb", "context": "clock", "explanation": "magnifier", "cause": "magnifier", "evidence": "chip", "misconception": "cross",
                "caveat": "warning", "safety": "warning", "steps": "check", "mistakes": "cross", "ending": "check"}
MAX_CARD = 80

# Protected spans (never split): clock times and time ranges such as "7:00 p.m. to 11:00 p.m.", "7 p.m. to 11 p.m.",
# "7:00 PM-11:00 PM", "7-11 p.m.", "9:30 a.m. through 10:45 a.m.". The periods inside "a.m."/"p.m." are not sentence ends.
_CLOCK = r"\d{1,2}(?::\d{2})?"
_MERIDIEM = r"(?:[ap]\.\s?m\.|[ap]m\b)"
TIME_SPAN = re.compile(
    rf"\b{_CLOCK}(?:\s*{_MERIDIEM})?\s*(?:to|through|thru|until|till|[-\u2013\u2014])\s*{_CLOCK}\s*{_MERIDIEM}"  # ranges
    rf"|\b{_CLOCK}\s*{_MERIDIEM}",  # single clock times
    re.I)


def _protect(text: str) -> tuple[str, list[str]]:
    spans: list[str] = []

    def keep(m: re.Match[str]) -> str:
        spans.append(m.group(0))
        # "...11:00 p.m. That finding": the abbreviation's period also ends the sentence -> keep a sentence boundary marker
        end = "\x01" if m.group(0).endswith(".") and re.match(r"\s+[A-Z]", text[m.end():]) else ""
        return f"\x00{len(spans) - 1}\x00{end}"

    return TIME_SPAN.sub(keep, text), spans


def _restore(text: str, spans: list[str]) -> str:
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], text)


def clauses(text: str) -> list[str]:
    masked, spans = _protect(text.strip())
    out = []
    for part in (p for chunk in re.split(r"\x01\s+", masked) for p in SPLIT.split(chunk)):
        part = _restore(part.strip().rstrip(".;:,!?").strip(), spans)  # a protected span keeps its own final period ("11:00 p.m.")
        if len(part.split()) >= 3:
            out.append(part)
    return out


def _fits(items: list[str], limit: int = MAX_CARD) -> list[str]:
    return [c for c in items if len(c) <= limit]


def repair_empty_callout(visual: dict[str, Any], sentences: list[str]) -> dict[str, Any]:
    """Phase 8.5: a callout must never be empty. Fill it with a COMPLETE approved sentence of the scene (verbatim, no model);
    the renderer wraps it, or shows it under a neutral KEY POINT label if it cannot fit as the statement."""
    if visual.get("type") != "callout" or str(visual.get("statement", "")).strip():
        return visual
    full = [s.strip() for s in sentences if len(s.split()) >= 3]
    if not full:
        return visual
    return {**visual, "statement": full[0], "detail": "", "wrap": True,
            "filled_from": "complete approved narration sentence (Phase 8.5 empty-callout fallback, no model)"}


def choose_visual(kind: str, sentences: list[str], allowed: list[str], wrap: bool = False) -> dict[str, Any]:
    narration = " ".join(sentences)
    cl = _fits([c for s in sentences for c in clauses(s)])
    icon = ICON_BY_KIND.get(kind, "magnifier")
    years = sorted(set(YEAR.findall(narration)))
    if "timeline" in allowed and len(years) >= 2:
        events = []
        for y in years[:5]:
            text = next((c for c in cl if y in c), None)
            if text:
                events.append({"label": y, "text": text})
        if len(events) >= 2:
            return {"type": "timeline", "events": events, "tone": "info"}
    if kind == "safety" and "safety_warning" in allowed and cl:
        return {"type": "safety_warning", "statement": cl[0], "detail": cl[1] if len(cl) > 1 else ""}
    if "statistic_card" in allowed and len(sentences) <= 2:
        m = STAT.search(narration)
        if m:
            label = next((c for c in cl if m.group(0) in c and c != m.group(0)), None)
            if label:
                return {"type": "statistic_card", "value": m.group(0), "label": label, "tone": "info"}
    imperative = [c for c in cl if IMPERATIVE.search(c)]
    if (kind in ("steps", "mistakes") or len(imperative) >= 2) and "checklist" in allowed and len(cl) >= 2:
        card = {"type": "checklist", "steps": [{"title": c} for c in (imperative or cl)[:4]]}
        if wrap:  # Phase 8.3: long grounded sentences wrap (or move into the body under a neutral label) instead of overflowing one line
            card["wrap"] = True
        return card
    flow_ok = len(cl) >= 2
    if wrap and flow_ok:
        # generic profiles (2026-11-28): a flow is steps, not one sentence cut at its commas ("The model year, tires, surface, weather"
        # -> "and complete test conditions..."): nodes must come from 2+ sentences and none may be a list fragment
        sources = {i for i, s in enumerate(sentences) for c in cl[:4] if c in s}
        fragment = re.compile(r"^(and|or|but|nor|plus|as well as|including)\b", re.I)
        flow_ok = len(sources) >= 2 and not any(fragment.match(c.strip()) for c in cl[:4])
    if kind in ("explanation", "cause") and flow_ok:
        for t in ("process_flow", "cause_effect", "flow"):
            if t in allowed:
                return {"type": t, "nodes": [{"text": c} for c in cl[:4]]}
    if len(cl) >= 3:
        if "icon_grid" in allowed and len(cl) >= 4:
            return {"type": "icon_grid", "items": [{"text": c, "icon": icon} for c in cl[:6]], "tone": "info"}
        return {"type": "bullet_list", "items": [{"text": c, "icon": icon} for c in cl[:4]], "tone": "info"}
    if cl:
        if kind in ("hook", "ending") and "fullscreen_headline" in allowed:
            return {"type": "fullscreen_headline", "statement": cl[0], "tone": "info"}
        if wrap and not flow_ok:   # generic: a whole sentence reads better than two halves of one
            whole = [s.strip().rstrip(".!?") for s in sentences if 3 <= len(s.split()) and len(s.strip()) <= 110]
            if whole:
                return {"type": "callout", "statement": whole[0], "detail": "", "icon": icon, "tone": "info", "wrap": True}
        return {"type": "callout", "statement": cl[0], "detail": cl[1] if len(cl) > 1 else "", "icon": icon, "tone": "info"}
    short = min(sentences, key=len).rstrip(".!?") if sentences else ""
    card = {"type": "callout", "statement": short[:110] if len(short) <= 110 else "", "detail": "", "icon": icon, "tone": "info"}
    return repair_empty_callout(card, sentences) if wrap else card  # automotive (wrap=False) keeps the original fallback


def headline(title: str, index: int, count: int, limit: int = 32, truncate: bool = True) -> str:
    """truncate=False (generic profiles, Phase 8.6): the complete section title is kept; the renderer wraps it."""
    suffix = f" · {index}/{count}" if count > 1 else ""
    if not truncate:
        return title.strip() + suffix
    room = limit - len(suffix)
    words, out = title.split(), ""
    for w in words:
        if len(out) + len(w) + (1 if out else 0) > room:
            break
        out = f"{out} {w}".strip()
    return (out or title[:room]) + suffix


def auto_cards(script: dict[str, Any], profile: dict[str, Any], supported: list[str]) -> tuple[dict[str, Any], dict[str, str]]:
    avoid = set(profile.get("visuals", {}).get("avoid_types", []))
    preferred = [t for t in profile.get("visuals", {}).get("preferred_types", []) if t in supported and t not in avoid]
    base = [t for t in ("callout", "bullet_list", "checklist", "flow", "comparison", "safety_warning") if t in supported and t not in avoid]
    allowed = preferred + [t for t in base if t not in preferred]
    cards, heads, used = {}, {}, set()
    for sec in script["sections"]:
        n = len(sec["scenes"])
        for i, sc in enumerate(sec["scenes"], start=1):
            key = f"{sec['id']}/scene{i}"
            sents = [st["text"] for st in sc.get("sentences", [])] or [sc.get("narration", "")]
            cards[key] = choose_visual(sec.get("kind", ""), sents, allowed, wrap=profile.get("id") != "automotive")
            full = profile.get("id") != "automotive"
            h = headline(sec.get("title", sec["id"]), i, n, truncate=not full)
            if h in used:  # two sections with the same title: prefix the section id
                h = headline(f"{sec['id'].upper()} {sec.get('title', '')}", i, n, truncate=not full)
            used.add(h)
            heads[key] = h
    return cards, heads
