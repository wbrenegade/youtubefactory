"""Phase 3 workflow steps used by factory.py. Each step logs to projects/<slug>/logs/factory.log."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..errors import PipelineError
from .checks import run_checks, save_flags
from .config import Settings
from .evidence import add_claim, extract_claims_with_llm, fetch_sources, load_policy, recheck_conflicts
from .llm import LLMClient, LLMUnavailable
from .metadata import captions_srt, chapters_from_manifest, cited_sources, compose_description, generate_metadata
from .project import ApprovalError, Project, now, slugify, write_review
from .scriptgen import generate_script, word_targets
from .storyboard import build_storyboard, to_render_content
from .topics import existing_topics, find_duplicates

CHANNEL = "Before You Replace It"


def create_project(settings: Settings, question: str, *, slug: str | None = None, allow_related: str = "", fixture: bool = False) -> Project:
    slug = slug or slugify(question)
    project = Project(settings.root, slug)
    if project.exists():
        raise ApprovalError(f"Project '{slug}' already exists at {project.dir}.")
    dups = [d for d in find_duplicates(question, existing_topics(settings.root)) if d["id"] != f"projects/{slug}"]
    if dups and not allow_related:
        listing = "\n".join(f"  {d['id']}: {d['text']} (similarity {d['similarity']})" for d in dups)
        raise ApprovalError(f"Topic is a near-duplicate of existing work:\n{listing}\nChoose a different topic, or pass --allow-related \"<why this is a distinct video>\".")
    project.write("topic.json", {"question": question, "slug": slug, "channel": CHANNEL, "created_at": now(), "fixture": fixture, "related_to": dups, "allow_related_reason": allow_related or None})
    project.set_stage("created")
    project.logger().info("project created: %s (fixture=%s, related=%s)", question, fixture, [d["id"] for d in dups])
    return project


def research(settings: Settings, project: Project, *, urls: list[str], extract: bool, progress: Any = print, policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """`policy` lets Phase 5 pass data/source_policy.json plus deterministic A/B domain additions; verification rules are unchanged."""
    log = project.logger()
    topic = project.read("topic.json")["question"]
    policy = policy or load_policy(settings.root)
    pack = project.evidence()
    added = fetch_sources(pack, urls, project.dir / "sources", policy)
    for s in added:
        progress(f"  {s.id} tier {s.tier} {s.status:7s} {s.url}" + (f"  ({s.error[:80]})" if s.error else ""))
    stats: dict[str, Any] = {"fetched_ok": sum(s.status == "ok" for s in added), "failed_or_blocked": sum(s.status != "ok" for s in added)}
    if extract:
        llm = LLMClient(settings, audit_dir=project.dir / "logs")
        progress(f"  extracting claims with {llm.label} (quotes are verified against the fetched text)...")
        stats.update(extract_claims_with_llm(llm, pack, project.dir, topic, policy))
        stats["extracted_by"] = llm.label
    stats["conflicts"] = len(recheck_conflicts(pack, policy))
    pack.save(project.path("evidence.json"))
    project.invalidate_approval("evidence changed")
    project.set_stage("research", **stats)
    log.info("research: %s", stats)
    return stats


def add_manual_claim(settings: Settings, project: Project, *, source_id: str, quote: str, text: str, method: str = "human", topic: str = "") -> Any:
    pack = project.evidence()
    claim = add_claim(pack, project.dir, text=text, source_id=source_id, quote=quote, method=method, policy=load_policy(settings.root), topic=topic or project.read("topic.json")["question"])
    recheck_conflicts(pack, load_policy(settings.root))
    pack.save(project.path("evidence.json"))
    project.invalidate_approval("evidence changed")
    project.logger().info("manual claim %s status=%s", claim.id, claim.status)
    return claim


def import_claims(settings: Settings, project: Project, path: Path) -> list[Any]:
    """Import claims from a JSON file; each quote is verified against the already-fetched source text.
    Claims whose quote is not found are rejected (removed), never kept as 'supported'."""
    data = json.loads(path.read_text(encoding="utf-8"))
    method = data.get("method", "human")
    results = []
    for item in data["claims"]:
        pack = project.evidence()
        dup = next((c for c in pack.claims if c.source_id == item["source"] and c.quote.strip() == item["quote"].strip()), None)
        if dup:
            results.append((item, dup, "duplicate"))
            continue
        claim = add_manual_claim(settings, project, source_id=item["source"], quote=item["quote"], text=item["text"], method=method, topic=item.get("topic", ""))
        if claim.status == "unsupported":
            pack = project.evidence()
            pack.claims = [c for c in pack.claims if c.id != claim.id]
            pack.save(project.path("evidence.json"))
            results.append((item, claim, "rejected"))
        else:
            results.append((item, claim, claim.status))
    project.set_stage("evidence_import", file=path.name, added=sum(r[2] in ("verified", "needs_review", "disputed") for r in results), rejected=sum(r[2] == "rejected" for r in results))
    return results


def write_script(settings: Settings, project: Project, *, minutes: tuple[float, float], progress: Any = print) -> dict[str, Any]:
    llm = LLMClient(settings, audit_dir=project.dir / "logs")
    topic = project.read("topic.json")["question"]
    started = time.time()
    script = generate_script(llm, topic, project.evidence(), settings.root, minutes, progress=progress)
    script["generation_seconds"] = round(time.time() - started, 1)
    script["llm_calls"] = llm.calls
    project.write("script.json", script)
    project.invalidate_approval("script changed")
    project.set_stage("script", generated_by=llm.label, words=script["word_count"], minutes=script["estimated_minutes"])
    project.logger().info("script generated by %s: %s words", llm.label, script["word_count"])
    return script


def split_sentence_scenes(sentences: list[dict[str, Any]], lo: int = 22, hi: int = 48) -> list[dict[str, Any]]:
    """Group tagged sentences into scenes. Never mixes key-off and engine-running steps in one scene."""
    scenes: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for s in sentences:
        n_cur = sum(len(x["text"].split()) for x in cur)
        procs = {x.get("procedure", "none") for x in cur} - {"none"}
        conflict = s.get("procedure", "none") != "none" and procs and s.get("procedure") not in procs
        if cur and (conflict or (n_cur >= lo and n_cur + len(s["text"].split()) > hi)):
            scenes.append(cur)
            cur = []
        cur.append(s)
    if cur:
        tail_procs = {x.get("procedure", "none") for x in cur} - {"none"}
        last_procs = ({x.get("procedure", "none") for x in scenes[-1]} - {"none"}) if scenes else set()
        if scenes and sum(len(x["text"].split()) for x in cur) < 12 and not (tail_procs and last_procs and tail_procs != last_procs):
            scenes[-1].extend(cur)
        else:
            scenes.append(cur)
    out = []
    for group in scenes:
        ids = sorted({c for x in group for c in x.get("claim_ids", [])}, key=lambda c: int(c[1:]) if c[1:].isdigit() else 0)
        out.append({"narration": " ".join(x["text"].strip() for x in group), "claim_ids": ids, "sentences": group})
    return out


def write_script_multipass(settings: Settings, project: Project, *, allow_paid: bool, run_cap: float, design: str = "local", offline_draft: bool = False, progress: Any = print) -> dict[str, Any]:
    from .llm import RunBudget
    from .multipass import run_multipass

    log = project.logger()
    topic_data = project.read("topic.json")
    topic = topic_data["question"]
    profile = None
    if topic_data.get("domain"):  # Phase 7 idea project: domain-specific writer context and deterministic cards
        from ..core.profiles import load_profile

        profile = load_profile(settings.root, topic_data["domain"])
    from .writer_modes import writer_setup

    setup = writer_setup(settings.root, project, topic_data, profile)  # Phase 9.1.4: legacy_battery / legacy_automotive / automotive_diagnostic / generic_profile
    ctx, writer_mode = setup["ctx"], setup["mode"]
    log.info("writer mode %s; editorial rules from conflict_resolutions.json: %s", writer_mode, setup["guidance"])
    pack = project.evidence()
    targets = word_targets(settings.root, ctx.minutes) if ctx.minutes else word_targets(settings.root)
    budget = RunBudget(cap_usd=run_cap)
    audit = project.dir / "logs"
    if offline_draft:
        writer = LLMClient(settings, audit_dir=audit)  # local fallback model, labeled as a draft
    else:
        if not settings.script_provider or not settings.script_model:
            raise LLMUnavailable("Production script model is not configured. Set YTF_SCRIPT_PROVIDER=openai_compatible and YTF_SCRIPT_MODEL=<model> (env or .env). The local model is only available with --offline-draft.")
        writer = LLMClient(settings, audit_dir=audit, role="script", allow_paid=allow_paid, run_budget=budget)
        if not writer.s.is_paid_provider:
            log.info("script provider %s is not a paid API", writer.label)
    progress(f"  writer: {writer.label}  (run cap ${run_cap:.2f}, lifetime cap ${writer.s.max_spend_usd:.2f}, ledger ${writer.ledger.total():.4f})")
    started = time.time()
    try:
        result = run_multipass(writer, topic, pack, targets, progress=progress, ctx=ctx, checkpoint=project.dir / "multipass" / "unfinished.json")
    finally:
        project.write("multipass/run_cost.json", {"writer": writer.label, **budget.summary()})
    for name in ("plan", "draft", "review", "revised"):
        project.write(f"multipass/{name}.json", result[name])
    return _save_multipass_script(settings, project, topic_data=topic_data, profile=profile, writer_mode=writer_mode, pack=pack, targets=targets,
                                  result=result, writer=writer, budget=budget, started=started, design=design, offline_draft=offline_draft)


def _save_multipass_script(settings: Settings, project: Project, *, topic_data: dict[str, Any], profile: dict[str, Any] | None, writer_mode: str,
                           pack: Any, targets: dict[str, Any], result: dict[str, Any], writer: Any, budget: Any, started: float, design: str = "local",
                           offline_draft: bool = False) -> dict[str, Any]:
    """script.json (scenes, cards, review record) from a multipass result: shared by the writer and the automatic flag repair."""
    from .multipass import script_words
    from .scriptgen import design_scene, is_battery_topic

    log = project.logger()
    topic = topic_data["question"]
    audit = project.dir / "logs"
    sections = []
    if profile is not None:  # idea projects: no model designs on-screen text; cards are built deterministically below
        designer_label = "deterministic auto-cards (no model)"
        for sec in result["revised"]["sections"]:
            meta = {"id": sec["id"], "kind": sec.get("kind", "explanation"), "title": sec.get("title", sec["id"]), "goal": sec.get("purpose", "")}
            sections.append({**meta, "procedure_context": "none", "scenes": split_sentence_scenes(sec["sentences"]), "generation_problems": []})
    else:
        designer = writer if design == "paid" else LLMClient(settings, audit_dir=audit)
        designer_label = designer.label
        verified = {c.id for c in pack.verified_claims()}
        battery = is_battery_topic(topic)
        for sec in result["revised"]["sections"]:
            meta = {"id": sec["id"], "kind": sec.get("kind", "cause"), "title": sec.get("title", sec["id"]), "goal": sec.get("purpose", "")}
            chunks = split_sentence_scenes(sec["sentences"])
            scenes, prev = [], []
            for k, chunk in enumerate(chunks, start=1):
                progress(f"    design {sec['id']} scene {k}/{len(chunks)} ({designer.label})")
                designed = design_scene(designer, topic, meta, chunk, prev, battery, verified)
                prev.append(designed["visual"]["type"])
                scenes.append(designed)
            sections.append({**meta, "procedure_context": sec.get("procedure_context", "none"), "scenes": scenes, "generation_problems": []})
    missing = list(result["plan"].get("missing_evidence", []))
    missing += [{"needed_for": r.get("finding_id"), "description": r.get("note", "")} for r in result["revised"].get("resolutions", []) if r.get("action") == "missing_evidence"]
    words = script_words(result["revised"])
    script = {
        "topic": topic,
        "engine": "multipass-3.1",
        **({"format": topic_data["format"]} if topic_data.get("format") not in (None, "explainer") else {}),
        "generated_by": writer.label + (" (OFFLINE DRAFT - not for production)" if offline_draft else ""),
        "offline_draft": offline_draft,
        "design_by": designer_label,
        "generated_at": result["generated_at"],
        "targets": targets,
        "sections": sections,
        "review_findings": result["review"]["findings"],
        "review_summary": result["review"].get("summary", ""),
        "resolutions": result["revised"].get("resolutions", []),
        "missing_evidence": missing,
        "uncertainties": result["plan"].get("uncertainties", []),
        "word_count": words,
        "estimated_minutes": round(words / targets["wpm"], 2),
        "generation_seconds": round(time.time() - started, 1),
        "paid_cost": budget.summary() | {"calls": None},
    }
    if profile is not None:
        from ..core.cards import auto_cards
        from ..scenes_v2 import supported_visual_types
        from .onscreen import GENERIC_SUBHEAD, apply_cards

        script["domain"] = profile["id"]
        script["writer_mode"] = writer_mode
        script["theme"] = topic_data.get("theme")
        cards, heads = auto_cards(script, profile, supported_visual_types())
        generic = profile["id"] != "automotive"
        apply_cards(script, cards, heads, kind_subheads=GENERIC_SUBHEAD if generic else None, limit=72 if generic else 32)  # Phase 8.6: full titles
        script["onscreen_design"] = {"by": "deterministic auto-cards (no model)", "profile": profile["id"]}
        project.write("onscreen_cards_auto.json", {"headlines": heads, "cards": cards})
    project.write("script.json", script)
    project.invalidate_approval("script changed")
    project.set_stage("script", engine="multipass-3.1", generated_by=script["generated_by"], words=words, cost_usd=round(budget.spent_usd, 4))
    log.info("multipass script by %s: %s words, cost $%.4f", writer.label, words, budget.spent_usd)
    return script


def targeted_repair(settings: Settings, project: Project, *, spec_path: Path, allow_paid: bool, run_cap: float, progress: Any = print) -> dict[str, Any]:
    """Phase 3.2: one targeted paid call to repair open blockers; validated deterministically before saving."""
    from .llm import RunBudget
    from .repair import SYSTEM as REPAIR_SYSTEM, apply_repair, build_prompt, validate_repair
    from .writer_modes import writer_setup

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    script = project.read("script.json")
    pack = project.evidence()
    targets = script.get("targets") or word_targets(settings.root)
    word_range = (targets["min"], targets["max"])
    flags = project.flags()
    blockers = [f"{f.id} [{f.severity}/{f.kind}] {f.where}: {f.message}" for f in flags if f.severity == "block" or f.kind in ("repetition", "possible_hidden_fact")]
    blockers = [b for b in blockers if "onscreen" not in b]  # on-screen cards are rebuilt locally, not by the paid model
    budget = RunBudget(cap_usd=run_cap)
    llm = LLMClient(settings, audit_dir=project.dir / "logs", role="script", allow_paid=allow_paid, run_budget=budget)
    progress(f"  repair model: {llm.label}  (repair cap ${run_cap:.2f}, lifetime ledger ${llm.ledger.total():.4f} of ${llm.s.max_spend_usd:.2f})")
    procedures = writer_setup(settings.root, project)["ctx"].procedures  # the labels this project's writer mode produces
    prompt = build_prompt(script, pack, blockers, spec["rewrite_sections"], spec["sentence_edits"], spec["claim_ids"], spec["rules"], word_range, procedures)
    validator = lambda d: validate_repair(d, script, pack, spec["rewrite_sections"], spec["sentence_edits"], spec["order_rules"], word_range,  # noqa: E731
                                          tuple(spec.get("procedure_sections", [])), procedures)
    try:
        data = llm.generate_json(REPAIR_SYSTEM, prompt, purpose="p32:repair", max_tokens=int(spec.get("max_tokens", 5000)), validator=validator, repairs=1)
    finally:
        project.write("repair_p32/run_cost.json", {"model": llm.label, **budget.summary()})
    project.write("repair_p32/response.json", data)
    repaired = apply_repair(script, data)
    for sec in repaired["sections"]:
        if any(sc.get("_resplit") for sc in sec["scenes"]):
            sents = [st for sc in sec["scenes"] for st in sc["sentences"]]
            sec["scenes"] = split_sentence_scenes(sents)
    repaired["repair_p32"] = {"model": llm.label, "notes": data.get("notes", ""), "rejected_review_findings": ["R6"], "cost_usd": round(budget.spent_usd, 6)}
    words = sum(len(st["text"].split()) for sec in repaired["sections"] for sc in sec["scenes"] for st in sc["sentences"])
    repaired["word_count"] = words
    repaired["estimated_minutes"] = round(words / targets["wpm"], 2)
    project.write("script.json", repaired)
    project.invalidate_approval("script repaired")
    project.set_stage("repair_p32", model=llm.label, cost_usd=round(budget.spent_usd, 4), words=words)
    project.logger().info("phase 3.2 repair by %s: cost $%.4f, %s words", llm.label, budget.spent_usd, words)
    return {"script": repaired, "cost": budget.summary(), "notes": data.get("notes", "")}


def set_section(settings: Settings, project: Project, edit_path: Path) -> dict[str, Any]:
    """Replace one section's sentences from a reviewed edit file (no model). Validated before saving."""
    import re

    from .checks import META
    from .evidence import _numbers
    from .multipass import SPOKEN_ID_RE
    from .writer_modes import writer_setup

    edit = json.loads(edit_path.read_text(encoding="utf-8"))
    script = project.read("script.json")
    pack = project.evidence()
    procedures = writer_setup(settings.root, project)["ctx"].procedures  # the labels this project's writer mode produces
    sec = next((s for s in script["sections"] if s["id"] == edit["section"]), None)
    if sec is None:
        raise ApprovalError(f"No section {edit['section']} in script.json")
    errors = []
    sents = []
    for i, st in enumerate(edit["sentences"], start=1):
        text, ids = st["text"].strip(), list(st.get("claim_ids", []))
        if st.get("type") not in ("technical", "nontechnical"):
            errors.append(f"sentence {i}: bad type")
        if st.get("procedure", "none") not in procedures:
            errors.append(f"sentence {i}: procedure must be one of {list(procedures)}")
        if st.get("type") == "technical" and not ids:
            errors.append(f"sentence {i}: technical sentence needs claim ids")
        if st.get("type") == "nontechnical" and ids:
            errors.append(f"sentence {i}: nontechnical sentence must not cite claims")
        for cid in ids:
            c = pack.claim(cid)
            if c is None or c.status != "verified":
                errors.append(f"sentence {i}: {cid} is not a verified claim")
        if SPOKEN_ID_RE.search(text) or META.search(text) or re.search(r"\b(evidence|verified|supplied)\b", text, re.I):
            errors.append(f"sentence {i}: viewer-facing text mentions ids or the evidence system")
        ev = set()
        for cid in ids:
            c = pack.claim(cid)
            if c:
                ev |= _numbers(c.text) | _numbers(c.quote)
        if _numbers(text) - ev:
            errors.append(f"sentence {i}: numbers {sorted(_numbers(text) - ev)} not in cited claims")
        sents.append({"text": text, "type": st["type"], "claim_ids": ids, "procedure": st.get("procedure", "none")})
    if errors:
        raise ApprovalError("Section edit rejected:\n  " + "\n  ".join(errors))
    before = [st["text"] for sc in sec["scenes"] for st in sc["sentences"]]
    sec["scenes"] = split_sentence_scenes(sents)
    words = sum(len(st["text"].split()) for s in script["sections"] for sc in s["scenes"] for st in sc["sentences"])
    targets = script.get("targets") or word_targets(settings.root)
    script["word_count"] = words
    script["estimated_minutes"] = round(words / targets["wpm"], 2)
    script.setdefault("edit_log", []).append({"at": now(), "section": edit["section"], "file": edit_path.name, "by": "manual edit (no model)", "sentences_before": before})
    project.write("script.json", script)
    project.invalidate_approval(f"section {edit['section']} edited")
    project.set_stage("edit_" + edit["section"], file=edit_path.name, words=words)
    return {"words": words, "scenes": len(sec["scenes"]), "before": before, "after": [s["text"] for s in sents]}


