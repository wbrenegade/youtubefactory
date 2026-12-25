"""YouTubeFactory Phase 3 CLI: research -> script -> storyboard -> review/approve -> render.

main.py (Phase 1/2) is unchanged. Nothing in this CLI uploads or publishes.
Run `python factory.py -h` or see README.md (Phase 3 section).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts.youtube_factory.errors import PipelineError
from scripts.youtube_factory.phase3.config import load_settings
from scripts.youtube_factory.phase3.llm import BudgetExceeded, LLMClient, LLMUnavailable
from scripts.youtube_factory.phase3.project import ApprovalError, Project


def _project(settings, slug: str) -> Project:
    project = Project(settings.root, slug)
    if not project.exists():
        raise ApprovalError(f"No project '{slug}'. Create one with: factory.py new \"<question>\"")
    return project


def cmd_doctor(settings, args) -> int:
    print(json.dumps(settings.describe(), indent=2))
    try:
        llm = LLMClient(settings)
        print(f"AI provider: OK ({llm.label}, paid={settings.is_paid_provider})")
    except LLMUnavailable as exc:
        print(f"AI provider: NOT AVAILABLE\n{exc}")
    print("YouTube Data API: " + ("key set (topic discovery uses measured public data)" if settings.youtube_api_key else "no key (topic discovery uses the curated fallback list, no demand data)"))
    model = settings.root / "models" / "kokoro" / "kokoro-v1.0.onnx"
    print("Kokoro model: " + ("present" if model.exists() else "missing (run scripts/download_kokoro_models.py; SAPI fallback will be used)"))
    return 0


def cmd_topics(settings, args) -> int:
    from scripts.youtube_factory.phase3.topics import discover

    result = discover(settings.root, api_key=settings.youtube_api_key, seeds=args.seed or None, max_searches=settings.youtube_max_searches)
    out = settings.data_dir / "topic_candidates_legacy.json"  # Phase 4 discover-topics owns topic_candidates.json
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"mode: {result['mode']}  (quota units ~{result['estimated_quota_units']})\n{result['disclaimer']}\n")
    for i, c in enumerate(result["candidates"][: args.limit], start=1):
        dup = "  [DUPLICATE: " + c["evidence"]["duplicates"][0]["id"] + "]" if c["evidence"].get("duplicates") else ""
        print(f"{i:2d}. {c['score']:.3f}  {c['question']}{dup}")
    print(f"\nSaved {out}")
    return 0


def cmd_discover_topics(settings, args) -> int:
    from scripts.youtube_factory.phase4.discovery import DiscoveryRefused, run_discovery
    from scripts.youtube_factory.phase4.youtube_api import YouTubeApiError, http_transport

    try:
        transport = http_transport(settings.youtube_api_key)
    except YouTubeApiError as exc:
        raise ApprovalError(f"{exc}. Set YOUTUBE_API_KEY (environment variable) to run discovery.") from None
    try:
        result = run_discovery(
            settings.root, transport=transport, refresh=args.refresh, max_quota=args.max_quota or settings.discovery_max_quota,
            allow_expensive=args.allow_expensive, search_hours=settings.yt_search_cache_hours, details_hours=settings.yt_details_cache_hours, dry_run=args.dry_run,
        )
    except DiscoveryRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 5
    if result.get("dry_run"):
        print("Dry run: no API calls made.")
        return 0
    doc, run = result["doc"], result["run"]
    s = doc["stats"]
    print(f"\nQuota used: {run['quota_units_used']} units {run['ledger']['calls']}{'  (PARTIAL: ' + str(run['failed_queries']) + ')' if run['partial'] else ''}")
    print(f"Videos analyzed: {s['videos_analyzed']} (clustered {s['videos_clustered']}; excluded {s['excluded']}); clusters: {s['clusters']} ({s['eligible_clusters']} eligible)\n")
    for c in doc["candidates"][: args.limit]:
        flag = "" if c["eligible"] else "  [not eligible: " + "; ".join(c["ineligible_reasons"])[:90] + "]"
        print(f"{c['rank']:3d}. {c['score']:5.1f}  {c['topic']}  ({c['supporting_video_count']} videos, overlap {c['overlap']['status']}){flag}")
    print("\nWrote data/topic_candidates.json, data/topic_candidates.csv, data/topic_report.md, data/topic_videos.json")
    return 0


def cmd_topic_quota(settings, args) -> int:
    from scripts.youtube_factory.phase4.discovery import last_run

    run = last_run(settings.root)
    if not run:
        print("No discovery run recorded yet (data/discovery_runs.json).")
        return 0
    ledger = run["ledger"]
    print(f"Run {run['run_id']} (refresh={run['refresh']}, partial={run['partial']})")
    print(f"  estimated before run: {run['estimate']['units_low']}-{run['estimate']['units_high']} units "
          f"({run['estimate']['searches_needed']} searches needed, {run['estimate']['searches_from_cache']} from cache)")
    print(f"  actually used:        {run['quota_units_used']} units  calls={ledger['calls']}")
    print(f"  cache:                {ledger['cache']}")
    if ledger["quota_exceeded"]:
        print(f"  QUOTA EXCEEDED: {ledger['quota_exceeded']}")
    for err in ledger["errors"]:
        print(f"  error: {err}")
    from datetime import datetime, timedelta, timezone

    runs = json.loads((settings.data_dir / "discovery_runs.json").read_text(encoding="utf-8"))["runs"]
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    recent = [r for r in runs if datetime.fromisoformat(r["started_at"]) >= cutoff]
    spending = [r for r in runs if r["quota_units_used"]]
    print(f"Last 24 h: {sum(r['quota_units_used'] for r in recent)} units over {len(recent)} discovery run(s) (default daily quota 10,000; resets midnight Pacific).")
    if spending and spending[-1] is not run:
        s = spending[-1]
        print(f"Most recent run that used quota: {s['run_id']}: {s['quota_units_used']} units, calls={s['ledger']['calls']}")
    return 0


def cmd_topic_report(settings, args) -> int:
    path = settings.data_dir / "topic_report.md"
    if not path.exists():
        raise ApprovalError("No data/topic_report.md yet. Run: factory.py discover-topics")
    sys.stdout.reconfigure(encoding="utf-8")
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_queue_topics(settings, args) -> int:
    from scripts.youtube_factory.phase4.topic_queue import TopicQueue, load_candidates

    queue = TopicQueue(settings.root)
    if args.set_status:
        topic_id, status = args.set_status
        rec = queue.set_status(topic_id, status, note=args.note or "")
        queue.save()
        print(f"{topic_id}: {rec['status']}")
        return 0
    if args.rank or args.topic:
        doc = load_candidates(settings.root)
        by_rank = {c["rank"]: c for c in doc["candidates"]}
        by_id = {c["topic_id"]: c for c in doc["candidates"]}
        picks = [by_rank.get(r) or _missing(f"rank {r}") for r in args.rank or []] + [by_id.get(t) or _missing(t) for t in args.topic or []]
        for cand in picks:
            rec = queue.add(cand, status=args.status, reason=args.reason or "", allow_duplicate=args.allow_duplicate or "", run_id=doc["run_id"])
            print(f"queued #{cand['rank']} {cand['topic_id']} ({cand['score']}) -> {rec['status']}")
        queue.save()
    for rec in queue.topics:
        print(f"  {rec['status']:11s} {rec['score']:5.1f}  {rec['topic_id']:24s} {rec['working_title']}" + (f"  [project {rec['project_slug']}]" if rec.get("project_slug") else ""))
    if not queue.topics:
        print("Queue is empty. Add with: factory.py queue-topics --rank 1 [--rank 2 ...]")
    return 0


def _missing(what: str):
    raise ApprovalError(f"No candidate {what} in data/topic_candidates.json")


def cmd_next_topic(settings, args) -> int:
    from scripts.youtube_factory.phase4.topic_queue import next_topic

    result = next_topic(settings, allow_duplicate=args.allow_duplicate or "", dry_run=args.dry_run, allow_parallel=args.allow_parallel)
    c = result["candidate"]
    for s in result["skipped_higher_or_ineligible"]:
        print(f"  skipped #{s['rank']} {s['topic']}: {'; '.join(s['why'])}")
    print(f"Selected #{c['rank']} {c['topic']} (score {c['score']}): {c['working_title']}")
    if args.dry_run:
        print(f"Dry run: would create projects/{result['slug']}")
        return 0
    print(f"Created {result['project_dir']} (status: researching). Discovery evidence saved to discovery_evidence.json.")
    print(f"Next (manual): factory.py research {result['slug']} --url <source> ...  (no script generation was started)")
    return 0


def cmd_find_sources(settings, args) -> int:
    from scripts.youtube_factory.phase5.run import find_sources

    project = _project(settings, args.slug)
    r = find_sources(settings, project, allow_paid=args.allow_paid, run_cap=args.run_cap, refresh=args.refresh, model=args.model, reextract=args.reextract)
    c, cats = r["cost"], r["claims"]
    print(f"\nPaid requests: {c['paid_calls']} (refused {c['refused_calls']}); web searches: {r['web_search_calls']}; cached tasks: {r['cache_hits']}")
    print(f"Tokens: input {c['input_tokens']}, output {c['output_tokens']} (reasoning {c['reasoning_tokens']}); cost ${c['cost_usd']:.4f} of run cap ${c['cap_usd']:.2f}")
    ok = sum(1 for s in r["sources"]["sources"] if s["status"] == "ok")
    print(f"Candidates {r['candidates']}; selected {r['selected']}; fetched ok {ok}; rejected candidates {len(r['rejected'])}")
    print("Claims: " + ", ".join(f"{k} {len(v)}" for k, v in cats.items()))
    _print_matrix(r["matrix"])
    print(f"Wrote {project.dir}\\(sources.json, claims.json, research_report.md, research_gaps.md, source_discovery.json). No script generated.")
    return 0


def _print_matrix(m) -> None:
    for r in m["rows"]:
        print(f"  {r['id']}{'*' if r['critical'] else ' '} {r['coverage']:8s} {r['source_quality']:28s} {', '.join(r['best_claim_ids'][:4]) or '-':22s} {r['label']}")
    print(f"Ready for script generation: {'YES' if m['ready'] else 'NO'}" + ("" if m["ready"] else " - " + "; ".join(m["blockers"])))


def cmd_close_gaps(settings, args) -> int:
    from scripts.youtube_factory.phase5.gaps import close_gaps

    project = _project(settings, args.slug)
    r = close_gaps(settings, project, allow_paid=args.allow_paid, run_cap=args.run_cap, refresh=args.refresh, no_search=args.no_search, model=args.model)
    c = r["cost"]
    print(f"\nPaid calls: {c['paid_calls']} (refused {c['refused_calls']}): grounded extraction {r['paid_extraction_calls']}, search {r['paid_search_calls']}; web searches {r['web_searches']}")
    print(f"Tokens: input {c['input_tokens']}, output {c['output_tokens']}; cost ${c['cost_usd']:.4f} of run cap ${c['cap_usd']:.2f}" + (f"  STOPPED: {r['stopped']}" if r["stopped"] else ""))
    print(f"Verified: {r['before']['verified']} -> {r['after']['verified']} (gained from existing sources {len(r['gained_from_existing_sources'])}, from new sources {len(r['gained_from_new_sources'])}); by tier {r['verified_by_tier']}")
    print("Claims: " + ", ".join(f"{k} {v}" for k, v in r["after"].items()))
    _print_matrix(r["matrix"])
    print(f"Wrote {project.dir}\\(coverage_matrix.json/.md, claims.json, sources.json, research_report.md, research_gaps.md, gap_closure.json). No script generated.")
    return 0


# ---------------------------------------------------------------- Phase 7: domain-agnostic factory

def cmd_classify(settings, args) -> int:
    from scripts.youtube_factory.core.classify import classify

    c = classify(settings.root, args.idea)
    print(json.dumps({"domain": c.domain, "confidence": c.confidence, "reason": c.reason, "alternate": c.alternate}, indent=2))
    if args.verbose:
        print(json.dumps({"scores": c.scores, "matched": c.matched}, indent=2))
    return 0


def _print_run(r) -> None:
    for a in r.actions:
        print(f"  - {a}")
    print(f"State: {r.state}\nNext: {r.stopped}")


def cmd_new_idea(settings, args) -> int:
    from scripts.youtube_factory.core import state
    from scripts.youtube_factory.core.ideas import new_idea

    project = new_idea(settings.root, args.idea, domain=args.domain, theme=args.theme, allow_duplicate=args.allow_duplicate or "")
    topic, plan = project.read("topic.json"), project.read("research_plan.json")
    cls = project.read("idea.json")["classification"]
    print(f"Created {project.dir}\n  domain: {topic['domain']} (confidence {cls['confidence']}, {cls['reason']}; alternate {cls['alternate']})\n  theme: {topic['theme']}")
    print(f"  research questions ({len(plan['questions'])}):")
    for q in plan["questions"]:
        print(f"    [{q['importance']:9s}] {q['id']}: {q['intent']}")
    print(f"State: {state.current(project)}. Stopped before paid research. Continue with: factory.py resume {project.slug} --allow-paid --budget <USD>")
    return 0


def cmd_make(settings, args) -> int:
    from scripts.youtube_factory.core.pipeline import make

    r = make(settings, args.idea, allow_paid=args.allow_paid, budget=args.budget, research_budget=args.research_budget, script_budget=args.script_budget,
             domain=args.domain, theme=args.theme, allow_duplicate=args.allow_duplicate or "")
    print(f"Project: projects/{r.slug}")
    _print_run(r)
    return 0


def cmd_resume(settings, args) -> int:
    from scripts.youtube_factory.core.pipeline import resume

    r = resume(settings, args.slug, allow_paid=args.allow_paid, budget=args.budget, research_budget=args.research_budget, script_budget=args.script_budget)
    _print_run(r)
    return 0


def cmd_publish(settings, args) -> int:
    from scripts.youtube_factory.core.pipeline import publish

    r = publish(settings, args.slug, confirm=args.confirm)
    print(json.dumps(r, indent=2))
    return 0


def cmd_add_idea(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import Queue

    q = Queue(settings.root)
    rec = q.add(args.idea, priority=args.priority, allow_duplicate=args.allow_duplicate or "", domain=args.domain, theme=args.theme)
    q.save()
    print(f"queued {rec['id']} ({rec['priority']}): {rec['idea']}  [{rec['domain']}, confidence {rec['classification']['confidence']}]")
    return 0


def cmd_ideas(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import overview

    ov = overview(settings.root)
    for r in ov["items"]:
        print(f"  {r['id']:4s} {r['status']:26s} {r['priority']:7s} {r['idea']}" + (f"  -> projects/{r['project']}" if r.get("project") else ""))
    for r in ov["unqueued_projects"]:
        print(f"  {'-':4s} {r['status']:26s} {'':7s} {r['idea']}  -> projects/{r['project']} (no queue record)")
    if not ov["items"]:
        print("No ideas queued. Add one with: factory.py add-idea \"<idea>\"")
    return 0


def cmd_pause_idea(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import pause

    r = pause(settings.root, args.key)
    print(f"{r['id']} paused")
    return 0


def cmd_resume_idea(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import resume_item

    r = resume_item(settings.root, args.key)
    print(f"{r['id']} -> {r['status']}")
    return 0


def cmd_remove_idea(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import remove

    r = remove(settings.root, args.key)
    print(f"{r['id']} removed (record kept)")
    return 0


def cmd_autopilot(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import autopilot

    r = autopilot(settings, allow_paid=args.allow_paid, budget_per_project=args.budget_per_project, dry_run=args.dry_run)
    print(("DRY RUN (nothing executed, nothing written)\n" if r.dry_run else "") + f"action: {r.action}\n{r.stopped}")
    if r.project or r.item:
        print(f"item: {r.item}  project: {r.project}  status: {r.status}")
    for d in r.details:
        print(f"  {d}")
    return 0


def cmd_autopilot_status(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import _next_action, lock_for

    lk = lock_for(settings.root)
    info = lk.info() if lk.path.exists() else None
    if info:
        stale, why = lk.stale(info)
        print(f"lock: {'STALE' if stale else 'ACTIVE'} - {why}")
    else:
        print("lock: none (no autopilot running)")
    plan = _next_action(settings.root)
    print(f"next autopilot action: {plan['kind']} - {plan['reason']}" + (f"\n  {plan['hint']}" if plan.get("hint") else ""))
    log = settings.root / "queue" / "autopilot_log.jsonl"
    if log.exists():
        print("recent events:")
        for line in log.read_text(encoding="utf-8").splitlines()[-5:]:
            print("  " + line[:200])
    return 0


def cmd_dashboard(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import dashboard

    print(dashboard(settings))
    return 0


def cmd_accept_render(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import accept_render

    r = accept_render(settings, args.slug, reviewer=args.reviewer)
    print(json.dumps(r, indent=2))
    print("Recorded human video acceptance. Nothing was published; publishing stays manual (factory.py publish).")
    return 0


def cmd_rebuild_evidence(settings, args) -> int:
    from scripts.youtube_factory.phase3.project import Project
    from scripts.youtube_factory.phase5.gaps import rebuild_local

    r = rebuild_local(settings, Project(settings.root, args.slug))
    print(f"LOCAL REBUILD ($0; no web, no paid model). registered={r['registered']} local extraction={r['local_extraction'].get('sources')}")
    print(f"salvaged: {len(r['salvaged'])}  cross-tagged claims: {r['cross_tagged']}  conflict check: {r['conflict_check']} ({len(r['conflicts'])} conflict(s))")
    for row in r["matrix"]["rows"]:
        print(f"  {row['id']:20s} {row['coverage']:9s} {', '.join(row['source_ids'])}")
    print("ready:", r["matrix"]["ready"], "| blockers:", "; ".join(r["matrix"]["blockers"]) or "none")
    return 0


def cmd_writer_context(settings, args) -> int:
    from scripts.youtube_factory.phase3.multipass import plan_prompt
    from scripts.youtube_factory.phase3.workflow import word_targets
    from scripts.youtube_factory.phase3.writer_modes import writer_setup
    from scripts.youtube_factory.phase5.conflicts import EXCLUDED_NOTE

    project = _project(settings, args.slug)
    topic = project.read("topic.json")
    setup = writer_setup(settings.root, project, topic)
    pack = project.evidence()
    excluded = sorted((c.id for c in pack.claims if any(n.startswith(EXCLUDED_NOTE) for n in c.notes)), key=lambda x: int(x[1:]))
    held = [c for c in pack.claims if c.status in ("needs_review", "disputed")]
    print("WRITER CONTEXT PREVIEW (no model call, nothing written, $0)")
    print(f"domain: {topic.get('domain') or '(legacy, none)'}")
    print(f"writer_mode: {setup['mode']}")
    print(f"legacy_battery_prompt: {str(setup['legacy_battery_prompt']).lower()}")
    print(f"editorial_rules: {len(setup['guidance'])}")
    for g in setup["guidance"]:
        print(f"  - {g}")
    print(f"verified claims available: {len(pack.verified_claims())}")
    print(f"held claims (never shown to the writer): {len(held)}")
    print(f"excluded claims: {', '.join(excluded) or 'none'}")
    if args.show_prompt:
        ctx = setup["ctx"]
        print("\n===== SYSTEM (writer) =====\n" + ctx.system)
        print("\n===== SYSTEM (reviewer) =====\n" + ctx.review_system)
        print("\n===== REVIEW CATEGORIES =====\n" + "\n".join(f"{k}. {v}" for k, v in ctx.review_categories.items()))
        print(f"\nsection kinds: {list(ctx.kinds)}\nprocedure labels: {list(ctx.procedures)}\n\n===== PASS 1 PLAN PROMPT =====")
        print(plan_prompt(topic["question"], pack, word_targets(settings.root), ctx))
    return 0


def cmd_visual_plan(settings, args) -> int:
    from scripts.youtube_factory.visuals.planner import plan_summary, write_plan

    plan = write_plan(settings.root, _project(settings, args.slug))
    print(f"Wrote projects/{args.slug}/visuals/visual_plan.json ({len(plan['scenes'])} scenes; local, $0; nothing searched, downloaded or generated)")
    if not plan["script_approved"]:
        print("note: the script is not approved yet; plan is a preview (gather-assets --web needs an approved script or --preview)")
    if args.show:
        print(plan_summary(plan))
    return 0


def cmd_gather_assets(settings, args) -> int:
    from scripts.youtube_factory.visuals.manifest import status_text
    from scripts.youtube_factory.visuals.planner import load_plan

    from scripts.youtube_factory.visuals.search import gather

    project = _project(settings, args.slug)
    images = args.images or not (args.images or args.videos)
    videos = args.videos or not (args.images or args.videos)
    local = args.local or not (args.local or args.web or getattr(args, "pixabay", False))
    if getattr(args, "dry_run", False):
        from scripts.youtube_factory.visuals.search import dry_run

        d = dry_run(settings, project, images=images, videos=videos, web=args.web, local=local, pixabay=getattr(args, "pixabay", False))
        print("DRY RUN (nothing searched, downloaded or written)")
        print(f"plan: {d['plan']}")
        for p in d["providers"]:
            extra = ""
            if p["name"] == "pixabay":
                extra = f"  api configured: {'yes' if p['api_configured'] else 'no'}; rate: {p['rate']}; cache max age {p['cache_max_age_hours']} h"
            print(f"  {p['name']:10s} {'available' if p['available'] else 'unavailable: ' + p['why']}{extra}")
        print(f"scenes to search: {len(d['scenes_to_search'])}; cached searches: {d['cached_searches']}; estimated live requests: {d['estimated_live_requests']}")
        print(f"likely uncovered: {', '.join(d['likely_uncovered']) or 'none'}")
        print(f"dry run clean: {'yes' if d['clean'] else 'no'}")
        return 0 if d["clean"] else 3
    if (args.web or getattr(args, "pixabay", False)) and not args.preview:
        try:
            project.check_render_allowed()
        except ApprovalError as exc:
            raise ApprovalError(f"gather-assets --web runs downstream of script approval ({exc}). Approve first, or pass --preview to collect candidates anyway.") from None
    if args.allow_ai and not (args.budget and args.budget > 0):
        raise ApprovalError("--allow-ai needs --budget <USD> (AI images are paid; nothing is generated without a budget)")
    plan = load_plan(project)
    print(f"gather-assets: images={images} videos={videos} local={local} web={args.web} pixabay={getattr(args, "pixabay", False) or args.web} ai={'yes, budget $%.2f' % args.budget if args.allow_ai else 'no'}"
          + ("" if plan else " (no visual plan yet: building it)"))
    from scripts.youtube_factory.visuals.vision_check import VisionChecker

    verify = VisionChecker(settings, project, offline=bool(getattr(args, "offline", False)),
                           topic=str((project.read("topic.json") or {}).get("question") or ""))
    r = gather(settings, project, images=images, videos=videos, web=args.web, local=local, allow_ai=args.allow_ai, budget=float(args.budget or 0.0),
               offline=bool(getattr(args, "offline", False)), pixabay=bool(getattr(args, "pixabay", False)), cache_only=bool(getattr(args, "cache_only", False)),
               verify=verify)
    print(status_text(project, r["qc"], r["manifest"], r["providers"]))
    vs = verify.summary()
    print(f"vision check: {vs['checked']} verdict(s) known, {vs['rejected']} rejected, {vs['calls_this_run']} call(s) this run, ${vs['usd_this_run']:.4f}"
          + (f" - {vs['disabled']}" if vs["disabled"] else ""))
    return 0


def cmd_visual_review(settings, args) -> int:
    from scripts.youtube_factory.visuals.models import load_policy, read_json, visuals_dir
    from scripts.youtube_factory.visuals.visual_review import contact_sheet, decide

    project = _project(settings, args.slug)
    selection = read_json(visuals_dir(project) / "selection_report.json")
    if not selection:
        print(f"No selection yet. Run: factory.py gather-assets {args.slug} ...")
        return 1
    if args.approve or args.reject:
        if not args.reviewer:
            raise ApprovalError("--reviewer is required to approve or reject visuals")
        decide(project, selection, approve=args.approve or [], reject=args.reject or [], reviewer=args.reviewer, note=args.note or "")
        print(f"Recorded: approved {args.approve or []}, rejected {args.reject or []} (reviewer {args.reviewer}). Rejected files are never selected again"
              f" and their scenes are now NEEDS_REPLACEMENT: run factory.py replace-rejected {args.slug} (free).")
    from scripts.youtube_factory.visuals.visual_review import asset_report

    sheet, rows = contact_sheet(project, selection, load_policy(settings.root))
    report = asset_report(project, selection, load_policy(settings.root))
    sel_rows = [r for r in rows if r["media_type"]]
    print(f"VISUAL REVIEW ({len(sel_rows)} selected asset(s), {len(rows)} scenes)\n  contact sheet: {sheet}\n  asset report:  {report}")
    for r in rows:
        if r["media_type"]:
            print(f"  {r['scene_id']} [{r['status']:12s}] {r['kind']:10s} {r['title'][:55]}  ({r['provider']}; {r['creator'][:24]})" + (f"  WARN {','.join(r['flags'])}" if r["flags"] else ""))
        else:
            print(f"  {r['scene_id']} [-           ] {r['kind']:10s} {r.get('fallback') or ''}" + ("  AI_FALLBACK_CANDIDATE" if r["ai_candidate"] else ""))
    print("Approve only what you have looked at: factory.py visual-review <slug> --approve scene_00X ... --reject scene_00Y --reviewer \"<name>\"")
    return 0


def cmd_replace_rejected(settings, args) -> int:
    from scripts.youtube_factory.visuals.replace import replace_rejected

    r = replace_rejected(settings, _project(settings, args.slug), pixabay=bool(args.pixabay))
    print(f"REPLACE REJECTED: {args.slug}  ($0; {'one targeted Pixabay search per scene allowed' if args.pixabay else 'cache only, no network'})")
    print(f"vacated now: {', '.join(r['vacated']) or 'none (already vacated)'}")
    for row in r["scenes"]:
        print(f"  {row['scene_id']}  goal: {row['visual_goal'] or '-'}")
        print(f"      rejected: {'; '.join(t or '?' for t in row['rejected'])}")
        print(f"      strategy: {row['strategy']}" + (f"  -> {row['asset']} {row['title']!r} (score {row['score']}) PENDING review" if row.get("asset") else ""))
        for key, why in row.get("closest", []):
            print(f"        {key}: {why}")
        if row.get("unscored"):
            print(f"        (+{row['unscored']} cached search results never downloaded/scored: below the pre-screen)")
    print(f"Next: factory.py visual-review {args.slug} (review any replacement), factory.py ai-visual-plan {args.slug} (free)")
    return 0


def cmd_ai_visual_plan(settings, args) -> int:
    from scripts.youtube_factory.visuals.ai_plan import plan_for, summary_text
    from scripts.youtube_factory.visuals.models import visuals_dir, write_json

    project = _project(settings, args.slug)
    p = plan_for(settings, project, args.budget)
    write_json(visuals_dir(project) / "ai_visual_plan.json", p)
    print(summary_text(p))
    return 0


def cmd_generate_ai_visuals(settings, args) -> int:
    from scripts.youtube_factory.visuals.ai_fallback import AIGenerationRefused
    from scripts.youtube_factory.visuals.ai_plan import generate

    project = _project(settings, args.slug)
    try:
        r = generate(settings, project, budget=float(args.budget), allow_paid=bool(args.allow_paid))
    except AIGenerationRefused as exc:
        raise ApprovalError(f"AI generation refused: {exc}") from None
    print(f"generated {len(r['generated'])} AI image(s); project visual-AI spend ${r['spent']:.4f}. All are PENDING human review.")
    print(f"Next: factory.py visual-review {args.slug}")
    return 0


def cmd_approve_visuals(settings, args) -> int:
    from scripts.youtube_factory.visuals.ai_plan import approve_package

    rec = approve_package(settings, _project(settings, args.slug), args.reviewer)
    print(f"Visual package approved by {rec['reviewer']} ({len(rec['assets'])} asset(s); human-approved non-text {rec['approved_nontext_share']:.0%}).")
    return 0


def cmd_visual_status(settings, args) -> int:
    from scripts.youtube_factory.visuals.manifest import load, status_text
    from scripts.youtube_factory.visuals.models import load_policy
    from scripts.youtube_factory.visuals.visual_qc import compute

    project = _project(settings, args.slug)
    plan, selection, manifest = load(project)
    if not plan:
        print(f"No visual plan yet. Run: factory.py visual-plan {args.slug}")
        return 1
    from scripts.youtube_factory.visuals.visual_review import load as load_review

    policy = load_policy(settings.root)
    qc = compute(plan, selection, policy, review=load_review(project))
    print(status_text(project, qc, manifest, (selection or {}).get("providers"), ai_cfg=policy["providers"].get("ai_image") or {}))
    if not selection:
        print(f"\n(no assets gathered yet: factory.py gather-assets {args.slug} --local [--web])")
    return 0


def cmd_reconcile_projects(settings, args) -> int:
    from scripts.youtube_factory.core.autopilot import reconcile

    rows = reconcile(settings.root, apply=args.apply)
    print("APPLIED (queue records added)" if args.apply else "READ-ONLY (nothing written; pass --apply to add queue records)")
    for r in rows:
        print(f"  {r['project']:38s} {r['status']:26s} pipeline={str(r['pipeline']):16s} queue={str(r['queue_item']):5s} {r['action']}")
        if r.get("note"):
            print(f"      {r['note']}")
    return 0


def cmd_next_idea(settings, args) -> int:
    from scripts.youtube_factory.core.ideas import next_idea

    rec, project = next_idea(settings.root)
    print(f"{rec['id']} -> created {project.dir} ({project.read('topic.json')['domain']}). Stopped before paid research.")
    print(f"Continue with: factory.py resume {project.slug} --allow-paid --budget <USD>")
    return 0


def cmd_profiles(settings, args) -> int:
    from scripts.youtube_factory.core.profiles import list_profiles, load_profile
    from scripts.youtube_factory.core.themes import list_themes

    for pid in list_profiles(settings.root):
        p = load_profile(settings.root, pid)
        print(f"  {pid:18s} theme={p['default_theme']:18s} {p['label']}")
    print("Themes: " + ", ".join(list_themes(settings.root)))
    return 0


def cmd_invalidate_render(settings, args) -> int:
    from scripts.youtube_factory.core.pipeline import invalidate_render

    r = invalidate_render(settings, args.slug, reason=args.reason, affected=[s.strip() for s in (args.scenes or "").split(",") if s.strip()], reviewer=args.reviewer, force=args.force)
    print(json.dumps(r, indent=2))
    print(f"Next: factory.py resume {args.slug}  (re-renders; approval unchanged)")
    return 0


def cmd_validate_profiles(settings, args) -> int:
    from scripts.youtube_factory.core.profiles import validate_all

    results = validate_all(settings.root)
    for pid, r in results.items():
        b = r["branding"]
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {pid:18s} brand={b.get('brand_label', '?')!r} theme={b.get('visual_theme', '?')} thumbnail={b.get('thumbnail_style', '?')}")
        for msg in r["problems"]:
            print(f"      problem: {msg}")
        for msg in r["warnings"]:
            print(f"      note: {msg}")
    bad = [pid for pid, r in results.items() if not r["ok"]]
    print(f"{len(results) - len(bad)}/{len(results)} profiles valid")
    return 1 if bad else 0


def cmd_smoke_domains(settings, args) -> int:
    from scripts.youtube_factory.core.fixtures import FIXTURE_DOMAINS, output_dir, render_fixture

    domains = args.domain or list(FIXTURE_DOMAINS)
    print(f"Rendering NON-PUBLISHABLE TEST FIXTURES into {output_dir(settings.root)} (no paid calls, no uploads)")
    results = []
    for d in domains:
        try:
            results.append(render_fixture(settings.root, d, workers=args.workers))
        except Exception as exc:  # noqa: BLE001 - report per domain and continue
            results.append({"domain": d, "passed": False, "stopped": f"{type(exc).__name__}: {exc}"})
    (output_dir(settings.root) / "smoke_report.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    for r in results:
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['domain']}")
        if "video" in r:
            print(f"      video:     {r['video']} ({r['duration_seconds']}s, theme {r['theme']}, brand {r['brand']})")
            print(f"      thumbnail: {r['thumbnail']}")
            print(f"      qc:        {r['qc']}")
            ld = r["layout_diversity"]
            print(f"      layouts:   {ld['distinct_layouts']} distinct / {ld['scenes']} scenes, top {ld['top_layout']} {ld['top_share']:.0%}")
        for msg in r.get("errors", []) + ([r["stopped"]] if r.get("stopped") else []):
            print(f"      error: {msg}")
        for msg in r.get("warnings", []):
            print(f"      warning: {msg}")
    return 0 if all(r["passed"] for r in results) else 1


def cmd_profile_status(settings, args) -> int:
    from scripts.youtube_factory.core.profiles import list_profiles
    from scripts.youtube_factory.core.publishing import profile_status

    ids = [args.profile] if args.profile else list_profiles(settings.root)
    for pid in ids:
        st = profile_status(settings.root, pid)
        print(f"{pid:20s}{st.get('label', 'NOT READY')}")
        if args.profile or not st["publish_ready"]:
            for msg in st["video_problems"]:
                print(f"    video: {msg}")
        if args.profile:
            pub = st.get("publishing", {})
            print(f"    channel: {pub.get('youtube_channel_title') or '(none)'} {pub.get('youtube_channel_id') or ''}".rstrip())
            print(f"    credentials profile: {pub.get('youtube_credentials_profile') or '(none)'}; category {pub.get('youtube_category_id')}; default privacy {pub.get('publish_default_privacy')}")
            for msg in st["publish_blockers"]:
                print(f"    publish blocked: {msg}")
            if st["publish_ready"]:
                print("    publishing configured (the uploader still verifies the live authenticated channel before any upload)")
    return 0


def cmd_preflight_idea(settings, args) -> int:
    from scripts.youtube_factory.core.preflight import format_preflight, preflight_idea

    print(format_preflight(preflight_idea(settings.root, args.idea, domain=args.domain, theme=args.theme)))
    return 0


def cmd_new(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import create_project

    project = create_project(settings, args.question, slug=args.slug, allow_related=args.allow_related or "", fixture=args.fixture)
    print(f"Created {project.dir}")
    return 0


def cmd_research(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import research

    project = _project(settings, args.slug)
    urls = list(args.url or [])
    if args.seeds:
        seeds = json.loads((settings.data_dir / "source_seeds.json").read_text(encoding="utf-8"))["topics"]
        if args.seeds not in seeds:
            raise ApprovalError(f"No seed list '{args.seeds}'. Available: {list(seeds)}")
        urls += seeds[args.seeds]
    if not urls and not args.extract:
        raise ApprovalError("Give --url (repeatable) and/or --seeds <key>, and/or --extract.")
    stats = research(settings, project, urls=urls, extract=args.extract)
    print(json.dumps(stats, indent=2))
    pack = project.evidence()
    print(f"Evidence: {sum(s.status == 'ok' for s in pack.sources)} sources ok, {len(pack.verified_claims())} verified claims / {len(pack.claims)} total")
    return 0


def cmd_claim(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import add_manual_claim

    project = _project(settings, args.slug)
    qids = {}
    if getattr(args, "question", None):  # Phase 9.1.2: tag the human claim with a research question so coverage can use it
        from scripts.youtube_factory.phase5.policy import load_policy as load_research_policy

        qids = {q["id"]: q for q in load_research_policy(settings.root, project.read("topic.json"), project.dir)["questions"]}
        bad = [q for q in args.question if q not in qids]
        if bad:
            raise ApprovalError(f"unknown research question(s) {bad}; valid: {sorted(qids)}")
    norm = lambda t: " ".join(t.split()).lower()  # noqa: E731
    dup = next((c for c in project.evidence().claims if c.source_id == args.source and norm(c.quote) == norm(args.quote) and norm(c.text) == norm(args.text)), None)
    if dup:  # Phase 9.1.5: never add the same human claim twice
        raise ApprovalError(f"{dup.id} already records this exact claim and quote from {args.source} (status {dup.status}); nothing added.")
    claim = add_manual_claim(settings, project, source_id=args.source, quote=args.quote, text=args.text)
    print(f"{claim.id}: {claim.status} {('- ' + '; '.join(claim.notes)) if claim.notes else ''}")
    if claim.status != "unsupported" and qids:
        ann = project.read("claim_annotations.json", {}) or {}
        ann.setdefault("claims", {})[claim.id] = {"question_id": args.question[0], "question_ids": list(args.question),
                                                  "section": qids[args.question[0]]["section"], "model_vehicle_specific": False, "method": "human"}
        project.write("claim_annotations.json", ann)
        print(f"tagged {claim.id} with {args.question}; run: factory.py rebuild-evidence {args.slug} (support, scope and conflict checks still apply)")
    return 0 if claim.status != "unsupported" else 2


def cmd_claim_batch(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import import_claims

    project = _project(settings, args.slug)
    path = Path(args.file) if Path(args.file).is_absolute() else settings.root / args.file
    rejected = 0
    for item, claim, status in import_claims(settings, project, path):
        rejected += status == "rejected"
        print(f"  {claim.id:4s} {status:12s} {item['source']}: {item['text'][:80]}" + (f"  ({'; '.join(claim.notes)})" if claim.notes else ""))
    return 2 if rejected else 0


def cmd_script(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import check_and_storyboard, write_script, write_script_multipass

    project = _project(settings, args.slug)
    if args.engine == "multipass":
        script = write_script_multipass(settings, project, allow_paid=args.allow_paid, run_cap=args.run_cap, design=args.design, offline_draft=args.offline_draft)
        cost = script["paid_cost"]
        print(f"Paid calls: {cost['paid_calls']} (refused {cost['refused_calls']}), input {cost['input_tokens']} tok, output {cost['output_tokens']} tok, cost ${cost['cost_usd']:.4f}")
    else:
        script = write_script(settings, project, minutes=(args.min_minutes, args.max_minutes))
    print(f"Script: {script['word_count']} words, ~{script['estimated_minutes']} min, by {script['generated_by']}")
    summary = check_and_storyboard(settings, project)
    print(json.dumps(summary, indent=2))
    print(f"Review packet: {project.path('review.md')}")
    return 0


def cmd_check(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import check_and_storyboard

    project = _project(settings, args.slug)
    print(json.dumps(check_and_storyboard(settings, project), indent=2))
    for f in project.unresolved():
        print(f"  {f.id} [{f.severity}/{f.kind}] {f.where}: {f.message}")
    print(f"Review packet: {project.path('review.md')}")
    return 0


def cmd_repair(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import targeted_repair

    project = _project(settings, args.slug)
    spec = Path(args.spec) if Path(args.spec).is_absolute() else settings.root / args.spec
    result = targeted_repair(settings, project, spec_path=spec, allow_paid=args.allow_paid, run_cap=args.run_cap)
    c = result["cost"]
    print(f"Paid calls: {c['paid_calls']} (refused {c['refused_calls']}), input {c['input_tokens']} tok, output {c['output_tokens']} tok (reasoning {c['reasoning_tokens']}), cost ${c['cost_usd']:.4f}")
    print("Notes:", result["notes"])
    print(f"Script now {result['script']['word_count']} words. Rebuild on-screen cards, then run: factory.py check {args.slug}")
    return 0


def cmd_onscreen(settings, args) -> int:
    from scripts.youtube_factory.phase3.onscreen import GENERIC_SUBHEAD, apply_cards

    project = _project(settings, args.slug)
    path = Path(args.cards) if Path(args.cards).is_absolute() else settings.root / args.cards
    card_file = json.loads(path.read_text(encoding="utf-8"))
    cards = card_file["cards"]
    script = project.read("script.json")
    domain = project.read("topic.json").get("domain")
    kind_subheads = GENERIC_SUBHEAD if domain and domain != "automotive" else None
    missing = apply_cards(script, cards, card_file.get("headlines"), subheads=card_file.get("subheads"), kind_subheads=kind_subheads)
    script["onscreen_design"] = {"by": "deterministic cards (no model)", "file": path.name}
    project.write("script.json", script)
    project.invalidate_approval("on-screen text changed")
    project.set_stage("onscreen", cards=path.name, missing=len(missing))
    print(f"Applied {len(cards)} cards; scenes without a card (placeholder callout): {missing or 'none'}")
    return 2 if missing else 0


def cmd_set_section(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import set_section

    project = _project(settings, args.slug)
    path = Path(args.file) if Path(args.file).is_absolute() else settings.root / args.file
    result = set_section(settings, project, path)
    print(f"Section replaced: {len(result['before'])} -> {len(result['after'])} sentences, {result['scenes']} scenes; script now {result['words']} words.")
    print(f"Rebuild on-screen cards for this section, then run: factory.py check {args.slug}")
    return 0


def cmd_narration(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import narration_text

    project = _project(settings, args.slug)
    out = project.path(args.out)
    out.write_text(narration_text(project), encoding="utf-8")
    print(f"Wrote {out}")
    return 0


def cmd_metadata(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import make_metadata

    meta = make_metadata(settings, _project(settings, args.slug))
    print(json.dumps({k: meta[k] for k in ("titles", "thumbnail_headlines", "affiliate_categories")}, indent=2))
    return 0


def cmd_resolve(settings, args) -> int:
    project = _project(settings, args.slug)
    project.resolve(args.flag, args.reviewer, args.note)
    from scripts.youtube_factory.phase3.project import write_review

    write_review(project)
    print(f"Resolved {args.flag}. Unresolved remaining: {len(project.unresolved())}")
    return 0


def cmd_approve(settings, args) -> int:
    approval = _project(settings, args.slug).approve(args.reviewer, confirm_reviewed=args.i_have_reviewed)
    print(f"Approved by {approval['reviewer']} at {approval['approved_at']}. Any later edit invalidates this approval.")
    return 0


def cmd_render(settings, args) -> int:
    from scripts.youtube_factory.core.profiles import load_profile
    from scripts.youtube_factory.core.themes import apply_theme, select_theme
    from scripts.youtube_factory.phase3.workflow import render

    project = _project(settings, args.slug)
    topic = project.read("topic.json")
    theme = select_theme(settings.root, topic, load_profile(settings.root, topic["domain"]) if topic.get("domain") else None)  # legacy -> automotive_dark (unchanged)
    with apply_theme(settings.root, theme, topic.get("design")):
        report = render(settings, project, workers=args.workers)
    print(json.dumps({k: report[k] for k in ("video", "thumbnail", "duration_seconds", "narration_engine", "qc_passed", "chapters")}, indent=2))
    print("Not uploaded. Publishing is manual.")
    return 0


def cmd_render_variant(settings, args) -> int:
    from scripts.youtube_factory.phase3.workflow import render_variant

    project = _project(settings, args.slug)
    plan = Path(args.plan) if Path(args.plan).is_absolute() else settings.root / args.plan
    report = render_variant(settings, project, plan_path=plan, workers=args.workers)
    print(json.dumps({k: report[k] for k in ("video", "thumbnail", "duration_seconds", "narration_full_sha256", "base_files_untouched", "qc_passed")}, indent=2))
    print(json.dumps({k: report["layout_plan"][k] for k in ("scenes_changed", "distribution", "max_consecutive_same_composition")}, indent=2))
    print("Not uploaded. Publishing is manual.")
    return 0


def cmd_status(settings, args) -> int:
    projects = [Project(settings.root, args.slug)] if args.slug else [Project(settings.root, p.name) for p in sorted((settings.root / "projects").glob("*")) if (p / "topic.json").exists()]
    for project in projects:
        status = project.read("status.json", {"stages": {}})
        topic = project.read("topic.json", {})
        stages = ", ".join(status["stages"])
        approved = "APPROVED" if project.path("approval.json").exists() else "not approved"
        fixture = " [FIXTURE]" if topic.get("fixture") else ""
        print(f"{project.slug}{fixture}: {topic.get('question')}\n  stages: {stages}\n  {approved}; unresolved flags: {len(project.unresolved()) if project.path('flags.json').exists() else 'n/a'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="factory.py", description="FaceFree Phase 3 (research, scripts, storyboards, approval, render). Never uploads.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="show configuration and provider availability")
    t = sub.add_parser("topics", help="(legacy Phase 3) rank topics; writes data/topic_candidates_legacy.json. Prefer discover-topics")
    t.add_argument("--seed", action="append", help="search query to evaluate (repeatable)")
    t.add_argument("--limit", type=int, default=20)
    dt = sub.add_parser("discover-topics", help="Phase 4: discover, cluster and score topics from YouTube Data API results (cached, quota-checked)")
    dt.add_argument("--refresh", action="store_true", help="ignore the cache and re-run every search (uses quota; prints a warning)")
    dt.add_argument("--max-quota", type=int, help="refuse the run if the estimate exceeds this many units (default YTF_DISCOVERY_MAX_QUOTA=3000)")
    dt.add_argument("--allow-expensive", action="store_true", help="run even if the estimate exceeds the cap")
    dt.add_argument("--dry-run", action="store_true", help="print the quota estimate only; no API calls")
    dt.add_argument("--limit", type=int, default=20)
    sub.add_parser("topic-quota", help="show estimated and actual quota use of the most recent discovery run")
    sub.add_parser("topic-report", help="print data/topic_report.md")
    qt = sub.add_parser("queue-topics", help="add ranked topics to queue/topics.json, list the queue, or change a status")
    qt.add_argument("--rank", type=int, action="append", help="candidate rank to queue (repeatable)")
    qt.add_argument("--topic", action="append", help="candidate topic_id to queue (repeatable)")
    qt.add_argument("--status", choices=("candidate", "queued"), default="queued")
    qt.add_argument("--reason", help="why this topic was selected (default: the discovery reasons)")
    qt.add_argument("--allow-duplicate", help="override the existing-catalog duplicate block, with a reason")
    qt.add_argument("--set-status", nargs=2, metavar=("TOPIC_ID", "STATUS"), help="candidate|queued|researching|scripted|review|approved|rendered|uploaded|failed")
    qt.add_argument("--note")
    nx = sub.add_parser("next-topic", help="pick the best eligible topic, create its project and set it to researching (no research/script started)")
    nx.add_argument("--allow-duplicate", help="override the existing-catalog duplicate block, with a reason")
    nx.add_argument("--dry-run", action="store_true", help="show the pick without creating anything")
    nx.add_argument("--allow-parallel", action="store_true", help="start another project even though one is already active")
    n = sub.add_parser("new", help="create a project for a topic question")
    n.add_argument("question")
    n.add_argument("--slug")
    n.add_argument("--allow-related", help="reason this is distinct from a near-duplicate existing video")
    n.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    r = sub.add_parser("research", help="fetch sources and extract verified claims")
    r.add_argument("slug")
    r.add_argument("--url", action="append")
    r.add_argument("--seeds", help="key in data/source_seeds.json, e.g. 'battery drain'")
    r.add_argument("--extract", action="store_true", help="use the AI provider to propose claims (quotes are verified mechanically)")
    fs = sub.add_parser("find-sources", help="Phase 5: discover sources with paid web search (cached), fetch + verify with the research system; stops before scripts")
    fs.add_argument("slug")
    fs.add_argument("--allow-paid", action="store_true", help="allow paid OpenAI web_search requests for uncached tasks")
    fs.add_argument("--run-cap", type=float, default=0.30, help="maximum USD for this command (also bounded by YTF_MAX_SPEND_USD)")
    fs.add_argument("--refresh", action="store_true", help="ignore the 30-day discovery cache and pay for new searches (prints a warning)")
    fs.add_argument("--model", help="override YTF_RESEARCH_MODEL (default gpt-5.6-luna)")
    fs.add_argument("--reextract", nargs="+", metavar="SOURCE_ID", help="re-run local claim extraction for these fetched sources (free; no new searches)")
    cg = sub.add_parser("close-gaps", help="Phase 5.1: grounded paid extraction on fetched sources, then targeted search for remaining gaps; coverage gate; stops before scripts")
    cg.add_argument("slug")
    cg.add_argument("--allow-paid", action="store_true", help="allow paid (gpt-5.6-luna) extraction/search for uncached requests")
    cg.add_argument("--run-cap", type=float, default=0.25, help="maximum USD for this command (also bounded by YTF_MAX_SPEND_USD)")
    cg.add_argument("--refresh", action="store_true", help="re-plan and re-pay targeted searches (extraction cache is always reused)")
    cg.add_argument("--no-search", action="store_true", help="only reprocess already-fetched sources")
    cg.add_argument("--model", help="override YTF_RESEARCH_MODEL (gpt-5.6-sol is refused)")
    cl = sub.add_parser("classify", help="Phase 7: classify an idea into a domain profile (free, local)")
    cl.add_argument("idea")
    cl.add_argument("--verbose", action="store_true")
    ni = sub.add_parser("new-idea", help="Phase 7: create a project from your own idea; stops before paid research")
    ni.add_argument("idea")
    for sp in (ni,):
        sp.add_argument("--domain", help="override the classified domain (profiles/<domain>.json)")
        sp.add_argument("--theme", help="override the profile's default theme (themes/<theme>.json)")
        sp.add_argument("--allow-duplicate", help="create even if similar to existing work, with a reason")
    mk = sub.add_parser("make", help="Phase 7: idea -> classify -> project -> research plan; paid stages only with --allow-paid --budget")
    mk.add_argument("idea")
    mk.add_argument("--domain")
    mk.add_argument("--theme")
    mk.add_argument("--allow-duplicate")
    rs2 = sub.add_parser("resume", help="Phase 7: continue a project from its next incomplete stage (stops at the approval and publish gates)")
    rs2.add_argument("slug")
    for sp in (mk, rs2):
        sp.add_argument("--allow-paid", action="store_true", help="allow paid research/script stages")
        sp.add_argument("--budget", type=float, help="project total paid budget in USD")
        sp.add_argument("--research-budget", type=float, help="research share of the budget (default 40%%)")
        sp.add_argument("--script-budget", type=float, help="script share of the budget (default 60%%)")
    pb = sub.add_parser("publish", help="Phase 7: upload an approved, rendered, QC-passed project with the existing uploader")
    pb.add_argument("slug")
    pb.add_argument("--confirm", action="store_true", help="actually upload (without it: dry run that writes the upload config)")
    ai = sub.add_parser("add-idea", help="add an idea to the queue (queue/ideas.json)")
    ai.add_argument("idea")
    ai.add_argument("--priority", choices=["high", "normal", "low"], default="normal")
    ai.add_argument("--domain")
    ai.add_argument("--theme")
    ai.add_argument("--allow-duplicate")
    sub.add_parser("ideas", help="list queue items (and projects without a queue record) with their current status")
    for name, hlp in (("pause-idea", "pause a queue item"), ("resume-idea", "un-pause, or clear failed/blocked after fixing the cause"),
                      ("remove-idea", "remove a queue item that has no project yet (the record is kept)")):
        sp = sub.add_parser(name, help=f"Phase 9: {hlp}")
        sp.add_argument("key", help="queue id (I3) or project slug")
    ap = sub.add_parser("autopilot", help="Phase 9: one autopilot step (stops at script review, video review, failures; never approves or publishes)")
    ap.add_argument("--allow-paid", action="store_true")
    ap.add_argument("--budget-per-project", type=float, help="USD budget for NEW projects only (existing budgets are never raised)")
    ap.add_argument("--dry-run", action="store_true", help="show what autopilot would do; executes and writes nothing")
    sub.add_parser("autopilot-status", help="Phase 9: lock, next action and recent autopilot events")
    sub.add_parser("dashboard", help="Phase 9: factory overview")
    ar = sub.add_parser("accept-render", help="Phase 9: record human acceptance of a QC-passed render (does NOT publish)")
    ar.add_argument("slug")
    ar.add_argument("--reviewer", required=True)
    vp = sub.add_parser("visual-plan", help="Phase 10: build visuals/visual_plan.json from the storyboard (local, $0; no search/download)")
    vp.add_argument("slug")
    vp.add_argument("--show", action="store_true", help="print a human-readable summary")
    ga = sub.add_parser("gather-assets", help="Phase 10: search licensed media, check rights, select per scene (no paid AI by default)")
    ga.add_argument("slug")
    ga.add_argument("--images", action="store_true")
    ga.add_argument("--videos", action="store_true")
    ga.add_argument("--web", action="store_true", help="search web providers (Wikimedia Commons; stock if an API key is set)")
    ga.add_argument("--local", action="store_true", help="search assets/library (default when neither --web nor --local is given)")
    ga.add_argument("--allow-ai", action="store_true", help="allow paid AI still images as a fallback (also needs --budget and an enabled provider)")
    ga.add_argument("--budget", type=float, default=0.0)
    ga.add_argument("--preview", action="store_true", help="allow --web before script approval (candidates only; render still needs approval)")
    ga.add_argument("--offline", action="store_true", help="re-select from cached search results and downloaded files only (no network)")
    ga.add_argument("--pixabay", action="store_true", help="search Pixabay (needs PIXABAY_API_KEY); --web = all configured web providers")
    ga.add_argument("--cache-only", action="store_true", help="search from cached results only (no API requests); downloads of cached results are allowed")
    ga.add_argument("--dry-run", action="store_true", help="report provider/API status, cache hits, estimated live requests and likely gaps; writes nothing")
    vr = sub.add_parser("visual-review", help="Phase 10.1: contact sheet of selected media; approve/reject per scene (web/AI media render only after approval)")
    vr.add_argument("slug")
    vr.add_argument("--approve", nargs="*", help="scene ids whose selected asset you approve after looking at it")
    vr.add_argument("--reject", nargs="*", help="scene ids whose selected asset you reject (never selected again)")
    vr.add_argument("--reviewer")
    vr.add_argument("--note")
    rr = sub.add_parser("replace-rejected", help="Phase 10.4.1: vacate human-rejected selections and pick cached alternates (free; pending review)")
    rr.add_argument("slug")
    rr.add_argument("--pixabay", action="store_true", help="allow ONE targeted Pixabay search per rejected scene from its visual goal (free)")
    avp = sub.add_parser("ai-visual-plan", help="Phase 10.4: rank AI-still candidates, planned scenes, predicted coverage, max cost (free; nothing generated)")
    avp.add_argument("slug")
    avp.add_argument("--budget", type=float, default=None)
    gav = sub.add_parser("generate-ai-visuals", help="Phase 10.4: PAID one-batch AI stills for the planned scenes (pending human review)")
    gav.add_argument("slug")
    gav.add_argument("--budget", type=float, required=True)
    gav.add_argument("--allow-paid", action="store_true", help="explicit permission to spend")
    apv = sub.add_parser("approve-visuals", help="Phase 10.4: final visual-package approval (all decisions made, hashes unchanged)")
    apv.add_argument("slug")
    apv.add_argument("--reviewer", required=True)
    vs = sub.add_parser("visual-status", help="Phase 10: media coverage, rights and AI spend for a project")
    vs.add_argument("slug")
    wc = sub.add_parser("writer-context", help="Phase 9.1.4: show the writer mode and exact context the paid script writer WOULD get ($0, no model call)")
    wc.add_argument("slug")
    wc.add_argument("--show-prompt", action="store_true", help="print the full system/reviewer prompts and the pass-1 plan prompt")
    rb = sub.add_parser("rebuild-evidence", help="Phase 9.1.2: re-process existing evidence only (local, $0): salvage, multi-category tags, conflicts, coverage")
    rb.add_argument("slug")
    rc = sub.add_parser("reconcile-projects", help="Phase 9: show how existing projects map into the queue (read-only by default)")
    rc.add_argument("--apply", action="store_true", help="add queue records for unqueued managed projects")
    sub.add_parser("next-idea", help="Phase 7: create a project for the next pending idea (stops before paid research)")
    sub.add_parser("profiles", help="Phase 7: list domain profiles and themes")
    ps = sub.add_parser("profile-status", help="Phase 8.1: which profiles can make videos and which can publish (and why not)")
    ps.add_argument("profile", nargs="?")
    pf = sub.add_parser("preflight-idea", help="Phase 8.1: free dry run for an idea: domain, profile, theme, voice, sources, paid stages, gates (no project, no API calls)")
    pf.add_argument("idea")
    pf.add_argument("--domain")
    pf.add_argument("--theme")
    ir = sub.add_parser("invalidate-render", help="Phase 8.5: reject a finished render after human review (archives the package, keeps history and approval)")
    ir.add_argument("slug")
    ir.add_argument("--reason", required=True)
    ir.add_argument("--scenes", help="comma-separated affected scene ids")
    ir.add_argument("--reviewer", default="human")
    ir.add_argument("--force", action="store_true", help="allow while the state says 'rendering' (only if no render process is actually running)")
    sub.add_parser("validate-profiles", help="Phase 8: validate every profile (schema, source policy, theme, branding, metadata, visuals)")
    sd = sub.add_parser("smoke-domains", help="Phase 8: render the NON-PUBLISHABLE domain fixtures into fixtures/domain_render/output (no paid calls, no upload)")
    sd.add_argument("--domain", action="append", help="render only this fixture domain (repeatable)")
    sd.add_argument("--workers", type=int)
    c = sub.add_parser("claim", help="add a human-entered claim with a verbatim quote from a fetched source")
    c.add_argument("slug")
    c.add_argument("--source", required=True)
    c.add_argument("--quote", required=True)
    c.add_argument("--text", required=True)
    c.add_argument("--question", action="append", help="research question id(s) this claim answers (repeatable); needed for Phase 5 coverage")
    cb = sub.add_parser("claim-batch", help="import claims (verbatim quotes from fetched sources) from a JSON file")
    cb.add_argument("slug")
    cb.add_argument("file")
    s = sub.add_parser("script", help="generate the script with the AI provider, then check + storyboard")
    s.add_argument("slug")
    s.add_argument("--min-minutes", type=float, default=7.0)
    s.add_argument("--max-minutes", type=float, default=9.0)
    s.add_argument("--engine", choices=("multipass", "legacy"), default="multipass", help="multipass = Phase 3.1 accuracy-first engine (production)")
    s.add_argument("--allow-paid", action="store_true", help="explicitly allow paid model calls for this command")
    s.add_argument("--run-cap", type=float, default=1.00, help="maximum USD for this command (in addition to YTF_MAX_SPEND_USD)")
    s.add_argument("--design", choices=("local", "paid"), default="local", help="model for on-screen text/visual design (local = free)")
    s.add_argument("--offline-draft", action="store_true", help="use the local fallback model; result is labeled and blocked from approval")
    ck = sub.add_parser("check", help="re-run checks, storyboard and review packet (after manual edits)")
    ck.add_argument("slug")
    rp = sub.add_parser("repair", help="Phase 3.2: one targeted paid call to repair open blockers (validated before saving)")
    rp.add_argument("slug")
    rp.add_argument("--spec", required=True, help="repair spec JSON (sections/sentences to touch, claims, rules, order rules)")
    rp.add_argument("--allow-paid", action="store_true")
    rp.add_argument("--run-cap", type=float, default=0.25)
    oc = sub.add_parser("onscreen", help="rebuild captions/headlines/visual cards deterministically from a cards file (no model)")
    oc.add_argument("slug")
    oc.add_argument("--cards", required=True)
    ss = sub.add_parser("set-section", help="replace one section's sentences from a reviewed edit file (no model)")
    ss.add_argument("slug")
    ss.add_argument("--file", required=True)
    nt = sub.add_parser("narration", help="write viewer-facing narration only (plain text) for human review")
    nt.add_argument("slug")
    nt.add_argument("--out", default="final_narration_review.txt")
    m = sub.add_parser("metadata", help="generate titles, thumbnail headlines, description, affiliate categories")
    m.add_argument("slug")
    rs = sub.add_parser("resolve", help="resolve a review flag with a note")
    rs.add_argument("slug")
    rs.add_argument("flag")
    rs.add_argument("--reviewer", required=True)
    rs.add_argument("--note", required=True)
    a = sub.add_parser("approve", help="approve research/script/storyboard for rendering")
    a.add_argument("slug")
    a.add_argument("--reviewer", required=True)
    a.add_argument("--i-have-reviewed", action="store_true")
    rd = sub.add_parser("render", help="render an approved project with Kokoro + the Phase 2 renderer")
    rd.add_argument("slug")
    rd.add_argument("--workers", type=int)
    rv = sub.add_parser("render-variant", help="Phase 3.4: re-render an approved project with a render-only visual plan (reuses narration audio, new output id)")
    rv.add_argument("slug")
    rv.add_argument("--plan", required=True, help="visual plan JSON (layouts/compositions only; text is validated against approved scenes)")
    rv.add_argument("--workers", type=int)
    st = sub.add_parser("status", help="show project stages")
    st.add_argument("slug", nargs="?")
    return p


COMMANDS = {
    "doctor": cmd_doctor, "topics": cmd_topics, "discover-topics": cmd_discover_topics, "topic-quota": cmd_topic_quota, "topic-report": cmd_topic_report,
    "queue-topics": cmd_queue_topics, "next-topic": cmd_next_topic, "find-sources": cmd_find_sources, "close-gaps": cmd_close_gaps, "classify": cmd_classify, "new-idea": cmd_new_idea, "make": cmd_make,
    "resume": cmd_resume, "publish": cmd_publish, "add-idea": cmd_add_idea, "ideas": cmd_ideas, "next-idea": cmd_next_idea, "profiles": cmd_profiles, "pause-idea": cmd_pause_idea, "resume-idea": cmd_resume_idea, "remove-idea": cmd_remove_idea, "autopilot": cmd_autopilot,
    "autopilot-status": cmd_autopilot_status, "dashboard": cmd_dashboard, "accept-render": cmd_accept_render, "reconcile-projects": cmd_reconcile_projects, "rebuild-evidence": cmd_rebuild_evidence, "writer-context": cmd_writer_context, "visual-plan": cmd_visual_plan, "gather-assets": cmd_gather_assets, "visual-status": cmd_visual_status, "ai-visual-plan": cmd_ai_visual_plan, "replace-rejected": cmd_replace_rejected, "generate-ai-visuals": cmd_generate_ai_visuals, "approve-visuals": cmd_approve_visuals, "visual-review": cmd_visual_review, "validate-profiles": cmd_validate_profiles, "invalidate-render": cmd_invalidate_render, "profile-status": cmd_profile_status, "preflight-idea": cmd_preflight_idea, "smoke-domains": cmd_smoke_domains, "new": cmd_new, "research": cmd_research, "claim": cmd_claim, "claim-batch": cmd_claim_batch,
    "script": cmd_script, "check": cmd_check, "metadata": cmd_metadata, "repair": cmd_repair, "onscreen": cmd_onscreen, "set-section": cmd_set_section, "narration": cmd_narration, "resolve": cmd_resolve,
    "approve": cmd_approve, "render": cmd_render, "render-variant": cmd_render_variant, "status": cmd_status,
}


def main() -> int:
    args = build_parser().parse_args()
    from scripts.youtube_factory.envcheck import environment_problem

    problem = environment_problem(Path(__file__).resolve().parent)
    if problem:
        print(f"ENVIRONMENT: {problem}", file=sys.stderr)
        return 5
    settings = load_settings(Path(__file__).resolve().parent)
    try:
        return COMMANDS[args.cmd](settings, args)
    except LLMUnavailable as exc:
        print(f"AI PROVIDER UNAVAILABLE:\n{exc}", file=sys.stderr)
        return 3
    except BudgetExceeded as exc:
        print(f"SPENDING LIMIT: {exc}", file=sys.stderr)
        return 4
    except (ApprovalError, PipelineError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
