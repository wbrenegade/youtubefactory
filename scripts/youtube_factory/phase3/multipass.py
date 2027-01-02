"""Phase 3.1 accuracy-first script engine.

PASS 1 evidence plan -> PASS 2 writer -> PASS 3 adversarial technical review -> PASS 4 revision.
PASS 5 (deterministic QC) lives in checks.py and runs afterwards.

Every narration sentence carries: type (technical | nontechnical), claim_ids, and procedure context
(none | key_off | engine_running). Viewer-facing text never contains claim ids.
Only verified claims are ever shown to the model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.formats import ATTRIBUTION_RE
from .checks import META
from .evidence import EvidencePack

log = logging.getLogger("ytf.multipass")

KINDS = ("hook", "symptoms", "cause", "diagnosis", "safety", "mistakes", "ending")
PROCEDURES = ("none", "key_off", "engine_running")
REVIEW_CATEGORIES = {
    1: "discharged battery described as failed",
    2: "parasitic-draw testing confused with charging-system testing",
    3: "key-off procedure mixed with engine-running procedure",
    4: "wrong test sequencing",
    5: "unsupported safety reasoning",
    6: "missing major cause",
    7: "invented waiting time",
    8: "invented voltage/current value or specification",
    9: "overclaiming what a test proves",
    10: "correlation presented as diagnosis",
    11: "plausible claim not supported by supplied evidence",
    12: "contradiction between sections",
}
SPOKEN_ID_RE = re.compile(r"\bC\d{1,3}\b|\[|\]")
NO_META_RULE = ("Never talk about the evidence, sources or claims in the narration (no \"the evidence shows/does not establish\"): viewers hear it. "
                "State limits as facts about the topic (\"there is no single formula for...\") or leave them out.")

SYSTEM = (
    "You are the lead writer and technical editor for 'Before You Replace It', a YouTube channel about automotive troubleshooting. "
    "Accuracy is the top priority. You may ONLY state technical facts, numbers, procedures, waiting times, safety reasons and diagnoses "
    "that are directly supported by the verified evidence claims provided (each has an exact source quote). If evidence is missing, "
    "say less, or report it as missing evidence. Never invent specifications, numbers, procedures, safety explanations or diagnoses. "
    "Keep key-off tests (parasitic draw: engine off, modules asleep, meter in series) strictly separate from engine-running tests "
    "(charging output, voltage drop with the engine running). A discharged battery is not the same as a failed battery. Output JSON only."
)


@dataclass(frozen=True)
class WritingContext:
    """Everything domain-specific about the multipass writer. AUTOMOTIVE reproduces the original prompts exactly."""

    domain: str
    system: str
    review_system: str
    kinds: tuple[str, ...]
    procedures: tuple[str, ...]
    review_categories: dict[int, str]
    required_kinds: tuple[str, ...]
    cause_kinds: tuple[str, ...]
    min_cause: int
    cause_message: str
    technical_kinds: tuple[str, ...]
    plan_rules: str
    write_procedure_rule: str
    excluded_example: str
    numbers_example: str
    mode: str = "legacy"  # Phase 9.1.4 (phase3/writer_modes.py)
    plan_context: str = ""  # extra plan-prompt block (e.g. research questions); empty = the original prompt, byte for byte
    no_meta: bool = False  # generic writer: forbid narration about "the evidence" in prompts and validation (automotive prompts stay frozen)
    dedupe: bool = False  # generic writer: after revision, one extra pass rewrites sentences that restate a point made earlier (2026-11-15)
    fmt: str = "explainer"  # 2026-11-28 video format (core/formats.py): list / news / story reshape the generic writer
    fiction: bool = False  # story format: no evidence, every sentence nontechnical
    min_sections: int = 6
    max_sections: int = 11
    list_count: int = 0
    list_min: int = 0      # lists with no number in the title may have fewer entries (formats.list_range); 0 = exactly list_count
    minutes: tuple[float, float] | None = None  # video length for this format (None: the standard 7-9 minutes)

    @property
    def procedure_values(self) -> str:
        return "|".join(self.procedures)


AUTOMOTIVE = WritingContext(
    domain="automotive",
    system=SYSTEM,
    review_system=(
        "You are a skeptical senior automotive technical editor (ASE master technician level). Your job is to find every technical error, "
        "unsupported statement and misleading implication in a script before it is published. Compare each sentence against the exact source "
        "quotes, not against general knowledge: a statement that is true in general but not supported by the supplied evidence is still a finding. Output JSON only."
    ),
    kinds=KINDS,
    procedures=PROCEDURES,
    review_categories=REVIEW_CATEGORIES,
    required_kinds=("hook", "safety", "mistakes", "ending"),
    cause_kinds=("cause",),
    min_cause=2,
    cause_message="plan needs a separate 'cause' section for each major verified cause (at least 2)",
    technical_kinds=("cause", "diagnosis", "safety", "symptoms"),
    plan_rules=("first section hook, last section ending. One 'cause' section for EACH major cause the evidence supports (battery condition / discharge, parasitic draw, charging system and connections).\n"
                "Keep key-off parasitic-draw testing and engine-running charging tests in DIFFERENT sections with the correct procedure_context."),
    write_procedure_rule='Tag each sentence\'s procedure: "key_off" for engine-off / modules-asleep / meter-in-series steps, "engine_running" for charging-output and running voltage-drop checks, otherwise "none".',
    excluded_example="e.g. promotional, vehicle-specific, off-topic",
    numbers_example='(e.g. "50 milliamps", "0.2 volts")',
)

GENERIC_KINDS = ("hook", "context", "explanation", "cause", "evidence", "misconception", "caveat", "safety", "steps", "mistakes", "ending")
GENERIC_REVIEW = (
    "overclaiming what the evidence shows", "plausible claim not supported by supplied evidence", "correlation or association presented as cause",
    "context-specific fact presented as universal", "invented number, date, statistic or specification", "unsupported safety reasoning",
    "missing major explanation or caveat", "contradiction between sections", "misleading implication or omission",
    "outdated or time-sensitive fact presented as current", "opinion or interpretation presented as fact", "wrong order of steps or events",
)


# 2026-11-11: generic videos read like a fact sheet. Viewers decide in the first seconds; these rules change how facts are told, never
# which facts may be told (every sentence still needs its verified claim).
STORY_RULES = (
    "Write for a viewer who will click away if bored. The first two sentences of the hook must grab attention with the most surprising "
    "verified fact or the central question and why it matters; never open with a greeting, 'In this video', or a dictionary definition. "
    "The hook may promise the payoff that comes later, but must not give everything away up front. Use short spoken sentences, active voice, "
    "and 'you' where natural; vary sentence length. Make numbers vivid by setting them beside other verified numbers, never by inventing "
    "comparisons. End each section with a reason to keep watching. Finish on the payoff and one memorable closing line, with no "
    "request to like or subscribe. Say each fact, definition and number ONCE, where it first matters; a later section may point back to it "
    "in a few words but must not explain it again, and the ending recaps in at most two sentences. Never restate a point in different words "
    "to fill time: use a verified fact the script has not used yet, or write less."
)

REPETITION_CATEGORY = "repeats a fact or point the script already made (in the same or different words)"


def context_for_profile(profile: dict[str, Any] | None) -> WritingContext:
    """Writer context for a domain profile. Automotive (and no profile) keep the original prompts."""
    if not profile or profile.get("script", {}).get("legacy_prompts"):
        return AUTOMOTIVE
    sc = profile["script"]
    label = profile["specific_context"]["label"]
    channel = profile.get("channel") or "an educational YouTube channel"
    cats = list(GENERIC_REVIEW) + [c for c in sc.get("extra_review_categories", []) if c not in GENERIC_REVIEW] + [REPETITION_CATEGORY]
    system = (
        f"You are {sc['persona']}. Accuracy is the top priority. You may ONLY state facts, numbers, dates, procedures, safety reasons and "
        "explanations that are directly supported by the verified evidence claims provided (each has an exact source quote). If evidence is missing, "
        "say less, or report it as missing evidence. Never invent numbers, dates, procedures, safety explanations or causes. "
        f"Never present {label} evidence as universal. {sc.get('writer_rules', '')} Tone: {sc.get('tone', 'clear and careful')}. "
        f"{STORY_RULES} Output JSON only."
    )
    review_system = (
        f"You are a {sc.get('reviewer', 'skeptical senior fact-checker')}. Your job is to find every factual error, unsupported statement and misleading "
        "implication in a script before it is published. Compare each sentence against the exact source quotes, not against general knowledge: "
        "a statement that is true in general but not supported by the supplied evidence is still a finding. Output JSON only."
    )
    n = int(sc.get("min_explanation_sections", 2))
    return WritingContext(
        domain=profile["id"], system=system, review_system=review_system, kinds=GENERIC_KINDS, procedures=("none",),
        review_categories={i + 1: c for i, c in enumerate(cats)},
        required_kinds=tuple(sc.get("required_section_kinds", ["hook", "ending"])), cause_kinds=("explanation", "cause"), min_cause=n,
        cause_message=f"plan needs at least {n} 'explanation' or 'cause' sections, one per major explanation the evidence supports",
        technical_kinds=("explanation", "cause", "evidence", "steps", "safety", "caveat", "misconception"),
        plan_rules=("first section hook, last section ending. Organize the middle sections around the research questions the evidence answers: "
                    "one 'explanation' or 'cause' section per major explanation the evidence supports, plus caveats and what NOT to conclude where the evidence supports them.\n"
                    "Order the middle like a story that builds toward the strongest payoff (the answer, the record, the twist), not like a list; "
                    "keep caveat and misconception sections short.\n"
                    f"Keep {label} facts in context; set procedure_context to \"none\"."),
        write_procedure_rule='Set every sentence\'s procedure to "none".',
        excluded_example=f"e.g. promotional, {label}, off-topic",
        numbers_example='(e.g. "40 percent", "1903")', no_meta=True, dedupe=True,
    )


# ---------------------------------------------------------------- repetition (2026-11-15)
# The 7-word check in checks.py only catches word-for-word repeats. Writers padding to the word target restate the same fact in new
# words ("Quickest refers to acceleration" ... "Quickest describes acceleration"). Two deterministic signals catch that: the sentence
# cites only claims an earlier section already used, or it shares most of its content words with an earlier sentence.

_STOP = set("a an the and or but of to in on for with by at as is are was were be been being it its this that these those than then so not no "
            "can could may might from into which who what when where why how there their they them do does did has have had more most also "
            "only just still each every any all you your we our here even".split())


def _content_words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+(?:[.'-][a-z0-9]+)*", text.lower()):
        if w in _STOP:
            continue
        out.add(re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 4 else w)
    return out


def repetition_findings(script: dict[str, Any], kinds: dict[str, str] | None = None, *, ending_recap: int = 2, limit: int = 12) -> list[dict[str, Any]]:
    """Sentences that restate a point made in an EARLIER section, as review findings for pass4_revise. A sentence that adds at least one
    claim the script has not cited yet is new information and is kept. The ending may recap in up to `ending_recap` sentences."""
    kinds = kinds or {sec["id"]: sec.get("kind", "") for sec in script.get("sections", [])}
    first_claim: dict[str, tuple[str, str]] = {}   # claim id -> (section, sentence) where it was first said
    earlier: list[tuple[str, str, set[str]]] = []
    recap_used = 0
    out: list[dict[str, Any]] = []
    for sec_id, s in _sentences(script):
        text = s.get("text", "").strip()
        words = _content_words(text)
        claims = [c for c in s.get("claim_ids", []) if c]
        old = [c for c in claims if c in first_claim and first_claim[c][0] != sec_id]
        restates_claims = bool(claims) and len(old) == len(claims)
        twin = None
        if len(words) >= 4:
            for prev_sec, prev_text, prev_words in earlier:
                if prev_sec == sec_id or len(prev_words) < 4:
                    continue
                shared = len(words & prev_words)
                if shared / len(words | prev_words) >= 0.45 or shared / min(len(words), len(prev_words)) >= 0.7:
                    twin = (prev_sec, prev_text)
                    break
        if (restates_claims or twin) and text:
            if kinds.get(sec_id) == "ending" and recap_used < ending_recap:
                recap_used += 1
            else:
                where, like = twin if twin else first_claim[old[0]]
                out.append({"id": f"D{len(out) + 1}", "severity": "major", "category": 0, "category_name": REPETITION_CATEGORY, "sentence": text,
                            "explanation": f"restates what section {where} already said" + (f": \"{like[:160]}\"" if like else ""),
                            "claim_ids": old, "correction": "Say it once. Remove this sentence, or replace it with a short pointer back (a few words, "
                            "no re-explaining) or with a verified fact the script has not used yet."})
                if len(out) >= limit:
                    break
        for c in claims:
            first_claim.setdefault(c, (sec_id, text))
        earlier.append((sec_id, text, words))
    return out


FICTION_EVIDENCE = "(none: this video is not based on research (original fiction, or commentary on the creator's own footage); cite no claim ids.)"
FICTION_PLAN_RULE = ("This video is not based on research: plan beats, not facts. Leave every claim_ids, safety_warnings, must_include and "
                     "excluded_claims list empty; use missing_evidence only if the idea cannot be made into a suitable video.")
FICTION_REVIEW_RULE = ("This video has no evidence (original fiction, or commentary on the creator's own footage): judge it as a story or commentary "
                       "(clarity, pacing, tension, payoff, suitability), not against sources.")


def _evidence_block(pack: EvidencePack, ids: set[str] | None = None) -> str:
    lines = []
    for c in pack.verified_claims():
        if ids is not None and c.id not in ids:
            continue
        src = pack.source(c.source_id)
        tier = src.tier if src else "?"
        domain = src.domain if src else "?"
        lines.append(f'{c.id} [{c.source_id} {domain} tier {tier}] {c.text}\n    quote: "{c.quote}"')
    return "\n".join(lines) or (FICTION_EVIDENCE if ids is None and not pack.claims else "")


def _sentences(script: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [(sec["id"], s) for sec in script.get("sections", []) for s in sec.get("sentences", [])]


def script_words(script: dict[str, Any]) -> int:
    return sum(len(s.get("text", "").split()) for _, s in _sentences(script))


def script_as_text(script: dict[str, Any], with_tags: bool = True) -> str:
    out = []
    for sec in script.get("sections", []):
        out.append(f"## {sec['id']} ({sec.get('kind', '')}) {sec.get('title', '')}")
        for s in sec.get("sentences", []):
            tag = f"  <{s.get('type')}; claims={','.join(s.get('claim_ids', [])) or '-'}; procedure={s.get('procedure', 'none')}>" if with_tags else ""
            out.append(f"- {s['text']}{tag}")
    return "\n".join(out)


# ---------------------------------------------------------------- validators

def validate_plan(plan: Any, verified: set[str], targets: dict[str, Any], ctx: WritingContext | None = None) -> list[str]:
    ctx = ctx or AUTOMOTIVE
    if not isinstance(plan, dict) or not isinstance(plan.get("sections"), list):
        return ['plan must be {"sections": [...], "safety_warnings": [...], "uncertainties": [...], "must_include": [...], "excluded_claims": [...], "missing_evidence": [...]}']
    errors: list[str] = []
    secs = plan["sections"]
    if not ctx.min_sections <= len(secs) <= ctx.max_sections:
        errors.append(f"plan needs {ctx.min_sections}-{ctx.max_sections} sections, got {len(secs)}")
    kinds = [s.get("kind") for s in secs if isinstance(s, dict)]
    for req in ctx.required_kinds:
        if req not in kinds:
            errors.append(f"plan is missing a '{req}' section")
    if sum(kinds.count(k) for k in ctx.cause_kinds) < ctx.min_cause:
        errors.append(ctx.cause_message)
    if ctx.fmt == "list" and not (ctx.list_min or ctx.list_count) <= kinds.count("entry") <= ctx.list_count:
        errors.append(ctx.cause_message + f", got {kinds.count('entry')}")
    if ctx.fmt == "commentary" and kinds.count("highlight") != ctx.list_count:
        errors.append(ctx.cause_message + f", got {kinds.count('highlight')}")
    if kinds and (kinds[0] != "hook" or kinds[-1] != "ending"):
        errors.append("first section must be 'hook' and last must be 'ending'")
    assigned: set[str] = set()
    total = 0
    for i, s in enumerate(secs):
        if not isinstance(s, dict):
            errors.append(f"sections[{i}] must be an object")
            continue
        if s.get("kind") not in ctx.kinds:
            errors.append(f"sections[{i}].kind must be one of {list(ctx.kinds)}")
        if s.get("procedure_context", "none") not in ctx.procedures:
            errors.append(f"sections[{i}].procedure_context must be one of {list(ctx.procedures)}")
        if not str(s.get("title", "")).strip() or len(str(s.get("title", ""))) > 40:
            errors.append(f"sections[{i}].title must be 1-40 characters")
        ids = s.get("claim_ids", [])
        bad = [c for c in ids if c not in verified]
        if bad:
            errors.append(f"sections[{i}].claim_ids {bad} are not verified claims; use only the listed ids")
        if s.get("kind") in ctx.technical_kinds and not ids:
            errors.append(f"sections[{i}] ({s.get('kind')}) has no supporting claims; technical sections need verified evidence")
        assigned |= set(ids)
        total += int(s.get("target_words", 0) or 0)
    if not targets["min"] * 0.9 <= total <= targets["max"] * 1.05:
        errors.append(f"target_words add up to {total}; they must add up to {targets['min']}-{targets['max']}")
    for key in ("must_include",):
        missing = [c for c in plan.get(key, []) if c not in assigned]
        if missing:
            errors.append(f"must_include ids {missing} are not assigned to any section")
        bad = [c for c in plan.get(key, []) if c not in verified]
        if bad:
            errors.append(f"{key} contains non-verified ids {bad}")
    for i, w in enumerate(plan.get("safety_warnings", [])):
        ids = w.get("claim_ids", []) if isinstance(w, dict) else []
        if not ids or any(c not in verified for c in ids):
            errors.append(f"safety_warnings[{i}] must cite verified claim ids")
    return errors


def promote_cited_sentences(script: dict[str, Any]) -> int:
    """Generic writer only (2026-11-15): a sentence labelled nontechnical that still cites claims becomes technical, in place.

    The model mislabelled one sentence and the whole paid rewrite was thrown away (job 7e130d2c). Technical is the stricter
    label (its claims are checked against the evidence), so promoting never lets an unsupported sentence through; the cited ids
    are still validated below. Returns how many sentences were promoted."""
    promoted = 0
    for sec in script.get("sections", []):
        if not isinstance(sec, dict) or not isinstance(sec.get("sentences"), list):
            continue
        for s in sec["sentences"]:
            if isinstance(s, dict) and s.get("type") == "nontechnical" and isinstance(s.get("claim_ids"), list) and s["claim_ids"]:
                s["type"] = "technical"
                promoted += 1
    return promoted


def validate_script(script: Any, plan: dict[str, Any], verified: set[str], targets: dict[str, Any] | None, *, check_length: bool = True,
                    ctx: WritingContext | None = None) -> list[str]:
    ctx = ctx or AUTOMOTIVE
    if not isinstance(script, dict) or not isinstance(script.get("sections"), list):
        return ['script must be {"sections": [{"id": "s1", "sentences": [...]}]}']
    if ctx.no_meta:
        promote_cited_sentences(script)
    errors: list[str] = []
    plan_ids = [s["id"] for s in plan["sections"]]
    reported = {s["id"]: s.get("kind") == "reported" for s in plan["sections"]}
    got_ids = [s.get("id") for s in script["sections"] if isinstance(s, dict)]
    if got_ids != plan_ids:
        errors.append(f"section ids must be exactly {plan_ids} in order, got {got_ids}")
    for sec in script["sections"]:
        if not isinstance(sec, dict) or not isinstance(sec.get("sentences"), list) or not sec["sentences"]:
            errors.append(f"section {sec.get('id') if isinstance(sec, dict) else '?'} needs a non-empty sentences list")
            continue
        for j, s in enumerate(sec["sentences"]):
            where = f"{sec.get('id')}.sentences[{j}]"
            if not isinstance(s, dict) or not str(s.get("text", "")).strip():
                errors.append(f"{where} needs text")
                continue
            if ctx.fiction and s.get("type") == "technical":
                s["type"] = "nontechnical"   # fiction has no evidence: nothing in it is "technical"
            if s.get("type") not in ("technical", "nontechnical"):
                errors.append(f"{where}.type must be 'technical' or 'nontechnical'")
            if ctx.fmt == "news" and reported.get(sec.get("id")) and s.get("type") == "technical" and not ATTRIBUTION_RE.search(s["text"]):
                errors.append(f"{where} is in a 'reported' section but states it as fact: {s['text'][:70]!r}; say it is unconfirmed and who "
                              "reported it (e.g. \"according to...\", \"reportedly\"), or move it to a 'confirmed' section if an official source says it")
            ids = s.get("claim_ids", [])
            if not isinstance(ids, list):
                errors.append(f"{where}.claim_ids must be a list")
                continue
            if s.get("type") == "technical" and not ids:
                errors.append(f"{where} is technical but cites no claim: {s['text'][:60]!r}")
            if s.get("type") == "nontechnical" and ids:
                errors.append(f"{where} is nontechnical but cites claims; classify it as technical or remove the ids")
            bad = [c for c in ids if c not in verified]
            if bad:
                errors.append(f"{where} cites non-verified/unknown ids {bad}")
            if s.get("procedure", "none") not in ctx.procedures:
                errors.append(f"{where}.procedure must be one of {list(ctx.procedures)}")
            if SPOKEN_ID_RE.search(s["text"]):
                errors.append(f"{where} text must not contain claim ids or brackets (it is spoken aloud)")
            if ctx.no_meta and META.search(s["text"]):
                errors.append(f"{where} talks about the evidence/sources instead of the topic (viewers would hear it): {s['text'][:70]!r}; "
                              "state the fact or the uncertainty about the topic itself, or remove the sentence")
    if check_length and targets:
        words = script_words(script)
        if not targets["min"] * 0.95 <= words <= targets["max"] * 1.05:
            errors.append(f"narration is {words} words; it must be {targets['min']}-{targets['max']} words")
    return errors


def validate_review(review: Any, script: dict[str, Any], ctx: WritingContext | None = None) -> list[str]:
    ctx = ctx or AUTOMOTIVE
    if not isinstance(review, dict) or not isinstance(review.get("findings"), list):
        return ['review must be {"findings": [...], "summary": "..."}']
    texts = {s["text"].strip() for _, s in _sentences(script)}
    errors = []
    for i, f in enumerate(review["findings"]):
        if not isinstance(f, dict):
            errors.append(f"findings[{i}] must be an object")
            continue
        if f.get("severity") not in ("blocking", "major", "minor"):
            errors.append(f"findings[{i}].severity must be blocking|major|minor")
        try:
            cat = int(f.get("category"))
        except (TypeError, ValueError):
            cat = 0
        if cat not in ctx.review_categories:
            errors.append(f"findings[{i}].category must be 1-{len(ctx.review_categories)}")
        sentence = str(f.get("sentence", "")).strip()
        if sentence != "(omission)" and sentence not in texts:
            errors.append(f"findings[{i}].sentence must be copied EXACTLY from the script (or '(omission)' for missing content): {sentence[:60]!r}")
        if not str(f.get("correction", "")).strip():
            errors.append(f"findings[{i}].correction is required")
    return errors


# 2026-12-27 ("top street racing clips"): the reviewer may ask only for a sentence's label or citations to change ("Relabel as technical
# and cite C1, C2"). The writer did that, the words rightly stayed, and the verbatim check stopped the video as if nothing was fixed.
RELABEL_RE = re.compile(r"^\W*(please )?(re-?label|re-?classif\w*|re-?tag|label|classify|tag|mark|cite|(add|change|correct|update|include) (the |its |a )?(\w+ )?(label|type|tag|claims?|claim ids?|citations?))\b", re.I)
REWORD_RE = re.compile(r"\b(re-?writ\w*|re-?word\w*|re-?phras\w*|replace\w*|remove\w*|delete\w*|say|state|narrow\w*|soften\w*|qualify|clarify|split|omit|drop|revise)\b", re.I)
# 2026-12-31 ("top 5 fastest cars"): "Retag and cite C22 and C23, or remove." offers two fixes; doing the first one is enough.
OR_REMOVE_RE = re.compile(r"[,;]?\s*\bor (?:else )?(?:remove|delete|omit|drop)(?: (?:it|(?:the|this) sentence))?\W*$", re.I)
# Removing repeated or unsupported sentences shortens a script: a rewrite may end up this far under the minimum instead of stopping the video.
REVISION_MIN_WORDS_SHARE = 0.85


def _label(s: dict[str, Any]) -> tuple[Any, ...]:
    return s.get("type"), tuple(sorted(str(c) for c in s.get("claim_ids") or [])), s.get("procedure", "none")


def relabel_resolved(finding: dict[str, Any], before: Any, after: Any) -> bool:
    """The finding asked only for a new label or citations, and the unchanged sentence now carries them everywhere it appears."""
    ask, text = OR_REMOVE_RE.sub("", str(finding.get("correction", ""))), str(finding.get("sentence", "")).strip()
    if not RELABEL_RE.search(ask) or REWORD_RE.search(ask):
        return False
    old = {_label(s) for _, s in _sentences(before) if s["text"].strip() == text}
    new = [s for _, s in _sentences(after) if s["text"].strip() == text]
    kind = re.search(r"\b(non-?technical|technical)\b", ask, re.I)
    want = kind.group(1).lower().replace("-", "") if kind else None
    return bool(old and new) and all(_label(s) not in old and (want is None or s.get("type") == want) for s in new)


def validate_revision(revised: Any, plan: dict[str, Any], verified: set[str], targets: dict[str, Any], findings: list[dict[str, Any]], ctx: WritingContext | None = None,
                      before: dict[str, Any] | None = None) -> list[str]:
    errors = validate_script(revised, plan, verified, targets, check_length=False, ctx=ctx)
    if not isinstance(revised, dict) or not isinstance(revised.get("sections"), list):
        return errors
    if not errors:
        words = script_words(revised)
        if not targets["min"] * REVISION_MIN_WORDS_SHARE <= words <= targets["max"] * 1.05:
            errors.append(f"narration is {words} words; it must be {targets['min']}-{targets['max']} words")
    res = {r.get("finding_id"): r for r in revised.get("resolutions", []) if isinstance(r, dict)}
    texts = {s["text"].strip() for _, s in _sentences(revised)} if isinstance(revised.get("sections"), list) else set()
    for f in findings:
        r = res.get(f["id"])
        if r is None:
            errors.append(f"finding {f['id']} has no resolution; every finding must be fixed, removed, or reported as missing_evidence")
            continue
        if r.get("action") not in ("fixed", "removed", "missing_evidence"):
            errors.append(f"resolution for {f['id']} must have action fixed|removed|missing_evidence")
        if r.get("action") in ("fixed", "removed") and f.get("sentence", "").strip() in texts:
            if r.get("action") == "fixed" and before is not None and relabel_resolved(f, before, revised):
                continue
            errors.append(f"finding {f['id']} is marked {r.get('action')} but the offending sentence is still in the script verbatim")
    return errors


# ---------------------------------------------------------------- passes

def plan_prompt(topic: str, pack: EvidencePack, targets: dict[str, Any], ctx: WritingContext | None = None) -> str:
    ctx = ctx or AUTOMOTIVE
    rules = ctx.plan_rules + (f"\n{ctx.plan_context}" if ctx.plan_context else "")
    return f"""Topic question: "{topic}"
