"""Phase 8.2.2 scope-aware numeric conflict detection (non-automotive profiles) + human conflict resolutions (all projects).

Automotive / legacy projects keep phase3.evidence.flag_conflicts exactly (same unit + >= 3 shared words + different values).
For generic profiles, differing numbers are NOT a conflict by themselves. A pair is compared only when both claims state
values of the same dimension (units normalized: ms/s, Hz..GHz, kbps..Gbps, %/percent, degC/degF, ...). Then:

  compatible     different scope: aggregate vs one provider/product/entity, different named entities, different period
                 (peak vs off-peak, different years), different conditions, a bound ("or better", "at least") vs a value,
                 or different metrics (little shared wording besides the numbers)
  conflict       same entity, same metric, same period and conditions, values that do not overlap
  needs_review   anything in between (scope could not be determined confidently)

Human resolutions live in projects/<slug>/conflict_resolutions.json and are applied after detection on every run, so a
reviewed false positive stays resolved; the detector's original verdict is kept in the audit trail.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

QTY_RE = re.compile(
    r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(%|percent|ms|milliseconds?|seconds?|secs?|s\b|minutes?|hours?|ghz|mhz|khz|hz|gbps|mbps|kbps|"
    r"°\s?c|°\s?f|degrees?\s?(?:celsius|fahrenheit|c|f)\b|volts?|v\b|watts?|w\b|dbm|db\b|psi|kpa|nm|mm|cm|km|kg|mg|years?)", re.I)
DIM = {  # unit -> (dimension, factor to the base unit)
    "%": ("ratio", 1.0), "percent": ("ratio", 1.0),
    "ms": ("time", 0.001), "millisecond": ("time", 0.001), "milliseconds": ("time", 0.001), "s": ("time", 1.0), "sec": ("time", 1.0), "secs": ("time", 1.0),
    "second": ("time", 1.0), "seconds": ("time", 1.0), "minute": ("time", 60.0), "minutes": ("time", 60.0), "hour": ("time", 3600.0), "hours": ("time", 3600.0),
    "hz": ("frequency", 1.0), "khz": ("frequency", 1e3), "mhz": ("frequency", 1e6), "ghz": ("frequency", 1e9),
    "kbps": ("bitrate", 1e3), "mbps": ("bitrate", 1e6), "gbps": ("bitrate", 1e9),
    "volt": ("voltage", 1.0), "volts": ("voltage", 1.0), "v": ("voltage", 1.0), "watt": ("power", 1.0), "watts": ("power", 1.0), "w": ("power", 1.0),
    "dbm": ("dbm", 1.0), "db": ("db", 1.0), "psi": ("pressure_psi", 1.0), "kpa": ("pressure_kpa", 1.0),
    "nm": ("length", 1e-9), "mm": ("length", 1e-3), "cm": ("length", 1e-2), "km": ("length", 1e3), "kg": ("mass", 1.0), "mg": ("mass", 1e-6),
    "year": ("years", 1.0), "years": ("years", 1.0),
}
BOUND_RE = re.compile(r"\b(?:at least|at most|below|above|under|over|less than|more than|greater than|up to|no more than|no less than|"
                      r"a minimum of|a maximum of)\s+(?:about\s+|roughly\s+)?\d"
                      r"|\d[\d.,]*\s*(?:%|[a-z°]+)?\s+or (?:more|less|better|higher|lower|worse|above|below)\b", re.I)  # bounds are tied to a number
COORD_START_RE = re.compile(r"^([A-Z][\w&'-]+)(?:,\s*|\s+(?:and|or)\s+)([A-Z][\w&'-]+)\b")


def uncertain_start(text: str, found: set[str]) -> bool:
    """A capitalized, non-generic first word that was not recognized as a subject: it may be a name (scope unknown)."""
    m = re.match(r"\s*([A-Z][\w&'-]+)", text)
    return bool(m) and not _generic_word(m.group(1)) and m.group(1).lower() not in {w.split()[0] for w in found}


UNKNOWN_QTY_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s+([a-z]{3,})\b", re.I)
SUBJECT_START_RE = re.compile(r"^([A-Z][\w&'-]+(?:\s+[A-Z][\w&'-]+)?)(?:'s|’s)?\s+(?:customers|users|subscribers|routers?|devices?|networks?|service|plans?|"
                              r"satellites?|modems?|phones?|laptops?|reported|measured|averaged|delivered|provided|offers?|states?)\b")
AGGREGATE_RE = re.compile(r"\b(majority|most|average|averaged|median|overall|national(?:ly)?|nationwide|all (?:tested|providers|isps|users|devices)|"
                          r"across (?:all|the)|typical(?:ly)?|in general|generally|aggregate|on average)\b", re.I)
PERIOD_RE = re.compile(r"\b(off[- ]?peak|peak(?: hours| periods?)?|night(?:time)?|daytime|evening|morning|weekends?|weekdays?|(?:19|20)\d{2}|"
                       r"(?:first|second|third|fourth) quarter|q[1-4])\b", re.I)
STOP = {"the", "a", "an", "of", "to", "and", "or", "in", "on", "at", "for", "with", "that", "this", "is", "are", "was", "were", "be", "by", "from",
        "as", "than", "during", "can", "may", "it", "its", "their", "they", "these", "those", "same", "under", "stated", "test", "period", "hours",
        "percent", "ratio"}
GENERIC_CAPS = {"I", "Wi-Fi", "WiFi", "Internet", "ISP", "ISPs", "FCC", "The", "A", "An", "In", "On", "During", "Most", "Average", "Overall", "Provider",
                "Providers", "Customers", "Users", "Devices", "Report", "Study", "Survey", "Some", "Many", "All", "These", "Those", "Each", "Every",
                "Several", "Older", "Newer", "Modern", "Both", "Bluetooth", "USB", "Ethernet", "Wireless", "Broadband", "Peak", "Off-peak"}
UNIT_WORDS = {u.lower() for u in ("GHz", "MHz", "kHz", "Hz", "Mbps", "Gbps", "kbps", "ms", "dB", "dBm", "V", "W", "TB", "GB", "MB")}


def _generic_word(w: str) -> bool:
    lw = w.lower()
    return w in GENERIC_CAPS or lw in UNIT_WORDS or lw.startswith(("wi-fi", "wifi")) or lw in {g.lower() for g in GENERIC_CAPS}


def quantities(text: str) -> list[dict[str, Any]]:
    out = []
    for num, unit in QTY_RE.findall(text):
        u = re.sub(r"\s+", "", unit.lower()).replace("°", "deg")
        if u.startswith("deg") or u.startswith("degree"):
            scale = "c" if u.endswith(("c", "celsius")) else "f"
            v = float(num.replace(",", "."))
            out.append({"dim": "temperature", "value": v if scale == "c" else (v - 32) * 5 / 9, "raw": f"{num}{unit}"})
            continue
        dim = DIM.get(u)
        if dim:
            out.append({"dim": dim[0], "value": float(num.replace(",", ".")) * dim[1], "raw": f"{num} {unit}"})
        else:
            out.append({"dim": f"unknown:{u}", "value": None, "raw": f"{num} {unit}"})
    return out


def entities(text: str, sc: dict[str, Any] | None = None) -> set[str]:
    """Named subjects: capitalized words not at the start of the sentence (Hughes, Comcast, Provider X), plus profile scope-pattern hits."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9&'-]*", text)
    out = set()
    m0 = SUBJECT_START_RE.match(text.strip())
    if m0 and not any(_generic_word(x) for x in m0.group(1).split()):  # 'Hughes customers ...', 'Comcast reported ...'
        out.add(m0.group(1).lower())
    mc = COORD_START_RE.match(text.strip())
    if mc:  # 'Comcast and Verizon customers ...'
        out |= {x.lower() for x in mc.groups() if not _generic_word(x)}
    for i, w in enumerate(words):
        if i == 0 or _generic_word(w) or not w[0].isupper():
            continue
        out.add(w.lower())
    for kind, pats in ((sc or {}).get("scope_patterns") or {}).items():
        for pat in pats:
            m = re.search(pat, text, re.I)
            if m:
                out.add(m.group(0).lower())
    return out


