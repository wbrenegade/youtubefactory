"""Data-driven scene types for long-form (Phase 3) videos.

Each scene reads its content from scene["visual"], so a storyboard can describe a new diagram
without new code. Reveals are keyed to narration cues exactly like the Phase 2 scenes.
All text is auto-fitted and registered so layout QC can verify fit, overlap and camera framing.
"""

from __future__ import annotations

import math
from typing import Any

from .gfx import (
    AMBER, BADGE_INK, BLUE, CYAN, DIM, GREEN, ICON_BODY, ICON_DARK, ICON_FILL, ICON_INK, INK, MUTED, NODE_FILL, PANEL, PANEL_ACTIVE,
    PANEL_ALT, RED, STEEL, WHITE,
    Canvas, battery, bulb_icon, calendar_icon, check_mark, chip_icon, clamp01, cross_mark,
    crystal_icon, gauge, key_icon, magnifier_icon, mix, partial_polyline, pulse, ramp,
    relay_icon, rgba, snowflake,
)
from .layout import Rect, fit_label, fit_text
from .scenes_v2 import CamKey, StageScene

TONES = {"bad": RED, "warn": AMBER, "good": GREEN, "info": CYAN, "neutral": BLUE}
ICONS = (
    "battery", "gauge", "wrench", "warning", "check", "cross", "clock", "snowflake", "bulb",
    "relay", "chip", "car", "key", "magnifier", "calendar", "dollar", "crystal", "plug",
)


def draw_icon(c: Canvas, name: str, cx: float, cy: float, r: float, color: tuple[int, int, int], alpha: float = 1.0, t: float = 0.0) -> None:
    if name == "battery":
        battery(c, Rect(cx - r * 1.1, cy - r * 0.6, cx + r * 1.1, cy + r * 0.75), level=0.55, level_color=color, show_cells=False, alpha=alpha)
    elif name == "gauge":
        gauge(c, (cx, cy), r * 0.95, value=0.55 + 0.05 * math.sin(t * 2), title="", zones=[(0, 0.4, RED), (0.4, 0.78, GREEN), (0.78, 1, AMBER)], alpha=alpha)
    elif name == "wrench":
        c.line([(cx - r * 0.6, cy + r * 0.6), (cx + r * 0.3, cy - r * 0.3)], rgba(color, alpha), r * 0.28)
        c.circle(cx + r * 0.42, cy - r * 0.42, r * 0.38, outline=rgba(color, alpha), width=r * 0.2)
        c.rect((cx + r * 0.38, cy - r * 0.95, cx + r * 0.95, cy - r * 0.38), fill=rgba(ICON_INK, alpha))
    elif name == "warning":
        pts = [(cx, cy - r), (cx + r * 1.05, cy + r * 0.8), (cx - r * 1.05, cy + r * 0.8)]
        c.polygon(pts, fill=rgba(AMBER, alpha))
        c.line([(cx, cy - r * 0.4), (cx, cy + r * 0.25)], rgba(ICON_INK, alpha), r * 0.2, joint=None)
        c.circle(cx, cy + r * 0.52, r * 0.12, fill=rgba(ICON_INK, alpha))
    elif name == "check":
        check_mark(c, cx, cy, r * 0.8, color, alpha=alpha)
    elif name == "cross":
        cross_mark(c, cx, cy, r * 0.8, color, alpha=alpha)
    elif name == "clock":
        c.circle(cx, cy, r * 0.85, fill=rgba(ICON_FILL, alpha), outline=rgba(color, alpha), width=4)
        a = t * 0.8
        c.line([(cx, cy), (cx + math.cos(a) * r * 0.6, cy + math.sin(a) * r * 0.6)], rgba(color, alpha), 4)
        c.line([(cx, cy), (cx, cy - r * 0.45)], rgba(INK, alpha), 5)
    elif name == "snowflake":
        snowflake(c, cx, cy, r * 0.85, color, alpha=alpha)
    elif name == "bulb":
        bulb_icon(c, cx, cy, r * 0.75, on=0.6 + 0.4 * pulse(t), alpha=alpha)
    elif name == "relay":
        relay_icon(c, cx, cy, r * 0.8, closed=1.0, color=color, alpha=alpha)
    elif name == "chip":
        chip_icon(c, cx, cy, r * 0.8, color, alpha=alpha)
    elif name == "car":
        c.polygon([(cx - r, cy + r * 0.3), (cx - r * 0.9, cy - r * 0.1), (cx - r * 0.45, cy - r * 0.25), (cx - r * 0.2, cy - r * 0.6), (cx + r * 0.45, cy - r * 0.6), (cx + r * 0.75, cy - r * 0.15), (cx + r, cy - r * 0.05), (cx + r, cy + r * 0.3)], fill=rgba(ICON_BODY, alpha), outline=rgba(color, alpha), width=3)
        for wx in (-0.55, 0.6):
            c.circle(cx + wx * r, cy + r * 0.33, r * 0.25, fill=rgba(ICON_DARK, alpha), outline=rgba(STEEL, alpha), width=3)
    elif name == "key":
        key_icon(c, cx - r * 0.2, cy, r * 0.8, color, alpha=alpha)
    elif name == "magnifier":
        magnifier_icon(c, cx, cy, r * 0.9, color, alpha=alpha)
    elif name == "calendar":
        calendar_icon(c, cx, cy, r * 0.75, color, alpha=alpha)
    elif name == "crystal":
        crystal_icon(c, cx, cy, r * 0.8, color, alpha=alpha)
    elif name == "dollar":
        c.circle(cx, cy, r * 0.85, fill=rgba(ICON_FILL, alpha), outline=rgba(color, alpha), width=4)
        c.text("$", (cx, cy + 2), int(r * 1.1), rgba(color, alpha), anchor="mm", register=False)
    elif name == "plug":
        c.rect((cx - r * 0.45, cy - r * 0.3, cx + r * 0.45, cy + r * 0.5), fill=rgba(ICON_FILL, alpha), outline=rgba(color, alpha), width=4, radius=6)
        for dx in (-0.2, 0.2):
            c.line([(cx + dx * r, cy - r * 0.3), (cx + dx * r, cy - r * 0.8)], rgba(color, alpha), 5, joint=None)
        c.line([(cx, cy + r * 0.5), (cx, cy + r * 0.95)], rgba(color, alpha), 5, joint=None)
    else:
        c.circle(cx, cy, r * 0.5, fill=rgba(color, alpha))