def narration_text(project: Project) -> str:
    """Viewer-facing narration only, in order, under section headings (no ids, no metadata)."""
    script = project.read("script.json")
    out = [script.get("topic", ""), ""]
    for sec in script["sections"]:
        out.append(sec.get("title", sec["id"]).upper())
        out.append("")
        sentences = [st["text"] for sc in sec["scenes"] for st in sc.get("sentences", [])] or [sc["narration"] for sc in sec["scenes"]]
        out.append(" ".join(sentences))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


FLAG_SENTENCE_RE = re.compile(r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*$""")   # the quoted sentence a check flag ends with
FLAG_CONCEPTS_RE = re.compile(r"\[(?:'[^']*'(?:, )?)+\]")   # ['burn'] in an on-screen safety flag
FLAG_NUMBER_RE = re.compile(r"'(\d+(?:\.\d+)?) [^']+'")
REPAIR_CORRECTION = ("rewrite this sentence so every fact and every number is stated exactly as in the verified evidence it cites, "
                     "or remove it if the evidence does not support it")


def blocking_findings(flags: list[Any], revised: dict[str, Any], kinds: tuple[str, ...] = (), domain: str | None = None, root: Path | None = None) -> list[dict[str, Any]]:
    """Revision findings (multipass pass-4 format) for the sentences that blocking check flags point at. A flag that names no sentence
    of the draft (layout, citation ids...) is left for the checks; numbers in on-screen cards follow the narration."""
    import ast

    from .checks import consequences, lexicon_for

    sentences = [(sec["id"], st["text"]) for sec in revised.get("sections", []) for st in sec.get("sentences", [])]
    found: dict[str, list[str]] = {}
    for f in flags:
        if f.severity != "block" and f.kind not in kinds:   # `kinds`: review flags the caller also wants cut (e.g. possible_hidden_fact)
            continue
        hits: list[str] = []
        m = FLAG_SENTENCE_RE.search(f.message)
        if m:
            try:
                snippet = ast.literal_eval(m.group(0).strip()).strip()
            except (ValueError, SyntaxError):
                snippet = ""
            if len(snippet) >= 12:
                hits = [t for _, t in sentences if t.strip().startswith(snippet)]
        if not hits and f.kind in ("unverified_number", "onscreen_number"):
            n = FLAG_NUMBER_RE.search(f.message)
            sec = str(f.where).split("/")[0]
            if n:
                hits = [t for sid, t in sentences if sid == sec and re.search(rf"(?<![\d.]){re.escape(n.group(1))}(?![\d])", t)]
        if not hits and f.kind == "onscreen_safety_rationale":
            # 2026-12-24 (job "Top 5 craziest police chases"): this flag quotes the card, not a sentence, so neither the repair nor the
            # cut could act on it and the video stopped. The cards are built from the narration: take the sentences with that word.
            m = FLAG_CONCEPTS_RE.search(f.message)
            concepts = set(ast.literal_eval(m.group(0))) if m else set()
            sec = str(f.where).split("/")[0]
            hits = [t for sid, t in sentences if sid == sec and concepts & set(consequences(t, lexicon_for(domain, root)))]
        for t in hits:
            found.setdefault(t, [])
            if f.message not in found[t]:
                found[t].append(f.message)
    return [{"id": f"A{i}", "severity": "blocking", "category": 0, "sentence": t, "explanation": "; ".join(msgs), "claim_ids": [],
             "correction": REPAIR_CORRECTION} for i, (t, msgs) in enumerate(found.items(), start=1)]


def repair_blocking_flags(settings: Settings, project: Project, *, allow_paid: bool, run_cap: float, progress: Any = print) -> dict[str, Any]:
    """For runs with no human to edit the script (FaceFree): the sentences behind the script's blocking check flags become findings for
    ONE multipass revision pass on the saved draft (rewrite from verified evidence, or remove), and script.json is rebuilt the way the
    writer builds it. Nothing is waived: the next check run decides whether the script passes."""
    from datetime import datetime, timezone

    from .llm import RunBudget
    from .multipass import pass4_revise
    from .writer_modes import writer_setup

    plan, revised = project.read("multipass/plan.json"), project.read("multipass/revised.json")
    if not plan or not revised:
        return {"findings": 0, "cost_usd": 0.0, "reason": "no multipass draft to revise"}
    findings = blocking_findings(project.flags(), revised, domain=(project.read("topic.json") or {}).get("domain"),
                                 root=settings.root)
    if not findings:
        return {"findings": 0, "cost_usd": 0.0, "reason": "no blocking flag points at a sentence"}
    topic_data = project.read("topic.json")
    profile = None
    if topic_data.get("domain"):
        from ..core.profiles import load_profile

        profile = load_profile(settings.root, topic_data["domain"])
    setup = writer_setup(settings.root, project, topic_data, profile)
    # the targets the draft was written to (wpm is measured per machine, so recomputing could reject a draft that was in range)
    pack, targets = project.evidence(), project.read("script.json", {}).get("targets") or word_targets(settings.root)
    budget = RunBudget(cap_usd=run_cap)
    writer = LLMClient(settings, audit_dir=project.dir / "logs", role="script", allow_paid=allow_paid, run_budget=budget)
    progress(f"  repairing {len(findings)} flagged sentence(s) ({writer.label}, cap ${run_cap:.2f})")
    started = time.time()
    try:
        fixed = pass4_revise(writer, topic_data["question"], pack, plan, {"sections": revised["sections"]}, {"findings": findings}, targets, setup["ctx"])
    except Exception as exc:  # noqa: BLE001 - 2026-11-15: a refused (cap) or invalid rewrite is a normal "could not repair", never a crash
        project.logger().warning("auto-repair failed: %s", str(exc)[:300])
        progress(f"    repair failed ({type(exc).__name__}: {str(exc)[:160]})")
        return {"findings": 0, "cost_usd": round(budget.spent_usd, 6), "reason": f"repair failed: {type(exc).__name__}"}
    finally:
        project.write("multipass/repair_cost.json", {"writer": writer.label, **budget.summary()})
    for sec in fixed["sections"]:
        meta = next(x for x in plan["sections"] if x["id"] == sec["id"])
        sec.update({k: meta[k] for k in ("kind", "title", "purpose", "procedure_context") if k in meta})
    review = project.read("multipass/review.json") or {"findings": []}
    result = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "plan": plan, "draft": project.read("multipass/draft.json") or {},
              "review": {**review, "findings": list(review.get("findings", [])) + findings}, "revised": fixed}
    project.write("multipass/repair_findings.json", findings)
    project.write("multipass/revised.json", fixed)
    _save_multipass_script(settings, project, topic_data=topic_data, profile=profile, writer_mode=setup["mode"], pack=pack, targets=targets,
                           result=result, writer=writer, budget=budget, started=started)
    project.logger().info("auto-repair of %d flagged sentence(s): cost $%.4f", len(findings), budget.spent_usd)
    return {"findings": len(findings), "cost_usd": round(budget.spent_usd, 6)}


DROP_MAX_SHARE = 0.25      # never cut more than a quarter of the sentences
DROP_MIN_WORDS_SHARE = 0.6  # and keep at least 60% of the minimum word target


def drop_blocking_sentences(settings: Settings, project: Project, *, progress: Any = print, kinds: tuple[str, ...] = ()) -> dict[str, Any]:
    """Last resort for runs with no human (FaceFree), after the paid repair failed or left blockers (2026-11-15): remove every sentence
    a blocking flag points at, with no model, and rebuild script.json from the remaining draft. Removing a sentence can only take a
    statement out, never add an unsupported one. Generic projects only (their cards are deterministic). Refuses when the cut would be
    large (> DROP_MAX_SHARE of sentences, or below DROP_MIN_WORDS_SHARE of the minimum words) so a gutted script is never rendered.
    Nothing is waived: the next check run decides whether the script passes."""
    from datetime import datetime, timezone

    from .llm import RunBudget
    from .multipass import script_words

    plan, revised, topic_data = project.read("multipass/plan.json"), project.read("multipass/revised.json"), project.read("topic.json") or {}
    if not plan or not revised or not topic_data.get("domain"):
        return {"dropped": 0, "reason": "no generic multipass draft"}
    findings = blocking_findings(project.flags(), revised, kinds, domain=topic_data["domain"], root=settings.root)
    bad = {f["sentence"].strip() for f in findings}
    if not bad:
        return {"dropped": 0, "reason": "no blocking flag points at a sentence"}
    total = sum(len(sec.get("sentences", [])) for sec in revised["sections"])
    kept_sections, removed = [], []
    for sec in revised["sections"]:
        keep = [st for st in sec.get("sentences", []) if st["text"].strip() not in bad]
        removed += [st["text"] for st in sec.get("sentences", []) if st["text"].strip() in bad]
        if keep:
            kept_sections.append({**sec, "sentences": keep})
    trimmed = {**revised, "sections": kept_sections}
    targets = project.read("script.json", {}).get("targets") or word_targets(settings.root)
    words = script_words(trimmed)
    if not removed or len(removed) > total * DROP_MAX_SHARE or words < targets["min"] * DROP_MIN_WORDS_SHARE:
        why = f"cutting {len(removed)} of {total} sentence(s) would leave {words} words"
        project.logger().warning("flagged-sentence removal refused: %s", why)
        return {"dropped": 0, "reason": why}
    from ..core.profiles import load_profile

    profile = load_profile(settings.root, topic_data["domain"])
    old = project.read("script.json", {}) or {}
    review = project.read("multipass/review.json") or {"findings": []}
    result = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "plan": plan, "draft": project.read("multipass/draft.json") or {},
              "review": {**review, "findings": list(review.get("findings", [])) + findings}, "revised": trimmed}
    writer = SimpleNamespace(label=f"{old.get('generated_by', 'writer')} + flagged sentences removed (no model)")
    project.write("multipass/dropped_sentences.json", {"removed": removed, "findings": findings})
    project.write("multipass/revised.json", trimmed)
    _save_multipass_script(settings, project, topic_data=topic_data, profile=profile, writer_mode=old.get("writer_mode", "generic_profile"), pack=project.evidence(),
                           targets=targets, result=result, writer=writer, budget=RunBudget(cap_usd=0.0), started=time.time())
    progress(f"    removed {len(removed)} flagged sentence(s) the repair could not fix ({words} words left)")
    project.logger().info("removed %d flagged sentence(s) without a model: %s", len(removed), [t[:60] for t in removed])
    return {"dropped": len(removed), "words": words}


def check_and_storyboard(settings: Settings, project: Project) -> dict[str, Any]:
    """Re-runs all checks, rebuilds the storyboard and review packet. Safe to run after manual edits."""
    script = project.read("script.json")
    if not script:
        raise ApprovalError("No script.json yet.")
    targets = script.get("targets") or word_targets(settings.root)
    flags = run_checks(script, project.evidence(), settings.root, (targets["min"], targets["max"]))
    board = build_storyboard(script, targets["wpm"])
    for u in board["unsupported_visuals"]:
        from .checks import Flag

        flags.append(Flag(f"F{len(flags) + 1}", "review", "unsupported_visual", u["scene_headline"], f"renderer cannot produce '{u['requested']}'; used {u['fallback']} instead"))
    from .checks import Flag

    order = project.read("procedure_order.json")
    if order:
        for sec in script["sections"]:
            sents = [st for sc in sec["scenes"] for st in sc.get("sentences", [])]
            for rule in order["rules"]:
                fb = next((i for i, st in enumerate(sents) if rule["before"] in st.get("claim_ids", [])), None)
                fa = next((i for i, st in enumerate(sents) if rule["after"] in st.get("claim_ids", [])), None)
                missing = fb is None and sec["id"] in order.get("procedure_sections", [])
                if fa is not None and (missing or (fb is not None and fb > fa)):
                    flags.append(Flag(f"F{len(flags) + 1}", "block", "procedure_order", sec["id"], f"{rule['label_after']} ({rule['after']}) comes before {rule['label_before']} ({rule['before']}); required: {rule['source']}"))
    for mf in project.read("manual_flags.json", []) or []:
        flags.append(Flag(f"F{len(flags) + 1}", mf["severity"], "manual:" + mf["kind"], mf["where"], f"{mf['message']} (raised by {mf.get('raised_by', 'reviewer')})"))
    for err in layout_preflight(settings, project, board, targets["wpm"]):
        from .checks import Flag

        flags.append(Flag(f"F{len(flags) + 1}", "block", "layout", err.split(":")[0], f"renderer layout QC would fail: {err}"))
    save_flags(project.path("flags.json"), flags)
    old_board = project.read("storyboard.json")
    project.write("storyboard.json", board)
    if old_board != board:
        project.invalidate_approval("storyboard changed")
    write_review(project)
    summary = {"flags": len(flags), "blocking": sum(f.severity == "block" for f in flags), "unresolved": len(project.unresolved()), "scenes": board["scene_count"], "estimated_seconds": board["estimated_seconds"]}
    project.set_stage("checked", **summary)
    project.logger().info("checks: %s", summary)
    return summary


def layout_preflight(settings: Settings, project: Project, board: dict[str, Any], wpm: float) -> list[str]:
    """Run the renderer's layout/camera QC with estimated sentence timings (no TTS, no rendering)."""
    import re

    from ..qc import QCReport, check_layout
    from ..renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, VideoRenderer

    if project.read("topic.json").get("domain"):  # Phase 8.4: generic projects preflight the exact content the renderer will use
        content = render_content_for(settings, project, board, video_id=project.video_id)
    else:
        content = to_render_content(board, video_id=project.video_id, title="preflight", thumbnail={}, series=CHANNEL.upper(), root=settings.root)
    scenes = []
    for sc in content["scenes"]:
        cursor, spans = 0.3, []
        for sentence in [s for s in re.split(r"(?<=[.!?])\s+", sc["narration"].strip()) if s]:
            dur = max(0.6, len(sentence.split()) / wpm * 60)
            spans.append((cursor, cursor + dur, sentence))
            cursor += dur + 0.32
        scenes.append({"id": sc["id"], "duration": cursor + 0.25, "sentences": spans})
    renderer = VideoRenderer({"video_spec": content, "fps": 30, "scenes": scenes})
    report = QCReport()
    check_layout(report, [renderer.runtime(i) for i in range(len(scenes))], 30, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    return report.errors


def render_variant(settings: Settings, project: Project, *, plan_path: Path, workers: int | None = None) -> dict[str, Any]:
    """Phase 3.4: re-render an approved project with a render-only visual plan.

    Same approval gate as render(). Narration audio is reused byte-for-byte from the base render
    (no TTS), the output gets its own id, and the base render's files are never written."""
    from ..pipeline_v2 import run_pipeline_v2
    from .project import PROTECTED_VIDEO_IDS, sha256_file
    from .visual_plan import apply_plan, load_plan

    log = project.logger()
    approval = project.check_render_allowed()
    plan = load_plan(plan_path)
    suffix = slugify(str(plan.get("suffix", "")))
    if not suffix:
        raise ApprovalError("Visual plan needs a 'suffix' for the new output id.")
    video_id = f"{project.video_id}_{suffix}"
    base_manifest = settings.root / "logs" / f"{project.video_id}_manifest.json"
    if video_id == project.video_id or video_id.startswith(PROTECTED_VIDEO_IDS):
        raise ApprovalError(f"Refusing to render into '{video_id}'.")
    if not base_manifest.exists():
        raise ApprovalError(f"No base render manifest at {base_manifest}; render the approved project first.")
    base_build = settings.root / "videos" / ".build" / project.video_id
    protected = {p: sha256_file(p) for p in (settings.root / "videos" / f"{project.video_id}.mp4", settings.root / "thumbnails" / f"{project.video_id}.png", base_build / "narration_full.wav")}

    topic = project.read("topic.json")
    board = project.read("storyboard.json")
    meta = project.read("metadata.json") or {}
    title = (meta.get("titles") or [topic["question"]])[meta.get("selected", {}).get("title", 0)]
    thumb = (meta.get("thumbnail_headlines") or [{}])[meta.get("selected", {}).get("thumbnail", 0)]
    content = to_render_content(board, video_id=video_id, title=title, thumbnail=thumb, series=CHANNEL.upper(), root=settings.root)
    summary = apply_plan(content, plan)
    content_path = project.write(f"render_content_{suffix}.json", content)
    log.info("render variant start: id=%s plan=%s approved_by=%s changed=%d", video_id, Path(plan_path).name, approval["reviewer"], summary["scenes_changed"])
    result = run_pipeline_v2(project_root=settings.root, content_path=content_path, workers=workers, reuse_narration_from=base_manifest)

    untouched = {str(p): sha256_file(p) == h for p, h in protected.items()}
    if not all(untouched.values()):
        raise PipelineError(f"Base render files changed during the variant render: {untouched}")
    new_wav = settings.root / "videos" / ".build" / video_id / "narration_full.wav"
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels:format=duration", "-of", "json", str(result.video_path)], capture_output=True, text=True)
    manifest = json.loads((settings.root / "logs" / f"{video_id}_manifest.json").read_text(encoding="utf-8"))
    report = {
        "rendered_at": now(),
        "variant": suffix,
        "plan": Path(plan_path).name,
        "video": str(result.video_path),
        "thumbnail": str(result.thumbnail_path),
        "duration_seconds": round(result.duration_seconds, 2),
        "narration_engine": result.engine,
        "narration_reused_from": project.video_id,
        "narration_full_sha256": {"base": protected[base_build / "narration_full.wav"], "variant": sha256_file(new_wav)},
        "base_files_untouched": untouched,
        "qc_passed": result.qc_passed,
        "qc_report": str(result.qc_path),
        "layout_plan": summary,
        "ffprobe": json.loads(probe.stdout) if probe.returncode == 0 else probe.stderr,
        "chapters": chapters_from_manifest(manifest, board),
        "approved_by": approval["reviewer"],
        "approval_hashes_unchanged": project.hashes() == approval["hashes"],
        "published": False,
    }
    project.write(f"render_report_{suffix}.json", report)
    shutil.copy2(settings.root / "logs" / f"{video_id}_qc.json", project.path(f"render_qc_{suffix}.json"))
    project.set_stage(f"rendered_{suffix}", video=str(result.video_path), seconds=report["duration_seconds"], scenes_changed=summary["scenes_changed"])
    log.info("render variant done: %s", report["video"])
    return report


def make_metadata(settings: Settings, project: Project) -> dict[str, Any]:
    llm = LLMClient(settings, audit_dir=project.dir / "logs")
    meta = generate_metadata(llm, project.read("script.json"))
    meta["sources"] = cited_sources(project.read("script.json"), project.evidence())
    meta["chapters"] = []
    meta["description_full"] = compose_description(meta, [], meta["sources"])
    meta["selected"] = {"title": 0, "thumbnail": 0}
    meta["publish"] = {"status": "not uploaded", "note": "Phase 3 never uploads. Publishing is a manual decision."}
    project.write("metadata.json", meta)
    project.set_stage("metadata", generated_by=llm.label)
    return meta


def render_content_for(settings: Settings, project: Project, board: dict[str, Any], *, video_id: str) -> dict[str, Any]:
    """The render content for a project (shared by render() and the layout preflight). Profile projects use their own branding,
    narration settings and generic thumbnail; legacy projects keep the original channel label and thumbnail headlines."""
    topic = project.read("topic.json")
    meta = project.read("metadata.json") or {}
    title = (meta.get("titles") or [topic["question"]])[meta.get("selected", {}).get("title", 0)]
    if topic.get("fixture"):
        title = f"[FIXTURE] {title}"
    series, audio_settings = CHANNEL.upper(), None
    if topic.get("domain"):  # Phase 8: profile branding + generic thumbnails for idea projects (legacy projects unchanged)
        from ..core.branding import for_topic
        from ..core.metadata_generic import thumbnail_input
        from ..core.narration_config import render_audio_settings
        from ..core.profiles import load_profile

        brand = for_topic(settings.root, topic)
        series = brand["brand_label"]
        audio_settings = render_audio_settings(settings.root, load_profile(settings.root, topic["domain"]), topic.get("narration"))
        if brand["thumbnail_style"] != "automotive_legacy":
            thumb = meta.get("thumbnail") or thumbnail_input(topic.get("idea") or topic["question"], load_profile(settings.root, topic["domain"]))
            if thumb.get("engine") == "generic" and len(str(thumb.get("headline", "")).split()) > 7:  # saved before headlines were capped (the check rejects > 7 words)
                thumb = dict(thumb, headline=thumbnail_input(topic.get("idea") or topic["question"], load_profile(settings.root, topic["domain"]))["headline"])
        else:
            thumb = (meta.get("thumbnail_headlines") or [{"line_1": "BEFORE YOU", "line_2": "REPLACE IT", "tagline": topic["question"][:32].upper()}])[meta.get("selected", {}).get("thumbnail", 0)]
    else:
        thumb = (meta.get("thumbnail_headlines") or [{"line_1": "BEFORE YOU", "line_2": "REPLACE IT", "tagline": topic["question"][:32].upper()}])[meta.get("selected", {}).get("thumbnail", 0)]
    content = to_render_content(board, video_id=video_id, title=title, thumbnail=thumb, series=series, root=settings.root, audio_settings=audio_settings)
    if isinstance(topic.get("music"), dict) and topic["music"].get("mood"):   # 2026-12-11: only when the topic asks (SaaS jobs write it)
        content["audio"] = {**(content.get("audio") or {}), "music": {k: topic["music"][k] for k in ("mood", "volume") if k in topic["music"]}}
    footage =topic.get("format") == "commentary" and (project.dir / "footage" / "highlights.json").exists()
    if footage:   # 2026-11-28: commentary on the customer's own footage: every scene plays its highlight (no stock search)
        from ..footage import attach_footage

        content["media_report"] = {"attached": attach_footage(project, content), "skipped": [], "qc": None, "source": "customer footage"}
    elif topic.get("domain") and (project.dir / "visuals" / "selection_report.json").exists():  # Phase 10: render-only media attachment
        from ..visuals.attach import attach_media

        content["media_report"] = attach_media(settings.root, project, content)
    if not footage and project.path("footage/clips.json").exists():   # 2026-12-17: the customer's own clips (user_clips.py)
        from ..user_clips import attach_user_clips

        report = content.get("media_report") or {"attached": [], "skipped": [], "qc": None}
        report["user_clips"] = attach_user_clips(project, content)
        content["media_report"] = report
    if project.path("scene_edits.json").exists():   # 2026-12-19 Edit Scene: the customer's own changes, render-only (scene_edits.py)
        from ..scene_edits import apply_scene_edits

        edited = apply_scene_edits(project, content)
        if edited and content.get("media_report") is not None:
            content["media_report"]["scene_edits"] = edited
    if footage or (topic.get("domain") and (project.dir / "visuals" / "selection_report.json").exists()):
        if (content.get("thumbnail") or {}).get("engine") == "generic":
            from ..visuals.attach import cover_photo

            photo = cover_photo(content, project.dir / "visuals")
            if photo:
                content["thumbnail"] = {**content["thumbnail"], "photo": photo}
    return content


def _make_shorts(project: Project, video: Path, manifest: dict[str, Any], board: dict[str, Any], topic: dict[str, Any], progress: Any) -> list[dict[str, Any]]:
    """Vertical Shorts cut from the approved render (2026-11-19). A failure here never fails the long video: it is logged and the
    package simply has no Shorts. YTF_SHORTS_COUNT=0 turns them off."""
    from .shorts import make_shorts

    if os.environ.get("YTF_SHORTS_COUNT", "3").strip() == "0":
        shutil.rmtree(project.path("shorts"), ignore_errors=True)   # never package Shorts left over from an earlier render
        return []
    try:
        made = make_shorts(video=Path(video), manifest=manifest, storyboard=board, video_title=str(topic.get("question") or topic.get("title") or ""),
                           out_dir=project.path("shorts"))
        progress(f"  shorts: {len(made)} made")
        return made
    except Exception as exc:  # noqa: BLE001
        project.logger().warning("shorts failed (the long video is unaffected): %s", exc)
        shutil.rmtree(project.path("shorts"), ignore_errors=True)
        progress(f"  shorts skipped: {str(exc)[:160]}")
        return []


def _no_media_at_all(media_report: dict[str, Any] | None, content: dict[str, Any]) -> bool:
    """True when neither the factory's picks nor the customer's own clips or pictures are in the video. A customer who took the
    pictures off themselves (Edit Scene) still has them listed as attached, so their choice is not an error."""
    if media_report is None or media_report.get("attached") or (media_report.get("user_clips") or {}).get("attached"):
        return False
    return not any(sc.get("media") for sc in content.get("scenes", []))


def render(settings: Settings, project: Project, *, workers: int | None = None, retries: int = 1, progress: Any = print,
           reuse_unchanged_from: Path | None = None) -> dict[str, Any]:
    """reuse_unchanged_from (2026-12-19, Edit Scene): a copy of the previous render's manifest; scenes whose words did not change
    keep their audio from it, so only edited scenes are voiced again."""
    from ..pipeline_v2 import run_pipeline_v2

    log = project.logger()
    approval = project.check_render_allowed()
    topic = project.read("topic.json")
    board = project.read("storyboard.json")
    meta = project.read("metadata.json") or {}
    content = render_content_for(settings, project, board, video_id=project.video_id)  # Phase 8.4: same builder as the layout preflight
    media_report = content.get("media_report")
    if (project.dir / "visuals" / "selection_report.json").exists() and _no_media_at_all(media_report, content):
        why = media_report.get("skipped") or ["no scene had a usable selected asset"]
        raise PipelineError("visual media is selected but NOTHING attached; a text-only video would render.\n  " + "\n  ".join(why[:10])
                            + "\n  fix: factory.py check <slug>, then gather-assets <slug> --offline, approve, visual-review --approve, approve-visuals")
    if media_report and (media_report.get("qc") or {}).get("errors"):  # Phase 10: rights/provenance problems never reach a video
        raise PipelineError("Visual media QC failed (rights/provenance):\n  " + "\n  ".join(media_report["qc"]["errors"][:25]))
    if media_report:
        project.write("visuals/render_media.json", media_report)
    content_path = project.write("render_content.json", content)
    vqc_args = None
    if topic.get("domain"):  # Phase 8.5: extended visual QC is part of production QC for profile projects
        from ..core.branding import for_topic
        from ..core.visual_qc import production_visual_qc

        vqc_args = {"root": settings.root, "profile_id": topic["domain"], "brand_label": for_topic(settings.root, topic)["brand_label"],
                    "target_minutes": (project.read("script.json") or {}).get("targets", {}).get("minutes")}
        pre = production_visual_qc(content, {"checks": {"thumbnail": {"engine": (content.get("thumbnail") or {}).get("engine")}}}, **vqc_args)
        project.write("visual_qc_prerender.json", pre)
        if pre["errors"]:
            raise PipelineError("Production visual QC failed before rendering:\n  " + "\n  ".join(pre["errors"][:25]))
    log.info("render start: id=%s approved_by=%s scenes=%d", project.video_id, approval["reviewer"], len(content["scenes"]))
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            result = run_pipeline_v2(project_root=settings.root, content_path=content_path, workers=workers, reuse_unchanged_from=reuse_unchanged_from)
            break
        except PipelineError as exc:
            last = exc
            log.error("render attempt %d failed: %s", attempt + 1, exc)
            if "Layout QC failed" in str(exc) or attempt == retries:
                raise
            progress(f"  render failed ({str(exc)[:120]}); retrying...")
    else:  # pragma: no cover
        raise PipelineError(str(last))
    manifest = json.loads((settings.root / "logs" / f"{project.video_id}_manifest.json").read_text(encoding="utf-8"))
    chapters = chapters_from_manifest(manifest, board)
    project.path("captions.srt").write_text(captions_srt(manifest), encoding="utf-8")   # subtitles from the real narration timings
    shorts = _make_shorts(project, result.video_path, manifest, board, topic, progress)
    if meta:
        meta["chapters"] = chapters
        meta["description_full"] = compose_description(meta, chapters, meta.get("sources", []))
        project.write("metadata.json", meta)
    qc_passed = result.qc_passed
    if vqc_args is not None:  # combine media/render QC with the extended visual QC (errors block ready_for_review)
        qc_path = Path(result.qc_path)
        qc = json.loads(qc_path.read_text(encoding="utf-8"))
        post = production_visual_qc(content, qc, duration_seconds=result.duration_seconds, **vqc_args)
        qc["visual_qc"] = post
        qc["warnings"] = list(qc.get("warnings", [])) + [f"visual: {w}" for w in post["warnings"] if not w.startswith("render: ")]
        qc["errors"] = list(qc.get("errors", [])) + [f"visual: {e}" for e in post["errors"] if not e.startswith("render: ")]
        qc["passed"] = bool(qc.get("passed")) and post["passed"]
        if media_report:  # Phase 10: media coverage thresholds are review warnings
            qc["warnings"] = list(qc["warnings"]) + [f"media: {w}" for w in (media_report.get("qc") or {}).get("warnings", [])] +                              [f"media: {w}" for w in media_report.get("skipped", [])]
            qc["media"] = {"attached": len(media_report.get("attached", [])), **{k: v for k, v in (media_report.get("qc") or {}).items() if k in ("counts", "nontext_share", "text_share")}}
        qc_path.write_text(json.dumps(qc, indent=2, ensure_ascii=False), encoding="utf-8")
        qc_passed = qc["passed"]
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels:format=duration", "-of", "json", str(result.video_path)], capture_output=True, text=True)
    report = {
        "rendered_at": now(),
        "video": str(result.video_path),
        "thumbnail": str(result.thumbnail_path),
        "duration_seconds": round(result.duration_seconds, 2),
        "narration_engine": result.engine,
        "qc_passed": qc_passed,
        "qc_report": str(result.qc_path),
        "ffprobe": json.loads(probe.stdout) if probe.returncode == 0 else probe.stderr,
        "chapters": chapters,
        "shorts": shorts,
        "approved_by": approval["reviewer"],
        "published": False,
    }
    project.write("render_report.json", report)
    shutil.copy2(settings.root / "logs" / f"{project.video_id}_qc.json", project.path("render_qc.json"))
    project.set_stage("rendered", video=str(result.video_path), seconds=report["duration_seconds"])
    log.info("render done: %s", report["video"])
    return report
