"""Domain profiles (profiles/*.json): source tiers, strictness, safety, specific-context rules, script voice, visuals, questions.

The automotive profile is special only in one way: it points at the original research policy
(data/research_policies/default.json) and keeps the original prompts and vehicle rules, so every
pre-Phase-7 automotive behavior is unchanged.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

FALLBACK = "general_education"
REQUIRED_KEYS = ("id", "label", "classifier", "preferred_source_types", "disallowed_source_types", "claim_strictness", "safety",
                 "specific_context", "script", "visuals", "prohibited_generalizations", "questions", "disclaimer", "default_theme")


class ProfileError(ValueError):
    pass


def profiles_dir(root: Path) -> Path:
    return root / "profiles"


def list_profiles(root: Path) -> list[str]:
    return sorted(p.stem for p in profiles_dir(root).glob("*.json"))


def load_profile(root: Path, profile_id: str) -> dict[str, Any]:
    path = profiles_dir(root) / f"{profile_id}.json"
    if not path.exists():
        raise ProfileError(f"No profile '{profile_id}'. Available: {', '.join(list_profiles(root))}")
    profile = json.loads(path.read_text(encoding="utf-8"))
    problems = validate_profile(profile)
    if problems:
        raise ProfileError(f"Profile {profile_id} is invalid: {'; '.join(problems)}")
    return profile


def validate_profile(profile: dict[str, Any]) -> list[str]:
    problems = [f"missing key '{k}'" for k in REQUIRED_KEYS if k not in profile]
    if not profile.get("legacy_policy"):
        tiers = (profile.get("source_policy") or {}).get("tiers", {})
        problems += [f"source_policy.tiers.{t} missing" for t in ("A", "B", "C", "D") if t not in tiers]
        if not (profile.get("source_policy") or {}).get("trusted_search_domains"):
            problems.append("source_policy.trusted_search_domains missing")
    for q in profile.get("questions", []):
        if q.get("importance") not in ("critical", "important", "optional"):
            problems.append(f"question {q.get('id')}: importance must be critical|important|optional")
    return problems


def research_policy(root: Path, profile: dict[str, Any]) -> dict[str, Any]:
    """Phase 5 research policy for a profile: the original default.json, with the profile's tiers/trusted domains replacing
    the automotive ones for non-automotive profiles. Selection, search and extraction settings are shared."""
    base = json.loads((root / "data" / "research_policies" / "default.json").read_text(encoding="utf-8"))
    if profile.get("legacy_policy"):
        return base
    pol = copy.deepcopy(base)
    sp = profile["source_policy"]
    pol["tiers"] = copy.deepcopy(sp["tiers"])
    pol["trusted_search_domains"] = list(sp["trusted_search_domains"])
    pol["manufacturer_document_hosts"] = list(profile["specific_context"].get("source_hosts", []))
    pol["note"] = f"Built from profiles/{profile['id']}.json on top of data/research_policies/default.json (tiers and trusted domains replaced)."
    return pol


def specific_context(profile: dict[str, Any] | None) -> dict[str, Any]:
    """Generic 'specific context' rules (vehicle-specific is the automotive instance)."""
    if not profile:
        return {"label": "vehicle-specific", "vehicle_rules": True, "numeric_values_specific": True, "claim_patterns": []}
    return dict(profile["specific_context"])


def validate_all(root: Path) -> dict[str, dict[str, Any]]:
    """Phase 8 `validate-profiles`: schema, source policy, theme, branding, metadata config, visual types, classifier patterns."""
    import re

    from ..scenes_v2 import supported_visual_types
    from .branding import FIELDS, METADATA_STYLES, THUMBNAIL_STYLES, branding
    from .themes import list_themes

    themes = set(list_themes(root))
    visuals = set(supported_visual_types())
    out: dict[str, dict[str, Any]] = {}
    labels: dict[str, str] = {}
    for pid in list_profiles(root):
        profile = json.loads((profiles_dir(root) / f"{pid}.json").read_text(encoding="utf-8"))
        problems = validate_profile(profile)
        warnings: list[str] = []
        if profile.get("id") != pid:
            problems.append(f"id '{profile.get('id')}' does not match file name")
        b = profile.get("branding") or {}
        problems += [f"branding.{f} missing" for f in FIELDS if not b.get(f) and pid != "automotive"]
        brand = branding(profile) if profile.get("id") == pid else {}
        if brand:
            if brand["visual_theme"] not in themes:
                problems.append(f"branding.visual_theme '{brand['visual_theme']}' is not a theme ({', '.join(sorted(themes))})")
            if profile.get("default_theme") != brand["visual_theme"]:
                problems.append(f"default_theme '{profile.get('default_theme')}' != branding.visual_theme '{brand['visual_theme']}'")
            if brand["thumbnail_style"] not in THUMBNAIL_STYLES:
                problems.append(f"unknown thumbnail_style '{brand['thumbnail_style']}'")
            if brand["default_metadata_style"] not in METADATA_STYLES:
                problems.append(f"unknown default_metadata_style '{brand['default_metadata_style']}'")
            if pid != "automotive" and "automotive_legacy" in (brand["thumbnail_style"], brand["default_metadata_style"]):
                problems.append("automotive_legacy styles are reserved for the automotive profile")
            if brand["brand_label"] in labels.values():
                problems.append(f"brand_label '{brand['brand_label']}' duplicates another profile")
            labels[pid] = brand["brand_label"]
            if not brand.get("production_ready", pid == "automotive"):
                warnings.append(f"branding is a TEST brand ({brand['brand_label']}); set a real channel before publishing")
        meta = profile.get("metadata") or {}
        if not meta.get("category_id"):
            problems.append("metadata.category_id missing")
        for pat in meta.get("title_patterns", []):
            try:
                pat.format(idea="x", idea_short="x")
            except (KeyError, IndexError, ValueError) as exc:
                problems.append(f"metadata.title_patterns {pat!r}: {exc}")
        vis = profile.get("visuals") or {}
        unknown = sorted(set(vis.get("preferred_types", [])) - visuals)
        if unknown:
            problems.append(f"visuals.preferred_types not renderable: {unknown}")
        for kind, pats in (profile.get("classifier") or {}).items():
            for pat in pats if isinstance(pats, list) else []:
                try:
                    re.compile(str(pat))
                except re.error as exc:
                    problems.append(f"classifier.{kind} pattern {pat!r}: {exc}")
        problems += _validate_p81(root, profile, brand)
        out[pid] = {"ok": not problems, "problems": problems, "warnings": warnings, "branding": brand}
    return out


def _validate_p81(root: Path, profile: dict[str, Any], brand: dict[str, Any]) -> list[str]:
    """Phase 8.1 blocks: publishing, narration, fact/safety lexicons, theme tokens."""
    import re

    from .narration_config import VOICE_FIELDS
    from .publishing import PRIVACY, PUBLISH_FIELDS

    problems: list[str] = []
    pub = profile.get("publishing") or {}
    problems += [f"publishing.{f} missing" for f in PUBLISH_FIELDS if f not in pub]
    if pub.get("publish_default_privacy", "private") not in PRIVACY:
        problems.append(f"publishing.publish_default_privacy must be one of {PRIVACY}")
    if pub.get("production_ready") and not (pub.get("youtube_channel_id") and pub.get("youtube_credentials_profile")):
        problems.append("publishing.production_ready is true but the channel id or credentials profile is missing")
    nar = profile.get("narration") or {}
    problems += [f"narration.{f} missing" for f in VOICE_FIELDS if f not in nar]
    ft = profile.get("fact_terms") or {}
    if ft.get("match") not in ("word", "substring"):
        problems.append("fact_terms.match must be 'word' or 'substring'")
    for pat in ft.get("patterns", []):
        try:
            re.compile(pat)
        except re.error as exc:
            problems.append(f"fact_terms pattern {pat!r}: {exc}")
    sc = profile.get("specific_context") or {}
    for kind, pats in (sc.get("scope_patterns") or {}).items():
        for pat in pats:
            try:
                re.compile(pat)
            except re.error as exc:
                problems.append(f"specific_context.scope_patterns.{kind} {pat!r}: {exc}")
    if profile.get("id") != "automotive":
        groups = (profile.get("relevance") or {}).get("concept_groups")
        if not groups or not all(isinstance(g, list) and g for g in groups):
            problems.append("relevance.concept_groups missing (Phase 8.2 domain-aware source relevance)")
    for concept, pat in ((profile.get("safety") or {}).get("consequence_terms") or {}).items():
        try:
            re.compile(pat)
        except re.error as exc:
            problems.append(f"safety.consequence_terms.{concept}: {exc}")
    if brand:
        from .themes import load_theme

        try:
            theme = load_theme(root, brand["visual_theme"])
            pal = theme.get("palette", {})
            missing = sorted(k for k in theme.get("tokens", {}).values() if k not in pal)
            from .. import gfx

            missing += sorted(k for k in dir(gfx) if k.isupper() and isinstance(getattr(gfx, k), tuple) and len(getattr(gfx, k)) == 3
                              and k not in pal and k not in ("WHITE", "BLACK"))
            if missing:
                problems.append(f"theme {brand['visual_theme']} is missing palette entries {sorted(set(missing))}")
            if not theme.get("tokens"):
                problems.append(f"theme {brand['visual_theme']} has no semantic tokens")
        except ValueError as exc:
            problems.append(str(exc))
    return problems
