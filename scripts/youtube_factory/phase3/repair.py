"""Phase 3.2: targeted blocker repair with one paid call.

Sends ONLY the current narration (sentence ids + tags), the open blockers, the relevant verified claims with
exact quotes, and explicit repair rules. Returns replacement sentence lists for whole sections and
single-sentence edits, which are validated deterministically before anything is written.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from .checks import META
from .evidence import EvidencePack, _numbers
from .multipass import PROCEDURES, SPOKEN_ID_RE

SYSTEM = (
    "You are the technical editor for 'Before You Replace It', an automotive troubleshooting channel. You make minimal, precise "
    "repairs to an existing script. Every technical sentence must be directly supported by the verified claims provided (exact quotes "
    "are given). Never invent numbers, procedures, waiting times, safety reasons, thresholds or diagnoses. Viewers must never hear "
    "about the evidence system: no sentences about 'evidence', 'sources', 'supplied', 'verified' or missing data. Output JSON only."
)


def sentence_ids(script: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for sec in script["sections"]:
        for ci, sc in enumerate(sec["scenes"], start=1):
            for si, st in enumerate(sc["sentences"], start=1):
                out[f"{sec['id']}.{ci}.{si}"] = st
    return out


def tagged_listing(script: dict[str, Any]) -> str:
    lines = []
    for sec in script["sections"]:
        lines.append(f"## {sec['id']} ({sec['kind']}) {sec['title']}")
        for ci, sc in enumerate(sec["scenes"], start=1):
            for si, st in enumerate(sc["sentences"], start=1):
                lines.append(f"[{sec['id']}.{ci}.{si}] ({st['type']}; claims={','.join(st['claim_ids']) or '-'}; procedure={st['procedure']}) {st['text']}")
    return "\n".join(lines)


def claims_block(pack: EvidencePack, ids: list[str]) -> str:
    out = []
    for cid in ids:
        c = pack.claim(cid)
        if c and c.status == "verified":
            out.append(f'{c.id} [{c.source_id}] {c.text}\n    quote: "{c.quote}"')
    return "\n".join(out)


def validate_repair(data: Any, script: dict[str, Any], pack: EvidencePack, rewrite_sections: list[str], edit_ids: list[str], order_rules: list[dict[str, str]], word_range: tuple[int, int], procedure_sections: tuple[str, ...] = (),
                    procedures: tuple[str, ...] = PROCEDURES) -> list[str]:
    if not isinstance(data, dict):
        return ['response must be {"sections": {...}, "sentence_edits": [...], "notes": "..."}']
    verified = {c.id for c in pack.verified_claims()}
    errors: list[str] = []
    secs = data.get("sections") or {}
    for sid in rewrite_sections:
        if not isinstance(secs.get(sid), list) or not secs[sid]:
            errors.append(f"sections.{sid} must be a non-empty list of sentence objects")
    extra = set(secs) - set(rewrite_sections)
    if extra:
        errors.append(f"only rewrite sections {rewrite_sections}; unexpected {sorted(extra)}")
    edits = data.get("sentence_edits") or []
    got = {e.get("id") for e in edits if isinstance(e, dict)}
    if got != set(edit_ids):
        errors.append(f"sentence_edits must cover exactly {edit_ids}, got {sorted(x for x in got if x)}")
    new_sentences: list[tuple[str, dict[str, Any]]] = [(sid, st) for sid in rewrite_sections for st in (secs.get(sid) or [])]
    for e in edits:
        if not isinstance(e, dict):
            continue
        if e.get("action") not in ("delete", "replace"):
            errors.append(f"edit {e.get('id')}: action must be delete|replace")
        if e.get("action") == "replace":
            if not isinstance(e.get("replacement"), dict):
                errors.append(f"edit {e.get('id')}: replace needs a replacement sentence object")
            else:
                new_sentences.append((str(e.get("id")), e["replacement"]))
    for where, st in new_sentences:
        if not isinstance(st, dict) or not str(st.get("text", "")).strip():
            errors.append(f"{where}: sentence needs text")
            continue
        text = st["text"]
        if st.get("type") not in ("technical", "nontechnical"):
            errors.append(f"{where}: type must be technical|nontechnical")
        ids = st.get("claim_ids", [])
        if st.get("type") == "technical" and not ids:
            errors.append(f"{where}: technical sentence needs claim ids: {text[:60]!r}")
        if st.get("type") == "nontechnical" and ids:
            errors.append(f"{where}: nontechnical sentence must not cite claims")
        if any(c not in verified for c in ids):
            errors.append(f"{where}: cites non-verified ids {[c for c in ids if c not in verified]}")
        if st.get("procedure", "none") not in procedures:
            errors.append(f"{where}: procedure must be one of {list(procedures)}")
        if SPOKEN_ID_RE.search(text) or META.search(text) or re.search(r"\b(evidence|verified|supplied)\b", text, re.I):
            errors.append(f"{where}: viewer-facing text mentions the evidence system or ids: {text[:70]!r}")
        if re.search(r"\b(between )?50 (through|to|and) 100\b", text) or re.search(r"\b50\b.*\b100\b.*\b(unclear|classif|interpret|gray|grey|borderline)", text, re.I):
            errors.append(f"{where}: must not interpret draws between 50 and 100 mA: {text[:70]!r}")
        ev_numbers = set()
        for c in ids:
            cl = pack.claim(c)
            if cl:
                ev_numbers |= _numbers(cl.text) | _numbers(cl.quote)
        bad = _numbers(text) - ev_numbers
        if bad:
            errors.append(f"{where}: numbers {sorted(bad)} are not in this sentence's cited claims")
    for sid in rewrite_sections:  # sourced procedure order within each rewritten section
        sents = secs.get(sid) or []
        for rule in order_rules:
            first_before = next((i for i, st in enumerate(sents) if rule["before"] in st.get("claim_ids", [])), None)
            first_after = next((i for i, st in enumerate(sents) if rule["after"] in st.get("claim_ids", [])), None)
            missing_step = first_before is None and sid in procedure_sections  # the main procedure must contain every earlier step
            if first_after is not None and (missing_step or (first_before is not None and first_before > first_after)):
                errors.append(f"{sid}: {rule['after']} ({rule['label_after']}) appears before {rule['before']} ({rule['label_before']}); required order: {rule['source']}")
    if not errors:
        trial = apply_repair(script, data)
        words = sum(len(st["text"].split()) for sec in trial["sections"] for sc in sec["scenes"] for st in sc["sentences"])
        if not word_range[0] <= words <= word_range[1]:
            errors.append(f"repaired script would be {words} words; keep it within {word_range[0]}-{word_range[1]}")
    return errors


def apply_repair(script: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Apply section rewrites and sentence edits. Scenes of rewritten sections are re-split later."""
    out = copy.deepcopy(script)
    ids = sentence_ids(out)
    for e in data.get("sentence_edits", []):
        st = ids.get(e["id"])
        if st is None:
            continue
        if e["action"] == "delete":
            st["_delete"] = True
        else:
            st.clear()
            st.update({k: e["replacement"][k] for k in ("text", "type", "claim_ids", "procedure") if k in e["replacement"]})
            st.setdefault("procedure", "none")
    for sec in out["sections"]:
        for sc in sec["scenes"]:
            sc["sentences"] = [st for st in sc["sentences"] if not st.get("_delete")]
        sec["scenes"] = [sc for sc in sec["scenes"] if sc["sentences"]]
        if sec["id"] in (data.get("sections") or {}):
            sents = [{"text": s["text"].strip(), "type": s["type"], "claim_ids": list(s.get("claim_ids", [])), "procedure": s.get("procedure", "none")} for s in data["sections"][sec["id"]]]
            sec["scenes"] = [{"narration": " ".join(s["text"] for s in sents), "claim_ids": sorted({c for s in sents for c in s["claim_ids"]}), "sentences": sents, "_resplit": True}]
    for sec in out["sections"]:
        for sc in sec["scenes"]:
            sc["narration"] = " ".join(s["text"] for s in sc["sentences"])
            sc["claim_ids"] = sorted({c for s in sc["sentences"] for c in s["claim_ids"]}, key=lambda c: int(c[1:]))
    return out


