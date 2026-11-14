"""Profile-aware deterministic metadata (no model, no SEO claims).

Titles come only from the idea itself (profile title patterns); the description quotes the narration
verbatim; tags are words that occur in the idea or narration; sources are the fetched evidence sources;
chapters come from the render manifest when available, else from estimated section timings.
Automotive projects keep the Phase 3 metadata generator unless explicitly configured otherwise.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .branding import branding

STOP = {"the", "and", "for", "with", "that", "this", "from", "your", "you", "are", "was", "were", "has", "have", "had", "can", "may", "will", "not",
        "does", "did", "but", "any", "all", "why", "what", "how", "when", "which", "who", "into", "about", "more", "most", "than", "then", "there",
        "their", "they", "its", "it's", "is", "be", "of", "to", "in", "on", "at", "by", "or", "if", "as", "so", "no", "do", "it", "a", "an", "also",
        "only", "even", "just", "very", "one", "two", "here", "actually", "really", "explained", "video", "test", "fixture"}


def _short(idea: str) -> str:
    return idea.strip().rstrip("?.! ")


def title_candidates(idea: str, profile: dict[str, Any]) -> list[str]:
    patterns = profile.get("metadata", {}).get("title_patterns", ["{idea}"])
    short = _short(idea)
    out = []
    for pat in patterns:
        t = pat.format(idea=idea.strip(), idea_short=short)
        t = t[0].upper() + t[1:] if t else t
        if t not in out and len(t) <= 100:
            out.append(t)
    return out


def tags(idea: str, narration: str, limit: int) -> list[str]:
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z\-']{2,}", f"{idea} {narration}")]
    idea_words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z\-']{2,}", idea)}
    counts = Counter(w for w in words if w not in STOP)
    ranked = sorted(counts, key=lambda w: (w not in idea_words, -counts[w], w))
    out = [_short(idea).lower()] + ranked
    return list(dict.fromkeys(out))[:limit]


def chapters(script: dict[str, Any], wpm: float, manifest_chapters: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if manifest_chapters:
        return manifest_chapters
    t, out = 0.0, []
    for sec in script.get("sections", []):
        out.append({"start_seconds": round(t), "title": sec.get("title", sec["id"])})
        words = sum(len(st["text"].split()) for sc in sec.get("scenes", []) for st in sc.get("sentences", []))
        t += words / wpm * 60
    return out


DANGLING = {"at", "to", "because", "of", "in", "on", "for", "with", "by", "from", "and", "or", "the", "a", "an", "is", "are", "does", "do", "did", "can",
            "when", "while", "after", "before", "than", "into", "about", "over", "under", "through", "your", "my", "their", "its"}
COMPARATIVE_VERB = {"slower": "slows", "faster": "speeds up", "hotter": "heats up", "colder": "cools", "louder": "gets louder", "weaker": "weakens",
                    "stronger": "strengthens", "worse": "worsens", "bigger": "grows", "smaller": "shrinks"}
PREFERRED_WORDS = 5
MAX_WORDS = 7  # thumbnail_generic rejects more than 7


def headline_candidates(idea: str) -> list[str]:
    """Grammatical thumbnail headlines from deterministic templates on the parsed idea (core/questions.parse_idea).
    Every candidate is a complete phrase: nothing is cut mid-phrase and no auxiliary is dropped ungrammatically."""
    import re

    from .questions import parse_idea

    idea = re.sub(r"(?i)\b(actually|really|just|even|still|ever)\s+", "", idea)  # filler adverbs: removing them never breaks grammar
    text = " ".join(idea.strip().split()).rstrip("?.! ")
    m = re.match(r"(?i)^what\s+(causes|makes|drives|determines|affects)\s+(.+)$", text)
    if m:
        return [f"What {m.group(1).lower()} {m.group(2)}"]
    p = parse_idea(idea)
    cands: list[str] = []
    if p["form"] == "why":
        clause = p["clause"]
        mm = re.match(r"^(.+?)\s+gets?\s+(\w+er)\b(.*)$", clause)
        if mm and mm.group(2).lower() in COMPARATIVE_VERB:  # "Wi-Fi gets slower at night" -> "Wi-Fi slows at night" (same meaning, fewer words)
            cands.append(f"Why {mm.group(1)} {COMPARATIVE_VERB[mm.group(2).lower()]}{mm.group(3)}")
        cands.append(f"Why {clause}")
    elif p["form"] == "why_be":
        cands += [idea.strip().rstrip(".!") + ("" if idea.strip().endswith("?") else "?"), f"Why {p['clause']}"]
    elif p["form"] == "how_work":
        cands += [f"How {p['subject']} works"]
    elif p["form"] == "how":
        cands += [p["topic"][0].upper() + p["topic"][1:]]
    elif p["form"] == "record":  # "What the fastest 0 to 60 production gasoline vehicle?" -> "Fastest 0-60 production gasoline vehicle?"
        subj = _compact(re.sub(r"(?i)^(?:the|a|an)\s+", "", p["subject"]))
        cands.append(subj[0].upper() + subj[1:] + "?")
        cut = re.split(r"(?i)\s+(?:that|which|who|ever|in|at|on|from|for|sold|made|built|with|of all time)\b", subj)[0]
        if cut != subj and len(cut.split()) >= 2:  # "most expensive car ever sold at auction" -> "Most expensive car?"
            cands.append(cut[0].upper() + cut[1:] + "?")
    # can / does / is / what-is questions: the question itself is the clearest grammatical headline
    cands.append(text + ("?" if idea.strip().endswith("?") and p["form"] in ("can", "yes_no", "what", "statement") else ""))  # always-grammatical fallback
    out = []
    for c in cands:
        c = " ".join(c.split())
        if c and c not in out and c.split()[-1].lower().rstrip("?") not in DANGLING:
            out.append(c)
    return out


def _compact(text: str) -> str:
    """Shorter spellings that keep the meaning: '0 to 60' -> '0-60', 'zero to sixty' -> '0-60', 'miles per hour' -> 'mph'."""
    text = re.sub(r"(?i)\b(\d+)\s+to\s+(\d+)\b", r"\1-\2", text)
    text = re.sub(r"(?i)\bzero\s+to\s+sixty\b", "0-60", text)
    text = re.sub(r"(?i)\bmiles\s+per\s+hour\b", "mph", text)
    return " ".join(text.split())


KEYWORD_DROP = (STOP - {"most", "only", "one", "two", "more", "than"}) | {"there", "whats", "what's", "is", "the", "a", "an", "my", "our", "ever", "please", "explain", "tell", "me", "some", "many", "certain", "often", "usually", "ordinary"}


def keyword_headline(idea: str, max_words: int = PREFERRED_WORDS) -> str:
    """Always-short fallback: the idea's own content words in order, at most max_words, never ending on a dangling word.
    Used only when no grammatical template is short enough, so every topic gets a headline the thumbnail can fit."""
    words = [w for w in _compact(idea.strip().rstrip("?.! ")).split() if w.lower().strip("'\",") not in KEYWORD_DROP]
    words = words[:max_words]
    while len(words) > 1 and words[-1].lower() in DANGLING:
        words.pop()
    head = " ".join(words) or _short(idea)
    if len(head.split()) > max_words:
        head = " ".join(head.split()[:max_words])
    return head + ("?" if idea.strip().endswith("?") else "")


def thumbnail_headline(idea: str) -> str:
    """Shortest grammatical candidate of 2-5 words; if no template is that short, the idea's own key words (at most 5).
    Never longer than 5 words, so a long question can no longer stop the render at the thumbnail check."""
    cands = [_compact(c) for c in headline_candidates(idea)]
    short = [c for c in cands if len(c.split()) <= PREFERRED_WORDS]
    if short:
        return min(short, key=lambda c: len(c.split())).upper()
    allowed = [c for c in cands if len(c.split()) <= MAX_WORDS]  # 6-7 words pass the thumbnail check (with a warning)
    return (min(allowed, key=lambda c: len(c.split())) if allowed else keyword_headline(idea)).upper()


def shorter_headlines(headline: str) -> list[str]:
    """Progressively shorter versions of a headline (4, 3, 2 key words) for when the font cannot fit it."""
    out = []
    for n in (4, 3, 2):
        h = keyword_headline(headline, n).upper()
        if h and h != headline and h not in out and len(h.split()) < len(headline.split()):
            out.append(h)
    return out


def thumbnail_input(idea: str, profile: dict[str, Any], override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generic thumbnail spec from the idea's own words (no new claims), phrased by deterministic grammatical templates."""
    cfg = {"engine": "generic", "style": branding(profile)["thumbnail_style"], "headline": thumbnail_headline(idea), "icon": "bulb"}
    cfg.update(override or {})
    return cfg


