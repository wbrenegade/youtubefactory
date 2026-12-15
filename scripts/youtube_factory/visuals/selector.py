"""Candidate scoring and selection (sections 13-14). Deterministic; every rejection is recorded with its reason.

Hard rejections: unusable rights (rejected / human_review are never auto-selected), tiny or unreadable media, wrong orientation that
cannot be used, watermark/logo/screenshot signals, terms the scene must not show, near-duplicates of media used in adjacent scenes,
and media already reused max_reuse_per_asset times.

Soft-blocked providers (content_filter.soft_block_providers, e.g. YouTube): the blocked/damage term lists are review notes instead of
rejections. A talk-show clip's own title is full of "cracked up", "dead", "fire" and would otherwise never qualify.
"""

from __future__ import annotations

import re
from typing import Any

from .downloader import hamming
from .models import AUTO_RIGHTS, Candidate

BAD_SIGNALS = re.compile(r"\b(watermark\w*|screenshot|screen ?shot|screen capture|icon|clip ?art|meme|infographic|poster|banner)\b", re.I)  # logos/ads: brand flags
WORD = re.compile(r"[a-z0-9]+")


def _tokens(s: str) -> set[str]:
    return {w for w in WORD.findall((s or "").lower()) if len(w) > 2}


GENERIC = {"car", "cars", "close", "detail", "everyday", "side", "inspection", "inspecting", "mechanic", "mechanics", "auto", "automobile", "vehicle",
           "vehicles", "garage", "repair", "workshop", "shop", "the", "and", "driver", "hands", "hand", "measuring"}  # never sufficient relevance on their own


def brand_flags(text: str, policy: dict[str, Any], video_text: str = "") -> list[str]:
    """A brand named in the video itself (a Ferrari in a video about Ferraris) is the subject, not a prominent-brand risk."""
    bf = policy.get("brand_filter") or {}
    low, vid = text.lower(), video_text.lower()
    hit = lambda term, s: re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", s)  # noqa: E731
    has = lambda terms: any(hit(t, low) for t in terms)  # noqa: E731
    flags = []
    if any(hit(t, low) and not hit(t, vid) for t in bf.get("brands", [])):
        flags.append("PROMINENT_BRAND")
    if has(bf.get("logo_terms", [])):
        flags.append("PROMINENT_LOGO")
    if has(bf.get("endorsement_terms", [])):
        flags.append("ENDORSEMENT_RISK")
    return flags


def _phrase_in(phrase: str, words: set[str]) -> bool:
    need = {w for w in _tokens(phrase) if w not in GENERIC}
    return bool(need) and need <= words


def primary_text(c: Candidate, top: int = 4) -> str:
    """What the asset is mainly about: its title plus, for providers that rank tags by relevance (Pixabay), only the first tags."""
    if c.provider == "pixabay":
        tags = c.tags[:top]
        title = c.title if c.title and c.title != ", ".join(c.tags[:6]) else ""
        return " ".join([title, " ".join(tags)])
    return " ".join([c.title, " ".join(c.tags)])


def subject_hits(c: Candidate, scene: dict[str, Any]) -> list[str]:
    """Scene subjects whose every (non-generic) word appears in the candidate's own title/categories (Pixabay: title + top tags). The
    search query itself never counts as evidence of relevance (providers match full text loosely)."""
    words = _tokens(primary_text(c, int(scene.get("_top_tags", 4))))  # free-text descriptions and minor tags mention too much
    aliases = scene.get("subject_aliases") or {s: [s] for s in scene.get("subjects", [])}
    low = primary_text(c, int(scene.get("_top_tags", 4))).lower()
    conf = scene.get("subject_confusers") or {}

    def confused(subject: str) -> bool:  # e.g. 'hub cap' is not a 'wheel hub'; 'rotor blades' are not a 'brake rotor'
        return any(re.search(r"(?<![a-z])" + re.escape(p) + r"(?![a-z])", low) for p in conf.get(subject, []))

    return [s for s in scene.get("subjects", [])[:4] if any(_phrase_in(a, words) for a in aliases.get(s, [s])) and not confused(s)]


BROAD_RELEVANCE = 0.5   # real footage of the scene's broader subject ("sports car" for "sports car launch"): preferred over an AI image


