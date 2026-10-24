"""`factory.py close-gaps <slug>` (Phase 5.1): close evidence gaps with the least paid spend.

Order (stops when the run cap would be exceeded; never raises the cap):
  1. PDF alternates for failed/near-empty PDFs (free)
  2. grounded paid extraction (gpt-5.6-luna) on ALREADY-FETCHED sources where local extraction found nothing or only held claims;
     Tier A government sources first
  3. held-claim review (deterministic; never promotes on its own)
  4. coverage gate -> targeted web search only for categories still below adequate, Tier A/B domains preferred
  5. fetch new sources with the EXISTING research system, grounded paid extraction on them
  6. reports + coverage matrix. Stops before script generation.
Every paid response is cached; a rerun without --refresh reuses the saved plan and costs $0.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from ..phase3.config import Settings
from ..phase3.evidence import load_policy as load_verifier_policy
from ..phase3.llm import BudgetExceeded, LLMClient, LLMUnavailable, RunBudget
from ..phase3.project import ApprovalError, Project
from . import pack as P
from .coverage import LEVELS, coverage_matrix
from .discover import candidates_from_results, select_sources, task_payload
from .grounded import eligible_for_paid, paid_extract, pdf_alternates, salvage
from .policy import classify_tier, domain_of, load_policy, normalize_url, verifier_policy_layer
from .run import assess_source, is_generic_policy, postprocess, refresh_source_meta, register_manual_sources, write_reports
from .web_search import WebSearchClient

FORBIDDEN_MODELS = ("gpt-5.6-sol",)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_vpolicy(root, pdir) -> dict[str, Any]:
    """data/source_policy.json + the deterministic A/B domains recorded by earlier Phase 5 runs."""
    base = load_verifier_policy(root)
    layer = (Project(root, pdir.name).read("source_policy_layer.json", {}) or {}).get("added", {})
    for tier, domains in layer.items():
        base["tiers"].setdefault(tier, [])
        base["tiers"][tier] += [d for d in domains if d not in base["tiers"][tier]]
    return base


def align_manual_tiers(project: Project, pack: Any, sources_meta: dict[str, dict[str, Any]], vpolicy: dict[str, Any]) -> list[str]:
    """Phase 9.1.2: a manually fetched source (`research --url`) never went through the Phase 5 step that records its deterministic
    A/B domain in source_policy_layer.json BEFORE fetching, so the verifier kept its fetch-time tier 3. Do that step now: record the
    domain, set the source's verifier tier, and drop ONLY the stale 'source tier N requires human review' note. Every other check
    (exact quote, support, vehicle/context scope, conflicts) still applies on the next postprocess."""
    from .policy import LETTER_TO_VERIFIER_TIER

    layer = project.read("source_policy_layer.json", {}) or {"added": {"1": [], "2": []}}
    min_tier = int(vpolicy.get("min_tier_for_auto_support", 2))
    changed = []
    for sid, m in sources_meta.items():
        target = LETTER_TO_VERIFIER_TIER.get(m.get("tier"))
        src = pack.source(sid)
        if m.get("phase") != "manual" or not m.get("tier_deterministic") or target is None or src is None or src.tier <= target:
            continue
        dom = domain_of(src.url)  # same normalization as verifier_policy_layer
        layer.setdefault("added", {}).setdefault(str(target), [])
        if dom not in layer["added"][str(target)]:
            layer["added"][str(target)].append(dom)
        vpolicy["tiers"].setdefault(str(target), [])
        if dom not in vpolicy["tiers"][str(target)]:
            vpolicy["tiers"][str(target)].append(dom)
        src.tier = target
        for c in pack.claims:
            if c.source_id == sid and target <= min_tier:
                c.notes = [n for n in c.notes if not n.startswith("source tier ")]
        m["verifier_tier_aligned"] = target
        changed.append(sid)
    if changed:
        project.write("source_policy_layer.json", layer)
    return changed


def close_gaps(settings: Settings, project: Project, *, allow_paid: bool, run_cap: float, refresh: bool = False, no_search: bool = False,
               model: str | None = None, search_transport: Any = None, fetcher: Any = None, conflict_llm: Any = None,
               progress: Callable[[str], None] = print) -> dict[str, Any]:
    from ..phase3 import evidence as ev
    from ..phase3.net import http_request
    from ..phase3.workflow import research

    root, pdir = settings.root, project.dir
    model = model or settings.research_model
    if model in FORBIDDEN_MODELS:
        raise ApprovalError(f"{model} is not allowed in Phase 5.1 (use {settings.research_model}).")
    topic = project.read("topic.json")
    policy = load_policy(root, topic, pdir)
    annotations = project.read("claim_annotations.json", {}) or {}
    sources_meta: dict[str, dict[str, Any]] = annotations.setdefault("sources_meta", {})
    annotations["subject_terms"] = policy["keywords"]  # stricter support: claims may not add topic subject terms
    annotations["specific_context"] = policy.get("specific_context")  # None for legacy automotive projects
    prev = project.read("gap_closure.json", {}) or {}
    vpolicy = load_vpolicy(root, pdir)
    budget = RunBudget(cap_usd=run_cap)
    common = dict(run_budget=budget, allow_paid=allow_paid, transport=search_transport, cache_days=settings.research_cache_days, audit_path=pdir / "logs" / "web_search_calls.jsonl")
    extract_client = WebSearchClient(settings, model, refresh=False, **common)  # extraction cache is never bypassed
    search_client = WebSearchClient(settings, model, refresh=refresh, **common)
    search_client.cache = extract_client.cache  # one in-memory cache: two copies of the same file would overwrite each other's entries
    fetch = fetcher or http_request
    if fetcher is not None:
        original, ev.http_request = ev.http_request, fetcher
    stopped = None
    search_info: dict[str, Any] = {"tasks": [], "selected": [], "rejected": []}
    try:
        pack = project.evidence()
        register_manual_sources(pack, sources_meta, policy)
        align_manual_tiers(project, pack, sources_meta, vpolicy)
        refresh_source_meta(pack, pdir, sources_meta, policy)
        postprocess(pack, annotations, vpolicy, pdir)
        before = write_reports(project, topic, policy, pack, annotations, sources_meta, _prev_rejected(project), [], _header(model, policy, budget, 0, "before Phase 5.1"))
        before_counts = {k: len(v) for k, v in before["cats"].items()}
        before_ids = {c["claim_id"] for c in before["cats"]["verified"]}
        progress(f"Before: verified {before_counts['verified']}; ready={before['matrix']['ready']}; blockers: {'; '.join(before['matrix']['blockers']) or 'none'}")

        # 1. PDF alternates (free)
        if "pdf_alternates" not in annotations:
            report = pdf_alternates(pack, fetch)
            annotations["pdf_alternates"] = report
            alts = [r for r in report if r["alternate_found"]]
            if alts:
                progress(f"PDF alternates found for {', '.join(r['source_id'] for r in alts)}; fetching with the research system")
                research(settings, project, urls=[r["alternate_found"] for r in alts], extract=False, progress=lambda m: progress("  " + m.strip()), policy=vpolicy)
                pack = project.evidence()
                for r in alts:
                    src = next(s for s in pack.sources if s.url == r["alternate_found"])
                    letter, reason, det = classify_tier(src.url, policy)
                    sources_meta[src.id] = {"tier": letter, "tier_reason": reason, "tier_deterministic": det, "tasks": ["pdf_alternate"], "alternate_of": r["source_id"], "triage": None}
            for r in report:
                if not r["alternate_found"]:
                    progress(f"  {r['source_id']}: {r['status']}")
        refresh_source_meta(pack, pdir, sources_meta, policy)

        # 2. grounded paid extraction on existing sources (Tier A .gov first)
        def order(s):
            m = sources_meta.get(s.id, {})
            return ({"A": 0, "B": 1, "C": 2}.get(m.get("tier"), 3), 0 if s.domain.endswith(".gov") else 1, int(s.id[1:]))
        existing_stats: dict[str, Any] = {}
        texts_now = refresh_source_meta(pack, pdir, sources_meta, policy)
        for src in sorted([s for s in pack.sources if s.status == "ok" and s.id in sources_meta], key=order):
            meta = sources_meta[src.id]
            if (is_generic_policy(policy) or policy.get("concept_groups")) and not meta.get("duplicate_of"):  # re-assess with the current (deterministic, free) rule
                meta["assessment"] = assess_source(policy, topic, texts_now[src.id], src, meta)
            if meta.get("duplicate_of") or (meta.get("assessment") or {}).get("usable") is False:
                continue  # duplicates and sources assessed as low-value are never paid for
            ok, why = eligible_for_paid(pack, annotations, src.id)
            if not ok and src.id not in annotations.get("paid_extracted", {}):
                existing_stats[src.id] = {"skipped": why}
                continue
            progress(f"Grounded extraction {src.id} (Tier {meta['tier']}, {src.domain}): {why}")
            st = paid_extract(extract_client, pack, pdir, src=src, policy=policy, vpolicy=vpolicy, annotations=annotations, topic=topic["question"], model=model, progress=progress)
            existing_stats[src.id] = st
            pack.save(project.path("evidence.json"))
            project.write("claim_annotations.json", annotations)
            if st["refused"]:
                stopped = f"paid extraction refused for {src.id}: {st.get('refused_reason', '')}"
                break
        salvage(pack, pdir, annotations, {q["id"]: q for q in policy["questions"]}, vpolicy, topic["question"])  # Phase 9.1.2 (free)
        postprocess(pack, annotations, vpolicy, pdir)
        mid = coverage_matrix(policy, P.categorize(pack, annotations, sources_meta))

        # 2b. gap-focused re-extraction: small windows around the topic's own identifiers in GENERAL fetched sources
        focus_terms = policy.get("focus_terms") or []
        open_gaps = [r for r in mid["rows"] if LEVELS.index(r["coverage"]) < LEVELS.index("adequate")]
        focus_stats: dict[str, Any] = {}
        if open_gaps and focus_terms and not stopped:
            general = [s for s in pack.sources if s.status == "ok" and s.id in sources_meta and not sources_meta[s.id].get("vehicle_scope")
                       and not sources_meta[s.id].get("duplicate_of")]
            for src in sorted(general, key=order):
                progress(f"Gap-focused extraction {src.id} (Tier {sources_meta[src.id]['tier']}, {src.domain}) for {[r['id'] for r in open_gaps]}")
                st = paid_extract(extract_client, pack, pdir, src=src, policy=policy, vpolicy=vpolicy, annotations=annotations, topic=topic["question"],
                                  model=model, progress=progress, focus=focus_terms)
                focus_stats[src.id] = st
                if st["refused"]:
                    stopped = f"paid extraction refused for {src.id}: {st.get('refused_reason', '')}"
                    break
            pack.save(project.path("evidence.json"))
            project.write("claim_annotations.json", annotations)
            postprocess(pack, annotations, vpolicy, pdir)
            mid = coverage_matrix(policy, P.categorize(pack, annotations, sources_meta))
        existing_stats["_gap_focused"] = focus_stats

        # 4-5. targeted search only for categories still below adequate
        gaps = [r for r in mid["rows"] if LEVELS.index(r["coverage"]) < LEVELS.index("adequate")]
        search_info["gaps_before_search"] = [r["id"] for r in gaps]
        new_stats: dict[str, Any] = {}
        prev_round = int(prev.get("search_round") or (1 if prev.get("search_tasks") else 0))
        critical_gaps = [r for r in gaps if r["critical"]]
        targeted = bool(prev.get("search_tasks")) and not refresh and prev_round < 2 and bool(critical_gaps)
        search_info["round"] = 2 if targeted else (prev_round if prev.get("search_tasks") and not refresh else 1)
        if gaps and not no_search and not stopped:
            r2 = annotations.get("gap_round2")
            if targeted and r2:  # an interrupted round 2: reuse its exact tasks (cache hits, no new paid searches)
                tasks = r2["tasks"]
                progress(f"Targeted gap search (round 2, resumed) for {r2['categories']}: reusing the recorded tasks")
            elif targeted:  # Phase 9.1.1: ONE narrow repeat round, only for the coverage-gate blockers, preferring new domains
                known_domains = sorted({s.domain for s in pack.sources})
                tasks = plan_gap_tasks(policy, critical_gaps, tried_queries(pdir), prefer_other_than=known_domains)
                annotations["gap_round2"] = {"planned_at": _now(), "categories": [r["id"] for r in critical_gaps], "tasks": tasks, "selected": None}
                project.write("claim_annotations.json", annotations)  # persisted BEFORE paying, so a crash never re-plans (and re-pays) the round
                progress(f"Targeted gap search (round 2) for {[r['id'] for r in critical_gaps]} only")
            else:
                tasks = prev.get("search_tasks") if (prev.get("search_tasks") and not refresh) else plan_gap_tasks(policy, gaps, tried_queries(pdir))
            results = []
            for task in tasks:
                payload = task_payload(task, policy, topic, [], model)
                try:
                    res = search_client.create(payload, purpose=f"p51:search:{project.slug}:{task['id']}", allowance_per_call=int(policy["search"]["search_tokens_allowance_per_call"]))
                except BudgetExceeded as exc:
                    stopped = f"run cap reached before search {task['id']}"
                    progress(f"  {task['id']} REFUSED: {exc}")
                    break
                progress(f"  search {task['id']} {'cache' if res['from_cache'] else 'paid '} cats={task['categories']} searches={res['web_search_calls']} ${res['cost_usd']:.4f} q={res['queries'][:2]}")
                results.append((task, res))
            search_info["tasks"] = tasks
            cands, rejected = candidates_from_results(results, policy)
            known = {normalize_url(s.url) for s in pack.sources}
            fresh = [c for c in cands if c["normalized_url"] not in known]
            if targeted:  # independent evidence: prefer domains the project has no source from yet
                seen_domains = {s.domain for s in pack.sources}
                fresh = [c for c in fresh if domain_of(c["url"]) not in seen_domains] or fresh
            ab = [c for c in fresh if c["tier"] in ("A", "B")]
            pool = ab if len(ab) >= 3 else fresh  # Tier C only when authoritative candidates are scarce
            gcfg = policy.get("gap_search", {})
            pol = dict(policy, selection=dict(policy["selection"], max_sources=int(gcfg.get("max_new_sources", 8))))
            selected, rej2 = select_sources(pool, pol)
            if not targeted and prev.get("search_tasks") and not refresh:
                selected = []  # Phase 9.1.2: replayed (cached) searches never pull leftover candidates into new paid extraction
            if targeted:
                if (annotations.get("gap_round2") or {}).get("selected") is not None:
                    selected = []  # round 2 already chose and fetched its sources; never add more on a resume
                else:
                    annotations["gap_round2"]["selected"] = [s["url"] for s in selected]
                    project.write("claim_annotations.json", annotations)
            rejected += rej2 + [{"url": c["url"], "reason": "Tier C skipped: enough Tier A/B candidates", "tier": c["tier"]} for c in fresh if c not in pool]
            search_info.update({"selected": [s["url"] for s in selected], "rejected": rejected})
            if selected:
                vpolicy, added = verifier_policy_layer(vpolicy, selected)
                layer = project.read("source_policy_layer.json", {}) or {"added": {"1": [], "2": []}}
                for t, ds in added.items():
                    layer.setdefault("added", {}).setdefault(t, [])
                    layer["added"][t] += [d for d in ds if d not in layer["added"][t]]
                project.write("source_policy_layer.json", layer)
                research(settings, project, urls=[s["url"] for s in selected], extract=False, progress=lambda m: progress("  " + m.strip()), policy=vpolicy)
                pack = project.evidence()
                by_norm = {normalize_url(s.url): s for s in pack.sources}
                for s in selected:
                    src = by_norm.get(s["normalized_url"])
                    if src and src.id not in sources_meta:
                        sources_meta[src.id] = {"tier": s["tier"], "tier_reason": s["tier_reason"], "tier_deterministic": s["tier_deterministic"], "tasks": s["tasks"],
                                                "triage": s["triage"], "question_ids_proposed": s["question_ids"], "rank_score": s["rank_score"], "phase": "5.1"}
                texts = refresh_source_meta(pack, pdir, sources_meta, policy)
                for s in selected:
                    src = by_norm.get(s["normalized_url"])
                    if not src or src.status != "ok" or sources_meta[src.id].get("duplicate_of"):
                        continue
                    a = assess_source(policy, topic, texts[src.id], src, sources_meta[src.id])
                    sources_meta[src.id]["assessment"] = a
                    if not a["usable"]:
                        new_stats[src.id] = {"skipped": "; ".join(a["reasons"])}
                        continue
                    progress(f"Grounded extraction {src.id} (new, Tier {sources_meta[src.id]['tier']}, {src.domain})")
                    st = paid_extract(extract_client, pack, pdir, src=src, policy=policy, vpolicy=vpolicy, annotations=annotations, topic=topic["question"], model=model, progress=progress)
                    new_stats[src.id] = st
                    pack.save(project.path("evidence.json"))
                    project.write("claim_annotations.json", annotations)
                    if st["refused"]:
                        stopped = f"paid extraction refused for {src.id}: {st.get('refused_reason', '')}"
                        break
    finally:
        if fetcher is not None:
            ev.http_request = original

    # 6. conflicts (free, local) + final reports
    postprocess(pack, annotations, vpolicy, pdir)
    llm = conflict_llm
    claim_ids_now = sorted(c.id for c in pack.claims)
    if annotations.get("conflict_check_claims") == claim_ids_now and "conflicts" in annotations:
        llm = False  # no new claims since the last check: reuse its result (reruns stay reproducible)
    if llm is None:  # local model only; unavailable = one warning (probed once per run), never fatal
        from .local_extractor import local_extractor

        llm, status = local_extractor(settings, pdir / "logs", lambda m: progress(m.replace("local extractor", "local conflict check")))
        annotations["local_extractor"] = status
    if llm:
        annotations["conflicts"] = P.semantic_conflicts(llm, pack, annotations, policy)
        annotations["conflict_check_claims"] = claim_ids_now
    post = postprocess(pack, annotations, vpolicy, pdir)
    pack.save(project.path("evidence.json"))
    project.write("claim_annotations.json", annotations)
    low_value = [sid for sid, m in sources_meta.items() if m.get("duplicate_of") or (m.get("assessment") or {}).get("usable") is False]
    rejected_all = _prev_rejected(project) + search_info.get("rejected", [])
    cost = budget.summary()
    web_calls = sum(c.get("web_search_calls", 0) for c in cost["calls"])
    out = write_reports(project, topic, policy, pack, annotations, sources_meta, rejected_all, low_value, _header(model, policy, budget, web_calls, "close-gaps (Phase 5.1)"))
    cats, matrix = out["cats"], out["matrix"]
    after_ids = {c["claim_id"] for c in cats["verified"]}
    new_source_ids = {sid for sid, m in sources_meta.items() if m.get("phase") == "5.1" or m.get("alternate_of")}
    gained = after_ids - before_ids
    summary = {
        "generated_at": _now(), "model": model, "stopped": stopped, "cost": {k: v for k, v in cost.items() if k != "calls"}, "calls": cost["calls"],
        "paid_extraction_calls": sum(1 for c in cost["calls"] if c.get("purpose", "").startswith("p51:extract") and not c.get("refused")),
        "paid_search_calls": sum(1 for c in cost["calls"] if c.get("purpose", "").startswith("p51:search") and not c.get("refused")), "web_searches": web_calls,
        "before": before_counts, "after": {k: len(v) for k, v in cats.items()},
        "verified_gained": sorted(gained, key=lambda x: int(x[1:])), "verified_lost": sorted(before_ids - after_ids, key=lambda x: int(x[1:])),
        "gained_from_existing_sources": sorted([c["claim_id"] for c in cats["verified"] if c["claim_id"] in gained and c["source_id"] not in new_source_ids], key=lambda x: int(x[1:])),
        "gained_from_new_sources": sorted([c["claim_id"] for c in cats["verified"] if c["claim_id"] in gained and c["source_id"] in new_source_ids], key=lambda x: int(x[1:])),
        "verified_by_tier": out["verified_by_tier"], "existing_source_extraction": existing_stats, "new_source_extraction": new_stats,
        "search": {k: v for k, v in search_info.items() if k != "rejected"},
        "search_tasks": search_info.get("tasks") or prev.get("search_tasks"), "search_round": search_info.get("round", prev.get("search_round")),
        "pdf_alternates": annotations.get("pdf_alternates"), "held_review_counts": _count(out["held_review"]), "ready": matrix["ready"], "blockers": matrix["blockers"], **post,
    }
    P.write_json(project.path("gap_closure.json"), summary)
    project.set_stage("close_gaps", model=model, cost_usd=round(budget.spent_usd, 6), verified=len(cats["verified"]), ready=matrix["ready"], stopped=stopped)
    project.logger().info("close-gaps: cost=$%.4f verified %s->%s ready=%s", budget.spent_usd, before_counts["verified"], len(cats["verified"]), matrix["ready"])
    return {**summary, "matrix": matrix, "claims": cats, "held_review": out["held_review"], "sources": out["sources_doc"]}


def rebuild_local(settings: Settings, project: Project, progress: Callable[[str], None] = print) -> dict[str, Any]:
    """Phase 9.1.2: re-process ONLY existing project evidence. No web search, no fetching, no paid model. Registers manually
    fetched sources, runs the local (free) extractor on registered sources never extracted, salvages overstated proposals,
    re-derives every mark (including multi-category tags), runs the local conflict check and rebuilds the coverage matrix."""
    from .local_extractor import local_extractor

    pdir = project.dir
    topic = project.read("topic.json")
    policy = load_policy(settings.root, topic, pdir)
    annotations = project.read("claim_annotations.json", {}) or {}
    sources_meta = annotations.setdefault("sources_meta", {})
    annotations["subject_terms"] = policy["keywords"]
    annotations["specific_context"] = policy.get("specific_context")
    vpolicy = load_vpolicy(settings.root, pdir)
    pack = project.evidence()
    registered = register_manual_sources(pack, sources_meta, policy)
    aligned = align_manual_tiers(project, pack, sources_meta, vpolicy)
    texts = refresh_source_meta(pack, pdir, sources_meta, policy)
    for sid in registered:
        sources_meta[sid]["assessment"] = assess_source(policy, topic, texts[sid], pack.source(sid), sources_meta[sid])
    done = set(annotations.get("extracted_sources", [])) | set(annotations.get("paid_extracted", {})) | {c.source_id for c in pack.claims}
    to_extract = [pack.source(sid) for sid in registered if sid not in done and sources_meta[sid]["tier"] in ("A", "B", "C")
                  and (sources_meta[sid].get("assessment") or {}).get("usable") and not sources_meta[sid].get("duplicate_of")]
    llm, status = local_extractor(settings, pdir / "logs", progress)
    annotations["local_extractor"] = status
    ex_stats: dict[str, Any] = {}
    if to_extract and llm is not None:
        ex_stats = P.extract(llm, pack, pdir, topic=topic["question"], sources=to_extract, policy=policy,
                             tier_letters={k: m["tier"] for k, m in sources_meta.items()}, verifier_policy=vpolicy, annotations=annotations, progress=progress)
    if to_extract:  # claims extracted in THIS run were verified at their fetch-time tier: align again
        aligned += [s for s in align_manual_tiers(project, pack, sources_meta, vpolicy) if s not in aligned]
        for sid in sources_meta:
            if sources_meta[sid].get("verifier_tier_aligned") is not None:
                min_tier = int(vpolicy.get("min_tier_for_auto_support", 2))
                for c in pack.claims:
                    if c.source_id == sid and pack.source(sid).tier <= min_tier:
                        c.notes = [n for n in c.notes if not n.startswith("source tier ")]
    qids = {q["id"]: q for q in policy["questions"]}
    postprocess(pack, annotations, vpolicy, pdir)  # support check first, so held claims of this run can be salvaged
    salvaged = salvage(pack, pdir, annotations, qids, vpolicy, topic["question"])
    postprocess(pack, annotations, vpolicy, pdir)
    conflict_check = "not run: local model unavailable (no paid fallback)"
    if llm is not None:
        annotations["conflicts"] = P.semantic_conflicts(llm, pack, annotations, policy)
        annotations["conflict_check_claims"] = sorted(c.id for c in pack.claims)
        conflict_check = "local model check"
    post = postprocess(pack, annotations, vpolicy, pdir)
    pack.save(project.path("evidence.json"))
    project.write("claim_annotations.json", annotations)
    low_value = [sid for sid, m in sources_meta.items() if m.get("duplicate_of") or (m.get("assessment") or {}).get("usable") is False]
    header = {"model": "none (local rebuild)", "policy_layers": policy["layers"], "stage": "rebuild-evidence (Phase 9.1.2, local, $0)", "cost": {"cost_usd": 0.0}}
    out = write_reports(project, topic, policy, pack, annotations, sources_meta, _prev_rejected(project), low_value, header)
    project.set_stage("rebuild_evidence", cost_usd=0.0, verified=len(out["cats"]["verified"]), ready=out["matrix"]["ready"])
    return {"registered": registered, "verifier_tier_aligned": aligned, "local_extraction": {"sources": [s.id for s in to_extract], **ex_stats, "extractor": status},
            "salvaged": salvaged, "conflict_check": conflict_check, "conflicts": annotations.get("conflicts", []), **post,
            "matrix": out["matrix"], "claims": out["cats"]}


def tried_queries(pdir) -> list[str]:
    """Queries the search model already ran for this project (from the audit log), so a re-plan does not pay for them again."""
    import json

    path = pdir / "logs" / "web_search_calls.jsonl"
    out: list[str] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out += json.loads(line).get("queries", [])
            except ValueError:
                continue
    return list(dict.fromkeys(out))


def plan_gap_tasks(policy: dict[str, Any], gaps: list[dict[str, Any]], avoid: list[str] | None = None,
                   prefer_other_than: list[str] | None = None) -> list[dict[str, Any]]:
    """One trusted-domain task per two gap categories (critical first), plus one open-web task for critical gaps.
    Tasks carry the policy's per-category hint and the queries already tried. `prefer_other_than` (targeted round) asks for
    sources from domains the project does not have yet (independent evidence)."""
    cfg = policy.get("gap_search", {})
    hints = dict(policy.get("gap_search_hints", {}))
    if prefer_other_than:
        extra = " Prefer sources from domains OTHER than: " + ", ".join(prefer_other_than[:25]) + " (an independent source is needed)."
        hints = {r["id"]: (hints.get(r["id"], "") + extra).strip() for r in gaps}
    domains = (policy.get("priority_search_domains") or policy["trusted_search_domains"])[:100]
    ordered = sorted(gaps, key=lambda r: (not r["critical"], r["id"]))
    cats = {c["id"]: c for c in policy.get("coverage_categories", [])}
    qids = lambda rows: [q for r in rows for q in (cats.get(r["id"], {}).get("questions") or [r["id"]])]  # noqa: E731
    hint = lambda rows: " ".join(hints[r["id"]] for r in rows if r["id"] in hints)  # noqa: E731
    tasks = []
    for i in range(0, len(ordered), 2):
        group = ordered[i:i + 2]
        tasks.append({"id": f"G{len(tasks) + 1}", "mode": "trusted", "categories": [r["id"] for r in group], "question_ids": qids(group), "allowed_domains": domains,
                      "hint": hint(group), "avoid_queries": list(avoid or [])})
    critical = [r for r in ordered if r["critical"]]
    if critical:
        tasks.append({"id": f"G{len(tasks) + 1}", "mode": "open", "categories": [r["id"] for r in critical], "question_ids": qids(critical), "allowed_domains": [],
                      "hint": hint(critical), "avoid_queries": list(avoid or [])})
    return tasks[: int(cfg.get("max_tasks", 5))]


def _prev_rejected(project: Project) -> list[dict[str, Any]]:
    return (project.read("source_discovery.json", {}) or {}).get("rejected", [])


def _header(model: str, policy: dict[str, Any], budget: RunBudget, web_calls: int, stage: str) -> dict[str, Any]:
    s = budget.summary()
    return {"model": model, "policy_layers": policy["layers"], "stage": stage, "cost": {**{k: v for k, v in s.items() if k != "calls"}, "web_search_calls": web_calls}}


def _count(held: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for h in held:
        out[h["C_class"]] = out.get(h["C_class"], 0) + 1
    return out
