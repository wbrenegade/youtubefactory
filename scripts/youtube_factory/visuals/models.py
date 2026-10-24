"""Shared data shapes for the visual-media engine (plain dicts on disk, dataclasses in memory)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MEDIA_CLASSES = ("real_video", "real_image", "ai_image", "diagram", "motion_graphic", "text_fallback")
NON_TEXT = ("real_video", "real_image", "ai_image", "diagram", "motion_graphic")
RIGHTS = ("approved", "needs_attribution", "human_review", "rejected")
AUTO_RIGHTS = ("approved", "needs_attribution")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Candidate:
    """A provider result, normalized (section 7 of the Phase 10 spec)."""
    provider: str
    provider_asset_id: str
    media_type: str  # image | video
    source_page_url: str = ""
    download_url: str = ""
    title: str = ""
    description: str = ""
    width: int = 0
    height: int = 0
    duration: float = 0.0
    creator: str = ""
    license_name: str = ""
    license_url: str = ""
    attribution_required: bool = False
    commercial_use_status: str = "unknown"  # allowed | not_allowed | unknown
    modification_status: str = "unknown"
    retrieved_at: str = field(default_factory=now)
    raw_metadata: dict[str, Any] = field(default_factory=dict)
    origin: str = "web"  # web | local | ai_generated
    tags: list[str] = field(default_factory=list)
    local_path: str = ""
    restrictions: list[str] = field(default_factory=list)
    query: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "Candidate":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def read_json(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_policy(root: Path) -> dict[str, Any]:
    return json.loads((root / "data" / "visual_policy.json").read_text(encoding="utf-8"))


def visuals_dir(project: Any) -> Path:
    return project.dir / "visuals"