class DataScene(StageScene):
    """Shared helpers: visual payload, cue timing with even fallback spacing."""

    max_zoom = 1.06

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.visual: dict[str, Any] = dict(self.scene.get("visual") or {})
        self.accent = TONES.get(str(self.visual.get("tone", "neutral")), BLUE)

    def reveal_times(self, items: list[dict[str, Any]], start: float = 0.5) -> list[float]:
        n = max(1, len(items))
        end = max(start + 0.5, self.T.speech_end - 0.8)
        times = []
        for i, item in enumerate(items):
            fallback_t = start + (end - start) * i / n
            cue = str(item.get("cue", "")).strip()
            t = self.T.cue(cue, -1.0) if cue else -1.0
            times.append(max(0.3, t - 0.15) if t >= 0 else fallback_t)
        for i in range(1, len(times)):  # keep reveal order monotonic
            times[i] = max(times[i], times[i - 1] + 0.35)
        return times


class BulletList(DataScene):
    TEXT_X, SLIDE, SAFE_INSET = 136, 30, 10  # text offset inside a row, reveal slide distance, right-hand safety inset

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.items = list(self.visual.get("items", []))[:4]
        self.times = self.reveal_times(self.items)
        n = max(1, len(self.items))
        margin = 46
        row_h = min(150.0, (self.H - 2 * margin - (n - 1) * 22) / n)
        top = (self.H - (row_h * n + 22 * (n - 1))) / 2
        self.rows = [self.keep(f"row{i}", Rect(margin, top + i * (row_h + 22), self.W - margin, top + i * (row_h + 22) + row_h), "rows") for i in range(n)]
        text_w = self.W - 2 * margin - 150
        if self.scene.get("safe_text"):  # Phase 8.4 (generic): fit inside the row even while the row slides in by up to SLIDE px
            text_w = (self.W - 2 * margin) - self.TEXT_X - self.SLIDE - self.SAFE_INSET
        self.fits = [fit_label(str(it.get("text", "")), family="display", max_width=text_w, max_height=row_h - 24, max_size=40, min_size=26, max_lines=2, variation="SemiBold") for it in self.items]

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for i, (item, row, fitted) in enumerate(zip(self.items, self.rows, self.fits)):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                c.rect(row.tuple(), outline=rgba(DIM, 0.35), width=2, radius=18)
                continue
            active = self.times[i] <= t < (self.times[i + 1] if i + 1 < len(self.times) else 1e9)
            tone = TONES.get(str(item.get("tone", "")), self.accent)
            r = row.offset((1 - a) * self.SLIDE, 0)
            c.rect(r.tuple(), fill=rgba(mix(PANEL, PANEL_ACTIVE, 0.8 if active else 0.0), a), outline=rgba(tone if active else DIM, a), width=3 if active else 2, radius=18)
            draw_icon(c, str(item.get("icon", "check")), r.x0 + 70, r.cy, min(40, row.h * 0.32), tone, alpha=a, t=t)
            c.text_fitted(fitted, (r.x0 + self.TEXT_X, r.cy - fitted.height / 2), rgba(INK, a))

    def camera_keys(self) -> list[CamKey]:
        keys = [CamKey(0.0, self.full, 0.01)]
        for i, row in enumerate(self.rows):
            keys.append(CamKey(self.times[i] - 0.2, row.inset(-200, -160), 1.2))
        return keys


