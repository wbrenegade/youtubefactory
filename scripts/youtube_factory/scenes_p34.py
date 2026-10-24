"""Phase 3.4 compositions: render-only scene layouts selected by a visual plan.

These add layout variety (full-screen diagrams, close-ups, horizontal step flows, split
comparisons, a meter schematic, a vehicle map, full-screen warnings, minimal-text scenes)
without touching narration or on-screen wording. Every word drawn on a stage comes from the
scene's approved visual payload or from plan labels that the plan validator has matched
verbatim against that scene's approved text (phase3/visual_plan.py). Decorative drawings carry
no text. Current-flow dots (which imply a direction) are only used where the narration states
the direction; elsewhere a path is highlighted with a direction-free pulse.

Design coordinates are a 1728 x 632 grid (the "focus" stage) scaled to the actual stage.
"""

from __future__ import annotations

import math
import random
from typing import Any

from .gfx import (
    AMBER, BLUE, CYAN, DIM, GREEN, INK, MUTED, RED, STEEL, WHITE,
    Canvas, battery, check_mark, chip_icon, clamp01, cross_mark, current_dots, ease_in_out, gauge,
    key_icon, label_chip, lerp, magnifier_icon, mix, partial_polyline, pulley, pulse, ramp, relay_icon,
    rgba,
)
from .layout import Rect, fit_text
from .scenes_generic import ICONS, TONES, DataScene, draw_icon
from .scenes_v2 import CamKey

GRID_W, GRID_H = 1728.0, 632.0


