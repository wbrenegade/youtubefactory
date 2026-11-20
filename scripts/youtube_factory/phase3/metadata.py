"""YouTube metadata: titles, thumbnail headlines, description, chapters (from real timings), affiliate categories."""

from __future__ import annotations

import re
from typing import Any

from .evidence import EvidencePack
from .schemas import validate_metadata

CLICKBAIT = (
    "shocking", "you won't believe", "insane", "secret", "they don't want", "mechanics hate", "never do this",
    "100%", "guaranteed", "instantly", "miracle", "destroy", "exposed", "!!!", "gone wrong",
)
DISCLAIMER = "This video is general educational information. Procedures and specifications vary by vehicle; follow your owner's or service manual, and use a qualified technician when unsure."

META_SYSTEM = (
    "You write honest YouTube metadata for 'Before You Replace It', an automotive troubleshooting channel. "
    "Titles must accurately reflect the video, with no clickbait, no exaggeration, no ALL-CAPS words except standard abbreviations. "
    "Never include URLs, prices, brand endorsements, or claims not in the script. Output JSON only."
)


def clickbait_issues(text: str) -> list[str]:
    lower = text.lower()
    issues = [f"clickbait phrase '{p}'" for p in CLICKBAIT if p in lower]
    caps = [w for w in re.findall(r"[A-Za-z]{4,}", text) if w.isupper() and w not in {"OBD", "OBDII", "CCA", "DIY", "AGM", "LED"}]
    if len(caps) > 2:
        issues.append(f"too many all-caps words: {caps[:4]}")
    if text.count("!") > 1:
        issues.append("multiple exclamation marks")
    return issues


def generate_metadata(llm: Any, script: dict[str, Any]) -> dict[str, Any]:
    outline = "\n".join(f"- {sec['title']}: " + " ".join(s["narration"] for s in sec["scenes"])[:400] for sec in script["sections"])
    prompt = f"""Video question: "{script['topic']}"
Script summary by section:
{outline}

Return JSON:
{{"titles": ["3 accurate title options, <= 70 chars each"],
 "thumbnail_headlines": [{{"line_1": "1-2 short words", "line_2": "1-2 short words", "tagline": "<= 32 chars"}}, ... 6 options; each line at most 16 characters],
 "description": "200-1500 characters: what the video covers and who it helps, in plain sentences. No URLs, no hashtags spam.",
 "affiliate_categories": ["up to 5 generic tool/product categories actually used in the video, e.g. 'digital multimeter'"]}}"""

    def thumb_ok(th: Any) -> bool:
        return (isinstance(th, dict) and 0 < len(str(th.get("line_1", "")).strip()) <= 16 and 0 < len(str(th.get("line_2", "")).strip()) <= 16
                and len(str(th.get("tagline", ""))) <= 32 and not clickbait_issues(f"{th.get('line_1')} {th.get('line_2')} {th.get('tagline', '')}"))

    def validator(data: Any) -> list[str]:
        if not isinstance(data, dict):
            return ["metadata must be an object"]
        trial = dict(data, thumbnail_headlines=[{"line_1": "A", "line_2": "B", "tagline": "C"}] * 3)
        errors = validate_metadata(trial)
        if not errors:
            for t in data["titles"]:
                errors += [f"title '{t}': {i}" for i in clickbait_issues(t)]
        if not any(thumb_ok(th) for th in data.get("thumbnail_headlines") or []):
            errors.append("no thumbnail headline option has both lines <= 16 characters")
        return errors

    data = llm.generate_json(META_SYSTEM, prompt, purpose="metadata", max_tokens=1500, validator=validator, repairs=3)
    options = data.get("thumbnail_headlines") or []
    valid = [th for th in options if thumb_ok(th)]
    data["thumbnail_headlines"] = valid[:3]
    data["thumbnail_rejected"] = [th for th in options if not thumb_ok(th)]
    if len(valid) < 3:
        data["thumbnail_note"] = f"only {len(valid)} of {len(options)} model thumbnail options met the length/clickbait rules; add more by hand if needed"
    data["generated_by"] = llm.label
    return data


def cited_sources(script: dict[str, Any], pack: EvidencePack) -> list[dict[str, str]]:
    ids = {cid for sec in script["sections"] for sc in sec["scenes"] for cid in sc.get("claim_ids", [])}
    sids = []
    for cid in sorted(ids, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0):
        claim = pack.claim(cid)
        if claim and claim.source_id not in sids:
            sids.append(claim.source_id)
    out = []
    for sid in sids:
        src = pack.source(sid)
        if src and src.status == "ok":
            out.append({"id": sid, "title": src.title or src.domain, "url": src.url})
    return out


