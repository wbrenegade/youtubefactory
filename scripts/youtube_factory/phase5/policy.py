"""Layered research policy (generic -> topic -> project), research questions and source tiers A-D.

Tier letters describe source quality for the report and for selection:
  A  manufacturer service info, government/regulatory, standards, OEM TSBs/training
  B  component/tool manufacturers, repair-information providers, technical education
  C  professional publications/resources; also unknown domains the triage model describes as
     technical (never above C: a model's description cannot promote a domain to A or B)
  D  discovery only (forums, Reddit, blogs, SEO, retail, marketing, video): never fetched as evidence

The existing verifier uses numeric tiers from data/source_policy.json. A run may add domains that
the *deterministic* rules here classify as A (-> tier 1) or B (-> tier 2) to a per-project policy
layer; C and D domains are never added, so they keep needing human review.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

TRACKING_PARAMS = re.compile(r"^(utm_\w+|gclid|fbclid|mc_cid|mc_eid|ref|ref_src|srsltid|cmpid|igshid)$", re.I)


def _merge(base: dict[str, Any], layer: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in layer.items():
        if key in ("note", "questions", "questions_mode"):
            continue
        if key.endswith("_extra") and isinstance(value, list):
            target = key[: -len("_extra")]
            out[target] = list(dict.fromkeys(list(out.get(target, [])) + value))
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_policy(root: Path, topic: dict[str, Any], project_dir: Path | None = None) -> dict[str, Any]:
    """default.json, then the topic layer named by the discovery topic id, then the project's own file."""
    pdir = root / "data" / "research_policies"
    policy = json.loads((pdir / "default.json").read_text(encoding="utf-8"))
    layers: list[tuple[str, dict[str, Any]]] = []
    tid = topic.get("discovery_topic_id") or ""
    if tid and (pdir / f"{tid}.json").exists():
        layers.append((f"data/research_policies/{tid}.json", json.loads((pdir / f"{tid}.json").read_text(encoding="utf-8"))))
    if project_dir and (project_dir / "research_policy.json").exists():
        layers.append(("research_policy.json", json.loads((project_dir / "research_policy.json").read_text(encoding="utf-8"))))
    domain_layer = None
    if topic.get("domain"):  # Phase 7 idea projects: the domain profile supplies tiers, questions and specific-context rules
        from ..core.profiles import load_profile, research_policy

        profile = load_profile(root, topic["domain"])
        policy = research_policy(root, profile)
        domain_layer = f"profiles/{profile['id']}.json"
        plan = json.loads((project_dir / "research_plan.json").read_text(encoding="utf-8")) if project_dir and (project_dir / "research_plan.json").exists() else None
        if plan is None:
            from ..core.questions import build_questions as generic_questions, coverage_categories

            qs = generic_questions(topic.get("idea") or topic.get("question", ""), profile)
            plan = {"questions": qs, "coverage_categories": coverage_categories(qs, profile)}
        policy["questions"] = plan["questions"]
        policy["coverage_categories"] = plan["coverage_categories"]
        policy["specific_context"] = dict(profile["specific_context"])
        policy["profile"] = profile["id"]
        policy["preferred_source_types"] = profile["preferred_source_types"]
        policy["disallowed_source_types"] = profile["disallowed_source_types"]
        for letter, doms in (profile.get("tier_additions") or {}).items():  # Phase 9.1.2: idea projects only; legacy policies stay frozen
            if letter in policy.get("tiers", {}) and isinstance(doms, list):
                policy["tiers"][letter]["domains"] = list(policy["tiers"][letter]["domains"]) + [d for d in doms if d not in policy["tiers"][letter]["domains"]]
        if profile.get("gap_search_hints"):
            policy["gap_search_hints"] = {**policy.get("gap_search_hints", {}), **profile["gap_search_hints"]}
        if profile["id"] == "automotive" and profile.get("symptom_concepts"):  # Phase 9.1.1: symptom concept relevance
            from .pack import concept_groups, concept_terms

            groups = concept_groups(topic.get("idea") or topic.get("question", ""), profile["symptom_concepts"])
            if groups:
                policy["concept_groups"] = groups
                policy["relevance_terms"] = concept_terms(groups)  # extraction windows; subject_terms (support check) stay policy["keywords"]
        if profile["id"] != "automotive":  # Phase 8.2: domain-aware relevance (automotive keeps the keyword/diagnostic assessment)
            from .relevance import relevance_terms

            idea = topic.get("idea") or topic.get("question", "")
            policy["relevance_profile"] = {"id": profile["id"], "relevance": profile.get("relevance") or {}, "fact_terms": profile.get("fact_terms") or {},
                                           "preferred_source_types": profile["preferred_source_types"]}
            policy["relevance_terms"] = relevance_terms(idea, policy["relevance_profile"])
    else:
        policy["questions"] = build_questions(policy, topic)
    for name, layer in layers:
        policy = _merge(policy, layer)
        if layer.get("questions"):
            if layer.get("questions_mode", "extend") == "replace":
                policy["questions"] = copy.deepcopy(layer["questions"])
            else:
                known = {q["id"] for q in policy["questions"]}
                policy["questions"] += [copy.deepcopy(q) for q in layer["questions"] if q["id"] not in known]
    policy["layers"] = ["data/research_policies/default.json"] + ([domain_layer] if domain_layer else []) + [n for n, _ in layers]
    policy.setdefault("keywords", default_keywords(topic))
    return policy