class Comparison(DataScene):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.sides = [dict(self.visual.get("left") or {}), dict(self.visual.get("right") or {})]
        gap, margin = 34, 40
        col_w = (self.W - 2 * margin - gap) / 2
        self.cols = [self.keep(f"col{i}", Rect(margin + i * (col_w + gap), margin, margin + i * (col_w + gap) + col_w, self.H - margin), "cols") for i in range(2)]
        self.titles = [fit_label(str(s.get("title", "")).upper(), family="display", max_width=col_w - 60, max_height=60, max_size=36, min_size=24, max_lines=1) for s in self.sides]
        self.items = [list(s.get("items", []))[:4] for s in self.sides]
        rows = max(1, max(len(x) for x in self.items))
        self.row_h = min(120.0, (self.H - 2 * margin - 120) / rows)
        self.item_fits = [[fit_label(str(it.get("text", it) if isinstance(it, dict) else it), family="body_semibold", max_width=col_w - 110, max_height=self.row_h - 16, max_size=32, min_size=22, max_lines=2, variation="Regular", leading=0.98) for it in col] for col in self.items]
        flat = [it if isinstance(it, dict) else {"text": it} for it in self.items[0] + self.items[1]]
        times = self.reveal_times([{"cue": ""}] * 0 + flat)
        self.times = [times[: len(self.items[0])], times[len(self.items[0]):]]
        self.title_times = [0.4, (self.times[1][0] - 0.4) if self.times[1] else 2.0]

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for k in range(2):
            side, col = self.sides[k], self.cols[k]
            tone = TONES.get(str(side.get("tone", "bad" if k == 0 else "good")), BLUE)
            a = ramp(t, self.title_times[k], 0.45)
            if a <= 0:
                c.rect(col.tuple(), outline=rgba(DIM, 0.35), width=2, radius=20)
                continue
            c.rect(col.tuple(), fill=rgba(PANEL, a), outline=rgba(tone, a), width=3, radius=20)
            c.rect((col.x0, col.y0, col.x1, col.y0 + 84), fill=rgba(mix(PANEL, tone, 0.25), a), radius=20)
            c.text_fitted(self.titles[k], (col.cx - self.titles[k].width / 2, col.y0 + 42 - self.titles[k].height / 2), rgba(INK, a))
            for i, fitted in enumerate(self.item_fits[k]):
                ia = ramp(t, self.times[k][i], 0.4) * a
                if ia <= 0:
                    continue
                y = col.y0 + 112 + i * self.row_h
                icon = "cross" if tone == RED else ("warning" if tone == AMBER else "check")
                draw_icon(c, icon, col.x0 + 46, y + self.row_h / 2 - 6, 24, tone, alpha=ia)
                c.text_fitted(fitted, (col.x0 + 86, y + (self.row_h - 12 - fitted.height) / 2), rgba(INK, ia))


