"""Search-task planning, web-search triage and source selection.

The discovery model plans its own queries inside each task and triages the URLs it found. It never
supplies evidence: a URL it lists is accepted only if the web_search results actually returned it,
and the tier is decided by deterministic rules (policy.classify_tier), with the model's publisher
description used only for unlisted domains and capped at Tier C.
"""

from __future__ import annotations

import math
from difflib import SequenceMatcher
from typing import Any

from ..phase3.llm import extract_json
from .policy import classify_tier, domain_of, normalize_url

PUBLISHER_TYPES = ["oem", "government", "standards", "component_manufacturer", "tool_manufacturer", "repair_info", "education", "publication",
                   "retailer", "forum", "blog", "video", "marketing", "other"]

SEARCH_INSTRUCTIONS = (
    "You are a research librarian finding source documents for a fact-checked automotive diagnostic video. "
    "Your only job is to run targeted web searches and triage the URLs you find. Do NOT answer the research questions, "
    "do NOT state facts about the topic, and do NOT invent URLs: list only URLs that appeared in your search results. "
    "Prefer primary technical sources: vehicle-manufacturer service or training material, government or regulatory documents, "
    "standards bodies, component and diagnostic-tool manufacturers' technical pages, technical schools, and professional "
    "repair publications. Avoid forums, Reddit, videos, generic blogs, SEO listicles, retailer product pages and dealer marketing. "
    "Return ONLY a JSON object: {\"queries\": [\"...\"], \"sources\": [{\"url\": \"...\", \"title\": \"...\", \"publisher\": \"...\", "
    "\"publisher_type\": \"one of " + "|".join(PUBLISHER_TYPES) + "\", \"question_ids\": [\"...\"], "
    "\"why\": \"what kind of technical content the page appears to contain (not a claim about the topic)\", \"diagnostic_detail\": true}]}. "
    "List at most 8 sources."
)


GENERIC_PUBLISHER_TYPES = PUBLISHER_TYPES + ["journal", "university", "regulator", "archive", "museum", "vendor_docs", "reference"]


def search_instructions(policy: dict[str, Any]) -> str:
    """Original automotive instructions for legacy projects (identical text, so cached responses stay valid);
    a domain-neutral version built from the profile's preferred/disallowed source types for idea projects."""
    if not policy.get("profile"):
        return SEARCH_INSTRUCTIONS
    preferred = "; ".join(policy.get("preferred_source_types", [])) or "authoritative primary sources"
    avoid = "; ".join(policy.get("disallowed_source_types", [])) or "forums, social posts, SEO pages"
    return (
        "You are a research librarian finding source documents for a fact-checked educational video. "
        "Your only job is to run targeted web searches and triage the URLs you find. Do NOT answer the research questions, "
        "do NOT state facts about the topic, and do NOT invent URLs: list only URLs that appeared in your search results. "
        f"Prefer primary, authoritative sources: {preferred}. Avoid: {avoid}. "
        "Return ONLY a JSON object: {\"queries\": [\"...\"], \"sources\": [{\"url\": \"...\", \"title\": \"...\", \"publisher\": \"...\", "
        "\"publisher_type\": \"one of " + "|".join(GENERIC_PUBLISHER_TYPES) + "\", \"question_ids\": [\"...\"], "
        "\"why\": \"what kind of content the page appears to contain (not a claim about the topic)\", \"diagnostic_detail\": true}]}. "
        "List at most 8 sources."
    )


def question_coverage(annotations: dict[str, Any], pack: Any) -> dict[str, int]:
    """Verified claims per research question from earlier runs (used to de-prioritize answered questions)."""
    counts: dict[str, int] = {}
    for cid, ann in annotations.get("claims", {}).items():
        claim = pack.claim(cid)
        if claim and claim.status == "verified" and ann.get("question_id"):
            counts[ann["question_id"]] = counts.get(ann["question_id"], 0) + 1
    return counts


