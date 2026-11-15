"""Claim extraction (local model) on fetched sources, vehicle-specific and conflict marking, gaps and reports.

Authority: every claim goes through phase3.evidence.add_claim, the existing verifier (exact quote
found in the fetched text, >= 7 words, trusted tier, numbers present in the quote). This module can
only make statuses STRICTER (verified -> needs_review for vehicle-specific claims; -> disputed for
conflicts). It never upgrades a claim.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..phase3.evidence import EvidencePack, add_claim, source_text
from ..phase4.taxonomy import _MAKE_RE, is_vehicle_specific, normalize

EXTRACT_SYSTEM = (
    "You extract factual automotive claims from a source document for a fact-checked video script. "
    "Only use information stated in the document. For every claim you MUST copy a supporting quote exactly, "
    "word for word, from the document (at least 8 consecutive words). Never paraphrase the quote. "
    "Skip marketing, product pitches, and anything not about diagnosis, causes, symptoms, testing, monitoring or safety. "
    "Tag each claim with the research question id it helps answer. Set vehicle_specific to true when the statement applies "
    "only to a particular manufacturer, model or engine, or gives a specific voltage, time, threshold, drive cycle or test sequence."
)
def extract_system(annotations: dict[str, Any]) -> str:
    """Local-model extraction prompt: original automotive text unless the project uses a non-automotive profile."""
    sc = annotations.get("specific_context")
    if not sc or sc.get("vehicle_rules", True):
        return EXTRACT_SYSTEM
    return (
        "You extract factual claims from a source document for a fact-checked educational video script. "
        "Only use information stated in the document. For every claim you MUST copy a supporting quote exactly, "
        "word for word, from the document (at least 8 consecutive words). Never paraphrase the quote. "
        "Skip marketing and anything not relevant to the research questions. Tag each claim with the research question id it helps answer. "
        f"Set specific_context to true only when the statement itself is restricted to a particular product, version, model, platform, "
        "place, jurisdiction, time period, population or study. Naming a device, a frequency band or a technology does NOT make a statement specific."
    )


CONFLICT_SYSTEM = (
    "You check a list of claims from different sources for direct contradictions. A contradiction means both cannot be true "
    "as written (for example 'X always means Y' versus 'X does not necessarily mean Y'). Different emphasis, different detail, "
    "or one claim being more specific is NOT a contradiction. Return JSON only."
)
SPEC_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:v|volts?|mv|millivolts?|hz|hertz|%|percent|rpm|seconds?|secs?|ms|milliseconds?|minutes?|miles?|mph|km/h|kph|"
    r"°\s?[fc]|degrees|ohms?|psi|kpa|in\.? ?hg|times)\b", re.I)
DIAG_RE = re.compile(r"\b(diagnos\w*|test\w*|check\w*|inspect\w*|caus\w*|measur\w*|monitor\w*|voltage|signal|scan tool|freeze frame|leak\w*)\b", re.I)
SALES_RE = re.compile(r"\b(add to cart|buy now|in stock|free shipping|checkout|shop now|\$\d+\.\d{2})\b", re.I)


# ---------------------------------------------------------------- source assessment

def assess_text(text: str, keywords: list[str], min_hits: int) -> dict[str, Any]:
    low = text.lower()
    kw = {k: low.count(k.lower()) for k in keywords}
    hits = sum(kw.values())
    diag = len(DIAG_RE.findall(text))
    sales = len(SALES_RE.findall(text))
    reasons = []
    if hits < min_hits:
        reasons.append(f"only {hits} topic keyword hits (need {min_hits})")
    if diag < 3:
        reasons.append("almost no diagnostic/testing language")
    if sales >= 5 and sales > diag:
        reasons.append("reads like a sales page")
    return {"keyword_hits": hits, "diagnostic_terms": diag, "sales_terms": sales, "usable": not reasons, "reasons": reasons, "chars": len(text)}


def _term_re(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + r"[\s-]+".join(re.escape(w) for w in re.split(r"[\s-]+", term.lower())) + r"(?![a-z0-9])", re.I)


def concept_groups(idea: str, concepts: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Phase 9.1.1: the profile's symptom concept groups the idea actually uses (by whole-word trigger)."""
    if not concepts:
        return []
    return [g for g in concepts.get("groups", []) if any(_term_re(t).search(idea) for t in g["triggers"])]


def assess_concepts(text: str, groups: list[dict[str, Any]], min_hits: int) -> dict[str, Any]:
    """Automotive symptom relevance: every active concept group must appear at least once (meaningful overlap: a source about
    'brakes' alone, or about 'vibration' alone, is not enough) and the groups together need min_hits mentions. The diagnostic-language
    and sales-page checks are the same as assess_text."""
    per_group = {g["id"]: sum(len(_term_re(t).findall(text)) for t in g["terms"]) for g in groups}
    hits = sum(per_group.values())
    diag = len(DIAG_RE.findall(text))
    sales = len(SALES_RE.findall(text))
    reasons = []
    missing = [gid for gid, n in per_group.items() if n == 0]
    if missing:
        reasons.append("no mention of the topic concept(s): " + ", ".join(missing))
    if hits < min_hits:
        reasons.append(f"only {hits} topic concept hits (need {min_hits})")
    if diag < 3:
        reasons.append("almost no diagnostic/testing language")
    if sales >= 5 and sales > diag:
        reasons.append("reads like a sales page")
    return {"keyword_hits": hits, "concept_hits": per_group, "diagnostic_terms": diag, "sales_terms": sales, "usable": not reasons, "reasons": reasons,
            "chars": len(text), "method": "automotive symptom concepts (Phase 9.1.1)"}


