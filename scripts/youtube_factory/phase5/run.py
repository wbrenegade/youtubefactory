"""`factory.py find-sources <slug>`: plan -> paid web search (cached) -> triage -> select -> EXISTING research fetch
-> local claim extraction verified by the EXISTING quote verifier -> evidence pack + reports. Stops before scripts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..phase3.config import Settings
from ..phase3.evidence import load_policy as load_verifier_policy, recheck_conflicts
from ..phase3.llm import BudgetExceeded, LLMClient, LLMUnavailable, RunBudget
from ..phase3.project import ApprovalError, Project
from . import pack as P
from .discover import build_tasks, candidates_from_results, question_coverage, select_sources, task_payload
from .policy import load_policy, normalize_url, verifier_policy_layer
from .web_search import WebSearchClient

DISCLAIMER = ("Web search results and the discovery model's triage are NOT evidence. A claim is verified only when its quote is found "
              "verbatim in the text fetched from the source URL by the existing research system (phase3/evidence.py).")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_sources(settings: Settings, project: Project, *, allow_paid: bool, run_cap: float, refresh: bool = False, model: str | None = None,
                 search_transport: Any = None, extractor: Any = None, fetcher: Any = None, reextract: list[str] | None = None,
                 progress: Callable[[str], None] = print) -> dict[str, Any]:
    root, pdir = settings.root, project.dir
    topic = project.read("topic.json")
    discovery = project.read("discovery_evidence.json", {}) or {}
    policy = load_policy(root, topic, pdir)
    model = model or settings.research_model
    annotations = project.read("claim_annotations.json", {}) or {}
    pack = project.evidence()
    budget = RunBudget(cap_usd=run_cap)
    client = WebSearchClient(settings, model, run_budget=budget, allow_paid=allow_paid, transport=search_transport,
                             cache_days=settings.research_cache_days, refresh=refresh, audit_path=pdir / "logs" / "web_search_calls.jsonl")

    # ---- plan
    coverage = question_coverage(annotations, pack)
    titles = [e["title"] for e in (discovery.get("candidate") or {}).get("strongest_examples", [])] + [v.get("title", "") for v in discovery.get("supporting_videos", [])[:6]]
    titles = list(dict.fromkeys(t for t in titles if t))
    prev = project.read("source_discovery.json", {}) or {}
    if prev.get("tasks") and prev.get("model") == model and not refresh:
        # rerun: rebuild the SAME requests so they hit the cache (re-planning would change them and cost money)
        keep = ("id", "mode", "question_ids", "allowed_domains")
        tasks = [{k: t[k] for k in keep} for t in prev["tasks"]]
        titles = prev.get("context_titles", titles)
    else:
        tasks = build_tasks(policy, coverage)  # first run or --refresh: plan around questions still lacking evidence
    payloads = [task_payload(t, policy, topic, titles, model) for t in tasks]
    allowance = int(policy["search"]["search_tokens_allowance_per_call"])
    uncached = [(t, p) for t, p in zip(tasks, payloads) if client.cached(p) is None]
    worst = sum(client.worst_case(p, allowance) for _, p in uncached)
    progress(f"Research questions: {len(policy['questions'])}; search tasks: {len(tasks)} ({len(tasks) - len(uncached)} cached, {len(uncached)} need paid web search).")
    progress(f"Model {model}; worst-case cost of uncached tasks ${worst:.4f}; run cap ${run_cap:.2f}; lifetime ledger ${client.ledger.total():.4f} of ${settings.max_spend_usd:.2f}.")
    if refresh:
        progress(f"WARNING: --refresh ignores the 30-day cache and pays for every search again (worst case ${worst:.4f}).")
    if uncached and not allow_paid:
        raise ApprovalError(f"{len(uncached)} search task(s) are not cached and need paid web search. Re-run with --allow-paid --run-cap <USD>.")

    # ---- search
    results, refused = [], []
    for task, payload in zip(tasks, payloads):
        try:
            res = client.create(payload, purpose=f"p5:{project.slug}:{task['id']}", allowance_per_call=allowance)
        except BudgetExceeded as exc:
            refused.append({"task": task["id"], "reason": str(exc)})
            progress(f"  {task['id']} REFUSED: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - API error on one task (message never contains the key)
            refused.append({"task": task["id"], "reason": f"API error: {exc}"[:400]})
            progress(f"  {task['id']} failed: {str(exc)[:200]}")
            continue
        task.update({"from_cache": res["from_cache"], "fetched_at": res["fetched_at"], "queries_run": res["queries"], "web_search_calls": res["web_search_calls"],
                     "searched_urls": len(res["searched_urls"]), "citations": len(res["citations"]), "cost_usd": round(res["cost_usd"], 6), "status": res.get("status")})
        progress(f"  {task['id']} {'cache' if res['from_cache'] else 'paid '} {task['mode']:7s} searches={res['web_search_calls']} urls={len(res['searched_urls'])} "
                 f"${res['cost_usd']:.4f}  q={res['queries'][:2]}")
        results.append((task, res))

    # ---- triage + select
    cands, rejected = candidates_from_results(results, policy)
    known = {normalize_url(s.url) for s in pack.sources}
    selected, rej2 = select_sources(cands, policy, known)
    rejected += rej2
    if len(selected) < policy["selection"]["min_sources"]:
        progress(f"  note: only {len(selected)} usable candidate sources (target {policy['selection']['min_sources']}-{policy['selection']['max_sources']}).")
    progress(f"Candidates {len(cands)}; selected {len(selected)}; rejected {len(rejected)}.")

    # ---- fetch through the EXISTING research system (verifier rules unchanged)
    base_policy = load_verifier_policy(root)
    vpolicy, added_domains = verifier_policy_layer(base_policy, selected)
    P.write_json(pdir / "source_policy_layer.json", {"note": "data/source_policy.json + domains that deterministic Phase 5 rules classify as Tier A (->1) or B (->2). Rules unchanged.", "added": added_domains})
    from ..phase3 import evidence as ev
    from ..phase3.workflow import research

    if fetcher is not None:  # tests: route the existing fetcher through a fake
        original = ev.http_request
        ev.http_request = fetcher
    try:
        stats = research(settings, project, urls=[s["url"] for s in selected], extract=False, progress=lambda m: progress("  " + m.strip()), policy=vpolicy)
    finally:
        if fetcher is not None:
            ev.http_request = original
    pack = project.evidence()
    by_norm = {normalize_url(s.url): s for s in pack.sources}
    sources_meta: dict[str, dict[str, Any]] = dict(annotations.get("sources_meta", {}))
    for s in selected:
        src = by_norm.get(s["normalized_url"])
        if src:
            sources_meta[src.id] = {"tier": s["tier"], "tier_reason": s["tier_reason"], "tier_deterministic": s["tier_deterministic"], "tasks": s["tasks"],
                                    "triage": s["triage"], "question_ids_proposed": s["question_ids"], "rank_score": s["rank_score"]}
    tier_letters = {sid: m["tier"] for sid, m in sources_meta.items()}

    # ---- assess and extract (local model; quotes verified by add_claim)
    if reextract:
        annotations["extracted_sources"] = [s for s in annotations.get("extracted_sources", []) if s not in set(reextract)]
    texts = refresh_source_meta(pack, pdir, sources_meta, policy)
    to_extract, low_value = [], [sid for sid, m in sources_meta.items() if (m.get("assessment") or {}).get("usable") is False or m.get("duplicate_of")]
    for src in pack.sources:
        meta = sources_meta.get(src.id)
        if src.status != "ok" or meta is None or src.id in annotations.get("extracted_sources", []):
            continue
        a = assess_source(policy, topic, texts[src.id], src, meta)
        if meta.get("duplicate_of"):
            a["usable"] = False
            a["reasons"].append(f"duplicate/superseded copy of {meta['duplicate_of']}")
        meta["assessment"] = a
        if a["usable"]:
            to_extract.append(src)
        else:
            low_value.append(src.id)
            annotations.setdefault("extracted_sources", []).append(src.id)  # do not re-assess every run
    ex_stats: dict[str, Any] = {}
    llm = extractor
    if to_extract or annotations.get("claims"):
        if llm is None:  # local default provider (Ollama); paid providers stay disabled here. Unavailable = one warning, not fatal.
            from .local_extractor import local_extractor

            llm, status = local_extractor(settings, pdir / "logs", progress)
            annotations["local_extractor"] = status
            if llm is None and to_extract:
                progress(f"  {len(to_extract)} eligible source(s) await extraction: " + ("the close-gaps stage extracts them with paid grounded extraction "
                         "within the research budget" if allow_paid else "paid extraction needs --allow-paid (stopping before paid extraction)"))
    annotations["sources_meta"] = sources_meta
    annotations["subject_terms"] = policy["keywords"]
    annotations["specific_context"] = policy.get("specific_context")  # None for legacy automotive projects
    if llm is not None and to_extract:
        ex_stats = P.extract(llm, pack, pdir, topic=topic["question"], sources=to_extract, policy=policy, tier_letters=tier_letters,
                             verifier_policy=vpolicy, annotations=annotations, progress=progress)
    if llm is not None and to_extract:
        annotations["conflicts"] = P.semantic_conflicts(llm, pack, annotations, policy)
    post = postprocess(pack, annotations, vpolicy, pdir)
    pack.save(project.path("evidence.json"))
    project.write("claim_annotations.json", annotations)

    # ---- outputs
    cost = budget.summary()
    discovery_doc = {
        "generated_at": _now(), "disclaimer": DISCLAIMER, "model": model, "policy_layers": policy["layers"], "questions": policy["questions"],
        "context_titles": titles, "tasks": tasks, "refused": refused, "candidates": cands, "selected": [s["url"] for s in selected],
        "rejected": rejected, "cost": {k: v for k, v in cost.items() if k != "calls"} | {"calls": cost["calls"], "web_search_calls": sum(c.get("web_search_calls", 0) for c in cost["calls"]),
                                                                                       "cache_hits": client.cache_hits}, "fetch_stats": stats,
    }
    P.write_json(project.path("source_discovery.json"), discovery_doc)
    header = {"model": model, "policy_layers": policy["layers"], "stage": "find-sources (Phase 5)", "cost": discovery_doc["cost"]}
    out = write_reports(project, topic, policy, pack, annotations, sources_meta, rejected, low_value, header)
    cats, matrix = out["cats"], out["matrix"]
    project.set_stage("find_sources", model=model, paid_requests=client.paid_requests, cost_usd=round(budget.spent_usd, 6), selected=len(selected),
                      fetched_ok=sum(1 for s in out["sources_doc"]["sources"] if s["status"] == "ok"), verified=len(cats["verified"]), ready=matrix["ready"])
    project.logger().info("find-sources: model=%s paid_requests=%s cost=$%.4f selected=%s verified=%s", model, client.paid_requests, budget.spent_usd, len(selected), len(cats["verified"]))
    return {"cost": cost, "web_search_calls": discovery_doc["cost"]["web_search_calls"], "tasks": tasks, "refused": refused, "candidates": len(cands),
            "selected": len(selected), "rejected": rejected, "sources": out["sources_doc"], "claims": cats, "matrix": matrix,
            "extraction": ex_stats, **post, "conflicts": annotations.get("conflicts", []), "cache_hits": client.cache_hits}


# ---------------------------------------------------------------- shared by find-sources and close-gaps

def is_generic_policy(policy: dict[str, Any]) -> bool:
    return bool(policy.get("relevance_profile"))


def assess_source(policy: dict[str, Any], topic: dict[str, Any], text: str, src: Any, meta: dict[str, Any]) -> dict[str, Any]:
    """Automotive/legacy: the original keyword + diagnostic-language assessment. Other profiles: domain-aware relevance."""
    if not is_generic_policy(policy):
        if policy.get("concept_groups"):  # Phase 9.1.1: automotive symptom ideas
            return P.assess_concepts(text, policy["concept_groups"], policy["extraction"]["min_keyword_hits"])
        return P.assess_text(text, policy["keywords"], policy["extraction"]["min_keyword_hits"])
    from .relevance import assess_relevance

    return assess_relevance(text, title=src.title or "", url=src.url, idea=topic.get("idea") or topic.get("question", ""), profile=policy["relevance_profile"],
                            questions=policy["questions"], tier=meta.get("tier", ""), publisher_type=(meta.get("triage") or {}).get("publisher_type", ""))


def source_decision(s: Any, m: dict[str, Any], extracted: set[str]) -> str:
    """Why a fetched source was or was not used (reports)."""
    if s.status != "ok":
        return f"failed to fetch: {(s.error or s.status)[:140]}"
    if m.get("duplicate_of"):
        return f"skipped: duplicate of {m['duplicate_of']}"
    a = m.get("assessment") or {}
    if a.get("usable") is False:
        return "skipped: not relevant enough (" + "; ".join(a.get("reasons", []))[:160] + ")"
    if s.id in extracted:
        return "extracted"
    return "eligible: awaiting extraction" if a else "not assessed"

def register_manual_sources(pack: Any, sources_meta: dict[str, dict[str, Any]], policy: dict[str, Any]) -> list[str]:
    """Phase 9.1.2: sources fetched with `factory.py research <slug> --url` had no Phase 5 metadata, so close-gaps never assessed
    or extracted them. Register them with the deterministic tier rule (no model triage)."""
    from .policy import classify_tier

    added = []
    for s in pack.sources:
        if s.status == "ok" and s.id not in sources_meta:
            letter, reason, det = classify_tier(s.url, policy)
            sources_meta[s.id] = {"tier": letter, "tier_reason": reason, "tier_deterministic": det, "tasks": ["manual_url"], "triage": None, "phase": "manual"}
            added.append(s.id)
    return added


def refresh_source_meta(pack: Any, pdir: Path, sources_meta: dict[str, dict[str, Any]], policy: dict[str, Any]) -> dict[str, str]:
    """Vehicle scope and duplicate detection for every fetched source we have tier metadata for. Returns texts."""
    texts = {s.id: P.source_text(pdir, s) for s in pack.sources if s.status == "ok" and s.id in sources_meta}
    dups = P.content_duplicates(texts)
    for sid, text in texts.items():
        src = pack.source(sid)
        sources_meta[sid]["vehicle_scope"] = P.source_vehicle_scope(src.title, text, sources_meta[sid]["tier"], src.domain, policy)
        sources_meta[sid]["duplicate_of"] = dups.get(sid)
    return texts


def postprocess(pack: Any, annotations: dict[str, Any], vpolicy: dict[str, Any], pdir: Path) -> dict[str, int]:
    """Re-derive every Phase 5 mark from the verifier's base result with the CURRENT rules (stricter-only)."""
    tier_letters = {sid: m["tier"] for sid, m in annotations.get("sources_meta", {}).items()}
    P.reset_p5_marks(pack, annotations)
    recheck_conflicts(pack, vpolicy, pdir)  # existing numeric conflict rule
    P.allow_product_claims(pack, annotations)  # recheck_conflicts re-applies the product rule; product profiles lift it again
    from .conflicts import apply_numeric_scope

    numeric = apply_numeric_scope(pack, annotations, vpolicy, pdir, P.is_generic(annotations.get("specific_context")))  # Phase 8.2.2
    n_vs = P.apply_vehicle_specific(pack, annotations, tier_letters)
    n_support = P.apply_support_check(pack, annotations)  # the quote must actually say what the claim says
    n_cross = P.apply_cross_tags(pack, annotations)  # Phase 9.1.2: corrective claims also answer misconceptions/not_conclude
    kept, dismissed = P.screen_conflicts(pack, annotations.get("conflicts", []))
    from .conflicts import apply_exclusions, resolved_pair

    human = [k for k in kept if resolved_pair(pdir, k["a"], k["b"])]  # a human-resolved pair is never re-marked as a conflict
    kept = [k for k in kept if k not in human]
    annotations["conflict_candidates_dismissed"] = dismissed + [{**k, "dismissed_because": "human conflict resolution recorded"} for k in human]
    P.apply_conflicts(pack, kept)
    excluded = apply_exclusions(pack, pdir)  # Phase 9.1.2: last, so nothing later re-verifies an excluded claim
    duplicates = P.apply_duplicates(pack, annotations)  # Phase 9.1.6
    return {("specific_context" if P.is_generic(annotations.get("specific_context")) else "vehicle_specific"): n_vs, "quote_support_failures": n_support, "conflicts_kept": len(kept), "conflicts_dismissed": len(dismissed),
            "numeric_conflict_review": numeric, "cross_tagged": n_cross, "excluded_by_resolution": excluded, "duplicates_retired": duplicates}