Target: {targets['minutes'][0]:.0f}-{targets['minutes'][1]:.0f} minute video = {targets['min']}-{targets['max']} narration words at the measured narration speed of {targets['wpm']} words per minute (pauses included).

VERIFIED EVIDENCE (the only facts that may appear; each with source id, trust tier and exact quote):
{_evidence_block(pack)}

Build an evidence plan. Return JSON:
{{"sections": [{{"id": "s1", "kind": "{"|".join(ctx.kinds)}", "title": "<= 40 chars", "purpose": "what this section must accomplish",
   "procedure_context": "{ctx.procedure_values}", "claim_ids": ["C1"], "target_words": 120}}],
 "safety_warnings": [{{"warning": "plain statement", "claim_ids": ["C.."]}}],
 "uncertainties": [{{"issue": "what the evidence does not settle (e.g. thresholds vary by source)", "claim_ids": ["C.."]}}],
 "must_include": ["claim ids of important evidence that must not be omitted"],
 "excluded_claims": [{{"claim_id": "C..", "reason": "{ctx.excluded_example}"}}],
 "missing_evidence": [{{"needed_for": "section or step", "description": "what fact is needed but not in the evidence"}}]}}
Rules: {rules}
{FICTION_PLAN_RULE if ctx.fiction else "Order tests correctly where the evidence states an order. Do not plan any fact that is not in the evidence."} Sum of target_words must be {targets['min']}-{targets['max']}."""


def pass1_plan(llm: Any, topic: str, pack: EvidencePack, targets: dict[str, Any], ctx: WritingContext | None = None) -> dict[str, Any]:
    ctx = ctx or AUTOMOTIVE
    verified = {c.id for c in pack.verified_claims()}
    prompt = plan_prompt(topic, pack, targets, ctx)
    return llm.generate_json(ctx.system, prompt, purpose="p31:plan", max_tokens=8000, validator=lambda d: validate_plan(d, verified, targets, ctx), repairs=1)


def pass2_write(llm: Any, topic: str, pack: EvidencePack, plan: dict[str, Any], targets: dict[str, Any], ctx: WritingContext | None = None) -> dict[str, Any]:
    ctx = ctx or AUTOMOTIVE
    verified = {c.id for c in pack.verified_claims()}
    meta_rule = NO_META_RULE + "\n" if ctx.no_meta else ""
    prompt = f"""Topic question: "{topic}"
