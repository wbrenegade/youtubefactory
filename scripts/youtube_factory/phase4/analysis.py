"""Per-video metrics, outlier scoring, topic clustering and the transparent 0-100 opportunity score.

Nothing here estimates search volume. Every number is either an observed public statistic
(views, likes, comments, subscribers, channel totals, publish date, duration) or an explicit
arithmetic function of those numbers. Missing statistics stay None and are excluded from the
calculations that need them; they are never filled with guesses.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from .taxonomy import Concept, classify, has_diagnostic_intent, is_off_topic, is_vehicle_specific, normalize

# ---------------------------------------------------------------- explicit constants (also written to the output)
THRESHOLDS = {
    "recent_days": 365,               # "recent" video
    "replacement_days": 730,          # a strong video newer than this counts as a recent replacement
    "old_days": 730,                  # "old" video for evergreen evidence
    "stale_leader_days": 1095,        # leaders this old with few replacements = opportunity
    "strong_views_per_day": 50,       # strong competing video: >= 50 views/day AND >= 50k views
    "strong_min_views": 50_000,
    "recent_demand_views_per_day": 30,
    "old_earning_views_per_day": 10,
    "outlier_min_views": 10_000,      # below this a video cannot be an outlier (tiny-channel noise)
    "outlier_flag": 0.5,
    "big_channel_subscribers": 1_000_000,
    "small_channel_subscribers": 100_000,
    "small_channel_min_views": 20_000,
    "short_max_seconds": 60,
    "min_supporting_videos": 3,
    "top_n_for_sums": 10,
}
WEIGHTS = {"demand": 30, "recent": 20, "outlier": 15, "competition": 15, "evergreen": 10, "relevance": 10}
PENALTIES = {"duplicate": 40, "related": 8}
SPECIFICITY_FACTOR = {1: 0.5, 2: 0.8, 3: 1.0, 4: 1.0}


# ---------------------------------------------------------------- small helpers

def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def log_scale(x: float | None, lo: float, hi: float) -> float:
    """0 at x <= lo, 1 at x >= hi, logarithmic in between. None -> 0."""
    if x is None or x <= lo:
        return 0.0
    if x >= hi:
        return 1.0
    return (math.log10(x) - math.log10(lo)) / (math.log10(hi) - math.log10(lo)) if lo > 0 else clamp(math.log10(1 + x) / math.log10(1 + hi))


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def age_days(published_at: str | datetime, now: datetime) -> float:
    """Days since publication, floored at 1 day so a same-day video does not divide by zero."""
    published = parse_time(published_at) if isinstance(published_at, str) else published_at
    return max(1.0, (now - published).total_seconds() / 86400.0)


def views_per_day(views: int | None, age: float) -> float | None:
    return None if views is None else views / max(1.0, age)


def parse_duration(iso: str | None) -> int | None:
    """ISO-8601 duration (PT1H2M3S, P1DT2H) -> seconds."""
    if not iso:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso)
    if not m:
        return None
    d, h, mi, s = (int(g) if g else 0 for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def subscriber_count(channel: dict[str, Any] | None) -> int | None:
    """None when the channel hides its count, the count is missing, or the channel was not returned."""
    stats = (channel or {}).get("statistics", {})
    if stats.get("hiddenSubscriberCount") or "subscriberCount" not in stats:
        return None
    return _int(stats.get("subscriberCount"))


# ---------------------------------------------------------------- per-video rows

def video_row(item: dict[str, Any], channel: dict[str, Any] | None, now: datetime, queries: list[str]) -> dict[str, Any]:
    sn, st, cd = item.get("snippet", {}), item.get("statistics", {}), item.get("contentDetails", {})
    cstats = (channel or {}).get("statistics", {})
    views, likes, comments = _int(st.get("viewCount")), _int(st.get("likeCount")), _int(st.get("commentCount"))
    subs = subscriber_count(channel)
    ch_videos, ch_views = _int(cstats.get("videoCount")), _int(cstats.get("viewCount"))
    age = age_days(sn["publishedAt"], now)
    vpd = views_per_day(views, age)
    ch_avg = (ch_views / ch_videos) if ch_views is not None and ch_videos else None
    duration = parse_duration(cd.get("duration"))
    title = sn.get("title", "")
    desc = sn.get("description", "") or ""
    thumbs = sn.get("thumbnails", {})
    thumb = next((thumbs[k]["url"] for k in ("maxres", "high", "medium", "default") if k in thumbs), None)
    lang = (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "").lower()
    is_short = (duration is not None and duration <= THRESHOLDS["short_max_seconds"]) or ("#short" in (title + " " + desc[:300]).lower() and (duration or 0) <= 180)
    return {
        "video_id": item["id"],
        "url": f"https://www.youtube.com/watch?v={item['id']}",
        "title": title,
        "channel_id": sn.get("channelId"),
        "channel_title": sn.get("channelTitle"),
        "published_at": sn.get("publishedAt"),
        "view_count": views,
        "like_count": likes,
        "comment_count": comments,
        "duration_seconds": duration,
        "description": desc[:500],
        "thumbnail_url": thumb,
        "language": lang or None,
        "channel_subscribers": subs,
        "channel_subscribers_hidden": bool(cstats.get("hiddenSubscriberCount")),
        "channel_video_count": ch_videos,
        "channel_total_views": ch_views,
        "age_days": round(age, 1),
        "views_per_day": None if vpd is None else round(vpd, 2),
        "views_per_month": None if vpd is None else round(vpd * 30.44, 1),
        "views_per_subscriber": round(views / subs, 3) if views is not None and subs else None,
        "channel_avg_views_per_video": round(ch_avg, 1) if ch_avg is not None else None,
        "views_vs_channel_avg": round(views / ch_avg, 3) if views is not None and ch_avg else None,
        "engagement_rate": round((likes + comments) / views, 5) if views and likes is not None and comments is not None else None,
        "is_short": is_short,
        "is_recent": age <= THRESHOLDS["recent_days"],
        "vehicle_specific": is_vehicle_specific(title),
        "diagnostic_intent": has_diagnostic_intent(title),
        "search_queries": sorted(set(queries)),
    }


def outlier_score(row: dict[str, Any], peer_median_vpd: float | None) -> dict[str, Any]:
    """Mean of the available signals (each 0..1, log scale):
    - views / subscribers           (1x -> 0, 30x -> 1)  skipped when subscribers hidden/missing
    - views / channel's avg per video (1x -> 0, 10x -> 1) skipped when channel totals missing
    - views/day / topic-peer median  (1x -> 0, 10x -> 1) age-normalized comparison within the topic
    Videos under outlier_min_views score 0 (a 40-subscriber channel with 400 views is not a signal)."""
    signals: dict[str, float] = {}
    if row.get("views_per_subscriber") is not None:
        signals["vs_subscribers"] = round(log_scale(row["views_per_subscriber"], 1, 30), 3)
    if row.get("views_vs_channel_avg") is not None:
        signals["vs_channel_average"] = round(log_scale(row["views_vs_channel_avg"], 1, 10), 3)
    if peer_median_vpd and row.get("views_per_day") is not None:
        signals["vs_topic_peers"] = round(log_scale(row["views_per_day"] / peer_median_vpd, 1, 10), 3)
    if not signals:
        return {"score": None, "signals": {}, "note": "no usable signals"}
    if (row.get("view_count") or 0) < THRESHOLDS["outlier_min_views"]:
        return {"score": 0.0, "signals": signals, "note": f"below {THRESHOLDS['outlier_min_views']} views"}
    return {"score": round(sum(signals.values()) / len(signals), 3), "signals": signals}


# ---------------------------------------------------------------- clustering

def assign_clusters(rows: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Concept], dict[str, int]]:
    """Group usable rows by their single most specific concept. Returns clusters, concepts, exclusion counts."""
    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    concepts: dict[str, Concept] = {}
    excluded = {"short": 0, "off_topic": 0, "non_english": 0, "no_statistics": 0, "unclassified": 0}
    for row in rows:
        reason = exclusion_reason(row)
        if reason:
            excluded[reason] += 1
            row["excluded"] = reason
            continue
        match = classify(row["title"])
        if match is None:
            excluded["unclassified"] += 1
            row["excluded"] = "unclassified"
            continue
        row["topic_id"] = match.concept.id
        row["matched_phrase"] = match.phrase
        concepts[match.concept.id] = match.concept
        clusters[match.concept.id].append(row)
    return dict(clusters), concepts, excluded


def exclusion_reason(row: dict[str, Any]) -> str | None:
    if row.get("view_count") is None:
        return "no_statistics"
    if row.get("is_short"):
        return "short"
    lang = row.get("language")
    if lang and not lang.startswith("en"):
        return "non_english"
    letters = [ch for ch in row["title"] if ch.isalpha()]
    if letters and sum(not ch.isascii() for ch in letters) / len(letters) > 0.3:
        return "non_english"
    if is_off_topic(row["title"]):
        return "off_topic"
    return None


# ---------------------------------------------------------------- cluster metrics

def _top(values: list[float], n: int) -> list[float]:
    return sorted(values, reverse=True)[:n]


def cluster_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    T = THRESHOLDS
    vpds = [r["views_per_day"] for r in rows]
    peer_median = statistics.median(vpds) if vpds else None
    for r in rows:
        r["outlier"] = outlier_score(r, peer_median)
    strong = [r for r in rows if r["views_per_day"] >= T["strong_views_per_day"] and r["view_count"] >= T["strong_min_views"]]
    recent = [r for r in rows if r["age_days"] <= T["recent_days"]]
    recent_demand = [r for r in recent if r["views_per_day"] >= T["recent_demand_views_per_day"]]
    replacements = [r for r in strong if r["age_days"] <= T["replacement_days"]]
    by_views = sorted(rows, key=lambda r: -r["view_count"])
    leaders = by_views[:3]
    leader_age = statistics.median([r["age_days"] for r in leaders]) if leaders else None
    top5 = by_views[:5]
    known = [r for r in top5 if r["channel_subscribers"] is not None]
    big_share = (sum(r["channel_subscribers"] >= T["big_channel_subscribers"] for r in known) / len(known)) if known else None
    small_wins = [
        r for r in rows if r["view_count"] >= T["small_channel_min_views"] and (
            (r["channel_subscribers"] is not None and r["channel_subscribers"] < T["small_channel_subscribers"] and (r["views_per_subscriber"] or 0) >= 2)
            or (r["channel_subscribers"] is None and (r["views_vs_channel_avg"] or 0) >= 5)
        )
    ]
    outliers = [r for r in rows if (r["outlier"]["score"] or 0) >= T["outlier_flag"]]
    old = [r for r in rows if r["age_days"] >= T["old_days"]]
    old_earning = [r for r in old if r["views_per_day"] >= T["old_earning_views_per_day"]]
    if leader_age is None or not strong:
        stale = 0.0
    elif leader_age >= T["stale_leader_days"] and len(replacements) <= 1:
        stale = 1.0
    elif leader_age >= T["replacement_days"] and len(replacements) <= 2:
        stale = 0.5
    else:
        stale = 0.0
    channels: dict[str, dict[str, Any]] = {}
    for r in rows:
        ch = channels.setdefault(r["channel_id"], {"channel_id": r["channel_id"], "channel_title": r["channel_title"], "subscribers": r["channel_subscribers"], "videos": 0, "views": 0, "views_per_day": 0.0})
        ch["videos"] += 1
        ch["views"] += r["view_count"]
        ch["views_per_day"] = round(ch["views_per_day"] + r["views_per_day"], 1)
    eng = [r["engagement_rate"] for r in rows if r["engagement_rate"] is not None]
    newest_strong = min((r["age_days"] for r in strong), default=None)
    return {
        "supporting_videos": len(rows),
        "competing_channels": len(channels),
        "sum_views_per_day_top10": round(sum(_top(vpds, T["top_n_for_sums"])), 1),
        "median_views_per_day": round(peer_median, 1) if peer_median is not None else None,
        "max_views_per_day": round(max(vpds), 1) if vpds else None,
        "videos_100k_plus": sum(r["view_count"] >= 100_000 for r in rows),
        "strong_competing_videos": len(strong),
        "recent_videos": len(recent),
        "recent_videos_with_demand": len(recent_demand),
        "recent_views_per_day_top10": round(sum(_top([r["views_per_day"] for r in recent], T["top_n_for_sums"])), 1),
        "multiple_recent_videos_show_demand": len(recent_demand) >= 2,
        "strong_recent_replacements": len(replacements),
        "leader_ages_days": [round(r["age_days"]) for r in leaders],
        "leader_median_age_days": round(leader_age) if leader_age is not None else None,
        "newest_strong_video_age_days": round(newest_strong) if newest_strong is not None else None,
        "big_channel_share_top5": round(big_share, 3) if big_share is not None else None,
        "top5_subscriber_counts_known": len(known),
        "stale_leaders": stale,
        "small_channel_wins": len(small_wins),
        "outlier_videos": len(outliers),
        "top_outlier_score": max((r["outlier"]["score"] or 0) for r in rows) if rows else 0.0,
        "old_videos": len(old),
        "old_videos_still_earning": len(old_earning),
        "generic_title_share": round(sum(not r["vehicle_specific"] for r in rows) / len(rows), 3) if rows else 0.0,
        "diagnostic_title_share": round(sum(r["diagnostic_intent"] for r in rows) / len(rows), 3) if rows else 0.0,
        "median_engagement_rate": round(statistics.median(eng), 5) if eng else None,
        "hidden_subscriber_videos": sum(r["channel_subscribers"] is None for r in rows),
        "top_channels": sorted(channels.values(), key=lambda c: -c["views"])[:5],
    }


# ---------------------------------------------------------------- opportunity score

def score_components(m: dict[str, Any], concept: Concept) -> dict[str, Any]:
    """Six explicit components; each records its inputs so the number can be re-derived by hand."""
    T, W = THRESHOLDS, WEIGHTS
    confidence = clamp(m["supporting_videos"] / 4)
    demand_flow = log_scale(m["sum_views_per_day_top10"], 10, 20_000)
    demand = W["demand"] * confidence * (0.7 * demand_flow + 0.3 * clamp(m["videos_100k_plus"] / 5))

    recent_flow = log_scale(m["recent_views_per_day_top10"], 5, 3_000)
    recent = W["recent"] * (0.6 * recent_flow + 0.4 * clamp(m["recent_videos_with_demand"] / 3))

    outlier = W["outlier"] * (0.6 * m["top_outlier_score"] + 0.4 * clamp(m["outlier_videos"] / 3))

    big = 0.5 if m["big_channel_share_top5"] is None else m["big_channel_share_top5"]
    demand_presence = clamp(m["sum_views_per_day_top10"] / 200)
    competition_raw = 0.30 * (1 - big) + 0.25 * m["stale_leaders"] + 0.25 * clamp(m["small_channel_wins"] / 2) + 0.20 * (1 - clamp(m["strong_competing_videos"] / 12))
    competition = W["competition"] * competition_raw * demand_presence

    old_share = (m["old_videos_still_earning"] / m["supporting_videos"]) if m["supporting_videos"] else 0.0
    evergreen = W["evergreen"] * (0.4 * clamp(old_share / 0.4) + 0.3 * m["generic_title_share"] + 0.3 * concept.evergreen)

    spec = SPECIFICITY_FACTOR[concept.specificity]
    relevance = W["relevance"] * (0.6 * concept.channel_fit * spec + 0.4 * m["diagnostic_title_share"])

    return {
        "demand_evidence": {"points": round(demand, 2), "max": W["demand"], "inputs": {
            "sum_views_per_day_top10": m["sum_views_per_day_top10"], "flow_scaled(10..20000 log)": round(demand_flow, 3),
            "videos_100k_plus": m["videos_100k_plus"], "evidence_confidence(n/4)": round(confidence, 3)}},
        "recent_performance": {"points": round(recent, 2), "max": W["recent"], "inputs": {
            "recent_views_per_day_top10": m["recent_views_per_day_top10"], "flow_scaled(5..3000 log)": round(recent_flow, 3),
            "recent_videos_with_demand": m["recent_videos_with_demand"], "recent_days": T["recent_days"]}},
        "outlier_strength": {"points": round(outlier, 2), "max": W["outlier"], "inputs": {
            "top_outlier_score": m["top_outlier_score"], "outlier_videos": m["outlier_videos"]}},
        "competition_opportunity": {"points": round(competition, 2), "max": W["competition"], "inputs": {
            "big_channel_share_top5": m["big_channel_share_top5"], "stale_leaders": m["stale_leaders"],
            "small_channel_wins": m["small_channel_wins"], "strong_competing_videos": m["strong_competing_videos"],
            "demand_presence(sum_vpd/200)": round(demand_presence, 3)}},
        "evergreen_value": {"points": round(evergreen, 2), "max": W["evergreen"], "inputs": {
            "old_videos_still_earning_share": round(old_share, 3), "generic_title_share": m["generic_title_share"],
            "concept_evergreen_editorial": concept.evergreen}},
        "channel_relevance": {"points": round(relevance, 2), "max": W["relevance"], "inputs": {
            "concept_channel_fit_editorial": concept.channel_fit, "specificity": concept.specificity,
            "specificity_factor": spec, "diagnostic_title_share": m["diagnostic_title_share"]}},
    }


def total_score(components: dict[str, Any], overlap_status: str) -> tuple[float, float]:
    raw = sum(c["points"] for c in components.values())
    penalty = PENALTIES.get(overlap_status, 0)
    return round(clamp(raw - penalty, 0, 100), 1), penalty


def freshness_label(m: dict[str, Any]) -> str:
    n = m["newest_strong_video_age_days"]
    if n is None:
        return "no strong videos yet" + (" (recent uploads exist)" if m["recent_videos"] else "")
    if n <= THRESHOLDS["recent_days"]:
        return f"active: newest strong video is {n} days old"
    return f"aging: newest strong video is {n / 365:.1f} years old"


def difficulty_label(m: dict[str, Any]) -> str:
    big = m["big_channel_share_top5"] or 0
    if m["strong_competing_videos"] >= 10 or big >= 0.6:
        return "high"
    if m["strong_competing_videos"] >= 4 or big >= 0.3:
        return "medium"
    return "low"


def reasons(m: dict[str, Any], comps: dict[str, Any]) -> list[str]:
    out = []
    if m["sum_views_per_day_top10"] >= 500:
        out.append(f"Observed demand: top videos earn ~{m['sum_views_per_day_top10']:,.0f} views/day combined.")
    if m["multiple_recent_videos_show_demand"]:
        out.append(f"{m['recent_videos_with_demand']} videos from the last 12 months each earn >= {THRESHOLDS['recent_demand_views_per_day']} views/day.")
    if m["stale_leaders"] >= 1:
        out.append(f"The most-viewed videos are old (median {m['leader_median_age_days'] / 365:.1f} y) with {m['strong_recent_replacements']} strong replacement(s) in the last 2 years.")
    elif m["stale_leaders"] >= 0.5:
        out.append("Leading videos are 2+ years old with few strong recent replacements.")
    if m["small_channel_wins"]:
        out.append(f"{m['small_channel_wins']} small-channel video(s) got disproportionate views, so new channels can rank here.")
    if m["outlier_videos"]:
        out.append(f"{m['outlier_videos']} outlier video(s) outperform their channel size or topic peers.")
    if m["big_channel_share_top5"] is not None and m["big_channel_share_top5"] <= 0.2:
        out.append("The top results are not dominated by 1M+ subscriber channels.")
    if not out:
        out.append("Weak evidence: limited observed demand or opportunity signals.")
    return out
