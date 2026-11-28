"""Phase 9.1.4: deterministic writer-mode selection for the multipass script engine.

  legacy_battery         battery-drain family (the original battery video and ideas like it): the frozen AUTOMOTIVE context, unchanged
  legacy_automotive      other projects created before Phase 7 (e.g. P0420): the same frozen AUTOMOTIVE context they always had
  automotive_diagnostic  every other automotive idea: an evidence-driven diagnostic context with NO fixed cause list, NO battery systems
                         and NO mandatory key-off / engine-running labels
  generic_profile        non-automotive profiles: multipass.context_for_profile, unchanged

The specific causes, checks and order of a video always come from the project's verified evidence, never from this module.
Human editorial rules recorded with conflict resolutions (conflict_resolutions.json) are appended to the writer and reviewer prompts.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

from .multipass import AUTOMOTIVE, GENERIC_REVIEW, SYSTEM, WritingContext, context_for_profile

LEGACY_MODES = ("legacy_battery", "legacy_automotive")
# The original battery video's diagnostic family: a battery that dies / drains / will not stay charged, or parasitic draw.
BATTERY_FAMILY = re.compile(
    r"\bbatter(?:y|ies)\b[^.?!]{0,60}?\b(?:dying|dies|die|dead|drain\w*|discharg\w*|flat|goes? dead|keeps? (?:dying|going dead)|"
    r"won['’]?t (?:stay|hold) (?:a )?charged?|(?:not|isn['’]?t) holding (?:a )?charge)\b"
    r"|\b(?:won['’]?t|doesn['’]?t|does not|will not)\b[^.?!]{0,30}?\bbatter(?:y|ies)\b[^.?!]{0,20}?\b(?:stay|hold)\w*\b"
    r"|\bparasitic (?:draw|drain)\b|\bbattery drain\b", re.I)

DIAG_KINDS = ("hook", "answer", "mechanism", "cause", "distinguish", "misconception", "diagnosis", "professional", "safety", "ending")
DIAG_PROCEDURES = ("none", "visual_check", "road_test", "measurement", "inspection", "spec_check", "professional_test", "key_off", "engine_running")
DIAG_REVIEW = (
    "factual statement not supported by the cited evidence",
    "cause or mechanism introduced that is not in the verified evidence (common repair knowledge is not evidence)",
    "held, excluded or human-resolved claim used, or a held claim generalized",
    "vehicle- or model-specific evidence presented as universal",
    "diagnostic order that contradicts the evidence, or replacement suggested before diagnosis",
    "symptom presented as a diagnosis, or overclaiming what a check or test proves",
    "invented number, measurement, specification or interval",
    "unsupported safety reasoning",
    "missing major verified cause, distinction or caveat",
    "contradiction between sections",
    "breaks a human editorial rule",
    "language about a system or test the evidence for THIS topic does not discuss (e.g. battery, charging or parasitic-draw wording in an unrelated video)",
    "inconsistent or confusing terminology",
    "no direct, useful answer for a normal viewer",
)


def writer_mode(topic_data: dict[str, Any], profile: dict[str, Any] | None) -> str:
    text = " ".join(str(topic_data.get(k, "")) for k in ("idea", "question", "working_title"))
    if not topic_data.get("domain"):  # created before Phase 7: frozen legacy prompts
        return "legacy_battery" if BATTERY_FAMILY.search(text) else "legacy_automotive"
    if (profile or {}).get("id") == "automotive":
        return "legacy_battery" if BATTERY_FAMILY.search(text) else "automotive_diagnostic"
    return "generic_profile"


def research_questions_block(project: Any) -> str:
    plan = project.read("research_plan.json", {}) or {}
    rows = {r["id"]: r for r in (project.read("coverage_matrix.json", {}) or {}).get("rows", [])}
    lines = []
    for q in plan.get("questions", []):
        level = rows.get(q["id"], {}).get("coverage", "unknown")
        lines.append(f"- {q['id']} [{q.get('importance', '')}, evidence {level}]: {q['intent']}")
    if not lines:
        return ""
    return ("RESEARCH QUESTIONS this video must answer (from the project's research plan, with evidence coverage). Answer the critical ones the "
            "evidence covers; never present a question with weak or missing evidence as settled:\n" + "\n".join(lines))


def automotive_diagnostic_context(profile: dict[str, Any], questions_block: str = "") -> WritingContext:
    channel = (profile.get("branding") or {}).get("channel_name") or profile.get("channel") or "an automotive troubleshooting YouTube channel"
    label = profile["specific_context"]["label"]
    tone = profile.get("script", {}).get("tone", "calm, practical and careful")
    system = (
        f"You are the lead writer and technical editor for {channel}, a channel about automotive troubleshooting. Accuracy is the top priority. "
        "The VERIFIED evidence claims provided (each with an exact source quote) are the only source of facts: state only causes, mechanisms, checks, "
        "numbers, procedures and safety reasons they directly support. Never add a cause, check or explanation because it is common in automotive "
        "repair or general knowledge; if evidence is missing, say less or report it as missing evidence. Claims that are held, excluded or resolved "
        "by a human reviewer are not provided and must not be used or generalized. "
        f"Never present {label} evidence (one make, model, year, bulletin or specification) as universal; mention such caveats only where the evidence "
        "supports them. Distinguish what an owner can safely observe from measurements, inspections and repairs that need a professional or the "
        "vehicle's service specifications. Favor diagnosis before replacing parts. "
        f"Tone: {tone}. Output JSON only."
    )
    review_system = (
        "You are a skeptical senior automotive technical editor (ASE master technician level). Your job is to find every technical error, unsupported "
        "statement and misleading implication in a script before it is published. Compare each sentence against the exact source quotes, not against "
        "general knowledge: a statement that is true in general but not supported by the supplied evidence is still a finding. Judge the script against "
        "THIS topic's evidence; do not expect sections about systems the evidence does not cover. Output JSON only."
    )
    cats = list(DIAG_REVIEW) + [c for c in GENERIC_REVIEW if c not in DIAG_REVIEW and c in ("outdated or time-sensitive fact presented as current",)]
    return WritingContext(
        domain="automotive", system=system, review_system=review_system, kinds=DIAG_KINDS, procedures=DIAG_PROCEDURES,
        review_categories={i + 1: c for i, c in enumerate(cats)},
        required_kinds=("hook", "ending"), cause_kinds=("mechanism", "cause"), min_cause=2,
        cause_message="plan needs at least 2 'mechanism' or 'cause' sections, one per major verified cause or mechanism",
        technical_kinds=("answer", "mechanism", "cause", "distinguish", "misconception", "diagnosis", "professional", "safety"),
        plan_rules=(
            "first section hook, last section ending. Build the middle from the verified evidence, adapting titles and order to it. A useful framework "
            "(use only the parts the evidence supports): a direct answer to the viewer's symptom/question and what it can indicate ('answer'); what is "
            "physically happening ('mechanism'); the main evidence-supported causes, one 'cause' section each; how symptoms or context help tell causes "
            "apart ('distinguish'); what the viewer should NOT automatically conclude ('misconception'); a logical diagnostic sequence before replacing "
            "parts, in the order the evidence gives ('diagnosis'); when professional inspection or the vehicle's specifications are needed "
            "('professional'); safety only where the evidence states a risk ('safety'); a concise conclusion ('ending'). "
            "Do not use a fixed cause list: every cause, check and distinction must come from the evidence. Set procedure_context to the kind of check "
            "a section describes when that helps, otherwise \"none\"."),
        write_procedure_rule=(
            'Tag each sentence\'s procedure with the kind of check it describes when the cited evidence supports it: "visual_check", "road_test", '
            '"measurement", "inspection", "spec_check" or "professional_test"; use "key_off" or "engine_running" ONLY if the cited evidence states that '
            'condition; otherwise "none".'),
        excluded_example=f"e.g. promotional, {label}, off-topic, duplicate",
        numbers_example='(e.g. "0.05 millimeters", "40 percent")',
        mode="automotive_diagnostic",
        plan_context=questions_block,
    )


def apply_guidance(ctx: WritingContext, guidance: list[str]) -> WritingContext:
    if not guidance:
        return ctx
    rules = " ".join(f"({i + 1}) {g}" for i, g in enumerate(guidance))
    return dataclasses.replace(ctx, system=ctx.system + f" Editorial rules from human evidence review (must follow): {rules}",
                               review_system=ctx.review_system + f" Also report any sentence that breaks these editorial rules from human evidence review: {rules}")


def writer_setup(root: Path, project: Any, topic_data: dict[str, Any] | None = None, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mode + exact WritingContext the paid writer would get (no model call, $0)."""
    from ..phase5.conflicts import script_guidance

    topic_data = topic_data or project.read("topic.json")
    if profile is None and topic_data.get("domain"):
        from ..core.profiles import load_profile

        profile = load_profile(root, topic_data["domain"])
    mode = writer_mode(topic_data, profile)
    if mode in LEGACY_MODES:
        ctx = AUTOMOTIVE
    elif mode == "automotive_diagnostic":
        ctx = automotive_diagnostic_context(profile, research_questions_block(project))
    else:
        ctx = context_for_profile(profile)
        fmt = topic_data.get("format") or "explainer"
        if fmt != "explainer":   # 2026-11-28: list / news / story (core/formats.py); automotive repair and legacy writers never change
            from ..core.formats import apply_to_context

            ctx = apply_to_context(ctx, fmt, str(topic_data.get("question") or topic_data.get("idea") or ""),
                                   footage=project.read("footage/highlights.json", None) if fmt == "commentary" else None)
    if topic_data.get("no_meta_narration") and not ctx.no_meta:   # set by FaceFree (SaaS) projects; local automotive runs stay frozen
        ctx = dataclasses.replace(ctx, no_meta=True)
    guidance = script_guidance(project.dir)
    ctx = apply_guidance(ctx, guidance)
    return {"mode": mode, "ctx": ctx, "guidance": guidance, "legacy_battery_prompt": ctx.system.startswith(SYSTEM), "profile": profile}
