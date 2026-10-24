"""Phase 8.1 profile-aware publish safety.

Every profile carries a `publishing` block (production_ready, youtube_channel_id, youtube_channel_title,
youtube_category_id, youtube_credentials_profile, publish_default_privacy). A project is published only to the
channel of its OWN profile, with that profile's credential set; nothing falls back to the automotive
youtube_publish.json. Credential sets live in data/publishing/credentials_profiles.json (paths only — the
factory never reads secrets) together with the channel each token was authorized for.

Layers of protection, all before the uploader runs:
  1. fixture / profile / production_ready / channel / credentials / domain checks here (no --confirm bypass);
  2. the per-project config always carries expected_channel_id/title of the profile, and the unchanged
     uploader (publish_youtube.py) re-checks them against the live authenticated channel before uploading.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .profiles import ProfileError, load_profile

CREDENTIALS_FILE = Path("data") / "publishing" / "credentials_profiles.json"
PUBLISH_FIELDS = ("production_ready", "youtube_channel_id", "youtube_channel_title", "youtube_category_id", "youtube_credentials_profile", "publish_default_privacy")
PRIVACY = ("private", "unlisted", "public")


def credentials_registry(root: Path) -> dict[str, dict[str, Any]]:
    path = root / CREDENTIALS_FILE
    if not path.exists():
        return {}
    return dict(json.loads(path.read_text(encoding="utf-8")).get("profiles", {}))


def profile_for_project(root: Path, topic: dict[str, Any]) -> dict[str, Any]:
    """Projects created before Phase 7 have no domain and are automotive."""
    return load_profile(root, topic.get("domain") or "automotive")


def publishing(profile: dict[str, Any]) -> dict[str, Any]:
    return dict(profile.get("publishing") or {})


def publish_blockers(root: Path, profile: dict[str, Any], *, topic: dict[str, Any] | None = None, meta: dict[str, Any] | None = None) -> list[str]:
    """Every reason this profile (and, if given, this project) cannot be published. Empty list = publishable."""
    pid = profile["id"]
    pub = publishing(profile)
    out: list[str] = []
    if not pub:
        return [f"profile '{pid}' has no publishing configuration"]
    if topic is not None:
        if topic.get("fixture"):
            out.append("project is a NON-PUBLISHABLE TEST FIXTURE")
        domain = topic.get("domain") or "automotive"
        if domain != pid:
            out.append(f"project domain '{domain}' does not match the publishing profile '{pid}'")
    if meta:
        for key, expected in (("profile", pid), ("channel_name", (profile.get("branding") or {}).get("channel_name"))):
            if meta.get(key) and expected and meta[key] != expected:
                out.append(f"metadata {key} '{meta[key]}' does not match profile '{pid}' ({expected})")
    if not pub.get("production_ready"):
        out.append(f"profile '{pid}' is not production_ready (no production YouTube channel configured)")
    channel_id = str(pub.get("youtube_channel_id") or "").strip()
    if not channel_id:
        out.append(f"profile '{pid}' has no youtube_channel_id")
    if not str(pub.get("youtube_channel_title") or "").strip():
        out.append(f"profile '{pid}' has no youtube_channel_title")
    if not str(pub.get("youtube_category_id") or "").strip():
        out.append(f"profile '{pid}' has no youtube_category_id")
    if pub.get("publish_default_privacy", "private") not in PRIVACY:
        out.append(f"publish_default_privacy must be one of {PRIVACY}")
    cred_name = str(pub.get("youtube_credentials_profile") or "").strip()
    if not cred_name:
        out.append(f"profile '{pid}' has no youtube_credentials_profile")
    else:
        cred = credentials_registry(root).get(cred_name)
        if cred is None:
            out.append(f"credentials profile '{cred_name}' is not defined in {CREDENTIALS_FILE.as_posix()}")
        else:
            for key in ("client_secrets", "token"):
                if not cred.get(key) or not (root / cred[key]).exists():
                    out.append(f"credentials profile '{cred_name}': {key} file is missing ({cred.get(key) or 'not set'})")
            auth_id = str(cred.get("authenticated_channel_id") or "").strip()
            if not auth_id:
                out.append(f"credentials profile '{cred_name}' has no recorded authenticated_channel_id (authorize it with publish_youtube.py --auth-only and record the channel)")
            elif channel_id and auth_id != channel_id:
                out.append(f"credentials profile '{cred_name}' is authenticated to {auth_id} ({cred.get('authenticated_channel_title', '?')}), "
                           f"not to the configured channel {channel_id} ({pub.get('youtube_channel_title', '?')})")
    if pid == "automotive" and (root / "youtube_publish.json").exists():
        base = json.loads((root / "youtube_publish.json").read_text(encoding="utf-8"))
        if channel_id and base.get("expected_channel_id") and base["expected_channel_id"] != channel_id:
            out.append(f"automotive profile channel {channel_id} differs from youtube_publish.json ({base['expected_channel_id']})")
    return out


def build_upload_config(profile: dict[str, Any], *, report: dict[str, Any], meta: dict[str, Any], fallback_title: str) -> dict[str, Any]:
    """Per-project uploader config (same keys as youtube_publish.json). Channel/category/privacy come from the profile."""
    pub = publishing(profile)
    titles = meta.get("titles") or [fallback_title]
    return {
        "video": report.get("video"), "thumbnail": report.get("thumbnail"),
        "title": titles[(meta.get("selected") or {}).get("title", 0)][:100],
        "description": meta.get("description_full") or meta.get("description", ""),
        "tags": meta.get("tags") or [], "category_id": str(pub["youtube_category_id"]),
        "privacy": (meta.get("publish") or {}).get("privacy") or pub.get("publish_default_privacy", "private"),
        # Phase 15: made_for_kids follows the channel's audience setting (absent -> False, unchanged for existing profiles)
        "publish_at": None, "made_for_kids": bool(pub.get("made_for_kids", False)), "contains_synthetic_media": bool(pub.get("contains_synthetic_media", False)),
        "notify_subscribers": bool(pub.get("notify_subscribers", True)),
        "expected_channel_id": pub["youtube_channel_id"], "expected_channel_title": pub["youtube_channel_title"],
    }


def uploader_args(root: Path, profile: dict[str, Any]) -> list[str]:
    """Extra publish_youtube.py arguments for the profile's credential set ('default' adds none: identical to before)."""
    name = publishing(profile).get("youtube_credentials_profile")
    if name == "default":
        return []
    cred = credentials_registry(root)[name]
    return ["--client-secrets", str(root / cred["client_secrets"]), "--token", str(root / cred["token"])]


def profile_status(root: Path, profile_id: str) -> dict[str, Any]:
    """`factory.py profile-status`: can this profile make videos, and can it publish (and if not, why)?"""
    from .profiles import validate_all

    try:
        profile = load_profile(root, profile_id)
    except ProfileError as exc:
        return {"profile": profile_id, "video_ready": False, "publish_ready": False, "video_problems": [str(exc)], "publish_blockers": []}
    v = validate_all(root).get(profile_id, {"ok": False, "problems": ["unknown profile"]})
    blockers = publish_blockers(root, profile)
    video_ready = v["ok"]
    label = "PRODUCTION READY" if video_ready and not blockers else ("VIDEO READY / PUBLISH BLOCKED" if video_ready else "NOT READY")
    return {"profile": profile_id, "label": label, "video_ready": video_ready, "publish_ready": not blockers, "video_problems": v["problems"],
            "publish_blockers": blockers, "publishing": publishing(profile)}
