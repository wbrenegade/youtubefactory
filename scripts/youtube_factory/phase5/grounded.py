"""Phase 5.1: grounded paid extraction from ALREADY-FETCHED text, held-claim review, and PDF alternates.

Grounded extraction: the model sees only a contiguous excerpt of text we fetched ourselves. Every proposal
then passes, in order: (1) the phase3 exact-quote verifier (add_claim), (2) the claim/quote support check
(pack.quote_support). Proposals failing either are discarded into rejected_proposals; nothing the model
says is evidence by itself. Responses are cached (same cache as web search) so reruns cost $0.
"""

from __future__ import annotations

import math
import re
import urllib.parse
from typing import Any, Callable

from ..phase3.evidence import add_claim, pdf_to_text, source_text, verify_quote
from ..phase3.llm import BudgetExceeded, extract_json
from ..phase3.net import FetchError, html_to_text
from . import pack as P

GROUNDED_INSTRUCTIONS = (
    "You extract evidence for a fact-checked automotive diagnostic video from ONE source excerpt. Use ONLY the excerpt. "
    "For each claim, copy ONE continuous quote exactly as it appears in the excerpt: character for character, at least 8 words, "
    "no ellipses, no added, removed or changed words, no joining of separate passages. Then write a claim that is FULLY supported by "
    "that quote alone, reusing the quote's key words: no added facts, no stronger wording, no generalizing beyond what the quote says. "
    "If the quote concerns specific manufacturers, models, engines, bulletins, numeric values, thresholds, drive cycles, enable criteria, "
    "waveforms or test sequences, set scope to \"vehicle_specific\"; otherwise \"general\". Skip marketing and anything irrelevant to the "
    "research questions. Return ONLY JSON: {\"claims\": [{\"claim\": \"...\", \"quote\": \"...\", \"question_ids\": [\"...\"], "
    "\"scope\": \"general|vehicle_specific\"}]}. At most 8 claims; an empty list is fine."
)