def write_reports(project: Project, topic: dict[str, Any], policy: dict[str, Any], pack: Any, annotations: dict[str, Any], sources_meta: dict[str, dict[str, Any]],
                  rejected: list[dict[str, Any]], low_value: list[str], header: dict[str, Any]) -> dict[str, Any]:
    from .coverage import coverage_matrix, render_matrix_md
    from .grounded import review_held

    cats = P.categorize(pack, annotations, sources_meta)
    matrix = coverage_matrix(policy, cats)
    held = review_held(pack, project.dir, cats, annotations.get("subject_terms"))
    extracted_ids = sorted(set(annotations.get("paid_extracted", {})) | {c.source_id for c in pack.claims})
    sources_doc = build_sources_doc(pack, sources_meta, rejected, low_value, cats, extracted_ids)
    tiers = {t: sum(1 for c in cats["verified"] if c.get("source_tier") == t) for t in ("A", "B", "C")}
    P.write_json(project.path("sources.json"), sources_doc)
    P.write_json(project.path("claims.json"), {"generated_at": _now(), "disclaimer": DISCLAIMER, "counts": {k: len(v) for k, v in cats.items()},
                                               "verified_by_tier": tiers, "held_review": held, **cats})
    P.write_json(project.path("coverage_matrix.json"), {"generated_at": _now(), **matrix})
    project.path("coverage_matrix.md").write_text(render_matrix_md(topic, matrix), encoding="utf-8")
    project.path("research_gaps.md").write_text(render_gaps(topic, matrix, annotations), encoding="utf-8")
    project.path("research_report.md").write_text(render_report(topic, sources_doc, cats, matrix, header, annotations, held, tiers), encoding="utf-8")
    return {"cats": cats, "matrix": matrix, "held_review": held, "sources_doc": sources_doc, "verified_by_tier": tiers}


