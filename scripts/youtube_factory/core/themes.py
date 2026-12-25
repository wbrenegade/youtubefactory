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


ENV_STYLE = "YTF_THEME_STYLE"   # the theme's picture style (shot transition, motion strength, colour grade), read by visuals/
NEUTRAL_STYLE: dict[str, Any] = {"transition": "fade", "motion_scale": 1.0,
                                 "grade": {"contrast": 1.0, "warmth": 0.0, "tint": [0, 0, 0], "tint_amount": 0.0, "saturation": 1.0},
                                 # 2026-11-28 frame: where the title sits, card corners/border, captions, the progress bar, the
                                 # section tag, fonts (file names found under /usr/share/fonts or YTF_FONT_DIRS) and the cover layout.
                                 # These defaults draw exactly what FaceFree drew before.
                                 "side": "left", "radius": 22, "border": "line", "caption": "box", "topbar": "segments", "kicker": "pill",
                                 "fonts": {}, "uppercase_titles": False, "cover": "classic",
                                 # 2026-12-24 custom designs (core/design.py)
                                 "light": False, "title_scale": 1.0, "caption_scale": 1.0, "grid": True, "chapter_label": True}
_STYLE_CACHE: list[Any] = [None, NEUTRAL_STYLE]


def active_style() -> dict[str, Any]:
    """The active theme's style (NEUTRAL_STYLE when no theme or an older theme without one is active). Cheap: called per frame."""
    raw = os.environ.get(ENV_STYLE)
    if raw != _STYLE_CACHE[0]:
        try:
            parsed = json.loads(raw) if raw else NEUTRAL_STYLE
        except ValueError:
            parsed = NEUTRAL_STYLE
        _STYLE_CACHE[:] = [raw, {**NEUTRAL_STYLE, **parsed, "grade": {**NEUTRAL_STYLE["grade"], **(parsed.get("grade") or {})}}]
    return _STYLE_CACHE[1]


RECENT_TO_AVOID = 5   # a new video's look differs from the workspace's last few


def recent_themes(root: Path, limit: int = RECENT_TO_AVOID) -> list[str]:
    """Themes of the most recently created projects under root/projects, newest first."""
    rows = []
    for p in (root / "projects").glob("*/topic.json"):
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if t.get("theme") and not t.get("fixture"):
            rows.append((str(t.get("created_at") or ""), p.stat().st_mtime, t["theme"]))
    rows.sort(reverse=True)
    return [r[2] for r in rows[:limit]]


def rotate_theme(root: Path, seed: str, recent: list[str] | None = None) -> str:
    """A theme for a new video when the customer did not pick one: never one of the recent looks (while others are left), varied by seed."""
    import hashlib

    themes = list_themes(root)
    if not themes:
        return DEFAULT_THEME
    avoid = recent_themes(root) if recent is None else recent
    pool = [t for t in themes if t not in avoid] or [t for t in themes if t != (avoid[0] if avoid else None)] or themes
    return pool[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(pool)]


def activate_from_env() -> bool:
    """Called in each spawned render worker: apply the theme the parent activated (no-op when none is active).
    The style needs nothing here: active_style() reads the inherited environment directly."""
    raw = os.environ.get(ENV_PALETTE)
    if not raw:
        return False
    _patch({k: tuple(v) for k, v in json.loads(raw).items()})
    return True


@contextmanager
def apply_theme(root: Path, theme_id: str, design: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    """design: the customer's own colours, fonts and layout on top of the look (core/design.py)."""
    from .design import themed

    theme = themed(load_theme(root, theme_id), design)
    palette = {k: tuple(v) for k, v in theme["palette"].items()}
    saved = _patch(palette)
    previous_env = os.environ.get(ENV_PALETTE)
    previous_style = os.environ.get(ENV_STYLE)
    os.environ[ENV_PALETTE] = json.dumps(palette)
    os.environ[ENV_STYLE] = json.dumps(theme.get("style") or NEUTRAL_STYLE)
    try:
        yield palette
    finally:
        if previous_style is None:
            os.environ.pop(ENV_STYLE, None)
        else:
            os.environ[ENV_STYLE] = previous_style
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
