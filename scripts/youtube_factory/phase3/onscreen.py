"""Deterministic on-screen layer (Phase 3.2). No model is used.

- captions: verbatim narration, chunked at clause boundaries
- headline: section title + scene number (unique, label only)
- subhead: neutral context label from section kind / procedure
- key_points: none
- visual: hand-written card per scene from a cards file; every content word must be grounded in the
  scene's narration or cited claims (enforced by checks.onscreen_grounding)
"""

from __future__ import annotations

import re
from typing import Any

SUBHEAD = {
    "key_off": "Key-off drain test",
    "engine_running": "Engine-running checks",
    "hook": "Before you replace anything",
    "symptoms": "Symptoms",
    "cause": "Possible cause",
    "diagnosis": "Diagnosis",
    "safety": "Safety first",
    "mistakes": "Common mistakes",
    "ending": "The answer",
}
# Phase 8: domain-neutral defaults for non-automotive profiles (the legacy map above stays the automotive default)
GENERIC_SUBHEAD = {"hook": "The question", "symptoms": "What you notice", "cause": "Why it happens", "diagnosis": "How to tell",
                   "safety": "Safety first", "mistakes": "Common mistakes", "ending": "The answer"}
MAX_CAPTION = 110


def caption_chunks(text: str, limit: int = MAX_CAPTION) -> list[str]:
    """Split one narration sentence into verbatim chunks at '; ' or ', ' (never rewrites words)."""
    text = text.strip()
    if len(text) <= limit:
        return [text]
    for sep in ("; ", ", "):
        cuts = [m.end() for m in re.finditer(re.escape(sep), text)]
        if cuts:
            mid = len(text) / 2
            cut = min(cuts, key=lambda c: abs(c - mid))
            left, right = text[:cut].strip(), text[cut:].strip()
            if left and right:
                return caption_chunks(left, limit) + caption_chunks(right, limit)
    words = text.split()
    half = len(words) // 2
    return [" ".join(words[:half]), " ".join(words[half:])]


def headline_for(title: str, index: int, count: int, limit: int = 32) -> str:
    suffix = f" · {index}/{count}" if count > 1 else ""
    if len(title) + len(suffix) <= limit:
        return title + suffix
    short = title.split(": ", 1)[-1]
    if len(short) + len(suffix) <= limit:
        return short + suffix
    return short[: limit - len(suffix)].rstrip() + suffix


def apply_cards(script: dict[str, Any], cards: dict[str, Any], headlines: dict[str, str] | None = None, limit: int = 32,
                subheads: dict[str, str] | None = None, kind_subheads: dict[str, str] | None = None) -> list[str]:
    """`headlines` / `subheads` (optional): neutral per-scene labels replacing the section-derived defaults
    (the default subhead comes from the section kind, e.g. 'Safety first' for any 'safety' section)."""
    headlines = headlines or {}
    subheads = subheads or {}
    kind_subheads = SUBHEAD if kind_subheads is None else kind_subheads
    bad = [f"{k}: {v!r} is longer than {limit} characters" for k, v in headlines.items() if len(v) > limit]
    dupes = [v for v in set(headlines.values()) if list(headlines.values()).count(v) > 1]
    if bad or dupes:
        raise ValueError("Headline overrides rejected: " + "; ".join(bad + [f"duplicate {d!r}" for d in dupes]))
    missing = []
    for sec in script["sections"]:
        n = len(sec["scenes"])
        for ci, sc in enumerate(sec["scenes"], start=1):
            key = f"{sec['id']}/scene{ci}"
            procs = {s.get("procedure", "none") for s in sc.get("sentences", [])} - {"none"}
            context = next(iter(procs)) if len(procs) == 1 else sec.get("kind", "")
            sc["headline"] = headlines.get(key) or headline_for(sec.get("title", sec["id"]), ci, n)
            sc["subhead"] = subheads.get(key) or kind_subheads.get(context, kind_subheads.get(sec.get("kind", ""), ""))
            sc["captions"] = [c for s in sc.get("sentences", []) for c in caption_chunks(s["text"])]
            sc["key_points"] = []
            for k in ("visual_fallback", "footage_suggestion"):
                sc.pop(k, None)
            card = cards.get(key)
            if card is None:
                missing.append(key)
                card = {"type": "callout", "statement": sc["headline"].split(" · ")[0], "icon": "magnifier", "tone": "info"}
            sc["visual"] = card
            sc["design_by"] = "deterministic (phase 3.2 cards)"
    return missing