class Checklist(DataScene):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.steps = list(self.visual.get("steps", []))[:5]
        n = max(1, len(self.steps))
        margin, gap = 40, 18
        # Phase 8.3 opt-in wrap mode (set by the generic card generator only; automotive cards never set it, so their layout is unchanged)
        self.wrap = bool(self.visual.get("wrap"))
        card_h = min(190.0 if self.wrap else 130.0, (self.H - 2 * margin - (n - 1) * gap) / n)
        top = (self.H - (card_h * n + gap * (n - 1))) / 2
        self.cards = [self.keep(f"step{i}", Rect(margin, top + i * (card_h + gap), self.W - margin, top + i * (card_h + gap) + card_h), "steps") for i in range(n)]
        self.times = self.reveal_times(self.steps)
        tw = self.W - 2 * margin - 200
        self.fits = []
        self.labels: list[str | None] = []
        if self.wrap:
            for i, s in enumerate(self.steps):
                self.fits.append(self._wrapped_step(s, i, n, tw, card_h))
            return
        for s in self.steps:
            self.labels.append(None)
            has_detail = bool(str(s.get("detail", "")).strip())
            title = fit_text(str(s.get("title", "")).upper(), family="display", max_width=tw, max_height=card_h * (0.48 if has_detail else 0.8), max_size=34, min_size=22, max_lines=1, variation="SemiBold")
            detail = fit_text(str(s.get("detail", "")), family="body", max_width=tw, max_height=card_h * 0.4, max_size=24, min_size=17, max_lines=1, variation="Regular") if has_detail else None
            self.fits.append((title, detail))

    def _wrapped_step(self, s: dict[str, Any], i: int, n: int, tw: float, card_h: float) -> tuple[Any, Any]:
        """Wrap mode: word-wrapped title (up to 2 lines, deterministic font fitting, no truncation). If the grounded sentence still
        cannot fit as a title, it moves into the body (up to 3 lines) under a neutral structural label that adds no factual meaning."""
        text = str(s.get("title", "")).strip()
        detail_text = str(s.get("detail", "")).strip()
        if not detail_text:
            title = fit_text(text.upper(), family="display", max_width=tw, max_height=card_h * 0.8, max_size=34, min_size=22, max_lines=2, variation="SemiBold")
            if title.fits:
                self.labels.append(None)
                return title, None
            label = "KEY POINT" if n == 1 else f"POINT {i + 1}"
            self.labels.append(label)
            title = fit_text(label, family="display", max_width=tw, max_height=card_h * 0.3, max_size=30, min_size=22, max_lines=1, variation="SemiBold")
            detail = fit_text(text, family="body", max_width=tw, max_height=card_h * 0.6, max_size=28, min_size=17, max_lines=3, variation="Regular", leading=1.05)
            return title, detail
        self.labels.append(None)
        title = fit_text(text.upper(), family="display", max_width=tw, max_height=card_h * 0.42, max_size=34, min_size=22, max_lines=2, variation="SemiBold")
        detail = fit_text(detail_text, family="body", max_width=tw, max_height=card_h * 0.5, max_size=26, min_size=17, max_lines=2, variation="Regular", leading=1.05)
        return title, detail

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for i, (card, (title, detail)) in enumerate(zip(self.cards, self.fits)):
            a = ramp(t, self.times[i] - 0.2, 0.45)
            if a <= 0:
                c.rect(card.tuple(), outline=rgba(DIM, 0.35), width=2, radius=16)
                continue
            done = t >= self.times[i] + 0.6
            edge = GREEN if done else CYAN
            r = card.offset((1 - a) * 36, 0)
            c.rect(r.tuple(), fill=rgba(PANEL_ALT, a), outline=rgba(edge, a), width=3 if not done else 2, radius=16)
            c.circle(r.x0 + 56, r.cy, min(28, card.h * 0.3), fill=rgba(edge, a))
            c.text(str(i + 1), (r.x0 + 56, r.cy + 1), int(min(30, card.h * 0.32)), rgba(BADGE_INK, a), anchor="mm")
            if self.wrap:  # vertically centered block: title (1-2 lines) then the body (wrapped)
                gap_px = 8 if detail is not None else 0
                block = title.height + gap_px + (detail.height if detail is not None else 0)
                y0 = r.cy - block / 2
                c.text_fitted(title, (r.x0 + 110, y0), rgba(INK if self.labels[i] is None else self.accent, a))
                if detail is not None:
                    c.text_fitted(detail, (r.x0 + 110, y0 + title.height + gap_px), rgba(INK if self.labels[i] else MUTED, a))
            elif detail is not None:
                c.text_fitted(title, (r.x0 + 110, r.cy - title.height - 2), rgba(INK, a))
                c.text_fitted(detail, (r.x0 + 110, r.cy + 6), rgba(MUTED, a))
            else:
                c.text_fitted(title, (r.x0 + 110, r.cy - title.height / 2), rgba(INK, a))
            if done:
                check_mark(c, r.x1 - 52, r.cy, min(26, card.h * 0.28), GREEN, amount=ramp(t, self.times[i] + 0.6, 0.35), alpha=a)

    def camera_keys(self) -> list[CamKey]:
        keys = [CamKey(0.0, self.full, 0.01)]
        if len(self.cards) > 2:
            keys.append(CamKey(self.times[0], Rect(0, 0, self.W, self.H * 0.7), 1.6))
            keys.append(CamKey(self.times[-1] - 0.5, Rect(0, self.H * 0.3, self.W, self.H), 1.6))
        return keys