class P34Scene(DataScene):
    layout = "focus"
    max_zoom = 1.05

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.p: dict[str, Any] = dict(self.visual.get("p34") or {})
        if self.p.get("tone") in TONES:
            self.accent = TONES[self.p["tone"]]
        self.kx, self.ky = self.W / GRID_W, self.H / GRID_H

    # design-grid helpers
    def X(self, x: float) -> float:
        return x * self.kx

    def Y(self, y: float) -> float:
        return y * self.ky

    def R(self, x0: float, y0: float, x1: float, y1: float) -> Rect:
        return Rect(self.X(x0), self.Y(y0), self.X(x1), self.Y(y1))

    def at(self, key: str, fallback: float) -> float:
        """Time the narrator reaches the plan cue `key` (fallback = fraction of speech)."""
        phrase = str((self.p.get("cues") or {}).get(key, "")).strip()
        t = self.T.cue(phrase, -1.0) if phrase else -1.0
        return max(0.2, t - 0.15) if t >= 0 else max(0.2, self.T.speech_end * fallback)

    def label(self, key: str, default: str = "") -> str:
        return str((self.p.get("labels") or {}).get(key, default))

    def draw_background(self, c: Canvas) -> None:
        c.rect((0, 0, self.W, self.H), fill=rgba((13, 19, 26)))
        step = 64
        for x in range(step // 2, int(self.W), step):
            for y in range(step // 2, int(self.H), step):
                c.circle(x, y, 1.6, fill=rgba((70, 92, 108), 0.28))

    def camera_keys(self) -> list[CamKey]:
        # gentle, continuous push; the renderer keeps visible labels inside the frame
        return [CamKey(0.0, self.full, 0.01), CamKey(0.4, self.full.inset(self.W * 0.03, self.H * 0.03), max(2.0, self.T.duration - 0.8))]


def glow_path(c: Canvas, pts: list[tuple[float, float]], color: tuple[int, int, int], t: float, alpha: float, width: float = 7) -> None:
    """Direction-free highlight of a conductor (no moving dots)."""
    if alpha <= 0.01 or len(pts) < 2:
        return
    c.line(pts, rgba(color, (0.10 + 0.14 * pulse(t, 0.8)) * alpha), width + 16)
    c.line(pts, rgba(color, 0.95 * alpha), width)


def ring(c: Canvas, x: float, y: float, r: float, color: tuple[int, int, int], t: float, alpha: float) -> None:
    if alpha <= 0.01:
        return
    c.circle(x, y, r + 5 * pulse(t, 1.1), outline=rgba(color, 0.9 * alpha), width=4)
    c.circle(x, y, r * 0.42, fill=rgba(color, alpha))


def battery_in(c: Canvas, box: Rect, **kw: Any) -> Rect:
    """Battery fitted (aspect ~1.75) and centered in box, leaving room for posts and +/- marks."""
    h = min(box.h * 0.78, box.w / 1.75)
    w = h * 1.75
    r = Rect(box.cx - w / 2, box.cy - h / 2 + h * 0.12, box.cx + w / 2, box.cy + h / 2 + h * 0.12)
    battery(c, r, **kw)
    return r


# ---------------------------------------------------------------- H: minimal text

class Minimal(P34Scene):
    """One large sentence + one icon. Text = visual.statement (+ optional visual.detail)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.icon = str(self.p.get("icon") or self.visual.get("icon", "magnifier"))
        statement = str(self.visual.get("statement", ""))
        detail = str(self.visual.get("detail", "")).strip() if self.p.get("show_detail", True) else ""
        self.cx, self.cy, self.r = W * 0.165, H * 0.5, min(H * 0.2, 118.0)
        self.tx = W * 0.31
        tw = W * 0.95 - self.tx
        self.st = fit_text(statement, family="display", max_width=tw, max_height=H * 0.4, max_size=92, min_size=64, max_lines=2)
        if not self.st.fits:  # prefer two big lines; fall back to three
            self.st = fit_text(statement, family="display", max_width=tw, max_height=H * 0.58, max_size=92, min_size=44, max_lines=3)
        self.dt = fit_text(detail, family="body_semibold", max_width=tw, max_height=H * 0.2, max_size=38, min_size=24, max_lines=2, variation="Regular", leading=0.98) if detail else None
        self.total = self.st.height + ((34 + self.dt.height) if self.dt else 0)
        self.ty = (H - self.total) / 2
        self.t_st = 0.45
        self.t_dt = max(self.t_st + 0.8, self.at("detail", 0.5)) if self.dt else 0.0

    def draw_static(self, c: Canvas) -> None:
        for k, a in ((2.3, 0.035), (1.8, 0.05), (1.4, 0.07)):
            c.circle(self.cx, self.cy, self.r * k, fill=rgba(self.accent, a))

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.2, 0.7)
        c.circle(self.cx, self.cy, self.r * 1.12 + 6 * pulse(t, 0.4), outline=rgba(self.accent, 0.45 * a), width=3)
        c.circle(self.cx, self.cy, self.r, fill=rgba((12, 18, 24), a), outline=rgba(self.accent, a), width=4)
        draw_icon(c, self.icon, self.cx, self.cy, self.r * 0.6, self.accent, alpha=a, t=t)
        sa = ramp(t, self.t_st, 0.6)
        if sa > 0:
            c.rect((self.tx - 40, self.ty + 4, self.tx - 30, self.ty + 4 + (self.total - 8) * ease_in_out(sa)), fill=rgba(self.accent, sa), radius=4)
            c.text_fitted(self.st, (self.tx, self.ty), rgba(INK, sa))
        if self.dt is not None:
            da = ramp(t, self.t_dt, 0.5)
            if da > 0:
                c.text_fitted(self.dt, (self.tx, self.ty + self.st.height + 34), rgba(MUTED, da))


# ---------------------------------------------------------------- G: full-screen warning

class FullWarning(P34Scene):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.accent = AMBER
        W, H = self.W, self.H
        self.icon_c = (W / 2, H * 0.25)
        self.ir = H * 0.13
        self.st = fit_text(str(self.visual.get("statement", "")), family="display", max_width=W * 0.84, max_height=H * 0.34, max_size=80, min_size=44, max_lines=2)
        detail = str(self.visual.get("detail", "")).strip()
        self.dt = fit_text(detail, family="body_semibold", max_width=W * 0.8, max_height=H * 0.16, max_size=36, min_size=24, max_lines=2, variation="Regular", leading=0.98) if detail else None
        self.sy = H * 0.45
        self.t_dt = max(1.4, self.at("detail", 0.45)) if self.dt else 0.0

    def draw_background(self, c: Canvas) -> None:
        W, H = self.W, self.H
        c.rect((0, 0, W, H), fill=rgba((22, 18, 12)))
        band, stripe = 30, 34
        for y0 in (0, H - band):
            c.rect((0, y0, W, y0 + band), fill=rgba((20, 16, 8)))
            for k in range(-2, int(W / stripe) + 4):
                x = k * stripe * 2
                c.polygon([(x, y0), (x + stripe, y0), (x + stripe - band, y0 + band), (x - band, y0 + band)], fill=rgba(AMBER, 0.75))
        c.rect((14, band + 12, W - 14, H - band - 12), outline=rgba(AMBER, 0.35), width=2, radius=18)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        cx, cy = self.icon_c
        a = ramp(t, 0.15, 0.5)
        r = self.ir * (0.9 + 0.1 * a) * (1 + 0.025 * pulse(t, 0.7))
        c.circle(cx, cy + r * 0.1, r * 1.3, fill=rgba(AMBER, 0.08 * a))
        draw_icon(c, "warning", cx, cy, r, AMBER, alpha=a)
        sa = ramp(t, 0.5, 0.5)
        if sa > 0:
            c.text_fitted(self.st, (self.W / 2 - self.st.width / 2, self.sy), rgba(INK, sa), align="center", box_width=self.st.width)
        if self.dt is not None:
            da = ramp(t, self.t_dt, 0.5)
            if da > 0:
                c.text_fitted(self.dt, (self.W / 2 - self.dt.width / 2, self.sy + self.st.height + 30), rgba((236, 214, 170), da), align="center", box_width=self.dt.width)

    def camera_keys(self) -> list[CamKey]:
        return [CamKey(0.0, self.full, 0.01), CamKey(0.4, self.full.inset(self.W * 0.015, self.H * 0.015), max(2.0, self.T.duration - 0.8))]


# ---------------------------------------------------------------- D: split comparison

class Versus(P34Scene):
    """Two large panels. Titles/items from visual.left/right (or plan titles/items, validated)."""

    layout = "wide"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        sides = [dict(self.visual.get("left") or {}), dict(self.visual.get("right") or {})]
        titles = self.p.get("titles") or [s.get("title", "") for s in sides]
        items = self.p.get("items") or [[str(x.get("text", x) if isinstance(x, dict) else x) for x in s.get("items", [])] for s in sides]
        self.tones = [TONES.get(str(self.p.get("tones", [None, None])[i] or sides[i].get("tone") or ("bad" if i == 0 else "good")), BLUE) for i in range(2)]
        self.art = list(self.p.get("art") or ["", ""])
        m, gap = 28.0, 96.0
        col_w = (W - 2 * m - gap) / 2
        self.panels = [Rect(m + i * (col_w + gap), m, m + i * (col_w + gap) + col_w, H - m) for i in range(2)]
        self.arts = [Rect(p.x0 + 30, p.y0 + 26, p.x1 - 30, p.y0 + p.h * 0.5) for p in self.panels]
        self.titles = [fit_text(str(x).upper(), family="display", max_width=col_w - 60, max_height=58, max_size=46, min_size=26, max_lines=1) for x in titles]
        self.items = [[fit_text(str(x), family="body_semibold", max_width=col_w - 130, max_height=64, max_size=32, min_size=22, max_lines=2, variation="Regular", leading=0.98) for x in col[:2]] for col in items]
        self.t_side = [self.at("left", 0.08), max(self.at("left", 0.08) + 0.8, self.at("right", 0.45))]
        self.t_items = []
        for i in range(2):
            cues = list((self.p.get("item_cues") or [[], []])[i])
            self.t_items.append([max(self.t_side[i] + 0.4 * (k + 1), self.at_phrase(cues[k]) if k < len(cues) else 0.0) for k in range(len(self.items[i]))])
        # optional lead: the approved visual.detail, shown large until the panels arrive
        lead = str(self.visual.get("detail", "")).strip() if self.p.get("lead") == "detail" else ""
        self.lead = fit_text(lead, family="display", max_width=W * 0.8, max_height=H * 0.4, max_size=64, min_size=36, max_lines=2) if lead else None

    def at_phrase(self, phrase: str) -> float:
        t = self.T.cue(phrase, -1.0) if phrase else -1.0
        return max(0.2, t - 0.15) if t >= 0 else 0.0

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        cx = self.W / 2
        if self.lead is not None and t < self.t_side[0] - 0.05:
            la = ramp(t, 0.3, 0.5) * (1 - ramp(t, self.t_side[0] - 0.55, 0.45))
            if la > 0.01:
                c.text_fitted(self.lead, (cx - self.lead.width / 2, self.H / 2 - self.lead.height / 2), rgba(INK, la), align="center", box_width=self.lead.width)
            return
        dv = ramp(t, self.t_side[0] - 0.3, 0.6)
        c.line(partial_polyline([(cx, self.H / 2), (cx, self.H * 0.1)], dv) or [(cx, self.H / 2)] * 2, rgba(DIM, 0.6), 2, joint=None)
        c.line(partial_polyline([(cx, self.H / 2), (cx, self.H * 0.9)], dv) or [(cx, self.H / 2)] * 2, rgba(DIM, 0.6), 2, joint=None)
        c.circle(cx, self.H / 2, 16 + 3 * pulse(t, 0.5), fill=rgba((16, 22, 29), dv), outline=rgba(STEEL, 0.9 * dv), width=3)
        for i in range(2):
            p, tone = self.panels[i], self.tones[i]
            a = ramp(t, self.t_side[i], 0.5)
            if a <= 0:
                if self.lead is None:
                    c.rect(p.tuple(), outline=rgba(DIM, 0.35), width=2, radius=22)
                continue
            c.rect(p.tuple(), fill=rgba(mix((15, 21, 28), tone, 0.06), a), outline=rgba(tone, 0.85 * a), width=3, radius=22)
            self.draw_art(c, self.art[i], self.arts[i], t, a, tone, self.t_side[i], self.t_items[i][0] if self.t_items[i] else self.t_side[i] + 1.2)
            ty = self.arts[i].y1 + 18
            title = self.titles[i]
            c.text_fitted(title, (p.cx - title.width / 2, ty), rgba(INK, a), align="center", box_width=title.width)
            y = ty + title.height + 26
            for k, fitted in enumerate(self.items[i]):
                ia = ramp(t, self.t_items[i][k], 0.45) * a
                if ia > 0:
                    icon = "cross" if tone == RED else ("warning" if tone == AMBER else "check")
                    draw_icon(c, icon, p.x0 + 62, y + fitted.line_height / 2 + 2, 22, tone, alpha=ia)
                    c.text_fitted(fitted, (p.x0 + 100, y), rgba(INK, ia))
                y += fitted.height + 18

    def draw_art(self, c: Canvas, art: str, box: Rect, t: float, a: float, tone: tuple[int, int, int], t0: float, t_mark: float) -> None:
        if art == "battery_low":
            battery_in(c, box, level=0.16 + 0.02 * math.sin(t * 2), level_color=AMBER, show_cells=False, alpha=a)
        elif art == "battery_good_fail":
            r = battery_in(c, box, level=0.9, level_color=GREEN, show_cells=False, alpha=a)
            ma = ramp(t, t_mark, 0.4) * a
            if ma > 0:
                c.rect(r.inset(-10).tuple(), outline=rgba(RED, ma * (0.5 + 0.5 * pulse(t, 1.0))), width=4, radius=18)
                cross_mark(c, r.x1 + 4, r.y0 - 6, 26, RED, alpha=ma)
        elif art in ("gauge_low", "gauge_high"):
            rad = min(box.h * 0.48, box.w * 0.3)
            target = 0.16 if art == "gauge_low" else 0.84
            v = lerp(0.0, target, ease_in_out(ramp(t, t0 + 0.2, 1.4))) + 0.012 * math.sin(t * 5)
            gauge(c, (box.cx, box.cy + rad * 0.12), rad, value=v, title="", zones=[(0.0, 0.34, GREEN), (0.34, 0.66, DIM), (0.66, 1.0, RED)], alpha=a)
        elif art == "key_off":
            key_icon(c, box.cx - box.w * 0.16, box.cy, min(70.0, box.h * 0.32), tone, alpha=a)
            draw_icon(c, "car", box.cx + box.w * 0.2, box.cy, min(84.0, box.h * 0.38), STEEL, alpha=a, t=t)
        elif art == "engine_running":
            rad = min(box.h * 0.36, 80.0)
            pulley(c, box.cx - box.w * 0.18, box.cy, rad, t * 5.0, STEEL, alpha=a)
            gauge(c, (box.cx + box.w * 0.2, box.cy + rad * 0.1), rad, value=0.55 + 0.03 * math.sin(t * 3), title="", zones=[(0.0, 1.0, DIM)], alpha=a)
        else:
            draw_icon(c, str(art or "magnifier"), box.cx, box.cy, min(box.h * 0.4, 80.0), tone, alpha=a, t=t)


# ---------------------------------------------------------------- C: horizontal step flow

class StepFlow(P34Scene):
    """Tiles left -> right joined by arrows that draw on. Items = visual.nodes or visual.steps."""

    layout = "wide"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        raw = self.visual.get("steps") or self.visual.get("nodes") or []
        self.items = [{"title": str(s.get("title", s.get("text", ""))), "detail": str(s.get("detail", ""))} for s in raw][:4]
        n = max(1, len(self.items))
        m, gap = 24.0, 88.0
        tw = (W - 2 * m - (n - 1) * gap) / n
        self.tiles = [Rect(m + i * (tw + gap), H * 0.07, m + i * (tw + gap) + tw, H * 0.93) for i in range(n)]
        self.icons = [str(x) for x in (self.p.get("icons") or [])] + ["check"] * n
        cues = list(self.p.get("item_cues") or [])
        self.times = self.reveal_times([{"cue": cues[i] if i < len(cues) else ""} for i in range(n)], start=0.5)
        self.layouts = []
        for tile, item in zip(self.tiles, self.items):
            title = fit_text(item["title"].upper(), family="display", max_width=tile.w - 56, max_height=tile.h * 0.3, max_size=40, min_size=24, max_lines=3, variation="SemiBold")
            detail = fit_text(item["detail"], family="body", max_width=tile.w - 56, max_height=tile.h * 0.2, max_size=28, min_size=18, max_lines=2, variation="Regular", leading=1.0) if item["detail"] else None
            self.layouts.append((title, detail))

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        n = len(self.tiles)
        for i, (tile, (title, detail)) in enumerate(zip(self.tiles, self.layouts)):
            if i > 0:
                prev = self.tiles[i - 1]
                path = [(prev.x1 + 12, prev.cy), (tile.x0 - 16, tile.cy)]
                grow = ramp(t, self.times[i] - 0.45, 0.4)
                pts = partial_polyline(path, grow)
                if len(pts) >= 2:
                    c.line(pts, rgba(STEEL), 6)
                    if grow >= 0.98:
                        x = tile.x0 - 10
                        c.polygon([(x - 20, tile.cy - 15), (x - 20, tile.cy + 15), (x, tile.cy)], fill=rgba(STEEL))
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                c.rect(tile.tuple(), outline=rgba(DIM, 0.35), width=2, radius=20)
                continue
            active = self.times[i] <= t < (self.times[i + 1] if i + 1 < n else 1e9)
            edge = self.accent if active else mix(DIM, self.accent, 0.35)
            c.rect(tile.tuple(), fill=rgba(mix((15, 21, 28), self.accent, 0.10 if active else 0.0), a), outline=rgba(edge, a), width=4 if active else 2, radius=20)
            c.circle(tile.x0 + 46, tile.y0 + 46, 24, fill=rgba(edge, a))
            c.text(str(i + 1), (tile.x0 + 46, tile.y0 + 47), 26, rgba((8, 14, 18), a), anchor="mm", register=False)
            icon_r = min(62.0, tile.h * 0.13)
            draw_icon(c, self.icons[i], tile.cx, tile.y0 + tile.h * 0.28, icon_r, self.accent if active else STEEL, alpha=a, t=t)
            ty = tile.y0 + tile.h * 0.48
            c.text_fitted(title, (tile.cx - title.width / 2, ty), rgba(INK, a), align="center", box_width=title.width)
            if detail is not None:
                c.text_fitted(detail, (tile.cx - detail.width / 2, ty + title.height + 18), rgba(MUTED, a), align="center", box_width=detail.width)


# ---------------------------------------------------------------- E: meter connection schematic

class MeterSchematic(P34Scene):
    """Battery post -> red meter lead -> meter -> black lead -> removed cable (as narrated).

    No numbers on the meter display; the conductive path is highlighted without direction."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.batt = self.R(620, 360, 1100, 570)
        b = self.batt
        post_w = b.w * 0.11
        self.neg = (b.x0 + b.w * 0.16 + post_w / 2, b.y0 - b.h * 0.1)
        self.pos = (b.x1 - b.w * 0.16 - post_w / 2, b.y0 - b.h * 0.1)
        self.meter = self.R(380, 30, 640, 276)
        m = self.meter
        self.jack_black = (m.x0 + m.w * 0.3, m.y1 - 26)
        self.jack_red = (m.x0 + m.w * 0.7, m.y1 - 26)
        self.lifted = (self.X(500), self.Y(372))
        self.t_saver = 0.3
        self.t_lift = self.at("lift", 0.3)
        self.t_red = max(self.t_lift + 0.9, self.at("red", 0.5))
        self.t_black = max(self.t_red + 0.8, self.at("black", 0.7))
        self.t_flow = max(self.t_black + 0.8, self.at("flow", 0.85))
        self.t_saver_end = max(self.t_saver + 1.0, self.T.s(1, 0.0) - 0.3)

    def clamp_pos(self, t: float) -> tuple[float, float]:
        k = ease_in_out(ramp(t, self.t_lift, 1.0))
        x0, y0 = self.neg
        return (lerp(x0, self.lifted[0], k), lerp(y0 - 4, self.lifted[1], k) - math.sin(k * math.pi) * self.Y(40))

    def cable(self, t: float) -> list[tuple[float, float]]:
        ex, ey = self.clamp_pos(t)
        return [(0, self.Y(470)), (self.X(300), self.Y(470)), (ex - self.X(90), ey), (ex, ey)]

    def red_lead(self) -> list[tuple[float, float]]:
        jx, jy = self.jack_red
        px, py = self.neg
        return [(jx, jy), (jx, self.Y(316)), (px, self.Y(316)), (px, py - 6)]

    def black_lead(self) -> list[tuple[float, float]]:
        jx, jy = self.jack_black
        lx, ly = self.lifted
        return [(jx, jy), (jx, ly - self.Y(52)), (lx, ly - self.Y(52)), (lx, ly - 14)]

    def draw_static(self, c: Canvas) -> None:
        px, py = self.pos
        c.line([(px, py), (px, self.Y(300)), (self.W, self.Y(300))], rgba((150, 60, 66), 0.75), 12)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        battery(c, self.batt, level=0.55, level_color=GREEN, show_cells=False)
        flow = ramp(t, self.t_flow, 0.6)
        # removed cable
        cab = self.cable(t)
        c.line(cab, rgba((16, 18, 20)), 16)
        c.line(cab, rgba((60, 66, 72)), 12)
        ex, ey = cab[-1]
        c.circle(ex, ey, 16, fill=rgba((40, 44, 48)), outline=rgba(STEEL), width=4)
        c.circle(ex, ey, 6, fill=rgba((13, 19, 26)))
        # meter body (no numeric display)
        m = self.meter
        c.rect(m.tuple(), fill=rgba((34, 36, 26)), outline=rgba(AMBER), width=3, radius=18)
        lcd = Rect(m.x0 + 22, m.y0 + 22, m.x1 - 22, m.y0 + m.h * 0.34)
        c.rect(lcd.tuple(), fill=rgba((14, 20, 12)), radius=8)
        bars = 10
        for k in range(bars):
            bx = lcd.x0 + 14 + k * (lcd.w - 28) / bars
            on = flow > 0 and (k + 0.5) / bars <= 0.25 + 0.5 * flow + 0.04 * math.sin(t * 4 + k)
            c.rect((bx, lcd.cy - 8, bx + (lcd.w - 28) / bars - 6, lcd.cy + 8), fill=rgba(GREEN if on else (40, 52, 36), 0.9), radius=2)
        dial = (m.cx, m.y0 + m.h * 0.6)
        c.circle(*dial, m.w * 0.17, fill=rgba((22, 24, 18)), outline=rgba(STEEL), width=3)
        c.line([dial, (dial[0] + m.w * 0.12, dial[1] - m.w * 0.06)], rgba(INK), 5)
        for (jx, jy), col in ((self.jack_black, (30, 30, 30)), (self.jack_red, RED)):
            c.circle(jx, jy, 13, fill=rgba(col), outline=rgba(STEEL), width=3)
        # leads draw on as narrated
        ra = ramp(t, self.t_red, 0.9)
        red = partial_polyline(self.red_lead(), ra)
        if len(red) >= 2:
            c.line(red, rgba(RED), 7)
        ba = ramp(t, self.t_black, 0.9)
        black = partial_polyline(self.black_lead(), ba)
        if len(black) >= 2:
            c.line(black, rgba((10, 10, 10)), 9)
            c.line(black, rgba((70, 70, 76)), 5)
        if flow > 0:
            glow_path(c, self.red_lead(), GREEN, t, flow, width=4)
            glow_path(c, self.black_lead(), GREEN, t, flow, width=4)
            c.rect(m.inset(-8).tuple(), outline=rgba(GREEN, flow * (0.5 + 0.4 * pulse(t, 0.8))), width=3, radius=22)
        # labels: verbatim phrases from this scene's approved narration
        if self.t_saver - 0.05 <= t < self.t_saver_end:
            sa = ramp(t, self.t_saver, 0.4)
            label_chip(c, self.label("saver"), (self.X(1420), self.Y(560)), size=22, edge=AMBER, alpha=sa, appear=self.t_saver)
        label_chip(c, self.label("meter"), (m.x1 + self.X(78), m.y0 + m.h * 0.4), size=24, edge=AMBER)
        if t >= self.t_red:
            a = ramp(t, self.t_red, 0.4)
            label_chip(c, self.label("red"), (self.X(880), self.Y(262)), size=22, edge=RED, alpha=a, appear=self.t_red)
            chip = label_chip(c, self.label("post"), (self.X(860), self.Y(470)), size=22, edge=RED, alpha=a, appear=self.t_red)
            px, py = self.neg
            c.line(partial_polyline([(chip.x0, chip.cy), (px, chip.cy), (px, py + self.Y(30))], ramp(t, self.t_red + 0.2, 0.6)) or [(chip.x0, chip.cy)] * 2, rgba(RED, 0.8 * a), 2)
        if t >= self.t_black:
            a = ramp(t, self.t_black, 0.4)
            label_chip(c, self.label("black"), (self.X(220), self.Y(318)), size=22, edge=STEEL, alpha=a, appear=self.t_black)
            label_chip(c, self.label("cable"), (self.X(220), self.Y(552)), size=22, edge=STEEL, alpha=a, appear=self.t_black)


# ---------------------------------------------------------------- F: vehicle electrical map (top view)

class VehicleMap(P34Scene):
    """Top-view car silhouette with battery, alternator, engine block, starter and chassis ground.

    `mode` selects which connections are highlighted (as narrated):
      charging  - alternator -> battery positive side, connection points
      grounds   - battery connections, positive to starter, negatives to engine block and chassis
      drain     - current leaving the battery while parked (narration: "flowing from the battery")
    Labels sit in the cabin area, each with a leader line to its component."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        R = self.R
        self.mode = str(self.p.get("mode", "charging"))
        self.body = R(110, 40, 1640, 600)
        self.bay_x = self.X(1060)
        self.batt = R(1090, 140, 1290, 254)
        b = self.batt
        post_w = b.w * 0.11
        self.neg = (b.x0 + b.w * 0.16 + post_w / 2, b.y0 - b.h * 0.1)
        self.pos = (b.x1 - b.w * 0.16 - post_w / 2, b.y0 - b.h * 0.1)
        self.block = R(1330, 270, 1540, 470)
        self.alt = (self.X(1500), self.Y(186), self.Y(44))
        self.starter = R(1236, 382, 1312, 456)
        self.ground = (self.X(1110), self.Y(520))
        Y = self.Y
        top = Y(104)
        self.w_alt = [(self.alt[0] - self.alt[2] * 0.7, self.alt[1] - self.alt[2] * 0.7), (self.alt[0] - self.alt[2] * 0.7, top), (self.pos[0], top), (self.pos[0], self.pos[1] - 6)]
        self.w_starter = [(self.X(1312), top), (self.X(1312), self.Y(340)), (self.starter.cx, self.Y(340)), (self.starter.cx, self.starter.y0)]
        lx = self.X(1066)
        self.w_neg = [(self.neg[0], self.neg[1] - 6), (self.neg[0], top), (lx, top), (lx, self.Y(500)), (self.block.cx, self.Y(500)), (self.block.cx, self.block.y1)]
        self.w_chassis = [(lx, self.Y(500)), (lx, self.ground[1]), (self.ground[0] - self.X(30), self.ground[1])]
        self.w_drain = [(self.pos[0], self.pos[1] - 6), (self.pos[0], top), (self.X(1312), top), (self.X(1312), self.Y(80)), (self.X(1000), self.Y(80)), (self.X(1000), self.Y(320)), (self.X(640), self.Y(320))]
        cues = self.p.get("cues") or {}
        self.events = {k: self.at(k, f) for k, f in (("e1", 0.1), ("e2", 0.35), ("e3", 0.6), ("e4", 0.75), ("e5", 0.88)) if k in cues}
        prev = -1.0
        for k in sorted(self.events, key=self.events.get):  # keep reveals at least 0.5 s apart
            self.events[k] = max(self.events[k], prev + 0.5)
            prev = self.events[k]

    def ev(self, key: str, t: float, length: float = 0.5) -> float:
        return ramp(t, self.events[key], length) if key in self.events else 0.0

    def draw_static(self, c: Canvas) -> None:
        b = self.body
        # wheels (peeking out at the sides), body, glass, mirrors
        for wx in (b.x0 + b.w * 0.2, b.x0 + b.w * 0.8):
            for wy in (b.y0 - 26, b.y1 - 26):
                c.rect((wx - 90, wy, wx + 90, wy + 52), fill=rgba((8, 10, 12)), outline=rgba((70, 80, 90)), width=3, radius=14)
        c.rect(b.tuple(), fill=rgba((26, 35, 45)), outline=rgba((92, 120, 144)), width=4, radius=150)
        c.rect(b.inset(26).tuple(), outline=rgba((92, 120, 144), 0.25), width=2, radius=124)
        wx0 = self.X(870)
        c.polygon([(wx0, b.y0 + 70), (wx0 + self.X(150), b.y0 + 40), (wx0 + self.X(150), b.y1 - 40), (wx0, b.y1 - 70)], fill=rgba((40, 62, 82), 0.9))
        c.polygon([(self.X(300), b.y0 + 80), (self.X(380), b.y0 + 70), (self.X(380), b.y1 - 70), (self.X(300), b.y1 - 80)], fill=rgba((40, 62, 82), 0.75))
        c.rect((self.X(380), b.y0 + 70, wx0, b.y1 - 70), fill=rgba((30, 40, 52)), outline=rgba((92, 120, 144), 0.3), width=2, radius=30)
        for my in (b.y0 - 18, b.y1 - 6):
            c.rect((wx0 - 40, my, wx0 + 10, my + 24), fill=rgba((26, 35, 45)), outline=rgba((92, 120, 144)), width=3, radius=8)
        for hy in (b.y0 + 70, b.y1 - 110):
            c.rect((b.x1 - 46, hy, b.x1 - 14, hy + 40), fill=rgba((70, 76, 70)), radius=8)
        c.line([(self.bay_x, b.y0 + 30), (self.bay_x, b.y1 - 30)], rgba((92, 120, 144), 0.35), 2, joint=None)
        # components (drawn without labels)
        blk = self.block
        c.rect(blk.tuple(), fill=rgba((40, 48, 56)), outline=rgba(STEEL), width=3, radius=16)
        for k in range(4):
            cy = blk.y0 + blk.h * (0.2 + k * 0.2)
            c.circle(blk.cx, cy, blk.h * 0.07, outline=rgba(DIM), width=3)
        s = self.starter
        c.rect(s.tuple(), fill=rgba((34, 42, 50)), outline=rgba(STEEL), width=3, radius=s.w / 2)
        gx, gy = self.ground
        for k in range(3):
            w = 26 - k * 8
            c.line([(gx - w, gy + k * 9), (gx + w, gy + k * 9)], rgba(STEEL), 4, joint=None)
        c.line([(gx - self.X(30), gy), (gx, gy)], rgba(STEEL), 4, joint=None)
        # resting wiring
        for w in (self.w_alt, self.w_starter, self.w_neg, self.w_chassis):
            c.line(w, rgba(STEEL, 0.55), 5)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        ax, ay, ar = self.alt
        hot = self.mode == "charging"
        pulley(c, ax, ay, ar, t * 4.0, STEEL)
        level = 0.75
        if self.mode == "drain":
            level = lerp(0.82, 0.3, ease_in_out(clamp01((t - self.events.get("e2", 1.0)) / max(1.0, self.T.speech_end - self.events.get("e2", 1.0)))))
        battery(c, self.batt, level=level, level_color=mix(RED, GREEN, (level - 0.25) / 0.55), show_cells=False)
        if self.mode == "charging":
            self.charging(c, t)
        elif self.mode == "grounds":
            self.grounds(c, t)
        else:
            self.drain(c, t)
        del hot

    def leader(self, c: Canvas, chip: Rect, target: tuple[float, float], color: tuple[int, int, int], a: float) -> None:
        start = (chip.x1, chip.cy)
        pts = partial_polyline([start, (target[0] - self.X(40), start[1]), target], a)
        if len(pts) >= 2:
            c.line(pts, rgba(color, 0.8 * a), 2)
        if a >= 0.99:
            c.circle(target[0], target[1], 5, fill=rgba(color))

    def tag(self, c: Canvas, key: str, ev: str, row: int, target: tuple[float, float], color: tuple[int, int, int], t: float) -> None:
        if ev not in self.events or t < self.events[ev] - 0.05:
            return
        a = ramp(t, self.events[ev], 0.45)
        y = self.Y(118 + row * 96)
        chip = label_chip(c, self.label(key), (self.X(640), y), size=24, edge=color, alpha=a, appear=self.events[ev])
        self.leader(c, chip, target, color, ramp(t, self.events[ev] + 0.2, 0.6))

    def charging(self, c: Canvas, t: float) -> None:
        conn = self.ev("e1", t)
        posi = self.ev("e2", t)
        under = self.ev("e3", t)
        glow_path(c, self.w_alt, RED, t, max(conn, posi) * 0.9, width=6)
        ax, ay, ar = self.alt
        ring(c, self.pos[0], self.pos[1] - 4, 16, AMBER, t, conn)
        ring(c, self.w_alt[0][0], self.w_alt[0][1], 16, AMBER, t, conn)
        if under > 0:
            b = self.batt
            c.rect(b.inset(-10).tuple(), outline=rgba(AMBER, under * (0.5 + 0.4 * pulse(t, 0.9))), width=4, radius=18)
        self.tag(c, "connections", "e1", 0, (self.w_alt[0][0], self.w_alt[0][1]), AMBER, t)
        self.tag(c, "positive", "e2", 1, (self.X(1200), self.Y(104)), RED, t)
        self.tag(c, "under", "e3", 2, (self.batt.x0, self.batt.cy), AMBER, t)
        if "e4" in self.events:
            self.tag(c, "alternator", "e4", 3, (ax - ar, ay + ar * 0.2), CYAN, t)

    def grounds(self, c: Canvas, t: float) -> None:
        g = self.ev("e1", t)
        conn = self.ev("e2", t)
        st = self.ev("e3", t)
        blk = self.ev("e4", t)
        ch = self.ev("e5", t)
        ring(c, self.pos[0], self.pos[1] - 4, 15, GREEN, t, conn)
        ring(c, self.neg[0], self.neg[1] - 4, 15, GREEN, t, conn)
        glow_path(c, self.w_starter, RED, t, st, width=6)
        glow_path(c, [self.w_neg[0], self.w_neg[1], self.w_neg[2], self.w_neg[3]], CYAN, t, max(blk, ch), width=6)
        glow_path(c, self.w_neg[3:], CYAN, t, blk, width=6)
        glow_path(c, self.w_chassis, CYAN, t, max(ch, g * 0.6), width=6)
        if blk > 0:
            c.rect(self.block.inset(-8).tuple(), outline=rgba(CYAN, blk * (0.5 + 0.4 * pulse(t, 0.8))), width=4, radius=20)
        if st > 0:
            c.rect(self.starter.inset(-8).tuple(), outline=rgba(RED, st * (0.5 + 0.4 * pulse(t, 0.8))), width=4, radius=self.starter.w / 2 + 8)
        self.tag(c, "grounds", "e1", 0, (self.ground[0] - self.X(30), self.ground[1]), CYAN, t)
        self.tag(c, "connections", "e2", 1, (self.batt.x0, self.batt.y0 + 10), GREEN, t)
        self.tag(c, "starter", "e3", 2, (self.starter.x0, self.starter.cy), RED, t)
        self.tag(c, "block", "e4", 3, (self.block.x0, self.block.y0 + 30), CYAN, t)
        self.tag(c, "chassis", "e5", 4, (self.ground[0] - self.X(30), self.ground[1] - 12), CYAN, t)

    def drain(self, c: Canvas, t: float) -> None:
        ok = self.ev("e1", t)
        flow = self.ev("e4" if "e4" in self.events else "e2", t)
        inv = self.ev("e3", t)
        if ok > 0:
            check_mark(c, self.batt.x1 + 22, self.batt.y0 - 6, 22, GREEN, amount=ok, alpha=ok)
        if max(inv, flow) > 0:
            c.line(self.w_drain, rgba(AMBER, 0.35 * inv + 0.35 * flow), 5)
        if flow > 0:  # narration: current "continues flowing from the battery" -> dots leave the battery
            current_dots(c, self.w_drain, t, AMBER, speed=0.22, count=7, alpha=flow)
        if inv > 0:
            magnifier_icon(c, self.X(600) + 14 * math.sin(t * 1.4), self.Y(320), 34, CYAN, alpha=inv)
        self.tag(c, "ok", "e1", 0, (self.batt.x0, self.batt.y0 + self.Y(24)), GREEN, t)
        self.tag(c, "parked", "e2", 1, (self.batt.x0, self.batt.y1 - self.Y(24)), AMBER, t)
        self.tag(c, "drain", "e3", 3, (self.X(640), self.Y(352)), CYAN, t)


# ---------------------------------------------------------------- B: battery close-ups

class BatteryFocus(P34Scene):
    """Large battery close-up. mode: charge_cycle | voltage_scale | cutaway."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.mode = str(self.p.get("mode", "charge_cycle"))
        R = self.R
        if self.mode == "cutaway":
            self.batt = R(110, 130, 880, 540)
            items = list(self.visual.get("items", []))[:3]
            self.rows = [{"text": str(it.get("text", "")), "icon": str(it.get("icon", "check"))} for it in items]
            cues = list(self.p.get("item_cues") or [])
            self.row_t = self.reveal_times([{"cue": cues[i] if i < len(cues) else ""} for i in range(len(self.rows))], start=0.6)
            self.row_fits = [fit_text(r["text"], family="display", max_width=self.X(600), max_height=self.Y(120), max_size=38, min_size=24, max_lines=2, variation="SemiBold") for r in self.rows]
            self.t_vib = self.at("vibration", 0.05)
            self.t_shed = self.at("shed", 0.3)
            self.t_short = self.at("short", 0.5)
            rng = random.Random(5)
            self.flakes = [(rng.randrange(6), rng.random(), rng.uniform(0.5, 1.1), rng.uniform(2.5, 4.5)) for _ in range(54)]
        elif self.mode == "voltage_scale":
            self.batt = R(130, 160, 640, 450)
            self.scale = R(820, 44, 880, 596)
            self.y_hi, self.y_lo = self.Y(214), self.Y(338)
            self.t_show = 0.3
            self.t_hi = self.at("high", 0.4)
            self.t_lo = max(self.t_hi + 1.0, self.at("low", 0.7))
            self.t_rc = max(self.t_lo + 0.6, self.at("recharge", 0.85))
        else:
            self.batt = R(150, 150, 760, 500)
            self.t_charge = self.at("charge", 0.05)
            self.t_start = max(self.t_charge + 1.2, self.at("start", 0.25))
            self.t_dead = max(self.t_start + 1.0, self.at("dead", 0.4))
            self.t_swap = max(self.t_dead + 1.2, self.at("statement", 0.55))
            self.st = fit_text(str(self.visual.get("statement", "")), family="display", max_width=self.X(760), max_height=self.Y(300), max_size=76, min_size=40, max_lines=3)
            detail = str(self.visual.get("detail", "")).strip()
            self.dt = fit_text(detail, family="body_semibold", max_width=self.X(760), max_height=self.Y(110), max_size=36, min_size=24, max_lines=2, variation="Regular", leading=0.98) if detail else None

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        getattr(self, "_" + self.mode, self._charge_cycle)(c, t)

    # 001: charged tonight -> one normal start -> silence next morning
    def _charge_cycle(self, c: Canvas, t: float) -> None:
        up = ease_in_out(ramp(t, self.t_charge, 2.0))
        down = ease_in_out(ramp(t, self.t_dead, 1.6))
        level = lerp(lerp(0.22, 0.95, up), 0.08, down)
        col = mix(mix(AMBER, GREEN, up), RED, down)
        battery(c, self.batt, level=level, level_color=col, show_cells=False)
        b = self.batt
        charging = up > 0 and t < self.t_start
        if charging:
            draw_icon(c, "plug", b.cx, b.cy - b.h * 0.1, 52, GREEN, alpha=ramp(t, self.t_charge, 0.4) * (0.6 + 0.4 * pulse(t, 1.2)), t=t)
        sa = ramp(t, self.t_start, 0.4) * (1 - ramp(t, self.t_dead - 0.2, 0.4))
        if sa > 0:
            check_mark(c, b.cx, b.cy - b.h * 0.1, 46, GREEN, amount=ramp(t, self.t_start, 0.5), alpha=sa)
        da = ramp(t, self.t_dead + 0.4, 0.5)
        if da > 0:
            cross_mark(c, b.cx, b.cy - b.h * 0.1, 46, RED, alpha=da)
        # three moments (verbatim words), then the approved statement in the same space
        tx = self.X(880)
        if t < self.t_swap - 0.1:
            fade = 1 - ramp(t, self.t_swap - 0.6, 0.45)
            for i, (key, start, color, icon) in enumerate((("tonight", self.t_charge, GREEN, "plug"), ("tomorrow", self.t_start, GREEN, "check"), ("morning", self.t_dead, RED, "cross"))):
                a = ramp(t, start, 0.45) * fade
                if a <= 0.01:
                    continue
                y = self.Y(170 + i * 120)
                draw_icon(c, icon, tx + 34, y, 30, color, alpha=a)
                c.text(self.label(key), (tx + 90, y), 46, rgba(INK, a), variation="SemiBold", anchor="lm", appear=start)
        sa = ramp(t, self.t_swap, 0.6)
        if sa > 0:
            y = self.Y(316) - (self.st.height + ((28 + self.dt.height) if self.dt else 0)) / 2
            c.rect((tx - 34, y + 4, tx - 24, y + 4 + (self.st.height - 8) * ease_in_out(sa)), fill=rgba(self.accent, sa), radius=4)
            c.text_fitted(self.st, (tx, y), rgba(INK, sa))
            if self.dt is not None:
                da2 = ramp(t, self.t_swap + 1.0, 0.5)
                if da2 > 0:
                    c.text_fitted(self.dt, (tx, y + self.st.height + 28), rgba(MUTED, da2))

    # 006: state-of-charge scale (positions are schematic; only the approved numbers are printed)
    def _voltage_scale(self, c: Canvas, t: float) -> None:
        hi = ease_in_out(ramp(t, self.t_hi, 1.0))
        lo = ease_in_out(ramp(t, self.t_lo, 1.2))
        level = lerp(lerp(0.55, 0.95, hi), 0.3, lo)
        col = mix(mix(STEEL, GREEN, hi), AMBER, lo)
        battery(c, self.batt, level=level, level_color=col, show_cells=False)
        s = self.scale
        a = ramp(t, self.t_show, 0.5)
        c.rect(s.tuple(), fill=rgba((10, 14, 18), a), outline=rgba(DIM, a), width=2, radius=s.w / 2)
        ga = ramp(t, self.t_hi - 0.1, 0.5)
        if ga > 0:
            c.rect((s.x0 + 6, s.y0 + 6, s.x1 - 6, self.y_hi), fill=rgba(GREEN, 0.85 * ga), radius=(s.w - 12) / 2)
        la = ramp(t, self.t_lo - 0.1, 0.5)
        if la > 0:
            c.rect((s.x0 + 6, self.y_lo, s.x1 - 6, s.y1 - 6), fill=rgba(AMBER, 0.85 * la), radius=(s.w - 12) / 2)
        for y, aa in ((self.y_hi, ga), (self.y_lo, la)):
            if aa > 0:
                c.line([(s.x0 - 18, y), (s.x1 + 18, y)], rgba(INK, aa), 4, joint=None)
        my = lerp(lerp((s.y0 + s.y1) / 2, self.Y(130), hi), self.Y(470), lo)
        if hi > 0:
            mx = s.x0 - 22
            c.polygon([(mx - 26, my - 16), (mx - 26, my + 16), (mx, my)], fill=rgba(INK, ramp(t, self.t_hi, 0.4)))
        tx = s.x1 + self.X(60)
        if ga > 0:
            c.text(self.label("high_note"), (tx, self.y_hi - self.Y(64)), 28, rgba(MUTED, ga), variation="SemiBold", anchor="lm", appear=self.t_hi - 0.1)
            label_chip(c, self.label("high"), (tx + self.X(190), self.y_hi), size=30, edge=GREEN, alpha=ga, appear=self.t_hi - 0.1)
        if la > 0:
            label_chip(c, self.label("low"), (tx + self.X(160), self.y_lo), size=30, edge=AMBER, alpha=la, appear=self.t_lo - 0.1)
        ra = ramp(t, self.t_rc, 0.5)
        if ra > 0:
            draw_icon(c, "plug", tx + 34, self.y_lo + self.Y(96), 30, AMBER, alpha=ra * (0.7 + 0.3 * pulse(t, 1.0)), t=t)
            c.text(self.label("recharge"), (tx + 84, self.y_lo + self.Y(96)), 34, rgba(INK, ra), variation="SemiBold", anchor="lm", appear=self.t_rc)

    # 008: vibration / material shedding from the plates / a shorted cell
    def _cutaway(self, c: Canvas, t: float) -> None:
        vib = ramp(t, self.t_vib, 0.3) * (1 - ramp(t, self.t_vib + 1.8, 0.5))
        dx = math.sin(t * 38) * 4 * vib
        b = self.batt.offset(dx, 0)
        battery(c, b, level=0.4, level_color=AMBER, show_cells=True)
        inner = Rect(b.x0 + 16, b.y0 + b.h * 0.24, b.x1 - 16, b.y1 - b.h * 0.26)
        cell_w = inner.w / 6
        shed = clamp01((t - self.t_shed) / 3.0)
        for i in range(6):
            cx0 = inner.x0 + i * cell_w + 4
            pile = (inner.h - 20) * (0.06 + 0.1 * shed) * (1.9 if i == 3 else 1.0) * (1 if shed > 0 else 0)
            if pile > 0:
                c.rect((cx0 + 4, inner.y1 - 4 - pile, cx0 + cell_w - 12, inner.y1 - 4), fill=rgba((150, 120, 90), 0.9), radius=3)
        if shed > 0:
            for cell, phase, speed, r in self.flakes:
                f = (phase + (t - self.t_shed) * speed * 0.45) % 1.0
                x = inner.x0 + cell * cell_w + 10 + ((phase * 997) % 1.0) * (cell_w - 28)
                y = lerp(inner.y0 + 14, inner.y1 - 12, f)
                c.circle(x, y, r, fill=rgba((196, 160, 120), 0.85 * min(1.0, shed * 3)))
        sh = ramp(t, self.t_short, 0.5)
        if sh > 0:
            cx0 = inner.x0 + 3 * cell_w + 4
            c.rect((cx0 - 4, inner.y0 - 6, cx0 + cell_w - 4, inner.y1 + 6), outline=rgba(RED, sh * (0.55 + 0.45 * pulse(t, 1.4))), width=5, radius=8)
        x0 = self.X(980)
        for i, (row, fitted) in enumerate(zip(self.rows, self.row_fits)):
            a = ramp(t, self.row_t[i], 0.45)
            y = self.Y(130 + i * 150)
            if a <= 0:
                continue
            draw_icon(c, row["icon"], x0 + 36, y + self.Y(40), 30, AMBER if i < 2 else RED, alpha=a, t=t)
            c.text_fitted(fitted, (x0 + 96, y + self.Y(40) - fitted.height / 2), rgba(INK, a))


# ---------------------------------------------------------------- B: fuse panel close-up

class FusePanel(P34Scene):
    """Fuses checked one at a time; at the narrated moment the reading drops and that circuit is marked."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.panel = self.R(100, 50, 820, 590)
        self.rows, self.cols = 4, 6
        self.target = (1, 3)
        self.bar = self.R(900, 60, 960, 580)
        self.t_drop = self.at("drop", 0.2)
        self.t_id = max(self.t_drop + 1.0, self.at("identified", 0.45))
        self.t_inspect = max(self.t_id + 0.8, self.at("inspect", 0.6))
        names = list(self.p.get("inspect") or [])
        cues = list(self.p.get("inspect_cues") or [])
        self.insp = names[:4]
        self.insp_t = [max(self.t_inspect + 0.35 * i, (self.T.cue(cues[i], -1.0) - 0.15) if i < len(cues) and self.T.cue(cues[i], -1.0) >= 0 else 0.0) for i in range(len(self.insp))]
        self.icons = ["plug", "relay", "key", "chip"]

    def fuse_rect(self, r: int, k: int) -> Rect:
        p = self.panel.inset(self.X(40), self.Y(50))
        w, h = p.w / self.cols, p.h / self.rows
        return Rect(p.x0 + k * w + w * 0.22, p.y0 + r * h + h * 0.14, p.x0 + k * w + w * 0.78, p.y0 + r * h + h * 0.86)

    def draw_static(self, c: Canvas) -> None:
        p = self.panel
        c.rect(p.tuple(), fill=rgba((22, 28, 34)), outline=rgba(STEEL), width=3, radius=22)
        for r in range(self.rows):
            for k in range(self.cols):
                f = self.fuse_rect(r, k)
                c.rect(f.inset(-6).tuple(), fill=rgba((12, 16, 20)), radius=8)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        order = [(r, k) for r in range(self.rows) for k in range(self.cols)]
        stop = order.index(self.target)
        span = max(0.6, self.t_drop - 0.4)
        cursor = min(stop, int(clamp01(t / span) * stop)) if t < self.t_drop else stop
        lift = ease_in_out(ramp(t, self.t_drop, 0.6))
        for idx, (r, k) in enumerate(order):
            f = self.fuse_rect(r, k)
            is_target = (r, k) == self.target
            dy = -self.Y(26) * lift if is_target else 0.0
            col = mix((86, 96, 106), AMBER, lift) if is_target else (86, 96, 106)
            c.rect((f.x0, f.y0 + dy, f.x1, f.y1 + dy), fill=rgba(col), outline=rgba((140, 150, 160)), width=2, radius=6)
            c.line([(f.cx, f.y0 + 10 + dy), (f.cx, f.y1 - 10 + dy)], rgba((40, 44, 50)), 4, joint=None)
            if idx == cursor and t < self.t_drop + 0.6:
                c.rect(f.inset(-10).offset(0, dy).tuple(), outline=rgba(CYAN, 0.9), width=3, radius=10)
        idm = ramp(t, self.t_id, 0.5)
        if idm > 0:
            f = self.fuse_rect(*self.target)
            c.rect(f.inset(-12).offset(0, -self.Y(26)).tuple(), outline=rgba(AMBER, idm * (0.6 + 0.4 * pulse(t, 1.0))), width=4, radius=12)
        # reading (value region, no numbers): high, then a significant drop
        b = self.bar
        level = lerp(0.82, 0.18, ease_in_out(ramp(t, self.t_drop, 0.8))) + 0.01 * math.sin(t * 6)
        c.rect(b.tuple(), fill=rgba((10, 14, 18)), outline=rgba(DIM), width=2, radius=b.w / 2)
        c.rect((b.x0 + 6, b.y1 - 6 - (b.h - 12) * level, b.x1 - 6, b.y1 - 6), fill=rgba(mix(GREEN, AMBER, 1 - ramp(t, self.t_drop, 0.8))), radius=(b.w - 12) / 2)
        x0 = self.X(1030)
        if t >= self.t_drop:
            a = ramp(t, self.t_drop, 0.4)
            label_chip(c, self.label("drop"), (x0 + self.X(300), self.Y(110)), size=24, edge=GREEN, alpha=a, appear=self.t_drop)
        if t >= self.t_id:
            label_chip(c, self.label("identified"), (x0 + self.X(300), self.Y(186)), size=24, edge=AMBER, alpha=ramp(t, self.t_id, 0.4), appear=self.t_id)
        for i, name in enumerate(self.insp):
            a = ramp(t, self.insp_t[i], 0.45)
            if a <= 0:
                continue
            y = self.Y(290 + i * 82)
            icon = self.icons[i % len(self.icons)]
            if icon == "relay":
                relay_icon(c, x0 + 40, y, 24, closed=1.0, color=CYAN, alpha=a)
            elif icon == "chip":
                chip_icon(c, x0 + 40, y, 24, CYAN, alpha=a)
            elif icon == "key":
                c.rect((x0 + 20, y - 14, x0 + 60, y + 14), fill=rgba((12, 18, 24), a), outline=rgba(CYAN, a), width=3, radius=6)
                c.circle(x0 + 48, y, 7, fill=rgba(CYAN, a))
            else:
                c.line([(x0 + 10, y + 8), (x0 + 30, y - 8), (x0 + 50, y + 8), (x0 + 70, y - 8)], rgba(CYAN, a), 5)
            c.text(name, (x0 + 100, y), 34, rgba(INK, a), variation="SemiBold", anchor="lm", appear=self.insp_t[i])


# ---------------------------------------------------------------- B: alternator close-up

class AlternatorFocus(P34Scene):
    """Alternator with its wiring connector and harness; a magnifier checks each as narrated."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.body = self.R(330, 150, 820, 470)
        self.pul = (self.X(250), self.Y(310), self.Y(108))
        self.conn = self.R(840, 200, 940, 300)
        self.harness = [(self.X(940), self.Y(250)), (self.X(1080), self.Y(250)), (self.X(1180), self.Y(360)), (self.X(1400), self.Y(360)), (self.X(1540), self.Y(470)), (self.X(1728), self.Y(470))]
        self.t_conn = self.at("connectors", 0.25)
        self.t_harn = max(self.t_conn + 0.8, self.at("harness", 0.55))
        self.t_test = max(self.t_harn + 0.8, self.at("tested", 0.8))

    def draw_static(self, c: Canvas) -> None:
        b = self.body
        c.rect(b.tuple(), fill=rgba((34, 42, 50)), outline=rgba(STEEL), width=4, radius=b.h * 0.42)
        for k in range(9):
            x = b.x0 + b.w * (0.12 + k * 0.095)
            c.line([(x, b.y0 + 22), (x, b.y1 - 22)], rgba(DIM), 6, joint=None)
        c.rect((b.x0 - self.X(40), b.cy - self.Y(26), b.x0 + 6, b.cy + self.Y(26)), fill=rgba((44, 52, 60)), outline=rgba(STEEL), width=3, radius=8)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        pulley(c, *self.pul, t * 4.0, STEEL)
        cn = ramp(t, self.t_conn, 0.5)
        hn = ramp(t, self.t_harn, 0.5)
        for k, col in enumerate(((150, 60, 66), (60, 70, 80), (180, 150, 60))):
            off = (k - 1) * 9
            c.line([(x, y + off) for x, y in self.harness], rgba(col), 6)
        c.line(self.harness, rgba(CYAN, 0.18 * hn + 0.10 * hn * pulse(t, 0.8)), 44)
        cr = self.conn
        c.rect(cr.tuple(), fill=rgba((24, 30, 36)), outline=rgba(mix(STEEL, CYAN, cn)), width=4, radius=10)
        for k in range(3):
            c.rect((cr.x0 + 18 + k * 24, cr.y0 + 30, cr.x0 + 30 + k * 24, cr.y1 - 30), fill=rgba(mix(STEEL, CYAN, cn)), radius=3)
        if cn > 0:
            c.rect(cr.inset(-12).tuple(), outline=rgba(CYAN, cn * (0.5 + 0.4 * pulse(t, 1.0))), width=3, radius=14)
            label_chip(c, self.label("connectors"), (self.X(1110), self.Y(110)), size=26, edge=CYAN, alpha=cn, appear=self.t_conn)
            c.line(partial_polyline([(self.X(1110), self.Y(132)), (self.X(1110), self.Y(170)), (cr.cx, self.Y(170)), (cr.cx, cr.y0 - 12)], cn), rgba(CYAN, 0.8), 2)
        if hn > 0:
            label_chip(c, self.label("harness"), (self.X(1330), self.Y(560)), size=26, edge=CYAN, alpha=hn, appear=self.t_harn)
            c.line(partial_polyline([(self.X(1330), self.Y(538)), (self.X(1330), self.Y(380))], hn), rgba(CYAN, 0.8), 2)
        label_chip(c, self.label("alternator"), (self.body.cx, self.body.y1 + self.Y(60)), size=26, edge=STEEL)
        ta = ramp(t, self.t_test, 0.5)
        if ta > 0:
            path = [(cr.cx, cr.cy - self.Y(10)), (self.X(1180), self.Y(330)), (self.X(1450), self.Y(380))]
            k = (math.sin((t - self.t_test) * 0.9) + 1) / 2
            x, y = partial_polyline(path, k)[-1] if k > 0 else path[0]
            magnifier_icon(c, x, y - self.Y(60), 40, AMBER, alpha=ta)


# ---------------------------------------------------------------- A: charging-circuit path

class CircuitPath(P34Scene):
    """Alternator -- connection -- wire -- connection -- battery. Low-voltage gauge; connections flagged as narrated."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.alt_body = self.R(150, 200, 470, 420)
        self.pul = (self.X(150), self.Y(310), self.Y(80))
        self.batt = self.R(1180, 250, 1580, 480)
        b = self.batt
        post_w = b.w * 0.11
        self.pos = (b.x1 - b.w * 0.16 - post_w / 2, b.y0 - b.h * 0.1)
        self.c1 = (self.X(500), self.Y(250))
        self.wire = [self.c1, (self.X(500), self.Y(130)), (self.pos[0], self.Y(130)), (self.pos[0], self.pos[1] - 8)]
        self.g = (self.X(860), self.Y(400), self.Y(110))
        self.t_low = self.at("low", 0.05)
        self.t_conn = max(self.t_low + 1.0, self.at("connections", 0.4))
        self.t_goal = max(self.t_conn + 1.0, self.at("goal", 0.7))

    def draw_static(self, c: Canvas) -> None:
        a = self.alt_body
        c.rect(a.tuple(), fill=rgba((34, 42, 50)), outline=rgba(STEEL), width=4, radius=a.h * 0.4)
        for k in range(7):
            x = a.x0 + a.w * (0.2 + k * 0.1)
            c.line([(x, a.y0 + 20), (x, a.y1 - 20)], rgba(DIM), 5, joint=None)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        pulley(c, *self.pul, t * 4.0, STEEL)
        battery(c, self.batt, level=0.4, level_color=AMBER, show_cells=False)
        grow = ramp(t, 0.2, 1.2)
        pts = partial_polyline(self.wire, grow)
        if len(pts) >= 2:
            c.line(pts, rgba((150, 60, 66)), 9)
        conn = ramp(t, self.t_conn, 0.5)
        glow_path(c, self.wire, AMBER, t, conn * 0.6, width=4)
        for x, y in (self.c1, (self.pos[0], self.pos[1] - 6)):
            c.circle(x, y, 12, fill=rgba((60, 66, 72)), outline=rgba(STEEL), width=3)
        ring(c, self.c1[0], self.c1[1], 22, AMBER, t, conn)
        ring(c, self.pos[0], self.pos[1] - 6, 22, AMBER, t, conn)
        gx, gy, gr = self.g
        la = ramp(t, self.t_low, 0.6)
        if la > 0:
            v = lerp(0.5, 0.18, ease_in_out(ramp(t, self.t_low + 0.2, 1.2))) + 0.01 * math.sin(t * 5)
            gauge(c, (gx, gy), gr, value=v, title="", zones=[(0.0, 0.34, AMBER), (0.34, 1.0, DIM)], alpha=la)
            label_chip(c, self.label("low"), (gx, gy + gr + self.Y(52)), size=24, edge=AMBER, alpha=la, appear=self.t_low)
        label_chip(c, self.label("alternator"), (self.alt_body.cx, self.alt_body.y1 + self.Y(52)), size=24, edge=STEEL)
        if t >= self.t_conn:
            label_chip(c, self.label("connections"), (self.X(860), self.Y(60)), size=26, edge=AMBER, alpha=conn, appear=self.t_conn)
        ga = ramp(t, self.t_goal, 0.5)
        if ga > 0:
            k = (math.sin((t - self.t_goal) * 1.1 - math.pi / 2) + 1) / 2
            x = lerp(self.alt_body.cx, self.batt.cx, k)
            magnifier_icon(c, x, self.Y(220), 36, CYAN, alpha=ga)


# ---------------------------------------------------------------- A: three-cause diagram

class Triptych(P34Scene):
    """Three large tiles (approved bullet items), each with an animated code-drawn illustration."""

    layout = "wide"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.items = [{"text": str(it.get("text", "")), "icon": str(it.get("icon", "check"))} for it in list(self.visual.get("items", []))[:3]]
        n = max(1, len(self.items))
        m, gap = 24.0, 36.0
        tw = (W - 2 * m - (n - 1) * gap) / n
        self.tiles = [Rect(m + i * (tw + gap), H * 0.06, m + i * (tw + gap) + tw, H * 0.94) for i in range(n)]
        cues = list(self.p.get("item_cues") or [])
        self.times = self.reveal_times([{"cue": cues[i] if i < len(cues) else ""} for i in range(n)], start=0.8)
        self.fits = [fit_text(it["text"], family="display", max_width=tw - 60, max_height=H * 0.26, max_size=38, min_size=24, max_lines=2, variation="SemiBold") for it in self.items]
        self.tones = [RED, AMBER, CYAN]

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for i, (tile, item, fitted) in enumerate(zip(self.tiles, self.items, self.fits)):
            a = ramp(t, self.times[i], 0.5)
            if a <= 0:
                c.rect(tile.tuple(), outline=rgba(DIM, 0.35), width=2, radius=22)
                continue
            tone = self.tones[i % 3]
            c.rect(tile.tuple(), fill=rgba(mix((15, 21, 28), tone, 0.07), a), outline=rgba(tone, a), width=3, radius=22)
            c.circle(tile.x0 + 46, tile.y0 + 46, 24, fill=rgba(tone, a))
            c.text(str(i + 1), (tile.x0 + 46, tile.y0 + 47), 26, rgba((8, 14, 18), a), anchor="mm", register=False)
            art = Rect(tile.x0 + 40, tile.y0 + 40, tile.x1 - 40, tile.y0 + tile.h * 0.58)
            icon = item["icon"]
            if icon == "battery":
                battery_in(c, art, level=lerp(0.6, 0.3, clamp01((t - self.times[i]) / 4.0)), level_color=AMBER, show_cells=False, alpha=a)
            elif icon == "gauge":
                gauge(c, (art.cx, art.cy + 14), min(art.h * 0.5, 100.0), value=0.3 + 0.02 * math.sin(t * 3), title="", zones=[(0.0, 1.0, DIM)], alpha=a)
            else:
                draw_icon(c, icon, art.cx, art.cy, min(art.h * 0.42, 80.0), tone, alpha=a, t=t)
                c.circle(art.cx, art.cy, min(art.h * 0.42, 80.0) * 1.35 + 4 * pulse(t, 0.9), outline=rgba(tone, 0.5 * a), width=3)
            c.text_fitted(fitted, (tile.cx - fitted.width / 2, tile.y0 + tile.h * 0.66), rgba(INK, a), align="center", box_width=fitted.width)


P34_TYPES: dict[str, type[P34Scene]] = {
    "p34_minimal": Minimal,
    "p34_warning": FullWarning,
    "p34_versus": Versus,
    "p34_steps": StepFlow,
    "p34_meter": MeterSchematic,
    "p34_vehicle": VehicleMap,
    "p34_battery": BatteryFocus,
    "p34_fuses": FusePanel,
    "p34_alternator": AlternatorFocus,
    "p34_circuit": CircuitPath,
    "p34_triptych": Triptych,
}
P34_ICONS = ICONS
