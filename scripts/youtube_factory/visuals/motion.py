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


def window(move: str, p: float) -> tuple[float, float, float]:
    """(zoom, dx, dy) at progress p in [0, 1]; dx/dy are fractions of the frame, eased."""
    e = p * p * (3 - 2 * p)
    if move == "push_in":
        return 1.0 + (MAX_ZOOM - 1.0) * e, 0.0, 0.0
    if move == "pull_out":
        return MAX_ZOOM - (MAX_ZOOM - 1.0) * e, 0.0, 0.0
    if move == "detail_crop":
        return 1.04 + 0.04 * e, 0.0, 0.0
    z = 1.0 + MAX_PAN * 2
    shift = MAX_PAN * (2 * e - 1)
    return {"pan_right": (z, shift, 0.0), "pan_left": (z, -shift, 0.0), "pan_up": (z, 0.0, -shift), "pan_down": (z, 0.0, shift)}.get(move, (1.0, 0.0, 0.0))


def plan_motion(scenes: list[dict[str, Any]]) -> dict[str, str]:
    out, prev = {}, None
    for s in scenes:
        m = choose(s["scene_id"], prev, s.get("purpose", ""))
        out[s["scene_id"]] = m
        prev = m
    return out