def _ts(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def build_metadata(*, idea: str, profile: dict[str, Any], script: dict[str, Any], sources: list[dict[str, str]], wpm: float = 134.0,
                   manifest_chapters: list[dict[str, Any]] | None = None, fixture: bool = False) -> dict[str, Any]:
    brand = branding(profile)
    cfg = profile.get("metadata", {})
    sentences = [st["text"] for sec in script.get("sections", []) for sc in sec.get("scenes", []) for st in sc.get("sentences", [])]
    narration = " ".join(sentences)
    lead = " ".join(sentences[:2])
    chaps = chapters(script, wpm, manifest_chapters) if cfg.get("chapters", True) else []
    disclosures = dict(cfg.get("disclosures", {}))
    parts = []
    if fixture:
        parts.append("NON-PUBLISHABLE TEST FIXTURE: synthetic narration and TEST ONLY evidence. Not for upload.")
    parts.append(lead)
    if chaps:
        parts.append("Chapters:\n" + "\n".join(f"{_ts(c['start_seconds'])} {c['title']}" for c in chaps))
    if cfg.get("list_sources", True) and sources:
        parts.append("Sources:\n" + "\n".join(f"- {s.get('title') or s.get('domain', '')}: {s['url']}" for s in sources))
    if profile.get("disclaimer", {}).get("needed"):
        parts.append(profile["disclaimer"]["text"])
    if disclosures.get("synthetic_narration"):
        parts.append(disclosures["synthetic_narration"])
    titles = title_candidates(idea, profile)
    if fixture:
        titles = [f"[TEST FIXTURE] {t}"[:100] for t in titles]
    return {
        "titles": titles,
        "selected": {"title": 0, "thumbnail": 0},
        "description": "\n\n".join(p for p in parts if p),
        "chapters": chaps,
        "tags": tags(idea, narration, int(cfg.get("max_tags", 12))),
        "sources": sources,
        "category_id": cfg.get("category_id", "27"),
        "disclosures": disclosures,
        "contains_synthetic_media": bool(disclosures.get("contains_synthetic_media", False)),
        "channel_name": brand["channel_name"],
        "brand_label": brand["brand_label"],
        "metadata_style": brand["default_metadata_style"],
        "generated_by": "deterministic generic metadata (no model)",
        "fixture": fixture,
        "publish": {"privacy": "private"},
    }