def build_sources_doc(pack: Any, meta: dict[str, dict[str, Any]], rejected: list[dict[str, Any]], low_value: list[str], cats: dict[str, list],
                      extracted_ids: list[str] | None = None) -> dict[str, Any]:
    supports: dict[str, set] = {}
    counts: dict[str, dict[str, int]] = {}
    for cat, items in cats.items():
        for c in items:
            if c.get("source_id"):
                counts.setdefault(c["source_id"], {}).setdefault(cat, 0)
                counts[c["source_id"]][cat] += 1
                if cat == "verified":
                    supports.setdefault(c["source_id"], set()).update(c.get("question_ids") or [])
    out = []
    extracted = set(extracted_ids or [])
    for s in pack.sources:
        m = meta.get(s.id, {})
        out.append({"decision": source_decision(s, m, extracted), "source_id": s.id, "url": s.url, "title": s.title, "domain": s.domain, "tier": m.get("tier", "legacy"), "tier_reason": m.get("tier_reason"),
                    "verifier_tier": s.tier, "status": s.status, "retrieved_at": s.fetched_at, "chars": s.chars, "sha256": s.sha256, "snapshot": s.snapshot,
                    "error": s.error or None, "low_value": s.id in low_value, "assessment": m.get("assessment"), "discovered_by_tasks": m.get("tasks", []),
                    "vehicle_scope": m.get("vehicle_scope", []), "duplicate_of": m.get("duplicate_of"), "alternate_of": m.get("alternate_of"),
                    "triage_model_note": m.get("triage"), "supports_questions": sorted(supports.get(s.id, [])), "claim_counts": counts.get(s.id, {})})
    return {"generated_at": _now(), "sources": out, "rejected_candidates": rejected}