def topic_kind(topic: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """(kind, template fields) from the discovery topic id: obd_* -> code, else symptom/component via the Phase 4 taxonomy."""
    tid = topic.get("discovery_topic_id") or ""
    label = topic.get("working_title") or topic.get("question", "")
    try:
        from ..phase4.taxonomy import concept_by_id

        concept = concept_by_id(tid) if tid else None
    except ImportError:  # pragma: no cover
        concept = None
    if tid.startswith("obd_"):
        code = tid[4:].upper()
        return "code", {"code": "P0301-P0308" if code == "P030X" else code, "label": concept.label if concept else label}
    if concept is not None:
        return ("component" if concept.kind == "component" else "symptom"), {"label": concept.label, "code": ""}
    return "symptom", {"label": label, "code": ""}


def build_questions(policy: dict[str, Any], topic: dict[str, Any]) -> list[dict[str, Any]]:
    kind, fields = topic_kind(topic)
    out = []
    for q in policy["question_templates"][kind]:
        item = dict(q)
        item["intent"] = q["intent"].format(**fields)
        out.append(item)
    return out


def default_keywords(topic: dict[str, Any]) -> list[str]:
    from ..phase3.topics import topic_tokens

    words = topic_tokens(f"{topic.get('question', '')} {topic.get('working_title', '')}")
    return sorted(w for w in words if len(w) > 3 and w not in {"check", "replace", "parts", "before", "what", "should"})


# ---------------------------------------------------------------- URLs and tiers

def normalize_url(url: str) -> str:
    """Canonical form for de-duplication: https, no www, no fragment, no tracking params, no trailing slash."""
    p = urllib.parse.urlparse(url.strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    host = p.netloc.lower().split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    host = re.sub(r"^(m|amp)\.", "", host)
    path = re.sub(r"/(amp|index\.html?)/?$", "", p.path) or "/"
    path = path.rstrip("/") or "/"
    query = urllib.parse.urlencode(sorted((k, v) for k, v in urllib.parse.parse_qsl(p.query) if not TRACKING_PARAMS.match(k)))
    return urllib.parse.urlunparse(("https", host, path, "", query, ""))


def domain_of(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _domain_in(domain: str, domains: list[str]) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in domains)


def classify_tier(url: str, policy: dict[str, Any], model_publisher_type: str = "") -> tuple[str, str, bool]:
    """(tier letter, reason, deterministic). 'X' = invalid/rejected URL."""
    norm = normalize_url(url)
    if not norm:
        return "X", "invalid URL", True
    domain = domain_of(norm)
    tiers = policy["tiers"]
    for pat in policy.get("reject_url_patterns", []):
        if re.search(pat, norm, re.I):
            return "X", f"URL looks like a sales/search/login page ({pat})", True
    d = tiers["D"]
    if _domain_in(domain, d["domains"]):
        return "D", f"{domain} is discovery-only (forum/blog/retail/SEO/video list)", True
    for pat in d.get("url_patterns", []):
        if re.search(pat, norm, re.I):
            return "D", f"URL pattern {pat!r} indicates a forum/blog/Q&A page", True
    for letter in ("A", "B", "C"):
        t = tiers[letter]
        if _domain_in(domain, t.get("domains", [])) or any(domain.endswith(s) for s in t.get("domain_suffixes", [])):
            return letter, f"{domain} matches the Tier {letter} list ({t['description']})", True
    for pat in d.get("unlisted_url_patterns", []):
        if re.search(pat, norm, re.I):
            return "D", f"unlisted domain with blog/Q&A URL pattern {pat!r}", True
    mapped = policy.get("model_publisher_type_to_tier", {}).get(model_publisher_type or "other", "D")
    return mapped, f"{domain} is not on any list; triage model described it as '{model_publisher_type or 'unknown'}' (unlisted domains are capped at Tier C)", False


LETTER_TO_VERIFIER_TIER = {"A": 1, "B": 2}


def verifier_policy_layer(base: dict[str, Any], selected: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Copy of data/source_policy.json with deterministic A/B domains added as tier 1/2. Rules are not relaxed."""
    policy = copy.deepcopy(base)
    added: dict[str, list[str]] = {"1": [], "2": []}
    for s in selected:
        if not s.get("tier_deterministic"):
            continue
        tier = LETTER_TO_VERIFIER_TIER.get(s["tier"])
        if tier is None:
            continue
        domain = domain_of(s["url"])
        listed = any(_domain_in(domain, policy["tiers"].get(t, [])) for t in ("1", "2"))
        if not listed:
            policy["tiers"].setdefault(str(tier), []).append(domain)
            added[str(tier)].append(domain)
    return policy, added