def broad_hits(c: Candidate, scene: dict[str, Any]) -> list[str]:
    """The visual director's broader subjects (generic profiles only) whose non-generic words all appear in the asset's own title/top tags."""
    words = _tokens(primary_text(c, int(scene.get("_top_tags", 4))))
    return [b for b in scene.get("broad_subjects") or [] if _phrase_in(b, words)]


def names_subject(c: Candidate, scene: dict[str, Any]) -> bool:
    """Videos about a named model (cars profile, visual_media.named_subject_required): the asset's own title/top tags must name it,
    so an S550 Mustang video never shows some other red sports car (2026-11-15)."""
    named = scene.get("named_subject")
    return not named or _phrase_in(named, _tokens(primary_text(c, int(scene.get("_top_tags", 4)))))


def relevance(c: Candidate, scene: dict[str, Any]) -> float:
    if not names_subject(c, scene):
        return 0.0
    hits = subject_hits(c, scene)
    subjects = scene.get("subjects", [])[:4]
    if not hits:
        return BROAD_RELEVANCE if broad_hits(c, scene) else 0.0
    first = 0.5 if subjects and subjects[0] in hits else 0.0
    return round(min(1.0, 0.5 * len(hits) / max(1, min(2, len(subjects))) + first), 3)


def _full_phrase(phrase: str, words: set[str]) -> bool:
    need = _tokens(phrase) or {w for w in WORD.findall(phrase.lower())}
    return bool(need) and need <= words


