"""Profile branding: channel name, on-video brand label, theme, thumbnail style, metadata style.

Projects without a domain (everything created before Phase 7) keep the original automotive branding.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

LEGACY = {"channel_name": "Before You Replace It", "brand_label": "BEFORE YOU REPLACE IT", "visual_theme": "automotive_dark",
          "thumbnail_style": "automotive_legacy", "default_metadata_style": "automotive_legacy", "production_ready": True}
THUMBNAIL_STYLES = ("automotive_legacy", "subject_headline", "split_comparison", "concept_diagram", "icon_focal", "timeline_focal", "statistic_focal", "question_answer")
METADATA_STYLES = ("automotive_legacy", "generic_educational")
FIELDS = ("channel_name", "brand_label", "visual_theme", "thumbnail_style", "default_metadata_style")


def branding(profile: dict[str, Any] | None) -> dict[str, Any]:
    if not profile:
        return dict(LEGACY)
    return {**LEGACY, **profile.get("branding", {})} if profile["id"] == "automotive" else dict(profile["branding"])


def for_topic(root: Path, topic: dict[str, Any]) -> dict[str, Any]:
    if not topic.get("domain"):
        return dict(LEGACY)
    from .profiles import load_profile

    return branding(load_profile(root, topic["domain"]))


def all_brand_labels(root: Path) -> dict[str, str]:
    from .profiles import list_profiles, load_profile

    return {pid: branding(load_profile(root, pid))["brand_label"] for pid in list_profiles(root)}