# ---------------------------------------------------------------- markdown

def render_gaps(topic: dict[str, Any], matrix: dict[str, Any], annotations: dict[str, Any]) -> str:
    lines = [f"# Research gaps: {topic.get('working_title') or topic.get('question')}", "",
             "Categories without adequate fetched, quote-verified, quote-supported evidence. A gap is left open rather than filled with an invented answer.", "",
             f"**Ready for script generation: {'YES' if matrix['ready'] else 'NO'}**" + ("" if matrix["ready"] else " - " + "; ".join(matrix["blockers"])), ""]
    open_rows = [r for r in matrix["rows"] if r["coverage"] in ("weak", "missing")]
    if not open_rows:
        lines.append("No weak or missing categories (human review of held claims still applies).")
    for r in open_rows:
        lines += [f"## {r['id']}. {r['label']} ({'critical' if r['critical'] else 'optional'}): {r['coverage'].upper()}", "",
                  f"- Source quality: {r['source_quality']}; verified general claims: {r['verified_general']}; sources: {', '.join(r['source_ids']) or 'none'}",
                  f"- Concern: {r['remaining_concern'] or '-'}",
                  "- " + ("Script: omit this point unless better evidence is found." if not r["critical"] else "Blocks script generation until at least adequate."), ""]
    pdf = annotations.get("pdf_alternates") or []
    unresolved = [p for p in pdf if not p.get("alternate_found")]
    if unresolved:
        lines += ["## Unreadable documents", ""] + [f"- {p['url']}: {p['status']}" for p in unresolved] + [""]
    return "\n".join(lines) + "\n"