def build_tasks(policy: dict[str, Any], coverage: dict[str, int]) -> list[dict[str, Any]]:
    cfg = policy["search"]
    questions = sorted(policy["questions"], key=lambda q: (coverage.get(q["id"], 0) >= 3, not q.get("required"), 0))
    open_q = [q for q in questions if coverage.get(q["id"], 0) < 3] or questions
    n_tasks, n_trusted = int(cfg["tasks"]), int(cfg["trusted_tasks"])
    tasks = []
    per = max(1, math.ceil(len(open_q) / max(1, n_trusted)))
    for i in range(n_trusted):
        group = open_q[i * per:(i + 1) * per]
        if group:
            tasks.append({"id": f"T{len(tasks) + 1}", "mode": "trusted", "question_ids": [q["id"] for q in group], "allowed_domains": policy["trusted_search_domains"][:100]})
    n_open = max(0, n_tasks - len(tasks))
    per = max(1, math.ceil(len(open_q) / max(1, n_open))) if n_open else 0
    for i in range(n_open):
        group = open_q[i * per:(i + 1) * per]
        if group:
            tasks.append({"id": f"T{len(tasks) + 1}", "mode": "open", "question_ids": [q["id"] for q in group], "allowed_domains": []})
    return tasks


def task_payload(task: dict[str, Any], policy: dict[str, Any], topic: dict[str, Any], context_titles: list[str], model: str) -> dict[str, Any]:
    cfg = policy["search"]
    qmap = {q["id"]: q for q in policy["questions"]}
    lines = [f"Video topic: {topic.get('question')}", f"Working title: {topic.get('working_title', '')}", "", "Research questions (find sources that could answer them):"]
    lines += [f"- {qid}: {qmap[qid]['intent']}" for qid in task["question_ids"]]
    if context_titles:
        lines += ["", "Popular YouTube titles on this topic (claims viewers hear; to be checked, NOT facts):"] + [f"- {t}" for t in context_titles[:6]]
    if task.get("hint"):
        lines += ["", f"What to look for: {task['hint']}"]
    if task.get("avoid_queries"):
        lines += ["", "Already searched (do not repeat these queries):"] + [f"- {q}" for q in task["avoid_queries"][:12]]
    if task["mode"] == "trusted":
        lines += ["", "Search is restricted to trusted technical domains. Use 1-2 precise queries."]
    elif policy.get("profile"):
        lines += ["", "Search the open web for primary, authoritative documents (" + "; ".join(policy.get("preferred_source_types", [])[:4]) + "). "
                      "Use 1-2 precise queries. Skip forums, videos, social posts and retail pages."]
    else:
        lines += ["", "Search the open web for primary technical documents (OEM service/training material, regulatory documents, "
                      "component-manufacturer technical pages). Use 1-2 precise queries. Skip forums, videos and retail pages."]
    tool: dict[str, Any] = {"type": "web_search", "search_context_size": cfg.get("search_context_size", "low")}
    if task["allowed_domains"]:
        tool["filters"] = {"allowed_domains": task["allowed_domains"]}
    return {
        "model": model,
        "instructions": search_instructions(policy),
        "input": "\n".join(lines),
        "tools": [tool],
        "include": ["web_search_call.action.sources"],
        "max_tool_calls": int(cfg["max_tool_calls_per_task"]),
        "max_output_tokens": int(cfg["max_output_tokens"]),
        "reasoning": {"effort": "low"},
    }


def parse_triage(result: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    try:
        data = extract_json(result.get("text") or "")
    except ValueError as exc:
        return [], f"triage JSON unreadable: {exc}"
    items = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], "triage JSON has no 'sources' list"
    return [i for i in items if isinstance(i, dict) and i.get("url")], ""