EVIDENCE PLAN:
{json.dumps(plan, indent=1)}

VERIFIED EVIDENCE:
{_evidence_block(pack)}

Write the full narration ({targets['min']}-{targets['max']} words total, follow each section's target_words) for a calm, engaging American narrator.
Requirements: a strong, specific opening hook that sets up the question; clear explanations; useful transitions; no filler; an ending that directly answers the question.
Every TECHNICAL sentence (any fact, cause, number, procedure, safety instruction or reason, diagnosis) must list the claim ids that directly support it.
Hooks, transitions and summaries that state no new fact are NONTECHNICAL with an empty claim_ids list.
Never put claim ids, brackets or source names in the spoken text. Write numbers as digits with units {ctx.numbers_example}.
{meta_rule}{ctx.write_procedure_rule}
Return JSON: {{"sections": [{{"id": "s1", "sentences": [{{"text": "...", "type": "technical|nontechnical", "claim_ids": ["C.."], "procedure": "{ctx.procedure_values}"}}]}}]}}
Use exactly the plan's section ids in order."""
    return llm.generate_json(ctx.system, prompt, purpose="p31:write", max_tokens=14000, validator=lambda d: validate_script(d, plan, verified, targets, ctx=ctx), repairs=1)


def pass3_review(llm: Any, topic: str, pack: EvidencePack, plan: dict[str, Any], script: dict[str, Any], ctx: WritingContext | None = None) -> dict[str, Any]:
    ctx = ctx or AUTOMOTIVE
    cited = {c for _, s in _sentences(script) for c in s.get("claim_ids", [])}
    unused = {c.id for c in pack.verified_claims()} - cited
    cats = "\n".join(f"{k}. {v}" for k, v in ctx.review_categories.items())
    system = ctx.review_system
    prompt = f"""Topic: "{topic}"

SCRIPT (each sentence shows its type, cited claims and procedure tag):
{script_as_text(script)}

EVIDENCE PLAN:
{json.dumps(plan, indent=1)}

VERIFIED EVIDENCE CITED BY THE SCRIPT:
{_evidence_block(pack, cited)}

VERIFIED EVIDENCE NOT USED BY THE SCRIPT (check for omitted major causes or steps):
{_evidence_block(pack, unused) or '(none)'}

Inspect specifically for:
{cats}
{FICTION_REVIEW_RULE if ctx.fiction else "Also check: every number, waiting time and threshold appears in a cited quote; each technical sentence is actually supported by the claims it cites; nontechnical sentences contain no facts."}
Return JSON: {{"findings": [{{"id": "R1", "severity": "blocking|major|minor", "category": 1, "sentence": "exact sentence copied from the script, or (omission)",
  "explanation": "why it is wrong or unsupported", "claim_ids": ["supporting or contradicting ids"], "correction": "specific recommended correction, or 'remove' / 'missing evidence: ...'"}}],
 "summary": "overall assessment"}}
Report every real problem; do not report style preferences. If the script is correct, return an empty findings list."""
    review = llm.generate_json(system, prompt, purpose="p31:review", max_tokens=10000, validator=lambda d: validate_review(d, script, ctx), repairs=1)
    for i, f in enumerate(review["findings"], start=1):
        f["id"] = f"R{i}"
        f["category_name"] = ctx.review_categories.get(int(f["category"]), "?")
    return review


def pass4_revise(llm: Any, topic: str, pack: EvidencePack, plan: dict[str, Any], script: dict[str, Any], review: dict[str, Any], targets: dict[str, Any],
                 ctx: WritingContext | None = None) -> dict[str, Any]:
    ctx = ctx or AUTOMOTIVE
    verified = {c.id for c in pack.verified_claims()}
    findings = review["findings"]
    meta_rule = (f"- {NO_META_RULE}\n- When you remove sentences, make up the length with verified facts the script has not used yet, never by repeating a point.\n"
                 if ctx.no_meta else "")
    prompt = f"""Topic: "{topic}"
CURRENT SCRIPT (JSON):
{json.dumps({"sections": script["sections"]}, indent=1)}

TECHNICAL REVIEW FINDINGS (every one must be resolved):
{json.dumps(findings, indent=1)}

EVIDENCE PLAN:
{json.dumps(plan, indent=1)}

VERIFIED EVIDENCE:
{_evidence_block(pack)}

Rewrite the script to resolve every finding. You may not ignore a finding.
- If the evidence supports a correction, rewrite the sentence (action "fixed").
- If the evidence is insufficient to state it safely, delete the statement (action "removed") or, if the content is needed, delete it and report it (action "missing_evidence").
- A "fixed" or "removed" sentence must not remain verbatim.
{meta_rule}Keep everything else that is correct, keep the same section ids and sentence format, stay within {targets['min']}-{targets['max']} words, keep claim ids out of the spoken text.
Return JSON: {{"sections": [{{"id": "s1", "sentences": [{{"text": "...", "type": "technical|nontechnical", "claim_ids": [], "procedure": "{ctx.procedure_values}"}}]}}],
 "resolutions": [{{"finding_id": "R1", "action": "fixed|removed|missing_evidence", "note": "what changed and which claims support it"}}]}}"""
    return llm.generate_json(ctx.system, prompt, purpose="p31:revise", max_tokens=16000, validator=lambda d: validate_revision(d, plan, verified, targets, findings, ctx, before=script), repairs=1)


class PassCheckpoint:
    """The paid passes of an unfinished script, so a retry continues where it stopped instead of paying for them again (2026-12-27).
    Only used for exactly the same topic, evidence, targets, rules and model; cleared once a script is finished."""

    def __init__(self, path: Path, *parts: Any) -> None:
        self.path = path
        self.key = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        self.passes: dict[str, Any] = data["passes"] if isinstance(data, dict) and data.get("key") == self.key and isinstance(data.get("passes"), dict) else {}

    def get(self, name: str, validator: Any) -> Any:
        """A saved pass that is still valid. An unusable one also drops the passes after it, which were built on it."""
        saved = self.passes.get(name)
        if saved is not None and not validator(saved):
            return saved
        for later in ("plan", "draft", "review")[("plan", "draft", "review").index(name):]:
            self.passes.pop(later, None)
        return None

    def save(self, name: str, value: Any) -> None:
        self.passes[name] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": self.key, "passes": self.passes}, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def clear(self) -> None:
        self.passes = {}
        self.path.unlink(missing_ok=True)


def run_multipass(llm: Any, topic: str, pack: EvidencePack, targets: dict[str, Any], progress: Any = print, ctx: WritingContext | None = None,
                  checkpoint: Path | None = None) -> dict[str, Any]:
    ctx = ctx or AUTOMOTIVE
    if len(pack.verified_claims()) < 5 and not ctx.fiction:
        raise ValueError("Fewer than 5 verified claims: collect and verify evidence before writing a script.")
    saved = PassCheckpoint(checkpoint, getattr(llm, "label", ""), ctx, plan_prompt(topic, pack, targets, ctx)) if checkpoint else None
    verified = {c.id for c in pack.verified_claims()} if saved else set()

    def paid_pass(name: str, make: Any, validator: Any) -> Any:
        done = saved.get(name, validator) if saved else None
        if done is not None:
            progress(f"    {name} kept from the earlier attempt (not paid for again)")
            return done
        value = make()
        if saved:
            saved.save(name, value)
        return value

    progress("  PASS 1 evidence plan")
    plan = paid_pass("plan", lambda: pass1_plan(llm, topic, pack, targets, ctx), lambda d: validate_plan(d, verified, targets, ctx))
    progress(f"    {len(plan['sections'])} sections, {len(plan.get('missing_evidence', []))} missing-evidence notes")
    progress("  PASS 2 script writer")
    draft = paid_pass("draft", lambda: pass2_write(llm, topic, pack, plan, targets, ctx), lambda d: validate_script(d, plan, verified, targets, ctx=ctx))
    progress(f"    draft {script_words(draft)} words")
    progress("  PASS 3 adversarial technical review")
    review = paid_pass("review", lambda: pass3_review(llm, topic, pack, plan, draft, ctx), lambda d: validate_review(d, draft, ctx))
    sev = {k: sum(f["severity"] == k for f in review["findings"]) for k in ("blocking", "major", "minor")}
    progress(f"    findings: {sev}")
    progress("  PASS 4 revision")
    revised = pass4_revise(llm, topic, pack, plan, draft, review, targets, ctx) if review["findings"] else {"sections": draft["sections"], "resolutions": []}
    progress(f"    revised {script_words(revised)} words")
    dedupe: dict[str, Any] = {}
    if ctx.dedupe:
        kinds = {s["id"]: s.get("kind", "") for s in plan["sections"]}
        repeats = repetition_findings(revised, kinds)
        dedupe = {"findings": repeats}
        if repeats:
            progress(f"  PASS 5 repetition: {len(repeats)} sentence(s) restate earlier points")
            try:
                deduped = pass4_revise(llm, topic, pack, plan, {"sections": revised["sections"]}, {"findings": repeats}, targets, ctx)
                left = repetition_findings(deduped, kinds)
                if len(left) < len(repeats):
                    revised = {**deduped, "resolutions": list(revised.get("resolutions", [])) + list(deduped.get("resolutions", []))}
                    dedupe["remaining"] = left
                    progress(f"    {len(repeats) - len(left)} fixed, {len(left)} left; {script_words(revised)} words")
                else:
                    dedupe["kept_previous"] = "the rewrite did not reduce repetition"
            except Exception as exc:  # noqa: BLE001 - an unfixable rewrite keeps the already-reviewed script (never stops the video)
                dedupe["error"] = str(exc)[:500]
                progress(f"    repetition rewrite failed ({str(exc)[:120]}); keeping the reviewed script")
    for sec in revised["sections"]:
        meta = next(s for s in plan["sections"] if s["id"] == sec["id"])
        sec.update({k: meta[k] for k in ("kind", "title", "purpose", "procedure_context") if k in meta})
    if saved:
        saved.clear()
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "plan": plan,
        "draft": draft,
        "review": review,
        "revised": revised,
        **({"dedupe": dedupe} if dedupe else {}),
    }
