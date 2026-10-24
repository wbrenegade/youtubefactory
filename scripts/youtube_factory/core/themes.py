"""Visual themes (themes/*.json): branding separate from subject matter.

A theme is a palette of the gfx color constants. apply_theme() patches those names in every rendering
module that imported them, and restores the originals afterwards. automotive_dark is the original palette.
"""

from __future__ import annotations

import importlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

DEFAULT_THEME = "automotive_dark"
RENDER_MODULES = ("gfx", "scenes_v2", "scenes_generic", "scenes_p34", "scenes_domain", "renderer_v2", "thumbnail_v2", "layout", "qc")


def list_themes(root: Path) -> list[str]:
    return sorted(p.stem for p in (root / "themes").glob("*.json"))


def load_theme(root: Path, theme_id: str) -> dict[str, Any]:
    path = root / "themes" / f"{theme_id}.json"
    if not path.exists():
        raise ValueError(f"No theme '{theme_id}'. Available: {', '.join(list_themes(root))}")
    return json.loads(path.read_text(encoding="utf-8"))


def select_theme(root: Path, topic: dict[str, Any], profile: dict[str, Any] | None) -> str:
    """Project choice first, then the profile default, then the original look."""
    for cand in (topic.get("theme"), (profile or {}).get("default_theme"), DEFAULT_THEME):
        if cand and (root / "themes" / f"{cand}.json").exists():
            return cand
    return DEFAULT_THEME


ENV_PALETTE = "YTF_THEME_PALETTE"  # spawned frame workers inherit the environment, not the parent's patched modules


def _patch(palette: dict[str, tuple[int, ...]]) -> list[tuple[Any, str, Any]]:
    saved: list[tuple[Any, str, Any]] = []
    for name in RENDER_MODULES:
        try:
            mod = importlib.import_module(f"scripts.youtube_factory.{name}")
        except Exception:  # noqa: BLE001 - optional modules
            continue
        for key, value in palette.items():
            if hasattr(mod, key):
                saved.append((mod, key, getattr(mod, key)))
                setattr(mod, key, value)
        tones = getattr(mod, "TONES", None)
        if isinstance(tones, dict):
            saved.append((mod, "TONES", dict(tones)))
            tones.update({"bad": palette.get("RED", tones.get("bad")), "warn": palette.get("AMBER", tones.get("warn")), "good": palette.get("GREEN", tones.get("good")),
                          "info": palette.get("CYAN", tones.get("info")), "neutral": palette.get("BLUE", tones.get("neutral"))})
    return saved


def activate_from_env() -> bool:
    """Called in each spawned render worker: apply the theme the parent activated (no-op when none is active)."""
    raw = os.environ.get(ENV_PALETTE)
    if not raw:
        return False
    _patch({k: tuple(v) for k, v in json.loads(raw).items()})
    return True


@contextmanager
def apply_theme(root: Path, theme_id: str) -> Iterator[dict[str, Any]]:
    palette = {k: tuple(v) for k, v in load_theme(root, theme_id)["palette"].items()}
    saved = _patch(palette)
    previous_env = os.environ.get(ENV_PALETTE)
    os.environ[ENV_PALETTE] = json.dumps(palette)
    try:
        yield palette
    finally:
        if previous_env is None:
            os.environ.pop(ENV_PALETTE, None)
        else:
            os.environ[ENV_PALETTE] = previous_env
        for mod, key, value in reversed(saved):
            if key == "TONES":
                getattr(mod, "TONES").clear()
                getattr(mod, "TONES").update(value)
            else:
                setattr(mod, key, value)
