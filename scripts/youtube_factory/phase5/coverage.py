"""Coverage gate: script readiness is decided per research category, never by a claim count.

Levels (computed only from claims that passed the exact-quote verifier AND the claim/quote support check):
  strong    Tier A/B evidence, corroborated by a second independent domain or two Tier A/B claims.
            A category supported only by Tier C can never be strong.
  adequate  one Tier A/B (primary) source, or two independent credible domains (Tier C allowed)
  weak      verified support from one Tier C domain only, or only held claims (review/vehicle-specific/conflicting)
  missing   nothing

The vehicle-specific category ("segregation") measures whether manufacturer procedures/specifications
were identified and kept out of the general evidence, not whether they are true for all vehicles.

Ready for script generation only if every critical category is at least adequate and no critical
category contains unresolved conflicts. Weak optional categories are omitted from the script; missing
categories are never used.
"""

from __future__ import annotations

from typing import Any

LEVELS = ["missing", "weak", "adequate", "strong"]


def categories(policy: dict[str, Any]) -> list[dict[str, Any]]:
    cats = policy.get("coverage_categories")
    if cats:
        return cats
    return [{"id": q["id"], "label": q["intent"], "questions": [q["id"]], "critical": bool(q.get("required")),
             "importance": q.get("importance") or ("critical" if q.get("required") else "important")} for q in policy["questions"]]


def _qids(c: dict[str, Any]) -> set[str]:
    return set(c.get("question_ids") or ([c["question_id"]] if c.get("question_id") else []))


def _quality(claims: list[dict[str, Any]]) -> str:
    tiers = {c.get("source_tier") for c in claims}
    for t in ("A", "B"):
        if t in tiers:
            return f"Tier {t}"
    return "Tier C only" if claims else "none"


# user-facing wording: automotive/legacy keeps the original text; generic profiles say "context-specific"
WORDS = {
    "vehicle_specific": {"leaked": "{n} vehicle-specific claim(s) are in the verified-general set",
                         "none": "no manufacturer-specific procedures/specifications identified",
                         "held_no_general": "specific procedures are identified and held, but no general source states that procedures/specifications vary by vehicle",
                         "held_only": "held vehicle-specific only", "only_specific": "only vehicle-specific evidence; do not generalize"},
    "specific_context": {"leaked": "{n} context-specific claim(s) are in the verified-general set",
                         "none": "no context-specific evidence ({label}) identified",
                         "held_no_general": "context-specific claims ({label}) are identified and held, but no general source states how this varies by context",
                         "held_only": "held context-specific only", "only_specific": "only context-specific evidence ({label}); do not generalize"},
}


