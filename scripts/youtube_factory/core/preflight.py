"""Phase 8.1 `factory.py preflight-idea "<idea>"`: a free, read-only dry run for an arbitrary idea.

Classifies locally, resolves the profile, theme, voice, source policy and publishing status, and lists the
paid stages and approval gates a real `make` would hit. Creates no project, writes nothing, calls no API.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .branding import branding
from .classify import classify
from .narration_config import narration_settings
from .profiles import load_profile, research_policy, validate_all
from .publishing import publish_blockers, publishing
from .themes import select_theme


def preflight_idea(root: Path, idea: str, *, domain: str | None = None, theme: str | None = None) -> dict[str, Any]:
    from ..scenes_v2 import supported_visual_types
    from .budget import DEFAULT_SPLIT
    from .ideas import find_duplicates

    cls = classify(root, idea)
    pid = domain or cls.domain
    profile = load_profile(root, pid)
    valid = validate_all(root).get(pid, {"ok": False, "problems": ["unknown profile"]})
    policy = research_policy(root, profile)
    brand = branding(profile)
    voice = narration_settings(profile)
    blockers = publish_blockers(root, profile, topic={"domain": pid})
    visuals = profile.get("visuals", {}).get("preferred_types", [])
    unrenderable = sorted(set(visuals) - set(supported_visual_types()))
    tiers = policy.get("tiers", {})
    return {
        "idea": idea,
        "classified_domain": cls.domain, "confidence": cls.confidence, "classification_reason": cls.reason, "runner_up": cls.alternate,
        "profile": pid, "profile_overridden": bool(domain and domain != cls.domain),
        "theme": select_theme(root, {"theme": theme} if theme else {}, profile), "brand_label": brand["brand_label"], "channel_name": brand["channel_name"],
        "thumbnail_style": brand["thumbnail_style"],
        "voice": {"voice": voice["voice"], "speed": voice["speed"], "sentence_pause": voice["sentence_pause"], "section_pause": voice["section_pause"]},
        "source_policy": {"legacy_automotive_policy": bool(profile.get("legacy_policy")),
                          "tier_a_domains": list((tiers.get("A") or {}).get("domains", []))[:8],
                          "trusted_search_domains": list(policy.get("trusted_search_domains", []))[:8],
                          "disallowed_source_types": profile.get("disallowed_source_types", [])},
        "claim_strictness": profile.get("claim_strictness"), "disclaimer": (profile.get("disclaimer") or {}).get("text") if (profile.get("disclaimer") or {}).get("needed") else None,
        "paid_stages": [
            {"stage": "research", "what": "find-sources (web search) + close-gaps (grounded extraction)", "budget_share": DEFAULT_SPLIT["research"], "needs": "--allow-paid --budget <USD>"},
            {"stage": "script", "what": "multipass writer + reviewer", "budget_share": DEFAULT_SPLIT["script"], "needs": "--allow-paid --budget <USD>"},
        ],
        "free_stages": ["classify", "project + research plan", "checks", "storyboard + cards", "metadata (deterministic)", "render (Kokoro + FFmpeg)", "QC", "ready_for_review package"],
        "research_supported": valid["ok"] and bool(policy.get("trusted_search_domains") or profile.get("legacy_policy")),
        "render_supported": valid["ok"] and not unrenderable,
        "render_problems": valid["problems"] + ([f"visual types not renderable: {unrenderable}"] if unrenderable else []),
        "publishing_configured": not blockers, "publish_blockers": blockers,
        "publish_channel": publishing(profile).get("youtube_channel_title") or None,
        "approval_gates": ["coverage gate (evidence must cover the critical questions)", "blocking check flags must be fixed",
                           "HUMAN approval of script/storyboard (factory.py approve)", "render QC must pass",
                           "HUMAN publish decision (factory.py publish <slug> --confirm)" + ("" if not blockers else " - currently BLOCKED")],
        "duplicates": [f"{d['id']} ({d['similarity']})" for d in find_duplicates(root, idea)][:3],
        "created_project": False, "api_calls": 0,
    }


def format_preflight(r: dict[str, Any]) -> str:
    lines = [f"Preflight (free, read-only): {r['idea']!r}",
             f"  domain:             {r['classified_domain']} (confidence {r['confidence']}; {r['classification_reason']})",
             f"  profile:            {r['profile']}" + (" (overridden by --domain)" if r["profile_overridden"] else ""),
             f"  theme:              {r['theme']}  brand {r['brand_label']!r}, thumbnail {r['thumbnail_style']}",
             f"  voice:              {r['voice']['voice']} (speed {r['voice']['speed']}, sentence pause {r['voice']['sentence_pause']}s, section pause {r['voice']['section_pause']}s)",
             f"  source policy:      " + ("original automotive policy" if r["source_policy"]["legacy_automotive_policy"] else
                                         "Tier A " + ", ".join(r["source_policy"]["tier_a_domains"][:5]) + " ..."),
             f"  claim strictness:   {r['claim_strictness']}"]
    if r["disclaimer"]:
        lines.append(f"  disclaimer:         {r['disclaimer']}")
    lines.append("  paid stages:        " + "; ".join(f"{p['stage']} ({int(p['budget_share'] * 100)}% of --budget): {p['what']}" for p in r["paid_stages"]))
    lines.append("  free stages:        " + ", ".join(r["free_stages"]))
    lines.append(f"  research supported: {'yes' if r['research_supported'] else 'NO'}")
    lines.append(f"  render supported:   {'yes' if r['render_supported'] else 'NO - ' + '; '.join(r['render_problems'])}")
    lines.append("  publishing:         " + (f"configured ({r['publish_channel']})" if r["publishing_configured"] else "BLOCKED - " + "; ".join(r["publish_blockers"])))
    lines.append("  approval gates:")
    lines += [f"    - {g}" for g in r["approval_gates"]]
    if r["duplicates"]:
        lines.append(f"  possible duplicates: {r['duplicates']}")
    lines.append("  no project created, no API calls made")
    return "\n".join(lines)
