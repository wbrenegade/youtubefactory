from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import PipelineError


REQUIRED_SCENE_FIELDS = {
    "id",
    "headline",
    "subhead",
    "visual_type",
    "visual_instructions",
    "narration",
    "captions",
}


def load_video_spec(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise PipelineError(f"Scene script not found: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PipelineError(f"Invalid JSON in {path}: {exc}") from exc

    for field in ("id", "title", "width", "height", "fps", "scenes"):
        if field not in data:
            raise PipelineError(f"Scene script is missing required field: {field}")

    scenes = data.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise PipelineError("Scene script must contain at least one scene.")

    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise PipelineError(f"Scene {index} must be an object.")
        missing = REQUIRED_SCENE_FIELDS - scene.keys()
        if missing:
            raise PipelineError(
                f"Scene {index} is missing required field(s): {', '.join(sorted(missing))}"
            )
        if not scene["narration"].strip():
            raise PipelineError(f"Scene {index} narration is empty.")
        captions = scene["captions"]
        if not isinstance(captions, list) or not all(str(c).strip() for c in captions):
            raise PipelineError(f"Scene {index} captions must be a non-empty list of text.")

    return data