def _short(text: str, n: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render_report(topic, sources_doc, cats, matrix, header, annotations, held, tiers) -> str:
    hk = P.held_key(cats)
    cost = header.get("cost") or {}
    lines = [f"# Research report: {topic.get('working_title') or topic.get('question')}", "", f"Generated {_now()} by {header['stage']}. {DISCLAIMER}", "",
             f"- Models: {header['model']} for paid discovery/grounded extraction; local qwen for earlier extraction; verifier: phase3 exact-quote rules + Phase 5 claim/quote support check",
             f"- This stage: paid requests {cost.get('paid_calls', 0)} (refused {cost.get('refused_calls', 0)}), web searches {cost.get('web_search_calls', 0)}, "
             f"tokens in {cost.get('input_tokens', 0)} / out {cost.get('output_tokens', 0)}, cost ${cost.get('cost_usd', 0):.4f} (cap ${cost.get('cap_usd', 0):.2f})",
             f"- Policy layers: {', '.join(header.get('policy_layers', []))}",
             "- Claims: " + ", ".join(f"{k} {len(v)}" for k, v in cats.items()) + f"; verified by tier: A {tiers['A']}, B {tiers['B']}, C {tiers['C']}",
             f"- **Ready for script generation: {'YES' if matrix['ready'] else 'NO'}**" + ("" if matrix["ready"] else " - " + "; ".join(matrix["blockers"])), "",
             "## Coverage (A-J)", "", "| Cat | Coverage | Quality | Best claims | Concern |", "|---|---|---|---|---|"]
    for r in matrix["rows"]:
        lines.append(f"| {r['id']}{' *' if r['critical'] else ''} {_short(r['label'], 60)} | **{r['coverage']}** | {r['source_quality']} | {', '.join(r['best_claim_ids']) or '-'} | {r['remaining_concern'] or '-'} |")
    lines += ["", "\\* critical", "", "## Sources", "", "| ID | Tier | Status | Source | Supports (verified) | Claims |", "|---|---|---|---|---|---|"]
    for s in sources_doc["sources"]:
        status = s["status"] + (" (low value)" if s["low_value"] else "") + ((" (vehicle-specific)" if hk == "vehicle_specific" else " (context-specific)") if s["vehicle_scope"] else "")
        cc = ", ".join(f"{k} {v}" for k, v in s["claim_counts"].items()) or "-"
        lines.append(f"| {s['source_id']} | {s['tier']} | {status} | [{_short(s['title'] or s['domain'], 70)}]({s['url']}) | {', '.join(s['supports_questions']) or '-'} | {cc} |")
    lines += ["", "## Verified general claims (by intended section)", ""]
    by_sec: dict[str, list] = {}
    for c in cats["verified"]:
        by_sec.setdefault(c["intended_section"] or "unassigned", []).append(c)
    for sec, items in by_sec.items():
        lines += [f"### {sec}", ""]
        for c in items:
            lines.append(f"- **{c['claim_id']}** ({c['source_id']}, Tier {c['source_tier']}, support {c.get('quote_support')}): {c['claim']}  \n  > \"{_short(c['quote'], 300)}\"")
        lines.append("")
    lines += ["## Conflicts", ""]
    if not annotations.get("conflicts") and not cats["conflicting"]:
        lines.append("None detected (numeric rule + local-model contradiction check).")
    dismissed = annotations.get("conflict_candidates_dismissed", [])
    for k in annotations.get("conflicts", []):
        if any(d["a"] == k["a"] and d["b"] == k["b"] for d in dismissed):
            continue
        lines.append(f"- {k['a']} vs {k['b']} ({k['question_id']}): {k['explanation']}")
    if dismissed:
        lines += ["", "Conflict candidates flagged by the local model but dismissed (no contradiction signal; listed for human review):", ""]
        lines += [f"- {d['a']} vs {d['b']} ({d['question_id']}): model said \"{_short(d['explanation'], 200)}\"; {d['dismissed_because']}" for d in dismissed]
    if hk == "vehicle_specific":
        lines += ["", "## Vehicle-specific limitations (held; never generalized)", ""]
        lines += [f"- {c['claim_id']} ({c['source_id']}): {_short(c['claim'])} - {'; '.join(c['vehicle_specific_reasons'])}" for c in cats[hk]] or ["None."]
    else:
        lines += ["", "## Context-specific limitations (held; never generalized)", ""]
        lines += [f"- {c['claim_id']} ({c['source_id']}): {_short(c['claim'])} - {'; '.join(c.get('specific_context_reasons') or [])}" for c in cats[hk]] or ["None."]
        ignored = [c for c in cats["verified"] if c.get("model_scope_tag_ignored")]
        if ignored:
            lines += ["", "Treated as general although the extraction model tagged them context-specific (no restriction found in claim, quote or source): "
                      + ", ".join(c["claim_id"] for c in ignored)]
    lines += ["", "## Source decisions", ""] + [f"- {s['source_id']} ({s['tier']}, {s['domain']}): {s['decision']}" + (
        f" [relevance {s['assessment'].get('score')}: {s['assessment'].get('explanation')}]" if (s.get("assessment") or {}).get("method") == "relevance_v1" else "")
        for s in sources_doc["sources"]]
    lines += ["", "## Held-claim review (A exact quote, B support, C class)", "", "| Claim | Src | A | B | C | Action |", "|---|---|---|---|---|---|"]
    for h in held:
        lines.append(f"| {h['claim_id']} | {h['source_id']} | {'yes' if h['A_exact_quote'] else 'NO'} | {h['B_support_overlap']} | {h['C_class']} | {_short(h['action'], 110)} |")
    lines += ["", "## Rejected proposals (not evidence)", ""]
    reasons: dict[str, int] = {}
    for r in annotations.get("rejected_proposals", []):
        key = r["reason"].split(":")[0]
        reasons[key] = reasons.get(key, 0) + 1
    lines += [f"- {k}: {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])] or ["None."]
    lines += ["", "## Rejected or unusable sources", ""]
    seen = set()
    for r in sources_doc["rejected_candidates"]:
        key = normalize_url(r["url"]) or r["url"]
        if key not in seen:
            seen.add(key)
            lines.append(f"- {r['url']}: {r['reason']}")
    for s in sources_doc["sources"]:
        if s["status"] != "ok":
            lines.append(f"- {s['url']}: fetch {s['status']}: {s['error']}")
        elif s["low_value"]:
            lines.append(f"- {s['url']}: fetched but not used ({'; '.join((s['assessment'] or {}).get('reasons', []) or ['duplicate'])})")
    for p in annotations.get("pdf_alternates") or []:
        lines.append(f"- PDF {p['url']}: {p['status']}" + (f" -> {p['alternate_found']}" if p.get("alternate_found") else ""))
    lines.append("")
    return "\n".join(lines)