def concept_terms(groups: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(t for g in groups for t in g["terms"]))


def best_chunks(text: str, keywords: list[str], n: int, size: int) -> list[tuple[int, str]]:
    chunks = [(i // size, text[i:i + size]) for i in range(0, len(text), size)]
    scored = sorted(chunks, key=lambda c: -sum(c[1].lower().count(k.lower()) for k in keywords))
    return sorted(scored[:n])


# ---------------------------------------------------------------- claim/quote support (stricter than the phase3 verifier)

SUPPORT_STOP = {
    "the", "a", "an", "of", "to", "and", "or", "in", "on", "for", "with", "that", "this", "it", "its", "as", "by", "if", "be", "is", "are", "was",
    "can", "may", "might", "should", "must", "will", "would", "could", "such", "other", "like", "also", "which", "when", "before", "after", "from",
    "than", "then", "there", "their", "they", "these", "those", "into", "about", "more", "most", "some", "any", "all", "has", "have", "been", "being",
    "important", "indicates", "indicate", "means", "mean", "code", "codes", "issue", "issues", "problem", "problems", "vehicle", "car", "proper", "properly",
    "does", "even", "just", "only", "very", "while", "also", "both", "each", "one", "two",
}
SUPPORT_SYN = {"o2": "oxygen", "catalytic": "catalyst", "cat": "catalyst", "converters": "catalyst", "converter": "catalyst", "convert": "catalyst",
               "sensors": "sensor", "leaks": "leak", "leaking": "leak"}
NEG_RE = re.compile(r"\b(not|no|never|without|cannot|neither|nor|false)\b|n['’]t\b", re.I)  # Phase 9.1.2: contractions (doesn't / doesn’t)
MIN_SUPPORT = 0.5


IRREGULAR = {"paid": "pay", "taken": "take", "took": "take", "made": "make", "done": "do", "written": "write", "given": "give", "found": "find", "driven": "drive", "ran": "run"}


def _stem(w: str) -> str:
    w = IRREGULAR.get(SUPPORT_SYN.get(w, w), SUPPORT_SYN.get(w, w))
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    else:
        for suf in ("ing", "ed", "es", "s", "ly"):
            if len(w) > 4 and w.endswith(suf):
                w = w[: -len(suf)]
                break
    if len(w) > 4 and w.endswith("e"):  # require / requires / required -> requir
        w = w[:-1]
    return SUPPORT_SYN.get(w, w)


def content_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace("’", "'"))
    return {_stem(w) for w in words if (len(w) > 2 or w in SUPPORT_SYN or w in ABBREVIATIONS) and w not in SUPPORT_STOP}


ABBREVIATIONS = {"dtc": {"diagnostic", "trouble"}, "mil": {"malfunction", "indicator", "light"}, "pcm": {"powertrain", "control", "module"},
                 "ecm": {"engine", "control", "module"}, "tsb": {"technical", "service", "bulletin"}, "obd": {"diagnostic", "board"}}
MAX_ADDED_TERMS, MAX_ADDED_SHARE = 2, 0.2


def _expand(terms: set[str]) -> set[str]:
    out = set(terms)
    for abbr, words in ABBREVIATIONS.items():
        if abbr in terms:
            out |= {_stem(w) for w in words}
        if {_stem(w) for w in words} <= terms:
            out.add(abbr)
    return out


def _compound_terms(quote: str, claim: str) -> set[str]:
    """Open vs closed compounds count as the same word: a quote's "paper clips" supports a claim's "paperclips", and a
    quote's "paperclips" supports a claim's "paper clips" (2026-11-10: every paperclip claim was rejected as adding a subject term)."""
    def words(t: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", t.lower().replace("’", "'"))
    qw, cw = words(quote), words(claim)
    out = {_stem(a + b) for a, b in zip(qw, qw[1:]) if len(a) > 2 and len(b) > 2}
    qstems = {_stem(w) for w in qw}
    for a, b in zip(cw, cw[1:]):
        if len(a) > 2 and len(b) > 2 and _stem(a + b) in qstems:
            out |= {_stem(a), _stem(b)}
    return out


def quote_support(claim: str, quote: str, subject_terms: list[str] | None = None) -> dict[str, Any]:
    """The claim must be carried by its quote: enough shared content terms, few terms the quote lacks, same polarity, no new codes."""
    ct, qt = content_terms(claim), _expand(content_terms(quote)) | _compound_terms(quote, claim)
    overlap = len(ct & qt) / len(ct) if ct else 0.0
    added_terms = sorted(ct - qt)
    neg_mismatch = bool(NEG_RE.search(claim)) and not NEG_RE.search(quote)
    reasons = []
    if overlap < MIN_SUPPORT:
        reasons.append(f"claim wording is not supported by its quote (term overlap {overlap:.2f} < {MIN_SUPPORT}); missing: " + ", ".join(added_terms[:8]))
    elif len(added_terms) > MAX_ADDED_TERMS and len(added_terms) / max(1, len(ct)) > MAX_ADDED_SHARE:
        reasons.append(f"claim adds {len(added_terms)} terms the quote does not contain: " + ", ".join(added_terms[:8]))
    if neg_mismatch:
        reasons.append("claim is negative but the quote is not (direction may be reversed)")
    subject = {_stem(w) for t in (subject_terms or []) for w in re.findall(r"[a-z0-9]+", t.lower())} - SUPPORT_STOP
    added_subject = sorted(set(added_terms) & subject)
    if added_subject:
        reasons.append("claim adds topic subject term(s) the quote does not contain: " + ", ".join(added_subject))
    added = sorted({c.upper() for c in DTC_IN_TEXT.findall(claim)} - {c.upper() for c in DTC_IN_TEXT.findall(quote)})
    if added:
        reasons.append("claim introduces identifier(s) the quote does not contain: " + ", ".join(added))
    return {"overlap": round(overlap, 3), "ok": not reasons, "reasons": reasons}


DTC_IN_TEXT = re.compile(r"\b[pbcu][0-3][0-9a-f]{3}\b", re.I)
CONTRADICTION_RE = re.compile(r"\b(contradict\w*|cannot both|can't both|incompatible|opposite|inconsistent|disagree\w*|whereas .{0,60}\bnot\b|but .{0,40}\b(not|never|no)\b)", re.I)


# ---------------------------------------------------------------- Phase 9.1.2: one verified claim may answer several questions

CROSS_PAIR = ("misconceptions", "not_conclude")
# A claim that states what something is WRONGLY taken to mean answers both "what is misunderstood" and "what not to conclude".
CROSS_STRONG = re.compile(
    r"\bmis(?:diagnos|interpret|attribut|identif|read)\w*\s+(?:as|for)\b"
    r"|\bmistaken(?:ly)?\s+(?:for|as)\b|\bconfused\s+with\b"
    r"|\bdo(?:es)?(?:\s+not|n['’]t)\s+(?:necessarily\s+|automatically\s+)?(?:mean|prove|indicate|confirm|guarantee)\b"
    r"|\bnot\s+necessarily\b"
    r"|\bis\s+not\s+(?:a\s+|the\s+)?(?:direct\s+or\s+sole|sole|only|direct)\b"
    r"|\bnothing\s+to\s+do\s+with\b"
    r"|\bjust\s+because\b.{0,80}?\b(?:does|do|is|are)(?:\s+not|n['’]t)\b", re.I)
# A negated cause ("X will NOT cause Y in most cases") is corrective only inside a corrective category.
CROSS_NEG_CAUSE = re.compile(r"\b(?:will|does|do|is|are|can)(?:\s+not|n['’]t)\s+(?:directly\s+)?(?:cause|generate|produce|create)\b", re.I)


def cross_tags(text: str, base: list[str]) -> tuple[list[str], str]:
    """(extra question ids, rule) for one claim; never removes or reorders the claim's own tags."""
    if CROSS_STRONG.search(text):
        return [q for q in CROSS_PAIR if q not in base], "corrective statement: says what something is wrongly taken to mean"
    if CROSS_NEG_CAUSE.search(text) and set(base) & set(CROSS_PAIR):
        return [q for q in CROSS_PAIR if q not in base], "negated cause inside a corrective category"
    return [], ""


def apply_cross_tags(pack: EvidencePack, annotations: dict[str, Any]) -> int:
    """Deterministic, idempotent: question_ids = the claim's own tags (question_ids_base, primary first) + cross tags.
    Loose keyword overlap never cross-tags; only the corrective patterns above do."""
    n = 0
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id)
        if not ann:
            continue
        base = ann.setdefault("question_ids_base", list(ann.get("question_ids") or ([ann["question_id"]] if ann.get("question_id") else [])))
        if not base:
            continue
        extra, rule = cross_tags(c.text, base)
        ann["question_ids"] = base + extra
        if extra:
            ann["cross_tags"] = [{"question": q, "rule": rule} for q in extra]
            n += 1
        else:
            ann.pop("cross_tags", None)
        ann.setdefault("question_id", base[0])
    return n


def apply_duplicates(pack: EvidencePack, annotations: dict[str, Any]) -> list[str]:
    """Phase 9.1.6: a claim recorded as an exact duplicate (annotations claims[id]['duplicate_of']) is held out of the verified set, so the
    writer and coverage use only the canonical claim. The claim stays in evidence.json for audit and its id is never reused."""
    out = []
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id) or {}
        if not ann.get("duplicate_of") or c.status == "unsupported":
            continue
        note = f"duplicate of {ann['duplicate_of']}: removed from active evidence ({ann.get('duplicate_reason', 'exact duplicate')})"
        c.notes = [n for n in c.notes if not n.startswith("duplicate of ")] + [note]
        c.status = "needs_review"
        out.append(c.id)
    return out