def build_prompt(script: dict[str, Any], pack: EvidencePack, blockers: list[str], rewrite_sections: list[str], edit_ids: list[str], claim_ids: list[str], rules: list[str], word_range: tuple[int, int],
                 procedures: tuple[str, ...] = PROCEDURES) -> str:
    labels = "|".join(procedures)
    return f"""CURRENT SCRIPT (sentence id, type, cited claims, procedure tag, text):
{tagged_listing(script)}

OPEN BLOCKERS TO REPAIR:
{chr(10).join('- ' + b for b in blockers)}

RELEVANT VERIFIED CLAIMS (exact quotes):
{claims_block(pack, claim_ids)}

REPAIR RULES:
{chr(10).join(f'{i}. {r}' for i, r in enumerate(rules, start=1))}

TASK: rewrite ONLY sections {rewrite_sections} (full replacement sentence lists) and handle ONLY sentences {edit_ids} (delete or replace).
Leave every other sentence unchanged. Keep the total narration within {word_range[0]}-{word_range[1]} words.
Return JSON:
{{"sections": {{{', '.join(f'"{s}": [{{"text": "...", "type": "technical|nontechnical", "claim_ids": ["C.."], "procedure": "{labels}"}}]' for s in rewrite_sections)}}},
 "sentence_edits": [{{"id": "s4.2.2", "action": "delete|replace", "replacement": {{"text": "...", "type": "...", "claim_ids": [], "procedure": "none"}}}}],
 "notes": "one line per change"}}"""