def windows(text: str, keywords: list[str], size: int, full_cover: int, top: int) -> list[tuple[int, str]]:
    """Contiguous excerpts. Sources up to `full_cover` windows long are covered completely; longer ones get the `top` densest windows."""
    n = max(1, math.ceil(len(text) / size))
    if n <= full_cover:
        return [(i, text[i * size:(i + 1) * size]) for i in range(n)]
    step = size // 2
    cands = [(i, text[i:i + size]) for i in range(0, max(1, len(text) - size // 2), step)]
    scored = sorted(cands, key=lambda c: -sum(c[1].lower().count(k.lower()) for k in keywords))
    picked: list[tuple[int, str]] = []
    for start, chunk in scored:
        if all(abs(start - s) >= size for s, _ in picked):
            picked.append((start, chunk))
        if len(picked) >= top:
            break
    return [(start // step, chunk) for start, chunk in sorted(picked)]


def grounded_instructions(policy: dict[str, Any]) -> str:
    """Original text for legacy (automotive) projects; a domain-neutral version for profile-based idea projects."""
    if not policy.get("profile"):
        return GROUNDED_INSTRUCTIONS
    label = (policy.get("specific_context") or {}).get("label", "context-specific")
    return (
        "You extract evidence for a fact-checked educational video from ONE source excerpt. Use ONLY the excerpt. "
        "For each claim, copy ONE continuous quote exactly as it appears in the excerpt: character for character, at least 8 words, "
        "no ellipses, no added, removed or changed words, no joining of separate passages. Then write a claim that is FULLY supported by "
        "that quote alone, reusing the quote's key words: no added facts, no stronger wording, no generalizing beyond what the quote says. "
        f"Set scope to \"specific_context\" ({label}) only when the quote itself restricts the statement to a particular product, version, model, "
        "platform, place, jurisdiction, time period, population or study; naming a device, a frequency band, a product category or a technology "
        "does NOT make a statement specific. Otherwise \"general\". Skip marketing and anything irrelevant to the research questions. "
        "Return ONLY JSON: {\"claims\": [{\"claim\": \"...\", \"quote\": \"...\", \"question_ids\": [\"...\"], "
        "\"scope\": \"general|specific_context\"}]}. At most 8 claims; an empty list is fine."
    )


def extraction_payload(model: str, src: Any, excerpt: str, k: int, qlist: str, max_out: int, instructions: str = GROUNDED_INSTRUCTIONS) -> dict[str, Any]:
    return {"model": model, "instructions": instructions,
            "input": f"Research questions (use these ids):\n{qlist}\n\nSource {src.id} ({src.title or src.domain}), excerpt {k + 1}:\n\"\"\"\n{excerpt}\n\"\"\"",
            "max_output_tokens": max_out, "reasoning": {"effort": "low"}}


def eligible_for_paid(pack: Any, annotations: dict[str, Any], sid: str) -> tuple[bool, str]:
    """Paid fallback only where local extraction produced no verified-general claim or produced held claims."""
    mine = [c for c in pack.claims if c.source_id == sid and c.id in annotations.get("claims", {})]
    general = [c for c in mine if c.status == "verified"]
    held = [c for c in mine if c.status in ("needs_review", "disputed")]
    if not general:
        return True, "local extractor found no verified-general claims"
    if held:
        return True, f"local extractor produced {len(held)} held claim(s)"
    return False, "local extraction already produced only verified-general claims"


def focus_windows(text: str, terms: list[str], size: int = 3000, max_n: int = 2) -> list[tuple[str, str]]:
    """Small excerpts centered on occurrences of the topic's own identifiers (e.g. 'P0420'), merged when they overlap."""
    hits = sorted(m.start() for t in terms for m in re.finditer(re.escape(t), text, re.I))
    spans: list[list[int]] = []
    for h in hits:
        start = max(0, h - size // 2)
        if spans and start <= spans[-1][1]:
            continue
        spans.append([start, min(len(text), start + size)])
    return [(f"f{s}:{size}", text[s:e]) for s, e in spans[:max_n]]


def paid_extract(client: Any, pack: Any, project_dir: Any, *, src: Any, policy: dict[str, Any], vpolicy: dict[str, Any], annotations: dict[str, Any],
                 topic: str, model: str, progress: Callable[[str], None], focus: list[str] | None = None) -> dict[str, int]:
    cfg = policy.get("grounded_extraction", {})
    size, full_cover, top, max_out = int(cfg.get("window_chars", 9000)), int(cfg.get("full_cover_windows", 4)), int(cfg.get("top_windows", 1)), int(cfg.get("max_output_tokens", 2500))
    if src.tier == 1 and src.domain.endswith(".gov"):
        top = max(top, int(cfg.get("top_windows_tier_a_gov", 3)))
    qids = {q["id"]: q for q in policy["questions"]}
    qlist = "\n".join(f"- {q['id']}: {q['intent']}" for q in policy["questions"])
    text = source_text(project_dir, src)
    done = annotations.setdefault("paid_extracted", {}).setdefault(src.id, [])
    stats = {"calls": 0, "cached": 0, "proposed": 0, "verified_general": 0, "held": 0, "rejected_quote": 0, "rejected_support": 0, "duplicates": 0, "superseded": 0, "refused": 0}
    if focus:  # excerpt numbers 100+ keep focus requests distinct from the regular window requests in the cache
        plan = [(key, 100 + n, excerpt) for n, (key, excerpt) in enumerate(focus_windows(text, focus, int(cfg.get("focus_window_chars", 3000)), int(cfg.get("focus_windows", 2))))]
    else:
        plan = [(f"w{k}:{size}", k, excerpt) for k, excerpt in windows(text, policy.get("relevance_terms") or policy["keywords"], size, full_cover, top)]
    for key, k, excerpt in plan:
        if key in done:
            continue
        payload = extraction_payload(model, src, excerpt, k, qlist, max_out, grounded_instructions(policy))
        try:
            res = client.create(payload, purpose=f"p51:extract:{src.id}:{k}", allowance_per_call=0)
        except BudgetExceeded as exc:
            stats["refused"] += 1
            stats["refused_reason"] = str(exc).replace("Paid web search refused before sending: ", "")
            progress(f"  {src.id} excerpt {k + 1}: REFUSED ({exc})")
            break
        stats["cached" if res["from_cache"] else "calls"] += 1
        try:
            data = extract_json(res.get("text") or "")
        except ValueError:
            data = {}
        items = data.get("claims") if isinstance(data, dict) else []
        for item in (items or [])[:8]:
            if not isinstance(item, dict) or not item.get("claim") or not item.get("quote"):
                continue
            stats["proposed"] += 1
            _accept(pack, project_dir, src, item, qids, vpolicy, annotations, topic, stats)
        done.append(key)
        progress(f"  {src.id} excerpt {k + 1}: {'cache' if res['from_cache'] else 'paid '} ${res['cost_usd']:.4f}; proposals so far {stats['proposed']}")
    return stats


def _norm_quote(q: str) -> str:
    return re.sub(r"\W+", " ", q.lower()).strip()


def _accept(pack, project_dir, src, item, qids, vpolicy, annotations, topic, stats) -> None:
    quote, claim_text = str(item["quote"]), str(item["claim"])
    q_ids = [q for q in (item.get("question_ids") or []) if q in qids]
    qnorm = _norm_quote(quote)
    rejected = annotations.setdefault("rejected_proposals", [])
    same = [c for c in pack.claims if c.source_id == src.id and _norm_quote(c.quote) == qnorm]
    old_ok = [c for c in same if (annotations.get("claims", {}).get(c.id, {}).get("quote_support") or {}).get("ok", True)
              and not annotations.get("claims", {}).get(c.id, {}).get("superseded_by")]
    if old_ok:
        stats["duplicates"] += 1
        return
    claim = add_claim(pack, project_dir, text=claim_text, source_id=src.id, quote=quote, method="paid_grounded_p51", policy=vpolicy, topic=topic)
    if claim.status == "unsupported":
        pack.claims.remove(claim)
        rejected.append({"source_id": src.id, "claim": claim_text, "quote": quote, "question_id": q_ids[0] if q_ids else None, "method": "paid_grounded_p51",
                         "reason": "quote not found verbatim in the fetched text: " + "; ".join(claim.notes)})
        stats["rejected_quote"] += 1
        return
    sup = P.quote_support(claim_text, quote, annotations.get("subject_terms"))
    if not sup["ok"]:
        pack.claims.remove(claim)
        rejected.append({"source_id": src.id, "claim": claim_text, "quote": quote, "question_id": q_ids[0] if q_ids else None, "method": "paid_grounded_p51",
                         "reason": "quote exists but does not support the claim: " + "; ".join(sup["reasons"])})
        stats["rejected_support"] += 1
        return
    ann = annotations.setdefault("claims", {})
    ann[claim.id] = {"question_id": q_ids[0] if q_ids else None, "question_ids": q_ids, "section": qids[q_ids[0]]["section"] if q_ids else None,
                     "model_vehicle_specific": item.get("scope") in ("vehicle_specific", "specific_context"), "method": "paid_grounded_p51"}
    for old in same:  # an earlier claim on this quote failed the support check: the new wording replaces it
        ann.setdefault(old.id, {})["superseded_by"] = claim.id
        stats["superseded"] += 1
    stats["verified_general" if claim.status == "verified" else "held"] += 1


# ---------------------------------------------------------------- Phase 9.1.2: claim salvage (narrow an overstated proposal to its quote)

SALVAGE_METHOD = "salvage_p912"
SALVAGE_CONNECTIVE = re.compile(r"^(?:in reality|however|actually|in fact|indeed|remember|also|but|yet|so|therefore|of course|again|instead)\b\s*,?\s*", re.I)
SALVAGE_ANAPHORA = re.compile(r"^(?:this|that|these|those|it|its|it['’]s|they|their|them|he|she|his|her|such|here|there['’]s)\b", re.I)
SALVAGE_CONTEXT_REF = re.compile(r"\b(?:this|these|those|such)\s+(?!as\b)[a-z]+", re.I)  # "this problem", "those rotors": needs context
SALVAGE_PERSONAL = re.compile(r"\b(?:i|i['’](?:ve|m|d|ll)|we|we['’](?:ve|re|ll)|our|us|my|me|you|your|you['’](?:ve|re|ll))\b", re.I)
SALVAGE_MIN_WORDS = 6
SALVAGE_IMPERATIVE = {"perform", "describe", "install", "connect", "use", "consult", "watch", "reinforce", "check", "inspect", "remove", "measure",
                      "clean", "replace", "refer", "note", "ensure", "verify", "make", "apply", "tighten", "set", "turn", "record", "see", "follow",
                      "do", "don't", "don’t", "always", "never", "be", "get", "take", "keep", "place", "start", "stop", "test", "compare", "ask", "remember"}
SALVAGE_LIST_FRAGMENT = re.compile(r"\s\d+\.$|^\d+[.)]\s")
SALVAGE_ANCHOR = 0.5  # share of the sentence's content terms that the original proposal also used (it was about THIS sentence)


def salvage_sentences(quote: str, original_claim: str | None = None) -> list[tuple[str, str, str]]:
    """[(sentence as it appears in the quote, narrowed claim, '' or why it was refused)]. The claim is the sentence itself,
    minus a leading discourse connective ('However,', 'In reality,'): it can never say more than the quote, and hedges
    ('often', 'in most cases', 'can') are kept because nothing but the connective is removed."""
    out = []
    for sent in re.split(r"(?<=[.!])\s+(?=[A-Z“\"(])", " ".join(quote.split())):
        sent = sent.strip()
        claim = SALVAGE_CONNECTIVE.sub("", sent).strip()
        claim = claim[:1].upper() + claim[1:]
        why = ""
        if not sent.endswith((".", "!")) or sent.startswith("("):
            why = "not a complete sentence"
        elif len(claim.split()) < SALVAGE_MIN_WORDS:
            why = f"fewer than {SALVAGE_MIN_WORDS} words"
        elif SALVAGE_ANAPHORA.match(claim) or SALVAGE_CONTEXT_REF.search(claim):
            why = "refers to context outside the quote ('this', 'those', 'it'...)"
        elif SALVAGE_PERSONAL.search(claim):
            why = "personal or second-person wording (anecdote/instruction), not a factual proposition"
        elif claim.split()[0].lower().strip(",") in SALVAGE_IMPERATIVE:
            why = "an instruction (imperative), not a factual proposition"
        elif SALVAGE_LIST_FRAGMENT.search(sent):
            why = "list fragment (numbering), not a complete statement"
        elif original_claim is not None:
            st, ot = P.content_terms(claim), P.content_terms(original_claim)
            share = len(st & ot) / len(st) if st else 0.0
            if share < SALVAGE_ANCHOR:
                why = f"not the statement the proposal was about (shares {share:.2f} of its terms with the proposal, need {SALVAGE_ANCHOR})"
        out.append((sent, claim, why))
    return out


def salvage(pack: Any, project_dir: Any, annotations: dict[str, Any], qids: dict[str, Any], vpolicy: dict[str, Any], topic: str) -> list[dict[str, Any]]:
    """Proposals rejected (or held) ONLY because the claim said more than its exact quote get a narrower claim taken from the
    quote's own words. The narrowed claim goes through the same verifier (exact quote) and support check again; vehicle/context
    rules apply later in postprocess as for any claim. Deterministic and free; every attempt is logged."""
    log = annotations.setdefault("salvage", [])
    done = {(r["source_id"], _norm_quote(r["salvaged_quote"])) for r in log}
    subject = annotations.get("subject_terms")
    cands = []
    for r in annotations.get("rejected_proposals", []):
        if str(r.get("reason", "")).startswith("quote exists but does not support the claim") and r.get("question_id") in qids:
            cands.append({"source_id": r["source_id"], "claim": r["claim"], "quote": r["quote"], "question_id": r["question_id"], "reason": r["reason"], "old": None})
    for c in pack.claims:
        ann = annotations.get("claims", {}).get(c.id) or {}
        support = ann.get("quote_support") or {}
        if c.quote_verified and support and not support.get("ok", True) and not ann.get("superseded_by") and ann.get("question_id") in qids:
            cands.append({"source_id": c.source_id, "claim": c.text, "quote": c.quote, "question_id": ann["question_id"],
                          "reason": "held: " + "; ".join(support.get("reasons", [])), "old": c.id})
    new = []
    for cand in cands:
        src = pack.source(cand["source_id"])
        if src is None or src.status != "ok" or not verify_quote(cand["quote"], source_text(project_dir, src)):
            continue
        for sent, claim_text, why in salvage_sentences(cand["quote"], cand["claim"]):
            key = (cand["source_id"], _norm_quote(sent))
            if key in done:
                continue
            done.add(key)
            rec = {"source_id": cand["source_id"], "original_claim": cand["claim"], "original_quote": cand["quote"], "original_reason": cand["reason"][:300],
                   "question_id": cand["question_id"], "salvaged_claim": claim_text, "salvaged_quote": sent, "claim_id": None}
            existing = [c for c in pack.claims if c.source_id == cand["source_id"] and _norm_quote(c.quote) == key[1]
                        and c.status != "unsupported" and not annotations.get("claims", {}).get(c.id, {}).get("superseded_by")
                        and (annotations.get("claims", {}).get(c.id, {}).get("quote_support") or {}).get("ok", True)]
            if why or existing:
                log.append({**rec, "result": "refused", "why": why or f"already covered by {existing[0].id}"})
                continue
            claim = add_claim(pack, project_dir, text=claim_text, source_id=cand["source_id"], quote=sent, method=SALVAGE_METHOD, policy=vpolicy, topic=topic)
            sup = P.quote_support(claim_text, sent, subject)
            if claim.status == "unsupported" or not sup["ok"]:
                pack.claims.remove(claim)
                log.append({**rec, "result": "refused", "why": "; ".join(claim.notes if claim.status == "unsupported" else sup["reasons"])[:300]})
                continue
            annotations.setdefault("claims", {})[claim.id] = {"question_id": cand["question_id"], "question_ids": [cand["question_id"]],
                                                              "section": qids[cand["question_id"]]["section"], "model_vehicle_specific": False,
                                                              "method": SALVAGE_METHOD, "salvaged_from": {"claim": cand["claim"], "quote": cand["quote"]}}
            if cand["old"]:
                annotations["claims"].setdefault(cand["old"], {})["superseded_by"] = claim.id
            rec.update(claim_id=claim.id, result="salvaged", why="proposal said more than its quote; claim narrowed to the quote's own words")
            log.append(rec)
            new.append(rec)
    return new


# ---------------------------------------------------------------- held-claim review (Step 3)

def review_held(pack: Any, project_dir: Any, cats: dict[str, list[dict[str, Any]]], subject_terms: list[str] | None = None) -> list[dict[str, Any]]:
    """A: exact quote match, B: semantic support, C: classification. Never promotes by itself: a held claim becomes
    verified-general only if the deterministic rules (verifier + support + vehicle scope) all pass on the current run."""
    hk = P.held_key(cats)
    out = []
    for cat in (hk, "needs_human_review", "conflicting"):
        for c in cats[cat]:
            src = pack.source(c["source_id"])
            exact = bool(src) and verify_quote(c["quote"], source_text(project_dir, src))
            sup = P.quote_support(c["claim"], c["quote"], subject_terms)
            if not exact or not sup["ok"]:
                cls = "unsupported"
            elif cat == "conflicting":
                cls = "conflicting"
            elif P.is_context_specific(c):
                cls = hk
            else:
                cls = "general"
            hold = [n for n in c["notes"] if not n.startswith(("vehicle_specific", "specific_context"))] if cls == "general" else []
            out.append({"claim_id": c["claim_id"], "source_id": c["source_id"], "source_tier": c.get("source_tier"), "category": cat,
                        "A_exact_quote": exact, "B_support_overlap": sup["overlap"], "B_supported": sup["ok"], "C_class": cls,
                        "action": "kept held: " + ("; ".join(hold) if hold else cls), "claim": c["claim"]})
    for c in cats["unverified"]:
        if c.get("superseded_by"):
            out.append({"claim_id": c["claim_id"], "source_id": c["source_id"], "source_tier": c.get("source_tier"), "category": "superseded",
                        "A_exact_quote": True, "B_support_overlap": c.get("quote_support"), "B_supported": False, "C_class": "unsupported",
                        "action": f"replaced by {c['superseded_by']} (claim rewritten to what the quote supports)", "claim": c["claim"]})
    return out


# ---------------------------------------------------------------- PDF alternates (Step 5)

def pdf_alternates(pack: Any, fetch: Callable[..., tuple[int, dict[str, str], bytes]]) -> list[dict[str, Any]]:
    """For failed/near-empty PDF sources: try the same path on sibling hosts we already fetched successfully
    (same registrable domain), and the URL without its query string. No OCR."""
    ok_hosts = {urllib.parse.urlparse(s.url).netloc for s in pack.sources if s.status == "ok"}
    known = {s.url for s in pack.sources}
    report = []
    for s in pack.sources:
        if s.status == "ok" or not (s.url.lower().split("?")[0].endswith(".pdf") or "too short" in (s.error or "")):
            continue
        p = urllib.parse.urlparse(s.url)
        base = ".".join(p.netloc.split(".")[-2:])
        cands = [urllib.parse.urlunparse(p._replace(netloc=h)) for h in sorted(ok_hosts) if h != p.netloc and h.endswith(base)]
        if p.query:
            cands.append(urllib.parse.urlunparse(p._replace(query="")))
        tried, found = [], None
        for alt in cands:
            if alt in known:
                continue
            try:
                _, headers, body = fetch(alt, timeout=60, retries=1)
                if body[:5] == b"%PDF-" or "pdf" in headers.get("content-type", ""):
                    title, text = pdf_to_text(body)
                else:
                    title, text = html_to_text(body.decode("utf-8", "replace"))
                tried.append({"url": alt, "chars": len(text)})
                if len(text) >= 400:
                    found = alt
                    break
            except (FetchError, UnicodeError) as exc:
                tried.append({"url": alt, "error": str(exc)[:120]})
        report.append({"source_id": s.id, "url": s.url, "error": s.error, "alternate_found": found, "tried": tried,
                       "status": "alternate text copy found" if found else "no usable text representation found (likely login page, scan or blocked); recorded as a research gap"})
    return report
