"""Deterministic, subtle motion for still images (section 16). Chosen from the scene id; never the same move twice in a row."""

from __future__ import annotations

import hashlib
from typing import Any

MOVES = ("push_in", "pan_right", "pull_out", "pan_left", "pan_up", "detail_crop", "pan_down")
MAX_ZOOM = 1.08   # at most 8% scale change across a scene
MAX_PAN = 0.04    # at most 4% of the frame


def choose(scene_id: str, previous: str | None, purpose: str = "") -> str:
    start = int(hashlib.sha256(scene_id.encode()).hexdigest(), 16) % len(MOVES)
    order = MOVES[start:] + MOVES[:start]
    if purpose in ("physical_component", "diagnostic_action") and "detail_crop" in order:
        order = ("detail_crop",) + tuple(m for m in order if m != "detail_crop")
    return next(m for m in order if m != previous)


MAX_SCALE = 1.6   # a theme's motion_scale is clamped to 0.5-1.6 (at most ~13% zoom, ~6% pan)


def _scale() -> float:
    from ..core.themes import active_style

    try:
        return max(0.5, min(MAX_SCALE, float(active_style().get("motion_scale") or 1.0)))
    except (TypeError, ValueError):
        return 1.0


def window(move: str, p: float) -> tuple[float, float, float]:
    """(zoom, dx, dy) at progress p in [0, 1]; dx/dy are fractions of the frame, eased. The active theme's motion_scale makes the
    moves gentler or livelier (1.0 = the original amounts)."""
    e = p * p * (3 - 2 * p)
    k = _scale()
    zoom = (MAX_ZOOM - 1.0) * k
    if move == "push_in":
        return 1.0 + zoom * e, 0.0, 0.0
    if move == "pull_out":
        return 1.0 + zoom - zoom * e, 0.0, 0.0
    if move == "detail_crop":
        return 1.0 + 0.5 * zoom + 0.5 * zoom * e, 0.0, 0.0
    pan = MAX_PAN * k
    z = 1.0 + pan * 2
    shift = pan * (2 * e - 1)
    return {"pan_right": (z, shift, 0.0), "pan_left": (z, -shift, 0.0), "pan_up": (z, 0.0, -shift), "pan_down": (z, 0.0, shift)}.get(move, (1.0, 0.0, 0.0))


def plan_motion(scenes: list[dict[str, Any]]) -> dict[str, str]:
    out, prev = {}, None
    for s in scenes:
        m = choose(s["scene_id"], prev, s.get("purpose", ""))
        out[s["scene_id"]] = m
        prev = m
    return out