class Flow(DataScene):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.nodes = list(self.visual.get("nodes", []))[:4]
        n = max(1, len(self.nodes))
        margin, gap = 44, 54
        node_h = min(120.0, (self.H - 2 * margin - (n - 1) * gap) / n)
        top = (self.H - (node_h * n + gap * (n - 1))) / 2
        w = self.W * 0.78
        self.boxes = [self.keep(f"node{i}", Rect((self.W - w) / 2, top + i * (node_h + gap), (self.W + w) / 2, top + i * (node_h + gap) + node_h), "flow") for i in range(n)]
        self.times = self.reveal_times(self.nodes)
        self.fits = [fit_label(str(nd.get("text", "")), family="display", max_width=w - 70, max_height=node_h - 20, max_size=36, min_size=22, max_lines=2, variation="SemiBold") for nd in self.nodes]

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for i, (box, fitted, node) in enumerate(zip(self.boxes, self.fits, self.nodes)):
            a = ramp(t, self.times[i], 0.45)
            if i > 0:
                prev = self.boxes[i - 1]
                path = [(prev.cx, prev.y1 + 6), (box.cx, box.y0 - 10)]
                grow = ramp(t, self.times[i] - 0.35, 0.35)
                pts = partial_polyline(path, grow)
                if len(pts) >= 2:
                    c.line(pts, rgba(STEEL), 5)
                    if grow >= 1:
                        c.polygon([(box.cx - 13, box.y0 - 22), (box.cx + 13, box.y0 - 22), (box.cx, box.y0 - 6)], fill=rgba(STEEL))
            if a <= 0:
                continue
            tone = TONES.get(str(node.get("tone", "")), self.accent if i < len(self.boxes) - 1 else GREEN)
            c.rect(box.tuple(), fill=rgba(NODE_FILL, a), outline=rgba(tone, a), width=3, radius=box.h / 2 if box.h < 90 else 22)
            c.text_fitted(fitted, (box.cx - fitted.width / 2, box.cy - fitted.height / 2), rgba(INK, a), align="center", box_width=fitted.width)

    def camera_keys(self) -> list[CamKey]:
        keys = [CamKey(0.0, self.full, 0.01)]
        for i, box in enumerate(self.boxes):
            keys.append(CamKey(self.times[i] - 0.2, box.inset(-220, -200), 1.3))
        keys.append(CamKey(self.times[-1] + 1.2, self.full, 1.6))
        return keys