def candidates_from_results(results: list[tuple[dict[str, Any], dict[str, Any]]], policy: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge triage + raw search URLs from all tasks. Returns (candidates, rejected)."""
    merged: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []
    for task, res in results:
        returned = {normalize_url(u["url"]) for u in res.get("searched_urls", []) + res.get("citations", [])} - {""}
        titles = {normalize_url(u["url"]): u.get("title", "") for u in res.get("searched_urls", []) + res.get("citations", []) if u.get("title")}
        triaged, err = parse_triage(res)
        if err:
            task["triage_error"] = err
        for item in triaged:
            norm = normalize_url(str(item["url"]))
            if not norm:
                rejected.append({"url": str(item["url"]), "reason": "invalid URL", "task": task["id"]})
                continue
            if norm not in returned:
                rejected.append({"url": str(item["url"]), "reason": "listed by the triage model but not returned by web search (possible hallucination)", "task": task["id"]})
                continue
            c = merged.setdefault(norm, {"url": str(item["url"]), "normalized_url": norm, "tasks": [], "question_ids": [], "triage": None})
            if task["id"] not in c["tasks"]:
                c["tasks"].append(task["id"])
            c["question_ids"] = sorted(set(c["question_ids"]) | {q for q in item.get("question_ids") or [] if isinstance(q, str)})
            c["triage"] = {k: item.get(k) for k in ("title", "publisher", "publisher_type", "why", "diagnostic_detail")}
            c["title"] = item.get("title") or titles.get(norm, "")
        for norm in returned:  # search results the model did not triage: kept only if a deterministic tier applies
            if norm in merged:
                if task["id"] not in merged[norm]["tasks"]:
                    merged[norm]["tasks"].append(task["id"])
                continue
            original = next((u["url"] for u in res.get("searched_urls", []) + res.get("citations", []) if normalize_url(u["url"]) == norm), norm)
            merged[norm] = {"url": original, "normalized_url": norm, "tasks": [task["id"]], "question_ids": [], "triage": None, "title": titles.get(norm, "")}
    out = []
    for c in merged.values():
        ptype = (c["triage"] or {}).get("publisher_type") or ""
        letter, reason, deterministic = classify_tier(c["url"], policy, ptype)
        c.update({"domain": domain_of(c["normalized_url"]), "tier": letter, "tier_reason": reason, "tier_deterministic": deterministic})
        if letter in ("X", "D"):
            rejected.append({"url": c["url"], "reason": (f"Tier D (discovery only): {reason}" if letter == "D" else reason), "task": ",".join(c["tasks"]), "tier": letter})
        else:
            out.append(c)
    return out, rejected


TIER_POINTS = {"A": 3.0, "B": 2.0, "C": 1.0}


def select_sources(cands: list[dict[str, Any]], policy: dict[str, Any], already: set[str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sel_cfg = policy["selection"]
    for c in cands:
        t = c["triage"] or {}
        c["rank_score"] = round(TIER_POINTS[c["tier"]] + 0.5 * len(c["question_ids"]) + (0.5 if t.get("diagnostic_detail") else 0) + 0.3 * (len(c["tasks"]) - 1)
                                + (0.5 if c["normalized_url"].endswith(".pdf") and c["tier"] in ("A", "B") else 0), 2)
    ranked = sorted(cands, key=lambda c: (-c["rank_score"], c["normalized_url"]))
    selected, rejected, per_domain = [], [], {}
    for c in ranked:
        dup = next((s for s in selected if c["title"] and s.get("title") and s["domain"] != c["domain"]
                    and SequenceMatcher(None, c["title"].lower(), s["title"].lower()).ratio() >= 0.92), None)
        if dup:
            rejected.append({"url": c["url"], "reason": f"duplicate/scraped copy of {dup['url']} (same title, lower rank)", "tier": c["tier"]})
            continue
        if per_domain.get(c["domain"], 0) >= sel_cfg["max_per_domain"]:
            rejected.append({"url": c["url"], "reason": f"domain cap ({sel_cfg['max_per_domain']} per domain) reached", "tier": c["tier"]})
            continue
        if len(selected) >= sel_cfg["max_sources"]:
            rejected.append({"url": c["url"], "reason": f"lower ranked than the {sel_cfg['max_sources']} selected sources", "tier": c["tier"]})
            continue
        selected.append(c)
        per_domain[c["domain"]] = per_domain.get(c["domain"], 0) + 1
    return selected, rejected
