"""Topic discovery, ranking and de-duplication.

Honesty rules:
- Search volume is never estimated. With the YouTube Data API we only report what the API
  returns (result titles, publish dates, public view/like/comment counts, channel subscriber
  counts when public) and derive clearly labeled *proxies* from them.
- Without an API key, topics come from a curated list and are labeled "no measured demand".
"""

from __future__ import annotations

import json
import logging
import math
import re
import statistics
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

from .net import get_json

log = logging.getLogger("ytf.topics")
YT_API = "https://www.googleapis.com/youtube/v3"

STOPWORDS = {
    "a", "an", "the", "my", "your", "is", "are", "why", "what", "how", "to", "do", "does", "of", "in", "on",
    "for", "and", "or", "it", "keeps", "keep", "car", "cars", "vehicle", "when", "after", "with", "i", "you",
    "can", "will", "be", "this", "that", "fix", "causes", "cause", "signs", "symptoms", "test", "testing",
}
SYNONYMS = {
    "dies": "dead", "dying": "dead", "die": "dead", "drains": "drain", "draining": "drain", "drained": "drain",
    "overnight": "overnight", "batteries": "battery", "alternators": "alternator", "wont": "nostart",
    "won't": "nostart", "start": "start", "starting": "start", "parasitic": "drain",
}
EVERGREEN_HINTS = ("why", "how", "what causes", "won't", "keeps", "symptoms", "signs", "test", "noise", "light", "smell", "leak")
TIME_SENSITIVE = ("2024", "2025", "2026", "recall", "news", "review", "vs", "best", "top 10", "unboxing")


def topic_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    out = set()
    for w in words:
        w = SYNONYMS.get(w, w)
        if w not in STOPWORDS and len(w) > 1:
            out.add(w)
    return out


def similarity(a: str, b: str) -> float:
    ta, tb = topic_tokens(a), topic_tokens(b)
    jac = len(ta & tb) / max(1, len(ta | tb))
    seq = SequenceMatcher(None, sorted(ta), sorted(tb)).ratio()  # word-level, not character-level
    return max(jac, seq * 0.9)


def find_duplicates(candidate: str, existing: list[tuple[str, str]], threshold: float = 0.62) -> list[dict[str, Any]]:
    """existing: (identifier, title/question). Returns matches at or above threshold, best first."""
    hits = []
    for ident, text in existing:
        score = similarity(candidate, text)
        if score >= threshold:
            hits.append({"id": ident, "text": text, "similarity": round(score, 3)})
    return sorted(hits, key=lambda h: -h["similarity"])


def dedupe_candidates(candidates: list["TopicCandidate"], threshold: float = 0.62) -> list["TopicCandidate"]:
    kept: list[TopicCandidate] = []
    for cand in sorted(candidates, key=lambda c: -c.score):
        if any(similarity(cand.question, k.question) >= threshold for k in kept):
            continue
        kept.append(cand)
    return kept