class Callout(DataScene):
    STRUCTURAL_LABELS = ("KEY POINT", "MAIN IDEA", "TAKEAWAY")

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 60
        self.icon_y = self.H * 0.24
        self.label: str | None = None
        self.variant = str(self.visual.get("variant") or "A")
        if self.variant in ("B", "C", "D") and self._init_variant(margin):  # Phase 8.6 render-only variants (fall back to A if text cannot fit)
            return
        self.variant = "A"
        if self.visual.get("wrap"):  # Phase 8.5 (generic): long grounded sentence, wrapped; never truncated, never empty
            self._init_wrapped(margin)
            return
        self.statement = fit_text(str(self.visual.get("statement", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.36, max_size=64, min_size=34, max_lines=3)
        detail = str(self.visual.get("detail", "")).strip()
        self.detail = fit_text(detail, family="body_semibold", max_width=self.W - 2 * margin, max_height=self.H * 0.18, max_size=32, min_size=22, max_lines=2, variation="Regular", leading=0.98) if detail else None
        self.keep("icon", Rect(self.W / 2 - 70, self.icon_y - 70, self.W / 2 + 70, self.icon_y + 70), "callout")
        self.t_detail = self.reveal_times([{"cue": self.visual.get("detail_cue", "")}, {}], start=1.2)[0] if self.detail else 0

    VARIANT_LABEL = {"B": "KEY POINT", "D": "MAIN IDEA"}

    def _init_variant(self, margin: float) -> bool:
        """B: neutral label + rule on top, statement below. C: left accent bar, left-aligned statement.
        D: split layout, neutral label column | divider | statement. All text verbatim; returns False if it cannot fit."""
        text = str(self.visual.get("statement", "")).strip()
        detail = str(self.visual.get("detail", "")).strip()
        if not text:
            return False
        v = self.variant
        if v == "B":
            self.vlabel = fit_text(self.VARIANT_LABEL["B"], family="display", max_width=self.W - 2 * margin, max_height=50, max_size=34, min_size=26, max_lines=1)
            self.box = Rect(margin, self.H * 0.27, self.W - margin, self.H - 40)
            align = "center"
        elif v == "C":
            self.vlabel = None
            self.box = Rect(margin + 44, 60, self.W - margin, self.H - 50)
            align = "left"
        else:
            self.vlabel = fit_text(self.VARIANT_LABEL["D"], family="display", max_width=self.W * 0.26, max_height=110, max_size=40, min_size=26, max_lines=2)
            self.box = Rect(self.W * 0.36, 60, self.W - margin, self.H - 50)
            align = "left"
        self.align = align
        stmt_h = self.box.h * (0.66 if detail else 1.0)
        self.statement = fit_text(text, family="display", max_width=self.box.w, max_height=stmt_h, max_size=56, min_size=30, max_lines=6)
        self.detail = fit_text(detail, family="body_semibold", max_width=self.box.w, max_height=self.box.h - self.statement.height - 24, max_size=32,
                               min_size=22, max_lines=3, variation="Regular", leading=0.98) if detail else None
        if not self.statement.fits or (self.detail is not None and not self.detail.fits):
            return False
        block = self.statement.height + ((24 + self.detail.height) if self.detail else 0)
        self.vy = self.box.y0 + max(0.0, (self.box.h - block) / 2) if v != "B" else self.box.y0 + max(0.0, (self.box.h - block) / 2) * 0.5
        self.t_detail = 1.2 if self.detail else 0
        return True

    def _draw_variant(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.3, 0.5)
        sa = ramp(t, 0.6, 0.5)
        v = self.variant
        if v == "B":
            c.text_fitted(self.vlabel, (self.W / 2 - self.vlabel.width / 2, self.H * 0.12), rgba(self.accent, a), align="center", box_width=self.vlabel.width)
            c.line([(self.W / 2 - 90, self.H * 0.12 + self.vlabel.height + 22), (self.W / 2 + 90, self.H * 0.12 + self.vlabel.height + 22)], rgba(self.accent, a), 5)
        elif v == "C":
            c.line([(self.box.x0 - 30, self.box.y0 + 10), (self.box.x0 - 30, self.box.y1 - 10)], rgba(self.accent, a), 8)
        else:
            lx = 60
            c.text_fitted(self.vlabel, (lx, self.H / 2 - self.vlabel.height / 2), rgba(self.accent, a))
            c.line([(self.W * 0.33, 80), (self.W * 0.33, self.H - 80)], rgba(STEEL, 0.7 * a), 3)
        if self.align == "center":
            c.text_fitted(self.statement, (self.W / 2 - self.statement.width / 2, self.vy), rgba(INK, sa), align="center", box_width=self.statement.width)
            if self.detail is not None:
                c.text_fitted(self.detail, (self.W / 2 - self.detail.width / 2, self.vy + self.statement.height + 24), rgba(MUTED, ramp(t, self.t_detail, 0.5)),
                              align="center", box_width=self.detail.width)
        else:
            c.text_fitted(self.statement, (self.box.x0, self.vy), rgba(INK, sa))
            if self.detail is not None:
                c.text_fitted(self.detail, (self.box.x0, self.vy + self.statement.height + 24), rgba(MUTED, ramp(t, self.t_detail, 0.5)))

    def _init_wrapped(self, margin: float) -> None:
        text = str(self.visual.get("statement", "")).strip()
        y0 = self.icon_y + 100
        avail = self.H - 36 - y0
        self.statement = fit_text(text, family="display", max_width=self.W - 2 * margin, max_height=avail, max_size=56, min_size=34, max_lines=5)
        self.detail = None
        if not self.statement.fits:  # neutral structural label + the COMPLETE sentence as body text
            self.label = "KEY POINT"
            self.statement = fit_text(self.label, family="display", max_width=self.W - 2 * margin, max_height=60, max_size=40, min_size=30, max_lines=1)
            self.detail = fit_text(text, family="body_semibold", max_width=self.W - 2 * margin, max_height=avail - self.statement.height - 20,
                                   max_size=36, min_size=22, max_lines=6, variation="Regular", leading=1.02)
        self.wrap_y = y0
        self.keep("icon", Rect(self.W / 2 - 70, self.icon_y - 70, self.W / 2 + 70, self.icon_y + 70), "callout")
        self.t_detail = 1.0 if self.detail else 0

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        if self.variant != "A":
            self._draw_variant(c, t)
            return
        a = ramp(t, 0.3, 0.5)
        draw_icon(c, str(self.visual.get("icon", "magnifier")), self.W / 2, self.icon_y, 54, self.accent, alpha=a, t=t)
        c.circle(self.W / 2, self.icon_y, 86 + 6 * pulse(t, 0.5), outline=rgba(self.accent, 0.3 * a), width=3)
        if self.visual.get("wrap"):
            sa = ramp(t, 0.6, 0.5)
            y = self.wrap_y
            c.text_fitted(self.statement, (self.W / 2 - self.statement.width / 2, y), rgba(self.accent if self.label else INK, sa), align="center", box_width=self.statement.width)
            if self.detail is not None:
                c.text_fitted(self.detail, (self.W / 2 - self.detail.width / 2, y + self.statement.height + 20), rgba(INK, ramp(t, 1.0, 0.5)), align="center", box_width=self.detail.width)
            return
        y = self.H * 0.42
        sa = ramp(t, 0.6, 0.5)
        c.text_fitted(self.statement, (self.W / 2 - self.statement.width / 2, y), rgba(INK, sa), align="center", box_width=self.statement.width)
        if self.detail is not None:
            da = ramp(t, max(1.2, self.t_detail), 0.5)
            c.text_fitted(self.detail, (self.W / 2 - self.detail.width / 2, y + self.statement.height + 30), rgba(MUTED, da), align="center", box_width=self.detail.width)

    def camera_keys(self) -> list[CamKey]:
        return [CamKey(0.0, self.full, 0.01), CamKey(0.5, self.full.inset(self.W * 0.02, self.H * 0.02), max(2.0, self.T.duration - 1.0))]


class Warning(Callout):
    def __init__(self, *args: Any) -> None:
        self_visual = dict(args[0].get("visual") or {})
        self_visual.setdefault("icon", "warning")
        self_visual["tone"] = "warn"
        args = ({**args[0], "visual": self_visual},) + args[1:]
        super().__init__(*args)

    def draw_background(self, c: Canvas) -> None:
        super().draw_background(c)
        stripe = 26
        for k in range(-2, int(self.W / stripe) + 4):
            x = k * stripe * 2
            c.polygon([(x, 0), (x + stripe, 0), (x + stripe - 18, 18), (x - 18, 18)], fill=rgba(AMBER, 0.55))
            c.polygon([(x, self.H - 18), (x + stripe, self.H - 18), (x + stripe - 18, self.H), (x - 18, self.H)], fill=rgba(AMBER, 0.55))


GENERIC_TYPES: dict[str, type[StageScene]] = {
    "bullet_list": BulletList,
    "comparison": Comparison,
    "checklist": Checklist,
    "flow": Flow,
    "callout": Callout,
    "safety_warning": Warning,
}
