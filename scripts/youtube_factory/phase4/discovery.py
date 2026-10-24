"""`factory.py discover-topics`: search -> details -> metrics -> clusters -> scores -> outputs.

Outputs (data/): topic_candidates.json, topic_candidates.csv, topic_report.md, topic_videos.json
(every analyzed video with its metrics) and discovery_runs.json (quota ledger per run).
Search volume is never estimated; see DISCLAIMER.
"""

from __future__ import annotations

import csv
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import analysis
from .catalog import scan_catalog, overlap
from .youtube_api import DAILY_DEFAULT_QUOTA, DiscoveryClient, QuotaExceeded, Transport, YouTubeApiError

SCHEMA = "ytf.topic_candidates.v4"
DISCLAIMER = (
    "The YouTube Data API does not report keyword search volume, and none is estimated here. "
    "Demand evidence is the observed views/day of public videos returned for the seed searches; "
    "every other metric is arithmetic on public statistics. Missing statistics are left empty, never guessed."
)


class DiscoveryRefused(RuntimeError):
    pass


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_seeds(path: Path) -> tuple[list[dict[str, str]], int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    seen, seeds = set(), []
    for s in data["seeds"]:
        key = s["query"].strip().lower()
        if key not in seen:  # never run an identical search twice in one run
            seen.add(key)
            seeds.append({"area": s["area"], "query": s["query"].strip()})
    return seeds, int(data.get("max_results_per_search", 50))


def compact(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": row["title"], "channel": row["channel_title"], "url": row["url"], "views": row["view_count"],
        "age_days": round(row["age_days"]), "views_per_day": row["views_per_day"], "subscribers": row["channel_subscribers"],
        "outlier_score": row["outlier"]["score"], "published_at": row["published_at"],
    }


def build_candidates(rows: list[dict[str, Any]], catalog: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    clusters, concepts, excluded = analysis.assign_clusters(rows)
    out = []
    for topic_id, members in clusters.items():
        concept = concepts[topic_id]
        m = analysis.cluster_metrics(members)
        comps = analysis.score_components(m, concept)
        ov = overlap(topic_id, [concept.label, concept.working_title, concept.question], catalog)
        total, penalty = analysis.total_score(comps, ov["status"])
        ineligible = []
        if ov["status"] == "duplicate":
            ineligible.append("already covered by an existing channel video/project (" + ", ".join(x["catalog_id"] for x in ov["matches"] if x["level"] == "duplicate") + ")")
        if concept.specificity == 1:
            ineligible.append("too broad for one video (generic bucket); pick a specific problem inside it")
        if m["supporting_videos"] < analysis.THRESHOLDS["min_supporting_videos"]:
            ineligible.append(f"thin evidence: {m['supporting_videos']} supporting video(s)")
        phrases = Counter(r["matched_phrase"] for r in members)
        queries = Counter(q for r in members for q in r["search_queries"])
        top_channels = m.pop("top_channels")
        out.append({
            "topic_id": topic_id,
            "topic": concept.label,
            "working_title": concept.working_title,
            "question": concept.question,
            "category": concept.category,
            "kind": concept.kind,
            "specificity": concept.specificity,
            "score": total,
            "score_before_penalty": round(sum(c["points"] for c in comps.values()), 1),
            "penalty": penalty,
            "components": comps,
            "eligible": not ineligible,
            "ineligible_reasons": ineligible,
            "overlap": ov,
            "metrics": m,
            "supporting_video_count": m["supporting_videos"],
            "strongest_examples": [compact(r) for r in sorted(members, key=lambda r: -r["views_per_day"])[:3]],
            "top_outliers": [compact(r) for r in sorted(members, key=lambda r: -(r["outlier"]["score"] or 0))[:3] if (r["outlier"]["score"] or 0) >= analysis.THRESHOLDS["outlier_flag"]],
            "important_competitors": top_channels,
            "freshness": analysis.freshness_label(m),
            "difficulty": analysis.difficulty_label(m),
            "reasons": analysis.reasons(m, comps),
            "source_search_phrases": [q for q, _ in queries.most_common()],
            "title_phrases": [p for p, _ in phrases.most_common(8)],
            "supporting_video_ids": [r["video_id"] for r in sorted(members, key=lambda r: -r["views_per_day"])],
        })
    out.sort(key=lambda c: (-c["score"], c["topic_id"]))
    for i, c in enumerate(out, start=1):
        c["rank"] = i
    return out, excluded


def run_discovery(root: Path, *, transport: Transport | None, refresh: bool = False, max_quota: int = 3000, allow_expensive: bool = False,
                  search_hours: float = 168, details_hours: float = 48, dry_run: bool = False, seeds_path: Path | None = None,
                  now: Callable[[], datetime] | None = None, progress: Callable[[str], None] = print) -> dict[str, Any]:
    now_fn = now or (lambda: datetime.now(timezone.utc))
    data_dir = root / "data"
    seeds, max_results = load_seeds(seeds_path or data_dir / "discovery_seeds.json")
    client = DiscoveryClient(transport, data_dir / "youtube_cache", search_max_age_hours=search_hours, details_max_age_hours=details_hours, refresh=refresh, now=now_fn)
    queries = [s["query"] for s in seeds]
    est = client.estimate(queries, max_results)
    progress(f"Seeds: {len(queries)} searches ({est['searches_from_cache']} fresh in cache, {est['searches_needed']} need the API).")
    progress(f"Estimated quota this run: {est['units_low']}-{est['units_high']} units (cap {max_quota}; default daily quota {DAILY_DEFAULT_QUOTA}).")
    if refresh:
        progress(f"WARNING: --refresh ignores the cache and re-runs every search: ~{est['units_high']} units of today's {DAILY_DEFAULT_QUOTA}-unit quota.")
    if est["units_high"] > max_quota and not allow_expensive:
        raise DiscoveryRefused(f"Estimated up to {est['units_high']} quota units exceeds the per-run cap of {max_quota}. "
                               "Reduce seeds, wait for cache, raise --max-quota, or pass --allow-expensive.")
    if est["units_high"] > DAILY_DEFAULT_QUOTA // 2:
        progress(f"WARNING: this run may use more than half of the default daily quota ({est['units_high']} units).")
    if dry_run:
        return {"dry_run": True, "estimate": est}

    started = now_fn()
    hits: dict[str, list[str]] = defaultdict(list)
    failed_queries: list[str] = []
    search_meta = []
    for seed in seeds:
        try:
            res = client.search(seed["query"], max_results)
        except QuotaExceeded as exc:
            failed_queries.append(seed["query"])
            progress(f"  QUOTA EXCEEDED at '{seed['query']}': {exc.reason}. Continuing with cached data only.")
            continue
        except YouTubeApiError as exc:
            failed_queries.append(seed["query"])
            progress(f"  search failed for '{seed['query']}': {exc}")
            continue
        search_meta.append({"query": seed["query"], "area": seed["area"], "results": len(res["items"]), "from_cache": res["from_cache"],
                            "stale": res.get("stale", False), "fetched_at": res["fetched_at"], "total_results_reported": res.get("total_results_reported")})
        progress(f"  {'cache' if res['from_cache'] else 'API  '} {len(res['items']):3d} results  {seed['query']}")
        for it in res["items"]:
            hits[it["video_id"]].append(seed["query"])
    raw_results = sum(len(v) for v in hits.values())
    videos = client.videos(list(hits)) if hits else {}
    channels = client.channels(sorted({v["snippet"]["channelId"] for v in videos.values() if v.get("snippet", {}).get("channelId")})) if videos else {}
    client.save()

    ts = now_fn()
    rows = [analysis.video_row(item, channels.get(item["snippet"].get("channelId")), ts, hits[vid]) for vid, item in videos.items() if item.get("snippet", {}).get("publishedAt")]
    catalog = scan_catalog(root)
    candidates, excluded = build_candidates(rows, catalog)
    ledger = client.ledger()
    run = {
        "run_id": started.strftime("%Y%m%dT%H%M%SZ"),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": now_fn().isoformat(timespec="seconds"),
        "refresh": refresh,
        "estimate": est,
        "quota_units_used": ledger["units_used"],
        "ledger": ledger,
        "partial": bool(failed_queries) or bool(ledger["quota_exceeded"]),
        "failed_queries": failed_queries,
        "search_results_total": raw_results,
        "unique_videos": len(hits),
        "videos_with_details": len(videos),
        "channels_with_details": len(channels),
        "clusters": len(candidates),
    }
    _append_run(data_dir / "discovery_runs.json", run)
    if not rows:
        raise DiscoveryRefused("No video data available (API failed and nothing cached). Nothing was written except the run record.")

    doc = {
        "schema": SCHEMA,
        "generated_at": ts.isoformat(timespec="seconds"),
        "run_id": run["run_id"],
        "mode": "youtube_api",
        "disclaimer": DISCLAIMER,
        "partial": run["partial"],
        "quota": {"estimated_low": est["units_low"], "estimated_high": est["units_high"], "units_used": ledger["units_used"], "calls": ledger["calls"]},
        "stats": {
            "searches": len(seeds), "search_results_total": raw_results, "unique_videos": len(hits), "videos_analyzed": len(rows),
            "videos_clustered": sum(c["supporting_video_count"] for c in candidates), "excluded": excluded, "clusters": len(candidates),
            "eligible_clusters": sum(c["eligible"] for c in candidates),
        },
        "searches": search_meta,
        "scoring": {"weights": analysis.WEIGHTS, "penalties": analysis.PENALTIES, "thresholds": analysis.THRESHOLDS, "specificity_factor": analysis.SPECIFICITY_FACTOR},
        "catalog": catalog,
        "candidates": candidates,
    }
    _write_json(data_dir / "topic_candidates.json", doc)
    _write_json(data_dir / "topic_videos.json", {"generated_at": doc["generated_at"], "run_id": run["run_id"], "videos": rows})
    write_csv(data_dir / "topic_candidates.csv", candidates)
    (data_dir / "topic_report.md").write_text(render_report(doc), encoding="utf-8")
    return {"doc": doc, "run": run}


def _append_run(path: Path, run: dict[str, Any]) -> None:
    runs = []
    if path.exists():
        try:
            runs = json.loads(path.read_text(encoding="utf-8")).get("runs", [])
        except (OSError, json.JSONDecodeError):
            runs = []
    _write_json(path, {"runs": (runs + [run])[-50:]})


def last_run(root: Path) -> dict[str, Any] | None:
    path = root / "data" / "discovery_runs.json"
    if not path.exists():
        return None
    runs = json.loads(path.read_text(encoding="utf-8")).get("runs", [])
    return runs[-1] if runs else None


# ---------------------------------------------------------------- CSV and Markdown

COMPONENT_KEYS = ("demand_evidence", "recent_performance", "outlier_strength", "competition_opportunity", "evergreen_value", "channel_relevance")


def write_csv(path: Path, candidates: list[dict[str, Any]]) -> None:
    cols = ["rank", "topic_id", "topic", "working_title", "score", *COMPONENT_KEYS, "penalty", "overlap", "eligible", "supporting_videos",
            "competing_channels", "strong_competing_videos", "sum_views_per_day_top10", "recent_videos_with_demand", "outlier_videos",
            "freshness", "difficulty", "source_search_phrases"]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for c in candidates:
            m = c["metrics"]
            w.writerow([c["rank"], c["topic_id"], c["topic"], c["working_title"], c["score"], *(c["components"][k]["points"] for k in COMPONENT_KEYS),
                        c["penalty"], c["overlap"]["status"], c["eligible"], m["supporting_videos"], m["competing_channels"], m["strong_competing_videos"],
                        m["sum_views_per_day_top10"], m["recent_videos_with_demand"], m["outlier_videos"], c["freshness"], c["difficulty"],
                        " | ".join(c["source_search_phrases"])])


def _n(x: Any) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:,.1f}"
    if isinstance(x, int):
        return f"{x:,}"
    return str(x)


def render_report(doc: dict[str, Any], top: int = 20) -> str:
    s, q = doc["stats"], doc["quota"]
    lines = [
        "# Topic Opportunities: Before You Replace It",
        "",
        f"Generated {doc['generated_at']} (run {doc['run_id']}){'; PARTIAL run (see discovery_runs.json)' if doc['partial'] else ''}.",
        "",
        f"> {doc['disclaimer']}",
        "",
        f"- Searches: {s['searches']}; search results: {s['search_results_total']}; unique videos analyzed: {s['videos_analyzed']}",
        f"- Videos clustered: {s['videos_clustered']}; excluded: " + ", ".join(f"{k} {v}" for k, v in s["excluded"].items()),
        f"- Topic clusters: {s['clusters']} ({s['eligible_clusters']} eligible for next-topic)",
        f"- Quota used this run: {q['units_used']} units (estimate {q['estimated_low']}-{q['estimated_high']}); calls {q['calls']}",
        "",
        "Score = demand (0-30) + recent (0-20) + outlier (0-15) + competition (0-15) + evergreen (0-10) + channel relevance (0-10)"
        f" − overlap penalty (duplicate {analysis.PENALTIES['duplicate']}, related {analysis.PENALTIES['related']}).",
        "",
        "## Existing catalog",
        "",
    ]
    for item in doc["catalog"]:
        lines.append(f"- `{item['id']}`: {item['title']} ({item['status']}; concept `{item['concept_id']}`)")
    lines += ["", f"## Top {top}", ""]
    lines.append("| # | Topic | Score | Dem | Rec | Out | Comp | Ever | Rel | Pen | Videos | Overlap | Eligible |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for c in doc["candidates"][:top]:
        p = [c["components"][k]["points"] for k in COMPONENT_KEYS]
        lines.append(f"| {c['rank']} | {c['topic']} | **{c['score']}** | " + " | ".join(f"{x:.1f}" for x in p)
                     + f" | {c['penalty']} | {c['supporting_video_count']} | {c['overlap']['status']} | {'yes' if c['eligible'] else 'no'} |")
    for c in doc["candidates"][:top]:
        m = c["metrics"]
        lines += [
            "",
            f"### {c['rank']}. {c['topic']}: {c['score']}/100",
            "",
            f"- **Working title:** {c['working_title']}",
            f"- **Topic id:** `{c['topic_id']}` ({c['kind']}, specificity {c['specificity']}, category {c['category']})",
            f"- **Eligible:** {'yes' if c['eligible'] else 'no: ' + '; '.join(c['ineligible_reasons'])}",
            "- **Score components:** " + ", ".join(f"{k.replace('_', ' ')} {c['components'][k]['points']:.1f}/{c['components'][k]['max']}" for k in COMPONENT_KEYS)
            + f"; penalty −{c['penalty']} → **{c['score']}**",
            f"- **Supporting videos:** {c['supporting_video_count']} from {m['competing_channels']} channels; strong competing videos {m['strong_competing_videos']}; "
            f"top-10 views/day sum {_n(m['sum_views_per_day_top10'])}; median views/day {_n(m['median_views_per_day'])}",
            f"- **Recent demand:** {m['recent_videos_with_demand']} video(s) under 12 months with ≥{analysis.THRESHOLDS['recent_demand_views_per_day']} views/day"
            f" ({'multiple recent videos show demand' if m['multiple_recent_videos_show_demand'] else 'not multiple'})",
            f"- **Freshness:** {c['freshness']}; leader ages (days): {m['leader_ages_days']}",
            f"- **Difficulty:** {c['difficulty']} (1M+ subscriber share of top 5: {_n(m['big_channel_share_top5'])}; known subscriber counts {m['top5_subscriber_counts_known']}/5)",
            "- **Why:** " + " ".join(c["reasons"]),
            "- **Overlap with channel:** " + (c["overlap"]["status"] if not c["overlap"]["matches"] else c["overlap"]["status"] + " ("
                                              + "; ".join(f"{x['catalog_id']}: {x['why']}" for x in c["overlap"]["matches"]) + ")"),
            "- **Search phrases:** " + ", ".join(f"\"{x}\"" for x in c["source_search_phrases"]) + "; title phrasings: " + ", ".join(f"\"{x}\"" for x in c["title_phrases"]),
            "- **Strongest examples:**",
        ]
        for e in c["strongest_examples"]:
            lines.append(f"  - [{e['title']}]({e['url']}) by {e['channel']}: {_n(e['views'])} views, {e['age_days']} days, {_n(e['views_per_day'])}/day, "
                         f"subs {_n(e['subscribers'])}, outlier {_n(e['outlier_score'])}")
        lines.append("- **Important competitors:** " + "; ".join(
            f"{ch['channel_title']} ({_n(ch['subscribers'])} subs, {ch['videos']} video(s), {_n(ch['views'])} views)" for ch in c["important_competitors"]))
    lines.append("")
    return "\n".join(lines)