def category_level(cat: dict[str, Any], cats: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    from .pack import held_key, is_context_specific

    hk = held_key(cats)
    words = {k: v.replace("{label}", cat.get("context_label") or "context-specific") for k, v in WORDS[hk].items()}
    qs = set(cat["questions"])
    general = [c for c in cats["verified"] if _qids(c) & qs]
    held = {k: [c for c in cats[k] if _qids(c) & qs] for k in (hk, "needs_human_review", "conflicting")}
    if cat.get("kind") in ("vehicle_specific_segregation", "specific_context_segregation"):
        vs = [c for c in cats[hk]]
        vs_sources = sorted({c["source_id"] for c in vs})
        leaked = [c for c in cats["verified"] if is_context_specific(c)]
        if leaked:
            level, concern = "weak", words["leaked"].format(n=len(leaked))
        elif not vs and not general:
            level, concern = "missing", words["none"]
        elif len(vs_sources) >= 2 and general and _quality(general) in ("Tier A", "Tier B"):
            level, concern = "strong", ""
        elif vs_sources or general:
            level = "adequate"
            concern = "" if general else words["held_no_general"]
        else:
            level, concern = "missing", ""
        best = (general + vs)[:6]
        return {"id": cat["id"], "label": cat["label"], "critical": cat.get("critical", False), "coverage": level, "source_quality": _quality(general) if general else (words["held_only"] if vs else "none"),
                "best_claim_ids": [c["claim_id"] for c in best], "source_ids": sorted({c["source_id"] for c in best}),
                "source_tiers": sorted({c.get("source_tier") or "?" for c in best}), "verified_general": len(general), "vehicle_specific_held": len(vs),
                "vehicle_specific_sources": vs_sources, "conflicting": len(held["conflicting"]), "remaining_concern": concern}
    domains = {c.get("source_domain") or c["source_id"] for c in general}
    ab = [c for c in general if c.get("source_tier") in ("A", "B")]
    if ab and (len(domains) >= 2 or len(ab) >= 2):
        level = "strong"
    elif ab or len(domains) >= 2:
        level = "adequate"
    elif general or any(held.values()):
        level = "weak"
    else:
        level = "missing"
    quality = _quality(general)
    if quality == "Tier C only" and level == "strong":  # unreachable by construction; kept as an explicit invariant
        level = "adequate"
    concern = []
    if level in ("weak", "missing"):
        concern.append("needs a Tier A/B source or a second independent source" if general else "no verified general claim")
    if quality == "Tier C only" and general:
        concern.append("supported by Tier C only")
    if held["conflicting"]:
        concern.append(f"{len(held['conflicting'])} conflicting claim(s) need human resolution")
    if held[hk] and not general:
        concern.append(words["only_specific"])
    ranked = sorted(general, key=lambda c: ({"A": 0, "B": 1}.get(c.get("source_tier"), 2), c["claim_id"]))
    return {"id": cat["id"], "label": cat["label"], "critical": cat.get("critical", False), "coverage": level, "source_quality": quality,
            "best_claim_ids": [c["claim_id"] for c in ranked[:5]], "source_ids": sorted({c["source_id"] for c in general}),
            "source_tiers": sorted({c.get("source_tier") or "?" for c in general}), "independent_domains": len(domains), "verified_general": len(general),
            "held": {k: len(v) for k, v in held.items()}, "conflicting": len(held["conflicting"]), "remaining_concern": "; ".join(concern)}


def _generic_fields(row: dict[str, Any], cat: dict[str, Any]) -> dict[str, Any]:
    """Generic matrix vocabulary (question / importance / remaining_risk) alongside the original fields."""
    importance = cat.get("importance") or ("critical" if cat.get("critical") else "important")
    return {**row, "question": cat["label"], "importance": importance, "remaining_risk": row.get("remaining_concern") or "none identified"}


def coverage_matrix(policy: dict[str, Any], cats: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    label = (policy.get("specific_context") or {}).get("label")
    rows = [_generic_fields(category_level({**c, "context_label": c.get("context_label") or label}, cats), c) for c in categories(policy)]
    blockers = [f"{r['id']} ({r['label']}) is {r['coverage'].upper()}" for r in rows if r["critical"] and LEVELS.index(r["coverage"]) < LEVELS.index("adequate")]
    blockers += [f"{r['id']} has {r['conflicting']} unresolved conflicting claim(s)" for r in rows if r["critical"] and r["conflicting"]]
    usable = [r["id"] for r in rows if LEVELS.index(r["coverage"]) >= LEVELS.index("adequate")]
    omit = [r["id"] for r in rows if not r["critical"] and r["coverage"] == "weak"]
    excluded = [r["id"] for r in rows if r["coverage"] == "missing"]
    return {"rows": rows, "ready": not blockers, "blockers": blockers, "verified_claims": len(cats["verified"]), "usable_in_script": usable, "omit_weak_optional": omit, "excluded_missing": excluded,
            "rule": "ready only if every critical category is at least adequate with no unresolved conflicts; weak optional points are omitted, missing ones never used"}


def render_matrix_md(topic: dict[str, Any], m: dict[str, Any]) -> str:
    lines = [f"# Coverage matrix: {topic.get('working_title') or topic.get('question')}", "", f"**Ready for script generation: {'YES' if m['ready'] else 'NO'}**", ""]
    if m["blockers"]:
        lines += ["Blockers:", ""] + [f"- {b}" for b in m["blockers"]] + [""]
    lines += ["| Cat | Question | Critical | Coverage | Source quality | Best claims | Sources (tiers) | Remaining concern |", "|---|---|---|---|---|---|---|---|"]
    for r in m["rows"]:
        lines.append(f"| {r['id']} | {r['label']} | {'yes' if r['critical'] else 'no'} | **{r['coverage']}** | {r['source_quality']} | {', '.join(r['best_claim_ids']) or '-'} | "
                     f"{', '.join(r['source_ids']) or '-'} ({', '.join(r['source_tiers']) or '-'}) | {r['remaining_concern'] or '-'} |")
    lines += ["", f"- Usable in the script: {', '.join(m['usable_in_script']) or 'none'}", f"- Weak optional points to omit: {', '.join(m['omit_weak_optional']) or 'none'}",
              f"- Missing (never used): {', '.join(m['excluded_missing']) or 'none'}", f"- Rule: {m['rule']}", ""]
    return "\n".join(lines)