def _metric_words(text: str) -> set[str]:
    t = QTY_RE.sub(" ", text)
    t = PERIOD_RE.sub(" ", t)
    t = AGGREGATE_RE.sub(" ", t)
    return {w.rstrip("s") for w in re.findall(r"[a-z][a-z-]+", t.lower()) if len(w) > 2 and w not in STOP}


def classify_pair(a_text: str, b_text: str, sc: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic verdict for two claims that both state numbers: compatible / conflict / needs_review (+ reason)."""
    qa, qb = quantities(a_text), quantities(b_text)
    dims = {q["dim"] for q in qa} & {q["dim"] for q in qb}
    if not dims:
        ua = {(u.lower(), v) for v, u in UNKNOWN_QTY_RE.findall(QTY_RE.sub(" ", a_text))}
        ub = {(u.lower(), v) for v, u in UNKNOWN_QTY_RE.findall(QTY_RE.sub(" ", b_text))}
        shared = {u for u, _ in ua} & {u for u, _ in ub}
        if any({v for u2, v in ua if u2 == u} != {v for u2, v in ub if u2 == u} for u in shared):
            return {"verdict": "needs_review", "reason": "unknown_units",
                    "explanation": f"values in unrecognized unit(s) {sorted(shared)} differ; units not normalized, so not compared automatically"}
        return {"verdict": "compatible", "reason": "different_metrics", "explanation": "the claims state values of different kinds (units/dimensions do not match)"}
    if all(d.startswith("unknown:") for d in dims):
        return {"verdict": "needs_review", "reason": "unknown_units", "explanation": f"units {sorted(dims)} could not be normalized; not compared automatically"}
    for d in sorted(x for x in dims if not x.startswith("unknown:")):
        va = {round(q["value"], 9) for q in qa if q["dim"] == d}
        vb = {round(q["value"], 9) for q in qb if q["dim"] == d}
        if va & vb:
            return {"verdict": "compatible", "reason": "same_value", "explanation": f"the claims share a value for {d}"}
    ea, eb = entities(a_text, sc), entities(b_text, sc)
    agg_a, agg_b = bool(AGGREGATE_RE.search(a_text)), bool(AGGREGATE_RE.search(b_text))
    if ea != eb and (uncertain_start(a_text, ea) or uncertain_start(b_text, eb)):
        return {"verdict": "needs_review", "reason": "scope_unclear",
                "explanation": "a sentence-initial capitalized word may name a subject; scope could not be determined confidently"}
    if ea != eb:
        if (agg_a and eb and not ea) or (agg_b and ea and not eb):
            sub = sorted(eb or ea)
            return {"verdict": "compatible", "reason": "different_scope",
                    "explanation": f"one claim is an aggregate (majority/average/overall) and the other is about {', '.join(sub)} specifically; both can be true"}
        if ea and eb and ea.isdisjoint(eb):
            return {"verdict": "compatible", "reason": "different_scope", "explanation": f"different subjects: {sorted(ea)} vs {sorted(eb)}"}
        if ea - eb and eb - ea:   # each names something the other does not: two different models/places ("911 Turbo S Lightweight" vs "Taycan Turbo S")
            return {"verdict": "compatible", "reason": "different_scope",
                    "explanation": f"different named subjects: {sorted(ea - eb)} vs {sorted(eb - ea)} (shared: {sorted(ea & eb)})"}
        return {"verdict": "needs_review", "reason": "scope_unclear", "explanation": f"subjects overlap only partly ({sorted(ea)} vs {sorted(eb)})"}
    pa = {p.lower().replace("-", " ") for p in PERIOD_RE.findall(a_text)}
    pb = {p.lower().replace("-", " ") for p in PERIOD_RE.findall(b_text)}
    if pa and pb and pa != pb:
        return {"verdict": "compatible", "reason": "different_period", "explanation": f"different periods/conditions: {sorted(pa)} vs {sorted(pb)}"}
    if agg_a != agg_b:
        return {"verdict": "compatible", "reason": "different_aggregation", "explanation": "aggregate value vs a value for a narrower group"}
    if BOUND_RE.search(a_text) or BOUND_RE.search(b_text):
        return {"verdict": "compatible", "reason": "bound_not_value", "explanation": "at least one claim states a bound (at least / or better / up to), not a competing value"}
    ma, mb = _metric_words(a_text), _metric_words(b_text)
    overlap = len(ma & mb) / max(1, min(len(ma), len(mb)))
    for d in sorted(dims):
        if d.startswith("unknown:"):
            continue
        va = {round(q["value"], 9) for q in qa if q["dim"] == d}
        vb = {round(q["value"], 9) for q in qb if q["dim"] == d}
        if va & vb:
            return {"verdict": "compatible", "reason": "same_value", "explanation": f"the claims share a value for {d}"}
    if overlap >= 0.6:
        return {"verdict": "conflict", "reason": "same_measurement_different_values",
                "explanation": f"same subject, metric and context with non-overlapping values (metric overlap {overlap:.2f}); human review required"}
    if overlap <= 0.25:
        return {"verdict": "compatible", "reason": "different_metrics", "explanation": f"the claims measure different things (metric overlap {overlap:.2f})"}
    return {"verdict": "needs_review", "reason": "scope_unclear", "explanation": f"partly similar wording (metric overlap {overlap:.2f}); scope could not be determined confidently"}


# ---------------------------------------------------------------- applying verdicts and human resolutions

CONFLICT_NOTE = "possible conflict with"


def _restore(c: Any, pack: Any, policy: dict[str, Any]) -> None:
    """Undo a numeric conflict mark the way phase3.recheck_conflicts does."""
    c.notes = [n for n in c.notes if not n.startswith(CONFLICT_NOTE)]
    if c.status == "disputed":
        if not c.quote_verified:
            c.status = "unsupported"
        elif [n for n in c.notes if not n.startswith(("numeric scope", "human-reviewed conflict"))]:
            c.status = "needs_review"
        else:
            src = pack.source(c.source_id)
            c.status = "verified" if src and src.tier <= int(policy.get("min_tier_for_auto_support", 2)) else "needs_review"


def load_resolutions(project_dir: Path | None) -> list[dict[str, Any]]:
    path = (project_dir / "conflict_resolutions.json") if project_dir else None
    if not path or not path.exists():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("resolutions", []))


def _resolved(resolutions: list[dict[str, Any]], a: str, b: str) -> dict[str, Any] | None:
    for r in resolutions:
        if {r.get("a"), r.get("b")} == {a, b} and r.get("status", "").startswith("resolved"):
            return r
    return None


EXCLUDED_NOTE = "excluded by human conflict resolution"


def resolved_pair(project_dir: Path | None, a: str, b: str) -> dict[str, Any] | None:
    return _resolved(load_resolutions(project_dir), a, b)


CONFLICT_NOTE_RE = re.compile(r"^(?:possible )?conflict with (C\d+)\b")


def exclude_conflicting_pairs(project_dir: Path, *, reviewer: str, reason: str, decided_at: str, extra: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """Record every unresolved conflicting claim pair (claims.json) as 'resolved_excluded' for BOTH claims, so neither value reaches the
    script. Claim text and quotes are never edited; the next evidence rebuild or research rerun applies the resolutions. Returns the pairs."""
    path = project_dir / "claims.json"
    claims = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    pairs: list[tuple[str, str]] = []
    for rec in claims.get("conflicting") or []:
        cid = rec.get("claim_id")
        for note in rec.get("notes") or []:
            m = CONFLICT_NOTE_RE.match(note)
            if cid and m and m.group(1) != cid:
                pair = tuple(sorted((cid, m.group(1)), key=lambda x: int(x[1:])))
                if pair not in pairs and not resolved_pair(project_dir, *pair):
                    pairs.append(pair)
    if pairs:
        resolutions = load_resolutions(project_dir)
        for a, b in pairs:
            resolutions.append({"a": a, "b": b, "status": "resolved_excluded", "exclude": [a, b], "reason": reason, "reviewer": reviewer,
                                "decided_at": decided_at, "auto": True, **(extra or {})})
        (project_dir / "conflict_resolutions.json").write_text(json.dumps({"resolutions": resolutions}, indent=2, ensure_ascii=False), encoding="utf-8")
    return pairs


def apply_exclusions(pack: Any, project_dir: Path | None) -> list[str]:
    """Phase 9.1.2: a 'resolved_excluded' human resolution keeps the named claim(s) OUT of the verified set (held, so the writer,
    which only uses verified claims, never sees them). Claim text and quote are never edited; re-applied on every run."""
    out = []
    for r in load_resolutions(project_dir):
        if r.get("status") != "resolved_excluded":
            continue
        for cid in r.get("exclude", []):
            c = pack.claim(cid)
            if c is None or c.status == "unsupported":
                continue
            other = r["b"] if cid == r.get("a") else r.get("a")
            note = f"{EXCLUDED_NOTE} vs {other}: {r.get('reason', '')} by {r.get('reviewer', 'human')} on {r.get('decided_at', '?')}"
            if note not in c.notes:
                c.notes.append(note)
            c.status = "needs_review"
            out.append(cid)
    return sorted(set(out))


def script_guidance(project_dir: Path | None) -> list[str]:
    """Editorial rules recorded with human conflict resolutions (passed to the script writer and its reviewer)."""
    return list(dict.fromkeys(g for r in load_resolutions(project_dir) if r.get("status", "").startswith("resolved")
                              for g in ([r["script_guidance"]] if isinstance(r.get("script_guidance"), str) else r.get("script_guidance") or [])))


def apply_numeric_scope(pack: Any, annotations: dict[str, Any], policy: dict[str, Any], project_dir: Path | None, generic: bool) -> dict[str, Any]:
    """Run after phase3.recheck_conflicts. Generic profiles: re-judge every numeric pair with scope. All projects: apply human resolutions."""
    from ..phase3.evidence import _content_words

    sc = annotations.get("specific_context") if generic else None
    resolutions = load_resolutions(project_dir)
    audit: list[dict[str, Any]] = []
    if generic:
        flagged = {}
        for c in pack.claims:
            for n in c.notes:
                m = re.match(r"possible conflict with (C\d+)", n)
                if m:
                    flagged[frozenset((c.id, m.group(1)))] = True
        for c in pack.claims:
            if any(n.startswith(CONFLICT_NOTE) for n in c.notes):
                _restore(c, pack, policy)
        claims = [c for c in pack.claims if c.status in ("verified", "needs_review") and quantities(c.text)]
        for i in range(len(claims)):
            for j in range(i + 1, len(claims)):
                a, b = claims[i], claims[j]
                if len(_content_words(a.text) & _content_words(b.text)) < 3:
                    continue
                v = classify_pair(a.text, b.text, sc)
                rec = {"a": a.id, "b": b.id, "detector": "scope-aware numeric (Phase 8.2.2)", **v, "legacy_rule_flagged": frozenset((a.id, b.id)) in flagged}
                human = _resolved(resolutions, a.id, b.id)
                if human:
                    rec["human_resolution"] = human
                    audit.append(rec)
                    continue
                audit.append(rec)
                if v["verdict"] == "conflict":
                    for c, other in ((a, b), (b, a)):
                        c.status = "disputed"
                        c.notes.append(f"{CONFLICT_NOTE} {other.id} (same measurement, different values: {v['explanation']}); human review required")
                elif v["verdict"] == "needs_review":
                    for c, other in ((a, b), (b, a)):
                        note = f"numeric scope unclear vs {other.id}: {v['explanation']}"
                        if note not in c.notes:
                            c.notes.append(note)
                        if c.status == "verified":
                            c.status = "needs_review"
    else:  # automotive / legacy: detection unchanged; only explicit human resolutions are honored (none exist by default)
        for r in resolutions:
            a, b = pack.claim(r.get("a")), pack.claim(r.get("b"))
            if a and b and r.get("status", "").startswith("resolved"):
                marked = [c for c in (a, b) if any(n.startswith(f"{CONFLICT_NOTE} {(b if c is a else a).id}") for n in c.notes)]
                if marked:
                    audit.append({"a": a.id, "b": b.id, "detector": "phase3 numeric rule", "verdict": "conflict", "human_resolution": r})
    for r in resolutions:  # human-reviewed false positives stay resolved on every rerun
        if not r.get("status", "").startswith("resolved"):
            continue
        for cid, other in ((r.get("a"), r.get("b")), (r.get("b"), r.get("a"))):
            c = pack.claim(cid)
            if c is None:
                continue
            c.notes = [n for n in c.notes if not n.startswith(f"{CONFLICT_NOTE} {other}") and not n.startswith(f"numeric scope unclear vs {other}")]
            note = f"human-reviewed conflict with {other}: {r['status']} ({r.get('reason', '')}) by {r.get('reviewer', 'human')} on {r.get('decided_at', '?')}"
            if note not in c.notes:
                c.notes.append(note)
            if c.status == "disputed" and not any(n.startswith(CONFLICT_NOTE) for n in c.notes):
                c.notes = [n for n in c.notes if n != note]
                _restore(c, pack, policy)
                c.notes.append(note)
    annotations["numeric_conflict_review"] = audit
    return {"pairs_checked": len(audit), "conflicts": sum(1 for r in audit if r.get("verdict") == "conflict" and not r.get("human_resolution")),
            "needs_review": sum(1 for r in audit if r.get("verdict") == "needs_review" and not r.get("human_resolution")),
            "human_resolved": sum(1 for r in audit if r.get("human_resolution"))}