def screen_conflicts(pack: EvidencePack, conflicts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep a model-flagged conflict only if there is an actual contradiction signal: opposite polarity between the two
    claims, or the explanation explicitly states a contradiction. 'Both claims discuss X' is agreement, not conflict.
    Dismissed candidates are kept in the report; numeric conflicts (phase3 rule) are unaffected."""
    kept, dismissed = [], []
    for k in conflicts:
        a, b = pack.claim(k["a"]), pack.claim(k["b"])
        if a is None or b is None:
            continue
        polarity = bool(NEG_RE.search(a.text)) != bool(NEG_RE.search(b.text))
        explicit = bool(CONTRADICTION_RE.search(k.get("explanation", ""))) and not k.get("explanation", "").lower().startswith("both claims")
        if polarity or explicit:
            kept.append(k)
        else:
            dismissed.append({**k, "dismissed_because": "no contradiction signal (same polarity; explanation describes different emphasis/detail, not incompatibility)"})
    return kept, dismissed


def apply_support_check(pack: EvidencePack, annotations: dict[str, Any]) -> int:
    n = 0
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id)
        if ann is None or c.status == "unsupported":
            continue
        sup = quote_support(c.text, c.quote, annotations.get("subject_terms"))
        ann["quote_support"] = sup
        if not sup["ok"]:
            n += 1
            note = "quote_support: " + "; ".join(sup["reasons"])
            if note not in c.notes:
                c.notes.append(note)
            if c.status == "verified":
                c.status = "needs_review"
    return n


def content_duplicates(texts: dict[str, str], threshold: float = 0.6) -> dict[str, str]:
    """Later source id -> earlier source id whose text shares most 8-word shingles (superseded/scraped copies)."""
    def shingles(t: str) -> set[str]:
        w = re.findall(r"[a-z0-9]+", t.lower())
        return {" ".join(w[i:i + 8]) for i in range(0, max(0, len(w) - 7), 3)}

    sh = {sid: shingles(t) for sid, t in texts.items()}
    order = sorted(sh, key=lambda s: int(s[1:]) if s[1:].isdigit() else 0)
    dup: dict[str, str] = {}
    for i, b in enumerate(order):
        for a in order[:i]:
            if a in dup or not sh[a] or not sh[b]:
                continue
            if len(sh[a] & sh[b]) / min(len(sh[a]), len(sh[b])) >= threshold:
                dup[b] = a
                break
    return dup


# ---------------------------------------------------------------- vehicle-specific

BULLETIN_RE = re.compile(r"\b(technical service bulletin|service bulletin|bulletin no\.?|preliminary information|models?:|applies to:|engine code|vin range|tsb)\b", re.I)


def source_vehicle_scope(title: str, text: str, tier_letter: str, domain: str, policy: dict[str, Any]) -> list[str]:
    """Reasons a whole source is specific to one context. Automotive (default): manufacturer/vehicle documents
    (bulletins, OEM service data, model-specific manuals). Other profiles: their own hosts and title patterns."""
    sc = policy.get("specific_context")
    if sc and not sc.get("vehicle_rules", True):
        reasons = []
        if any(domain == h or domain.endswith("." + h) for h in sc.get("source_hosts", [])):
            reasons.append(f"{sc.get('label', 'context-specific')} source ({domain})")
        for pat in sc.get("claim_patterns", []):
            if re.search(pat, title or "", re.I):
                reasons.append(f"title is {sc.get('label', 'context-specific')} ({(title or '')[:60]})")
                break
        return reasons
    reasons = []
    head = text[:2500]
    oem = [d for d in policy["tiers"]["A"]["domains"] if not d.endswith((".org", ".gov")) and d not in ("sae.org", "iso.org", "unece.org")]
    if any(domain == d or domain.endswith("." + d) for d in oem) or domain.endswith(".ext.gm.com"):
        reasons.append(f"manufacturer document ({domain})")
    hosts = policy.get("manufacturer_document_hosts", [])
    if any(domain == h or domain.endswith("." + h) for h in hosts):
        reasons.append(f"manufacturer communication from the {domain} archive (bulletins, spec books, recall documents)")
    if tier_letter == "A" and BULLETIN_RE.search(head) and is_vehicle_specific(head):  # bulletins are OEM documents; trade articles mention models in passing
        reasons.append("manufacturer bulletin/service document for listed vehicles")
    elif tier_letter == "A" and _MAKE_RE.search(normalize(head)):
        reasons.append("Tier A document whose opening names a specific make/model")
    if _MAKE_RE.search(normalize(title)):  # makes/models only: titles often carry a publication year
        reasons.append(f"title names a specific vehicle ({title[:60]})")
    return reasons


P5_MARKS = ("vehicle_specific:", "specific_context:", "quote_support:", "conflict with", "numeric scope unclear", "human-reviewed conflict",
            "excluded by human conflict resolution", "duplicate of ")
VERIFIER_REVIEW_NOTES = ("source tier", "claim contains numbers", "product/brand-specific")


PRODUCT_NOTE = "product/brand-specific"


def allow_product_claims(pack: EvidencePack, annotations: dict[str, Any]) -> int:
    """Profiles whose subject IS products (cars: "the 911 Turbo S runs 0-60 in 2.24 s", "MotorTrend tested...") set
    specific_context.product_claims_ok. Naming a model or the publication is then the point, not promotion, so the verifier's
    product/brand hold is lifted; every other hold (tier, numbers not quoted, conflicts, support) still applies. 2026-11-15."""
    if not ((annotations.get("specific_context") or {}).get("product_claims_ok")):
        return 0
    n = 0
    for c in pack.claims:
        if not any(x.startswith(PRODUCT_NOTE) for x in c.notes):
            continue
        c.notes = [x for x in c.notes if not x.startswith(PRODUCT_NOTE)]
        n += 1
        if c.status == "needs_review" and c.quote_verified and not any(x.startswith(VERIFIER_REVIEW_NOTES + P5_MARKS + ("possible conflict",)) for x in c.notes):
            c.status = "verified"
    return n


def reset_p5_marks(pack: EvidencePack, annotations: dict[str, Any]) -> None:
    """Re-derive Phase 5 claims from the verifier's own result each run, so the current rules (not stale marks) decide.
    Base status = what phase3 add_claim gives: verified unless one of its review notes applies."""
    for c in pack.claims:
        if c.id not in annotations.get("claims", {}) or c.status == "unsupported" or not c.quote_verified:
            continue
        c.notes = [n for n in c.notes if not n.startswith(P5_MARKS) and not n.startswith("possible conflict")]
        c.status = "needs_review" if any(n.startswith(VERIFIER_REVIEW_NOTES) for n in c.notes) else "verified"
    allow_product_claims(pack, annotations)


def vehicle_specific_reasons(claim_text: str, source_tier_letter: str, source_domain: str, model_flag: bool, source_scope: list[str] | None = None,
                             sc: dict[str, Any] | None = None) -> list[str]:
    """Why a claim is specific to one context. `sc` = the profile's specific_context rules; None = automotive (vehicle rules)."""
    reasons = []
    vehicle = not sc or sc.get("vehicle_rules", True)
    if vehicle and is_vehicle_specific(claim_text):
        reasons.append("names a specific make/model/year")
    for pat in ([] if vehicle else sc.get("claim_patterns", [])):
        m = re.search(pat, claim_text, re.I)
        if m:
            reasons.append(f"{sc.get('label', 'context-specific')} wording ('{m.group(0)}')")
            break
    specs = SPEC_RE.findall(claim_text) if (vehicle or sc.get("numeric_values_specific", True)) else []
    if specs and not (source_tier_letter == "A" and source_domain.endswith(".gov") and not source_scope):
        reasons.append("contains a specific value (" + ", ".join(dict.fromkeys(s.strip() for s in specs)) + ")")
    if model_flag:
        reasons.append("extraction model tagged it as vehicle-specific")
    if source_scope:
        reasons.append("source is vehicle-specific: " + "; ".join(source_scope))
    return reasons



def is_generic(sc: dict[str, Any] | None) -> bool:
    """Profile projects other than automotive use specific_context; legacy/automotive projects keep the vehicle rules."""
    return bool(sc) and not sc.get("vehicle_rules", True)


# Scope signals that hold in any non-automotive domain. Each must restrict the STATEMENT (or its quote) to one context;
# merely naming a device, a frequency band, a product category or a technology is not a restriction.
GENERIC_SCOPE = {
    "study-specific": r"\b(?:report|study|survey|trial|experiment|analysis)(?:'s|’s)\b"
                      r"|\b(?:this|our|the) (?:report|study|survey|trial|experiment|analysis) (?:focuses|focused|measured|measures|found|finds|tested|tests|defines|defined|uses|used|shows|showed)\b"
                      r"|(?<!not measured )(?<!not included )(?<!not covered )\bin (?:this|our) (?:study|report|survey|sample|tests?|measurements?)\b"
                      r"|\b(?:participants|respondents|whiteboxe?s?)\b",
    "country-specific": r"\b(?:in|across|throughout) the (?:united states|u\.s\.|us|uk|united kingdom|eu|european union)\b"
                        r"|\bin (?:canada|australia|germany|france|japan|china|india|mexico|brazil|ontario|california|texas|new york|florida)\b",
    "year-specific": r"\b(?:in|as of|since|during|for) (?:19|20)\d{2}\b|\b(?:tax year|this year|next year|last year)\b",
    "population-specific": r"\b(?:in|among) (?:children|adolescents|teens|older adults|seniors|women|men|patients|mice|rats)\b|\bpeople aged\b",
}


def specific_context_reasons(claim_text: str, quote: str, source_tier_letter: str, source_domain: str, model_flag: bool,
                             source_scope: list[str] | None, sc: dict[str, Any]) -> tuple[list[dict[str, str]], bool]:
    """Generic (non-automotive) scope check. Returns (reasons [{kind, detail}], model_tag_ignored).
    The extraction model's tag alone never holds a claim: the claim, its quote or its source must show the restriction."""
    reasons: list[dict[str, str]] = []
    label = sc.get("label", "context-specific")
    text = f"{claim_text}\n{quote}"
    for kind, pats in (sc.get("scope_patterns") or {}).items():
        for pat in pats:
            m = re.search(pat, text, re.I)
            if m:
                reasons.append({"kind": kind, "detail": f"names '{m.group(0).strip()}'"})
                break
    if not sc.get("scope_patterns"):
        for pat in sc.get("claim_patterns", []):
            m = re.search(pat, text, re.I)
            if m:
                reasons.append({"kind": label, "detail": f"wording '{m.group(0).strip()}'"})
                break
    off = set(sc.get("generic_scope_off", []))
    for kind, pat in GENERIC_SCOPE.items():
        if kind in off or any(r["kind"] == kind for r in reasons):
            continue
        m = re.search(pat, text, re.I)
        if m:
            reasons.append({"kind": kind, "detail": f"restricted to '{m.group(0).strip()}'"})
    specs = SPEC_RE.findall(claim_text) if sc.get("numeric_values_specific", False) else []
    if specs and not (source_tier_letter == "A" and source_domain.endswith(".gov") and not source_scope):
        reasons.append({"kind": "value-specific", "detail": "contains a specific value (" + ", ".join(dict.fromkeys(x.strip() for x in specs)) + ")"})
    if source_scope:
        reasons.append({"kind": label, "detail": "source is " + "; ".join(source_scope)})
    return reasons, bool(model_flag and not reasons)


# ---------------------------------------------------------------- extraction

def extract(llm: Any, pack: EvidencePack, project_dir: Path, *, topic: str, sources: list[Any], policy: dict[str, Any], tier_letters: dict[str, str],
            verifier_policy: dict[str, Any], annotations: dict[str, Any], progress: Any = print) -> dict[str, int]:
    cfg = policy["extraction"]
    qids = {q["id"]: q for q in policy["questions"]}
    qlist = "\n".join(f"- {q['id']}: {q['intent']}" for q in policy["questions"])
    stats = {"proposed": 0, "verified": 0, "needs_review": 0, "rejected": 0, "duplicates": 0}
    seen_quotes = {re.sub(r"\W+", " ", c.quote.lower()).strip() for c in pack.claims}
    for src in sources:
        text = source_text(project_dir, src)
        chunks = best_chunks(text, policy["keywords"], cfg["chunks_per_source"], cfg["chunk_chars"])
        progress(f"  extracting {src.id} ({tier_letters.get(src.id, '?')}) {src.domain}: {len(chunks)} chunk(s)")
        before = stats["proposed"]
        attempts = [(chunks, "")]
        if len(text) > cfg["chunk_chars"]:  # one retry with smaller chunks if the first pass proposes nothing
            attempts.append((best_chunks(text, policy["keywords"], cfg["chunks_per_source"] + 1, cfg["chunk_chars"] // 2), ":retry"))
        for chunk_set, suffix in attempts:
            if suffix and stats["proposed"] > before:
                break
            if suffix:
                progress(f"  {src.id}: no proposals; retrying with smaller chunks")
            _extract_chunks(llm, pack, project_dir, src, chunk_set, suffix, topic, qlist, qids, cfg, verifier_policy, annotations, stats, seen_quotes)
        annotations.setdefault("extracted_sources", []).append(src.id)
    return stats


def _scope_field(annotations: dict[str, Any]) -> str:
    return "specific_context" if is_generic(annotations.get("specific_context")) else "vehicle_specific"


def _extract_chunks(llm, pack, project_dir, src, chunks, suffix, topic, qlist, qids, cfg, verifier_policy, annotations, stats, seen_quotes) -> None:
    for idx, chunk in chunks:
        prompt = (f"Video topic: {topic}\n\nResearch questions:\n{qlist}\n\nDocument (source {src.id}, part {idx + 1}):\n\"\"\"\n{chunk}\n\"\"\"\n\n"
                  'Return JSON: {"claims": [{"claim": "one factual sentence in plain English", "quote": "exact words copied from the document", '
                  '"question_id": "one of the ids above", "' + _scope_field(annotations) + '": false}]}. '
                  f"Return at most {cfg['max_claims_per_chunk']} claims that help answer the research questions. Return an empty list if none.")
        try:
            data = llm.generate_json(extract_system(annotations), prompt, purpose=f"p5_extract:{src.id}:{idx}{suffix}", max_tokens=1800)
        except Exception as exc:  # noqa: BLE001 - one failed chunk must not end the run
            annotations.setdefault("errors", []).append(f"extract {src.id}:{idx}: {exc}"[:300])
            continue
        for item in (data.get("claims") or [])[: cfg["max_claims_per_chunk"]] if isinstance(data, dict) else []:
            if not isinstance(item, dict) or not item.get("claim") or not item.get("quote"):
                continue
            stats["proposed"] += 1
            qnorm = re.sub(r"\W+", " ", str(item["quote"]).lower()).strip()
            if qnorm in seen_quotes:
                stats["duplicates"] += 1
                continue
            claim = add_claim(pack, project_dir, text=str(item["claim"]), source_id=src.id, quote=str(item["quote"]), method="llm_extracted_p5", policy=verifier_policy, topic=topic)
            qid = item.get("question_id") if item.get("question_id") in qids else None
            if claim.status == "unsupported":
                pack.claims.remove(claim)  # the existing rule: a quote not found in the fetched text is discarded
                annotations.setdefault("rejected_proposals", []).append({"source_id": src.id, "claim": claim.text, "quote": claim.quote, "question_id": qid, "reason": "; ".join(claim.notes)})
                stats["rejected"] += 1
                continue
            seen_quotes.add(qnorm)
            annotations.setdefault("claims", {})[claim.id] = {"question_id": qid, "section": qids[qid]["section"] if qid else None,
                                                              "model_vehicle_specific": bool(item.get("vehicle_specific") or item.get("specific_context")),
                                                              "method": "llm_extracted_p5"}
            stats["verified" if claim.status == "verified" else "needs_review"] += 1


GENERIC_CODE_LINE = re.compile(r"^\s*(P0[0-9A-F]{3})\s+[A-Za-z][A-Za-z0-9 /(),-]{8,}$", re.I)


def generic_code_definition(claim_text: str, quote: str) -> bool:
    """True only for a code-list line such as 'P0420 Catalyst system efficiency below threshold (Bank 1)' whose code the claim
    repeats. P0xxx codes are SAE-standardized (generic); P1xxx and other manufacturer-specific codes never qualify."""
    m = GENERIC_CODE_LINE.match(re.sub(r"\s+", " ", quote).strip())  # web text often carries no-break / narrow spaces
    return bool(m) and m.group(1).upper() in claim_text.upper()


def apply_vehicle_specific(pack: EvidencePack, annotations: dict[str, Any], tier_letters: dict[str, str]) -> int:
    if is_generic(annotations.get("specific_context")):
        return apply_specific_context(pack, annotations, tier_letters)
    n = 0
    scopes = {sid: m.get("vehicle_scope", []) for sid, m in annotations.get("sources_meta", {}).items()}
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id)
        if ann is None:
            continue
        src = pack.source(c.source_id)
        reasons = vehicle_specific_reasons(c.text, tier_letters.get(c.source_id, ""), src.domain if src else "", ann.get("model_vehicle_specific", False), scopes.get(c.source_id),
                                           annotations.get("specific_context"))
        ann.pop("vehicle_specific_override", None)
        if reasons == ["extraction model tagged it as vehicle-specific"] and generic_code_definition(c.text, c.quote):
            reasons = []
            ann["vehicle_specific_override"] = ("model's vehicle-specific tag overridden: the quote is a generic SAE P0-code definition line from a general "
                                                "(non-manufacturer) source; P0 codes are standardized across manufacturers")
        ann["vehicle_specific_reasons"] = reasons
        ann["vehicle_specific"] = bool(reasons)
        if reasons:
            n += 1
            note = "vehicle_specific: " + "; ".join(reasons) + " - do not generalize"
            if note not in c.notes:
                c.notes.append(note)
            if c.status == "verified":
                c.status = "needs_review"
    return n


def apply_specific_context(pack: EvidencePack, annotations: dict[str, Any], tier_letters: dict[str, str]) -> int:
    """Generic profiles: hold a claim only when its claim/quote/source is actually restricted to one context."""
    sc = annotations["specific_context"]
    n = 0
    scopes = {sid: m.get("vehicle_scope", []) for sid, m in annotations.get("sources_meta", {}).items()}
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id)
        if ann is None:
            continue
        src = pack.source(c.source_id)
        reasons, ignored = specific_context_reasons(c.text, c.quote, tier_letters.get(c.source_id, ""), src.domain if src else "",
                                                    ann.get("model_vehicle_specific", False), scopes.get(c.source_id), sc)
        for k in ("vehicle_specific", "vehicle_specific_reasons", "vehicle_specific_override"):
            ann.pop(k, None)
        ann["specific_context"] = bool(reasons)
        ann["specific_context_reasons"] = [f"{r['kind']}: {r['detail']}" for r in reasons]
        ann["specific_context_kinds"] = sorted({r["kind"] for r in reasons})
        ann["model_scope_tag_ignored"] = ("extraction model tagged it as context-specific, but the claim, quote and source show no product/version/"
                                          "model/platform/place/year/population/study restriction; treated as general") if ignored else None
        if reasons:
            n += 1
            note = "specific_context: " + "; ".join(ann["specific_context_reasons"]) + " - do not generalize"
            if note not in c.notes:
                c.notes.append(note)
            if c.status == "verified":
                c.status = "needs_review"
    return n


def held_key(cats: dict[str, Any]) -> str:
    """The held-for-context category: 'specific_context' for generic profiles, 'vehicle_specific' for automotive/legacy."""
    return "specific_context" if "specific_context" in cats else "vehicle_specific"


def is_context_specific(rec: dict[str, Any]) -> bool:
    return bool(rec.get("vehicle_specific") or rec.get("specific_context"))


CONFLICT_CORRECTIVE = ("not_conclude", "misconceptions")
CONFLICT_EXPLAINS = ("what_is_it", "why_it_happens")


def semantic_conflicts(llm: Any, pack: EvidencePack, annotations: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    """Ask the local model to flag direct contradictions between claims from DIFFERENT sources, per question."""
    found = []
    by_q: dict[str, list[Any]] = defaultdict(list)
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id)
        if ann and ann.get("question_id") and c.status in ("verified", "needs_review", "disputed"):
            for q in dict.fromkeys([ann["question_id"]] + list(ann.get("question_ids") or [])):  # Phase 9.1.1: every tagged question
                if all(x.id != c.id for x in by_q[q]):
                    by_q[q].append(c)
    # Phase 9.1.1: claims that CORRECT a belief (not_conclude / misconceptions) are also checked against the explanatory claims they may
    # contradict (e.g. "pulsation usually means a warped rotor" vs "runout by itself is not a direct or sole generator of pulsation").
    explain: dict[str, Any] = {}  # Claim objects are unhashable: de-duplicate by claim id
    for q in CONFLICT_EXPLAINS:
        for c in by_q.get(q, []):
            explain.setdefault(c.id, c)
    for q in CONFLICT_CORRECTIVE:
        if by_q.get(q):
            corr = by_q[q]
            corr_ids = {c.id for c in corr}
            by_q[f"{q}~vs~explanations"] = (corr + [c for cid, c in explain.items() if cid not in corr_ids])[:20]
    for qid, claims in by_q.items():
        if len({c.source_id for c in claims}) < 2:
            continue
        limit = 20 if "~vs~" in qid else 14
        listing = "\n".join(f"{c.id} [{c.source_id}]: {c.text}" for c in claims[:limit])
        prompt = (f"Claims about: {qid}\n{listing}\n\n"
                  'Return {"conflicts": [{"a": "C1", "b": "C2", "explanation": "why both cannot be true"}]} using only pairs from different sources. '
                  'Return {"conflicts": []} if there are none.')
        try:
            data = llm.generate_json(CONFLICT_SYSTEM, prompt, purpose=f"p5_conflicts:{qid}", max_tokens=800)
        except Exception as exc:  # noqa: BLE001
            annotations.setdefault("errors", []).append(f"conflicts {qid}: {exc}"[:300])
            continue
        ids = {c.id: c for c in claims}
        for item in (data.get("conflicts") or []) if isinstance(data, dict) else []:
            a, b = ids.get(str(item.get("a"))), ids.get(str(item.get("b")))
            if not a or not b or a.source_id == b.source_id or not str(item.get("explanation", "")).strip():
                continue
            found.append({"a": a.id, "b": b.id, "question_id": qid, "explanation": str(item["explanation"])[:400], "method": "local model check"})
    return found


def apply_conflicts(pack: EvidencePack, conflicts: list[dict[str, Any]]) -> None:
    """Re-applied every run, because phase3 recheck_conflicts only re-derives numeric conflicts."""
    for k in conflicts:
        for cid, other in ((k["a"], k["b"]), (k["b"], k["a"])):
            c = pack.claim(cid)
            if c is None or c.status == "unsupported":
                continue
            c.status = "disputed"
            note = f"conflict with {other}: {k['explanation']} ({k['method']}; human review required)"
            if note not in c.notes:
                c.notes.append(note)


# ---------------------------------------------------------------- views and reports

def claim_record(c: Any, pack: EvidencePack, ann: dict[str, Any], sources_meta: dict[str, dict[str, Any]]) -> dict[str, Any]:
    src = pack.source(c.source_id)
    meta = sources_meta.get(c.source_id, {})
    return {
        "claim_id": c.id, "claim": c.text, "quote": c.quote, "source_id": c.source_id, "source_url": src.url if src else None,
        "source_title": src.title if src else None, "source_tier": meta.get("tier"), "verifier_tier": src.tier if src else None,
        "retrieved_at": src.fetched_at if src else None, "verification_status": c.status, "quote_verified": c.quote_verified,
        "question_id": ann.get("question_id"), "question_ids": ann.get("question_ids") or ([ann["question_id"]] if ann.get("question_id") else []),
        "intended_section": ann.get("section"), "vehicle_specific": ann.get("vehicle_specific", False), "source_domain": src.domain if src else None,
        "quote_support": (ann.get("quote_support") or {}).get("overlap"), "superseded_by": ann.get("superseded_by"),
        "vehicle_specific_override": ann.get("vehicle_specific_override"),
        "vehicle_specific_reasons": ann.get("vehicle_specific_reasons", []), "notes": c.notes, "method": c.method,
    } | ({"specific_context": ann.get("specific_context", False), "specific_context_reasons": ann.get("specific_context_reasons", []),
          "model_scope_tag_ignored": ann.get("model_scope_tag_ignored")} if "specific_context" in ann else {})


def categorize(pack: EvidencePack, annotations: dict[str, Any], sources_meta: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    key = "specific_context" if is_generic(annotations.get("specific_context")) else "vehicle_specific"
    cats: dict[str, list[dict[str, Any]]] = {"verified": [], "unverified": [], "conflicting": [], key: [], "needs_human_review": []}
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id, {})
        rec = claim_record(c, pack, ann, sources_meta)
        if ann.get("superseded_by"):
            rec["notes"] = rec["notes"] + [f"superseded by {ann['superseded_by']} (same quote, wording the quote actually supports)"]
            cats["unverified"].append(rec)
        elif ann.get("duplicate_of"):  # Phase 9.1.6: exact duplicate retired from active evidence (kept for audit; its id is never reused)
            cats["unverified"].append(rec)
        elif c.status == "disputed":
            cats["conflicting"].append(rec)
        elif c.status == "unsupported":
            cats["unverified"].append(rec)
        elif ann.get("vehicle_specific") or ann.get("specific_context"):
            cats[key].append(rec)
        elif c.status == "needs_review":
            cats["needs_human_review"].append(rec)
        else:
            cats["verified"].append(rec)
    for r in annotations.get("rejected_proposals", []):
        src = pack.source(r["source_id"])
        cats["unverified"].append({"claim_id": None, "claim": r["claim"], "quote": r["quote"], "source_id": r["source_id"], "source_url": src.url if src else None,
                                   "source_title": src.title if src else None, "source_tier": sources_meta.get(r["source_id"], {}).get("tier"),
                                   "retrieved_at": src.fetched_at if src else None, "verification_status": "rejected_quote_not_found",
                                   "question_id": r.get("question_id"), "intended_section": None, "notes": [r["reason"]]})
    return cats


def gap_analysis(policy: dict[str, Any], cats: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    out = []
    for q in policy["questions"]:
        ver = [c for c in cats["verified"] if c["question_id"] == q["id"]]
        other = {k: [c for c in cats[k] if c["question_id"] == q["id"]] for k in (held_key(cats), "needs_human_review", "conflicting")}
        srcs = {c["source_id"] for c in ver}
        strong = {c["source_id"] for c in ver if c["source_tier"] in ("A", "B")}
        if (len(ver) >= 2 and strong) or len(srcs) >= 2:
            status = "answered"
        elif ver or any(other.values()):
            status = "weak"
        else:
            status = "gap"
        out.append({"question_id": q["id"], "intent": q["intent"], "required": q.get("required", False), "status": status, "verified_claims": len(ver),
                    "verified_sources": sorted(srcs), "tier_ab_sources": sorted(strong), **{f"{k}_claims": len(v) for k, v in other.items()}})
    return out


def sufficiency(policy: dict[str, Any], gaps: list[dict[str, Any]], cats: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    cfg = policy["sufficiency"]
    reasons = []
    req_missing = [g["question_id"] for g in gaps if g["required"] and g["status"] != "answered"]
    if req_missing:
        reasons.append("required questions not adequately answered: " + ", ".join(req_missing))
    n_ver = len(cats["verified"])
    n_src = len({c["source_id"] for c in cats["verified"]})
    if n_ver < cfg["min_verified_claims"]:
        reasons.append(f"{n_ver} verified claims (need {cfg['min_verified_claims']})")
    if n_src < cfg["min_verified_sources"]:
        reasons.append(f"verified claims come from {n_src} source(s) (need {cfg['min_verified_sources']})")
    if cats["conflicting"]:
        reasons.append(f"{len(cats['conflicting'])} conflicting claim(s) need human resolution")
    return {"sufficient": not reasons, "reasons": reasons, "verified_claims": n_ver, "verified_sources": n_src,
            "needs_human_review": len(cats["needs_human_review"]) + len(cats[held_key(cats)])}


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