def format_ts(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def chapters_from_manifest(manifest: dict[str, Any], storyboard: dict[str, Any], min_len: float = 10.0) -> list[dict[str, Any]]:
    """YouTube chapters from actual rendered scene start times, one per storyboard chapter."""
    starts: dict[int, float] = {}
    titles: dict[int, str] = {}
    by_id = {s["id"]: s for s in storyboard["scenes"]}
    for sc in manifest["scenes"]:
        chapter = by_id.get(sc["id"], {}).get("chapter")
        if not chapter:
            continue
        idx = int(chapter["index"])
        if idx not in starts:
            starts[idx] = float(sc["start_seconds"])
            titles[idx] = chapter["title"]
    items = [{"start": starts[i], "title": titles[i]} for i in sorted(starts)]
    if not items:
        return []
    items[0]["start"] = 0.0
    total = float(manifest["duration_seconds"])
    merged: list[dict[str, Any]] = []
    for item in items:  # YouTube requires chapters of at least 10 seconds
        if merged and item["start"] - merged[-1]["start"] < min_len:
            continue
        merged.append(item)
    if len(merged) > 1 and total - merged[-1]["start"] < min_len:
        merged.pop()
    for item in merged:
        item["timestamp"] = format_ts(item["start"])
    return merged


def compose_description(meta: dict[str, Any], chapters: list[dict[str, Any]], sources: list[dict[str, str]]) -> str:
    parts = [meta["description"].strip()]
    if len(chapters) >= 3:
        parts.append("Chapters:\n" + "\n".join(f"{c['timestamp']} {c['title']}" for c in chapters))
    if sources:
        parts.append("Sources used for fact-checking:\n" + "\n".join(f"- {s['title']}: {s['url']}" for s in sources))
    parts.append(DISCLAIMER)
    return "\n\n".join(parts)


# ---------------------------------------------------------------- captions (2026-11-18)
CAPTION_MAX_CHARS = 84      # two lines of ~42 characters, the usual subtitle limit
CAPTION_MIN_SECONDS = 0.8


def _srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _wrap_two_lines(words: list[str], max_chars: int = CAPTION_MAX_CHARS) -> str:
    text = " ".join(words)
    if len(text) <= max_chars // 2:
        return text
    best, cut = len(text), 1
    for i in range(1, len(words)):   # the most even split into two lines
        a = len(" ".join(words[:i]))
        if abs(len(text) - 2 * a) < best:
            best, cut = abs(len(text) - 2 * a), i
    return " ".join(words[:cut]) + "\n" + " ".join(words[cut:])


def caption_cues(manifest: dict[str, Any], max_chars: int = CAPTION_MAX_CHARS) -> list[tuple[float, float, str]]:
    """(start, end, text) cues from the narrated sentence timings. A long sentence is split into parts of at most two lines, each
    timed in proportion to its share of the sentence's characters (narration speed is close to constant within a sentence)."""
    cues: list[tuple[float, float, str]] = []
    for sc in manifest.get("scenes") or []:
        base = float(sc.get("start_seconds") or 0.0)
        for sent in sc.get("sentences") or []:
            words = str(sent.get("text") or "").split()
            if not words:
                continue
            start, end = base + float(sent["start"]), base + float(sent["end"])
            parts: list[list[str]] = [[]]
            for w in words:
                if parts[-1] and len(" ".join(parts[-1] + [w])) > max_chars:
                    parts.append([])
                parts[-1].append(w)
            total = sum(len(" ".join(p)) for p in parts) or 1
            t = start
            for p in parts:
                d = (end - start) * len(" ".join(p)) / total
                cues.append((t, t + d, _wrap_two_lines(p, max_chars)))
                t += d
    out: list[tuple[float, float, str]] = []
    total = float(manifest.get("duration_seconds") or 0.0)
    for i, (a, b, text) in enumerate(cues):   # keep cues readable, never overlapping and never past the end of the video
        nxt = cues[i + 1][0] if i + 1 < len(cues) else (total if total > a else None)
        b = max(b, a + CAPTION_MIN_SECONDS)
        if nxt is not None:
            b = min(b, nxt)
        out.append((a, max(b, a + 0.05), text))
    return out


def captions_srt(manifest: dict[str, Any]) -> str:
    """SubRip captions for YouTube (Studio → Subtitles → Upload file → With timing)."""
    return "".join(f"{i}\n{_srt_time(a)} --> {_srt_time(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(caption_cues(manifest), 1))