def existing_topics(root: Path) -> list[tuple[str, str]]:
    """Titles already produced or in progress: content/*.json and projects/*/topic.json."""
    out: list[tuple[str, str]] = []
    for path in sorted((root / "content").glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append((f"content/{path.name}", str(data.get("title", ""))))
        except (OSError, json.JSONDecodeError):
            continue
    for path in sorted((root / "projects").glob("*/topic.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append((f"projects/{path.parent.name}", str(data.get("question", ""))))
        except (OSError, json.JSONDecodeError):
            continue
    return out


@dataclass
class TopicCandidate:
    question: str
    source: str  # "youtube_api" | "curated"
    score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def evergreen_score(question: str) -> float:
    q = question.lower()
    score = 0.5
    if any(h in q for h in EVERGREEN_HINTS):
        score += 0.3
    if any(h in q for h in TIME_SENSITIVE):
        score -= 0.4
    return max(0.0, min(1.0, score))


# ---------------------------------------------------------------- curated fallback

def load_curated(path: Path) -> list[TopicCandidate]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for item in data["topics"]:
        ev = evergreen_score(item["question"])
        useful = float(item.get("usefulness", 0.5))
        out.append(
            TopicCandidate(
                question=item["question"],
                source="curated",
                score=round(0.5 * ev + 0.5 * useful, 3),
                score_breakdown={"evergreen": ev, "usefulness_editorial": useful},
                evidence={"demand": "not measured (curated list, no API data)", "category": item.get("category", "")},
                notes=["Curated topic: search demand and competition were NOT measured. Add YOUTUBE_API_KEY for measured signals."],
            )
        )
    return out


# ---------------------------------------------------------------- YouTube Data API

def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def youtube_search(query: str, api_key: str, fetch: Callable[[str], Any] = get_json, max_results: int = 25) -> dict[str, Any]:
    """search.list (100 quota units) + videos.list (1) + channels.list (1). Returns raw observed data."""
    params = urllib.parse.urlencode({"part": "snippet", "q": query, "type": "video", "maxResults": max_results, "relevanceLanguage": "en", "key": api_key})
    search = fetch(f"{YT_API}/search?{params}")
    ids = [item["id"]["videoId"] for item in search.get("items", []) if item.get("id", {}).get("videoId")]
    videos: list[dict[str, Any]] = []
    channels: dict[str, Any] = {}
    if ids:
        vparams = urllib.parse.urlencode({"part": "snippet,statistics", "id": ",".join(ids), "key": api_key})
        videos = fetch(f"{YT_API}/videos?{vparams}").get("items", [])
        ch_ids = sorted({v["snippet"]["channelId"] for v in videos})
        if ch_ids:
            cparams = urllib.parse.urlencode({"part": "statistics", "id": ",".join(ch_ids[:50]), "key": api_key})
            for ch in fetch(f"{YT_API}/channels?{cparams}").get("items", []):
                channels[ch["id"]] = ch.get("statistics", {})
    return {"query": query, "total_results_reported": search.get("pageInfo", {}).get("totalResults"), "videos": videos, "channels": channels}


def score_youtube_result(question: str, raw: dict[str, Any], now: datetime | None = None) -> TopicCandidate:
    now = now or datetime.now(timezone.utc)
    rows = []
    for v in raw.get("videos", []):
        stats = v.get("statistics", {})
        if "viewCount" not in stats:
            continue
        published = _parse_time(v["snippet"]["publishedAt"])
        age_days = max(1.0, (now - published).total_seconds() / 86400)
        ch = raw.get("channels", {}).get(v["snippet"]["channelId"], {})
        subs = None if ch.get("hiddenSubscriberCount") else (int(ch["subscriberCount"]) if "subscriberCount" in ch else None)
        rows.append({
            "title": v["snippet"]["title"],
            "video_id": v["id"],
            "published": v["snippet"]["publishedAt"],
            "age_days": round(age_days),
            "views": int(stats["viewCount"]),
            "likes": int(stats["likeCount"]) if "likeCount" in stats else None,
            "comments": int(stats["commentCount"]) if "commentCount" in stats else None,
            "views_per_day": int(stats["viewCount"]) / age_days,
            "channel_subscribers": subs,
            "title_similarity": round(similarity(question, v["snippet"]["title"]), 3),
        })
    notes = ["Demand/competition values are proxies derived from public YouTube results, not search volume."]
    if not rows:
        return TopicCandidate(question, "youtube_api", 0.0, {}, {"observed_videos": 0}, notes + ["No videos with public statistics returned."])

    vpd = [r["views_per_day"] for r in rows]
    old = [r for r in rows if r["age_days"] >= 730]
    median_vpd = statistics.median(vpd)
    old_share = len(old) / len(rows)
    old_vpd = statistics.median([r["views_per_day"] for r in old]) if old else 0.0
    subs = [r["channel_subscribers"] for r in rows if r["channel_subscribers"] is not None]
    median_subs = statistics.median(subs) if subs else None
    close_matches = sum(1 for r in rows if r["title_similarity"] >= 0.5)
    engagement = [((r["likes"] or 0) + (r["comments"] or 0)) / r["views"] for r in rows if r["views"] > 0 and r["likes"] is not None]

    # normalized 0..1 components (log scales; constants documented in README)
    demand = min(1.0, math.log10(1 + median_vpd) / 3.0)  # ~1000 views/day across top results -> 1.0
    evergreen_obs = min(1.0, old_share * 0.6 + min(1.0, math.log10(1 + old_vpd) / 2.5) * 0.4)
    competition = 0.5 if median_subs is None else min(1.0, math.log10(1 + median_subs) / 6.5)  # ~3M subs -> 1.0
    saturation = min(1.0, close_matches / 15)
    ev_text = evergreen_score(question)
    score = 0.35 * demand + 0.25 * evergreen_obs + 0.15 * ev_text + 0.15 * (1 - competition) + 0.10 * (1 - saturation)
    breakdown = {
        "demand_proxy": round(demand, 3),
        "evergreen_observed": round(evergreen_obs, 3),
        "evergreen_text": round(ev_text, 3),
        "competition_proxy": round(competition, 3),
        "title_saturation": round(saturation, 3),
    }
    evidence = {
        "observed_videos": len(rows),
        "median_views_per_day": round(median_vpd, 1),
        "share_older_than_2y": round(old_share, 3),
        "median_views_per_day_older_than_2y": round(old_vpd, 1),
        "median_channel_subscribers": median_subs,
        "close_title_matches": close_matches,
        "median_engagement_rate": round(statistics.median(engagement), 4) if engagement else None,
        "api_total_results_reported": raw.get("total_results_reported"),
        "top_videos": sorted(rows, key=lambda r: -r["views"])[:5],
    }
    if median_subs is None:
        notes.append("Channel subscriber counts were hidden or unavailable; competition proxy set to neutral 0.5.")
    return TopicCandidate(question, "youtube_api", round(score, 3), breakdown, evidence, notes)


def discover(root: Path, *, api_key: str = "", seeds: list[str] | None = None, max_searches: int = 10, fetch: Callable[[str], Any] = get_json) -> dict[str, Any]:
    curated = load_curated(root / "data" / "curated_topics.json")
    existing = existing_topics(root)
    if api_key:
        queries = (seeds or [c.question for c in curated])[:max_searches]
        candidates = []
        for q in queries:
            try:
                candidates.append(score_youtube_result(q, youtube_search(q, api_key, fetch)))
            except Exception as exc:  # noqa: BLE001 - one failed query must not end the run
                log.warning("YouTube query failed for %r: %s", q, exc)
        mode = "youtube_api"
        quota = len(queries) * 102
    else:
        candidates = curated
        mode = "curated_fallback"
        quota = 0
    ranked = dedupe_candidates(candidates)
    for cand in ranked:
        dups = find_duplicates(cand.question, existing)
        if dups:
            cand.notes.append(f"Near-duplicate of existing work: {dups[0]['id']} ({dups[0]['similarity']})")
            cand.evidence["duplicates"] = dups
    ranked.sort(key=lambda c: (bool(c.evidence.get("duplicates")), -c.score))
    return {
        "mode": mode,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "estimated_quota_units": quota,
        "disclaimer": "No search volume is estimated. API mode reports observed public statistics and derived proxies; curated mode has no demand data.",
        "candidates": [c.to_json() for c in ranked],
    }