def curation_flags(text: str, narration: str, policy: dict[str, Any], info: dict[str, Any] | None = None, *, video_text: str = "") -> list[str]:
    """Review flags that rank an asset down (never prove anything): brand/logo/endorsement, show-car, era, modified/racing parts,
    condition words (unless the scene narration states them) and a crude rust-colour hint. Show-car and racing flags are for
    repair videos (a supercar is the wrong picture of a brake job); when the video itself is about supercars, speed records or
    racing (curation.topic_exempt), those pictures are the subject and are not flagged (2026-11-11: a fastest-production-car
    video lost every car photo)."""
    cur = policy.get("curation") or {}
    low, nar, vid = text.lower(), narration.lower(), video_text.lower()

    def has(terms, where=None):
        where = low if where is None else where
        return next((t for t in terms if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", where)), None)

    exempt = {flag: bool(vid and has(terms, vid)) for flag, terms in (cur.get("topic_exempt") or {}).items()}
    flags = brand_flags(text, policy, video_text)
    if has(cur.get("showcar_terms", [])) and not exempt.get("PRODUCT_SHOWCAR"):
        flags.append("PRODUCT_SHOWCAR")
    era = has(cur.get("era_terms", []))
    if era and not re.search(r"(?<![a-z])" + re.escape(era) + r"(?![a-z])", nar):
        flags.append("ERA_MISMATCH")
    if has(cur.get("modified_terms", [])) and not exempt.get("MODIFIED_RACING_PART"):
        flags.append("MODIFIED_RACING_PART")
    for flag, terms in (cur.get("condition_warn_terms") or {}).items():
        t = has(terms)
        if t and not re.search(r"(?<![a-z])" + re.escape(t[:4]), nar):
            flags.append(flag)
    rf = (info or {}).get("rust_fraction")
    if rf is not None and (cur.get("rust_color") or {}).get("enabled", True) and rf >= float((cur.get("rust_color") or {}).get("threshold", 0.12)) and "rust" not in nar:
        flags.append("POSSIBLE_RUST_COLOR")
    return list(dict.fromkeys(flags))


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def score(c: Candidate, rights: dict[str, Any], info: dict[str, Any] | None, scene: dict[str, Any], *, policy: dict[str, Any],
          trust: float, used: dict[str, Any], prev_hashes: list[dict[str, str]], history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    q = policy["quality"]
    reasons, notes = [], []
    w = int((info or {}).get("width") or c.width or 0)
    h = int((info or {}).get("height") or c.height or 0)
    if rights["status"] not in AUTO_RIGHTS:
        reasons.append(f"rights {rights['status']}: " + "; ".join(rights["reasons"]))
    if info and info.get("error"):
        reasons.append(info["error"])
    if c.media_type == "image" and w and w < q["reject_image_width_below"]:
        reasons.append(f"too small ({w}x{h})")
    if c.media_type == "video" and h and h < q["min_video_height"]:
        reasons.append(f"video below {q['min_video_height']}p ({w}x{h})")
    text = " ".join([c.title, c.description, " ".join(c.tags)])
    cf = policy.get("content_filter", {})
    soft = c.provider in (cf.get("soft_block_providers") or [])  # e.g. YouTube: a clip title is not a description of the footage
    blocked = next((t for t in cf.get("blocked_terms", []) if re.search(r"\b" + re.escape(t) + r"\b", text, re.I)), None)
    if blocked and not soft:
        reasons.append(f"sensitive content ('{blocked}') is never auto-selected")
    elif blocked:
        notes.append(f"metadata mentions '{blocked}' (kept: soft-blocked provider)")
    narration = scene.get("narration", "")
    dmg = next((t for t in cf.get("damage_terms", []) if re.search(r"\b" + re.escape(t) + r"\b", text, re.I)
                and not re.search(r"\b" + re.escape(t[:4]) + r"\w*", narration, re.I)), None)
    if dmg and not soft:
        reasons.append(f"shows '{dmg}', which this scene's narration does not state (visuals must not imply damage or failure)")
    elif dmg:
        notes.append(f"metadata mentions damage word '{dmg}'")
    excl = next((t for t in scene.get("exclude_terms", []) if re.search(r"(?<![a-z])" + re.escape(t) + r"s?(?![a-z])", text, re.I)), None)
    if excl:
        reasons.append(f"wrong context for this topic ('{excl}')")
    if BAD_SIGNALS.search(text):
        reasons.append(f"watermark/logo/screenshot signal in metadata ('{BAD_SIGNALS.search(text).group(0)}')")
    for term in scene.get("must_not_show", []):
        if len(term.split()) <= 2 and re.search(r"\b" + re.escape(term) + r"\b", text, re.I):
            reasons.append(f"shows '{term}', which this scene must not show")
    portrait = (h / w) if w and h else 0.0
    if portrait > 2.0:
        reasons.append(f"extreme portrait orientation ({w}x{h})")
    key = f"{c.provider}:{c.provider_asset_id}"
    if used.get(key, 0) >= q["max_reuse_per_asset"]:
        reasons.append(f"already used {used[key]} times (max {q['max_reuse_per_asset']})")
    ph = (info or {}).get("phash") or {}
    for prev in prev_hashes:
        if ph and prev and hamming(ph["dhash"], prev["dhash"]) <= q["phash_duplicate_distance"]:
            reasons.append("near-duplicate of media used in an adjacent scene")
            break
    rel = relevance(c, scene)
    if rel == 0:
        reasons.append("none of the scene's subjects appears in the asset's own title, description or categories")
    elif rel == BROAD_RELEVANCE and not subject_hits(c, scene):
        notes.append(f"broad match: shows '{broad_hits(c, scene)[0]}' (real footage preferred over an AI image)")
    ptext = primary_text(c, int(scene.get("_top_tags", 4)))
    words_tt = _tokens(ptext) | {w for w in WORD.findall(ptext.lower())}
    anchors = scene.get("context_anchors") or []
    if anchors and not any(_full_phrase(a, words_tt) for a in anchors):
        reasons.append("no topic context in title/tags (e.g. car, vehicle, brake disc): single words like rotor, hub, drum, pedal or wheel also describe unrelated things")
    prefer = scene.get("action_prefer") or []
    primary = scene.get("action_primary_prefer") or prefer
    if not prefer:
        action = 0.5
    elif any(_full_phrase(p, words_tt) for p in primary):
        action = 1.0  # shows what the narration is doing first (e.g. pedal feel -> pedal/driver)
    elif any(_full_phrase(p, words_tt) for p in prefer):
        action = 0.5  # matches a secondary action in the narration
    else:
        action = 0.0
    res = min(1.0, (w * h) / (1920 * 1080)) if w and h else 0.3
    aspect = (w / h) if w and h else 16 / 9
    aspect_fit = max(0.0, 1 - abs(aspect - 16 / 9) / (16 / 9))
    if w and w < q["min_image_width"] and c.media_type == "image":
        notes.append(f"below preferred width {q['min_image_width']}")
    dur_fit = 1.0
    if c.media_type == "video" and c.duration and scene.get("duration"):
        dur_fit = min(1.0, c.duration / max(1.0, scene["duration"]))
        if dur_fit < 0.6:
            notes.append(f"clip {c.duration:.1f}s is shorter than the scene ({scene['duration']:.1f}s); would need a recorded loop")
    flags = curation_flags(text, scene.get("narration", ""), policy, info, video_text=scene.get("_video_text", ""))
    cur = policy.get("curation") or {}
    pens = cur.get("penalties") or {}
    rep = cur.get("repetition") or {}
    for prev in (history or [])[-int(rep.get("window", 3)):]:
        if ph and prev.get("phash") and hamming(ph["dhash"], prev["phash"]["dhash"]) <= int(rep.get("composition_phash_distance", 12)):
            flags.append("REPEATED_COMPOSITION")
        if _jaccard(c.tags, prev.get("tags", [])) >= float(rep.get("same_family_jaccard", 0.6)):
            flags.append("SAME_PHOTO_FAMILY")
    if history and c.creator and history[-1].get("creator") == c.creator:
        flags.append("SAME_CREATOR_AS_PREVIOUS")
    family_uses = sum(1 for prev in (history or []) if prev.get("creator") == c.creator and c.creator
                      and _jaccard(c.tags, prev.get("tags", [])) >= float(rep.get("same_family_jaccard", 0.6)))
    if family_uses >= int(rep.get("family_video_max", 2)):
        flags.append("PHOTO_FAMILY_OVERUSED")  # the same photo series already appears this many times in the video
    flags = list(dict.fromkeys(flags))
    if flags:
        notes.append("flagged for human review: " + ", ".join(flags))
    bonus = float((policy.get("provider_priority") or {}).get("score_bonus", {}).get(f"{c.provider}:{c.media_type}",
                  (policy.get("provider_priority") or {}).get("score_bonus", {}).get("ai_image" if c.origin == "ai_generated" else c.provider, 0.0)))
    pen_map = {"PROMINENT_BRAND": pens.get("VISIBLE_MAKE_MODEL", 0.2), "REPEATED_COMPOSITION": rep.get("composition_penalty", 0.15),
               "SAME_PHOTO_FAMILY": rep.get("same_family_penalty", 0.1), "SAME_CREATOR_AS_PREVIOUS": rep.get("same_creator_penalty", 0.05),
               "PHOTO_FAMILY_OVERUSED": rep.get("family_overuse_penalty", 0.25)}
    brand_pen = sum(float(pens.get(f, pen_map.get(f, 0.0))) for f in flags)
    act = cur.get("action") or {}
    action_part = float(act.get("weight", 0.2)) * action - (float(act.get("miss_penalty", 0.1)) if prefer and action == 0 else 0.0)
    if c.media_type == "image" and (c.raw_metadata or {}).get("below_preferred_width"):
        notes.append("below the preferred 1600 px width (largest size this API key can download)")
    rights_w = 1.0 if rights["status"] == "approved" else 0.9
    media_pref = scene.get("preferred_media", [])
    kind = "video" if c.media_type == "video" else ("ai_image" if c.origin == "ai_generated" else "image")
    pref = 1.0 - (media_pref.index(kind) * 0.08 if kind in media_pref else 0.4)
    reuse_pen = 0.15 * used.get(key, 0)
    total = round(0.40 * rel + 0.15 * res + 0.10 * aspect_fit + 0.10 * trust + 0.10 * rights_w + 0.10 * pref + 0.05 * dur_fit - reuse_pen + bonus
                  - brand_pen + action_part, 4)
    return {"score": total if not reasons else 0.0, "rejected": bool(reasons), "reasons": reasons, "notes": notes, "flags": flags,
            "parts": {"relevance": rel, "action_match": action, "resolution": round(res, 3), "aspect": round(aspect_fit, 3), "trust": trust, "rights": rights_w,
                      "preference": round(pref, 3), "duration_fit": round(dur_fit, 3), "reuse_penalty": reuse_pen, "curation_penalty": round(brand_pen, 3)}}