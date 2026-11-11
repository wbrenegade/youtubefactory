"""Phase 7 reusable, domain-neutral scene types (data-driven, like scenes_generic).

Every visible string comes from scene["visual"], which the on-screen checks require to be grounded in the
scene's narration or cited evidence (numbers included). Layout rectangles are registered for layout QC.
Colors are read from module globals at draw time, so themes (core/themes.py) recolor them.
"""

from __future__ import annotations

import math
from typing import Any

from .gfx import AMBER, BLUE, CYAN, DIM, GREEN, INK, MUTED, PANEL, STEEL, Canvas, mix, ramp, rgba
from .layout import Rect, fit_label as fit_text
from .scenes_generic import Comparison, DataScene, Flow, draw_icon
from .scenes_v2 import CamKey



class Timeline(DataScene):
    """events: [{label (e.g. a year), text}] left to right along a line."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.events = list(self.visual.get("events", []))[:5]
        n = max(1, len(self.events))
        margin = 60
        self.y = self.H * 0.42
        self.xs = [margin + (self.W - 2 * margin) * (i + 0.5) / n for i in range(n)]
        col_w = (self.W - 2 * margin) / n - 16
        self.keep("axis", Rect(margin, self.y - 6, self.W - margin, self.y + 6), "timeline")
        self.labels = [fit_text(str(e.get("label", "")), family="display", max_width=col_w, max_height=56, max_size=40, min_size=22, max_lines=1) for e in self.events]
        self.texts = [fit_text(str(e.get("text", "")), family="body_semibold", max_width=col_w, max_height=self.H * 0.36, max_size=28, min_size=18, max_lines=4, variation="Regular", leading=0.98) for e in self.events]
        self.boxes = [self.keep(f"event{i}", Rect(x - col_w / 2, self.y + 36, x + col_w / 2, self.y + 36 + self.H * 0.36), "events") for i, x in enumerate(self.xs)]
        self.times = self.reveal_times(self.events)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        c.line([(self.xs[0] - 40, self.y), (self.xs[-1] + 40, self.y)], rgba(STEEL, ramp(t, 0.1, 0.5)), 5)
        for i, x in enumerate(self.xs):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                continue
            c.circle(x, self.y, 14, fill=rgba(self.accent, a))
            lab = self.labels[i]
            c.text_fitted(lab, (x - lab.width / 2, self.y - 30 - lab.height), rgba(INK, a), align="center", box_width=lab.width)
            txt = self.texts[i]
            c.text_fitted(txt, (x - txt.width / 2, self.y + 40), rgba(MUTED, a), align="center", box_width=txt.width)


class QuoteCard(DataScene):
    """quote + attribution. The quote must be verbatim narration/evidence (checked)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 90
        self.keep("quote", Rect(margin, self.H * 0.18, self.W - margin, self.H * 0.78), "quote")
        self.quote = fit_text("“" + str(self.visual.get("quote", "")).strip() + "”", family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.48, max_size=54, min_size=28, max_lines=5)
        attr = str(self.visual.get("attribution", "")).strip()
        self.attr = fit_text("— " + attr, family="body_semibold", max_width=self.W - 2 * margin, max_height=60, max_size=30, min_size=20, max_lines=1, variation="Regular") if attr else None

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.4, 0.6)
        c.rect((60, self.H * 0.16, 70, self.H * 0.8), fill=rgba(self.accent, a))
        q = self.quote
        c.text_fitted(q, (self.W / 2 - q.width / 2, self.H * 0.2), rgba(INK, a), align="center", box_width=q.width)
        if self.attr is not None:
            c.text_fitted(self.attr, (self.W / 2 - self.attr.width / 2, self.H * 0.2 + q.height + 28), rgba(MUTED, ramp(t, 1.2, 0.5)), align="center", box_width=self.attr.width)


class StatisticCard(DataScene):
    """value (with unit, quoted from evidence), label, optional detail."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 80
        self.keep("stat", Rect(margin, self.H * 0.14, self.W - margin, self.H * 0.86), "stat")
        self.value = fit_text(str(self.visual.get("value", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.34, max_size=120, min_size=48, max_lines=1)
        self.label = fit_text(str(self.visual.get("label", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.22, max_size=44, min_size=26, max_lines=2, variation="SemiBold")
        detail = str(self.visual.get("detail", "")).strip()
        self.detail = fit_text(detail, family="body", max_width=self.W - 2 * margin, max_height=self.H * 0.14, max_size=28, min_size=18, max_lines=2, variation="Regular") if detail else None

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.3, 0.5)
        y = self.H * 0.2
        c.text_fitted(self.value, (self.W / 2 - self.value.width / 2, y), rgba(self.accent, a), align="center", box_width=self.value.width)
        y += self.value.height + 24
        c.text_fitted(self.label, (self.W / 2 - self.label.width / 2, y), rgba(INK, ramp(t, 0.8, 0.5)), align="center", box_width=self.label.width)
        if self.detail is not None:
            c.text_fitted(self.detail, (self.W / 2 - self.detail.width / 2, y + self.label.height + 20), rgba(MUTED, ramp(t, 1.4, 0.5)), align="center", box_width=self.detail.width)


class IconGrid(DataScene):
    """items: [{text, icon}] in a grid of up to 6."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.items = list(self.visual.get("items", []))[:6]
        n = max(1, len(self.items))
        cols = 3 if n > 4 else 2 if n > 1 else 1
        rows = math.ceil(n / cols)
        margin, gap = 50, 26
        cw = (self.W - 2 * margin - (cols - 1) * gap) / cols
        ch = (self.H - 2 * margin - (rows - 1) * gap) / rows
        self.cells = [self.keep(f"cell{i}", Rect(margin + (i % cols) * (cw + gap), margin + (i // cols) * (ch + gap), margin + (i % cols) * (cw + gap) + cw, margin + (i // cols) * (ch + gap) + ch), "grid") for i in range(n)]
        self.fits = [fit_text(str(it.get("text", "")), family="body_semibold", max_width=cw - 40, max_height=ch * 0.42, max_size=32, min_size=18, max_lines=3, variation="Regular", leading=0.98) for it in self.items]
        self.times = self.reveal_times(self.items)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        for i, (cell, fitted, item) in enumerate(zip(self.cells, self.fits, self.items)):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                c.rect(cell.tuple(), outline=rgba(DIM, 0.35), width=2, radius=18)
                continue
            c.rect(cell.tuple(), fill=rgba(PANEL, a), outline=rgba(self.accent, a), width=2, radius=18)
            draw_icon(c, str(item.get("icon", "check")), cell.cx, cell.y0 + cell.h * 0.3, min(44, cell.h * 0.2), self.accent, alpha=a, t=t)
            c.text_fitted(fitted, (cell.cx - fitted.width / 2, cell.y0 + cell.h * 0.55), rgba(INK, a), align="center", box_width=fitted.width)


class SimpleChart(DataScene):
    """bars: [{label, value}] horizontal bar chart; values and labels must be grounded (checked)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.bars = [b for b in list(self.visual.get("bars", []))[:5] if isinstance(b, dict)]
        self.unit = str(self.visual.get("unit", ""))
        n = max(1, len(self.bars))
        margin = 60
        top = self.H * 0.16
        cap = str(self.visual.get("caption", "")).strip()
        self.caption = fit_text(cap, family="display", max_width=self.W - 2 * margin, max_height=60, max_size=34, min_size=22, max_lines=1, variation="SemiBold") if cap else None
        row_h = (self.H - top - margin) / n
        self.label_w = (self.W - 2 * margin) * 0.34
        self.rows = [self.keep(f"bar{i}", Rect(margin, top + i * row_h + 8, self.W - margin, top + (i + 1) * row_h - 8), "bars") for i in range(n)]
        self.labels = [fit_text(str(b.get("label", "")), family="body_semibold", max_width=self.label_w - 16, max_height=row_h - 20, max_size=28, min_size=16, max_lines=2, variation="Regular") for b in self.bars]
        vals = []
        for b in self.bars:
            try:
                vals.append(float(b.get("value", 0)))
            except (TypeError, ValueError):
                vals.append(0.0)
        self.values = vals
        self.vmax = max(vals) if vals and max(vals) > 0 else 1.0
        self.times = self.reveal_times(self.bars)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        if self.caption is not None:
            c.text_fitted(self.caption, (60, self.H * 0.05), rgba(INK, ramp(t, 0.2, 0.4)))
        for i, (row, lab, val) in enumerate(zip(self.rows, self.labels, self.values)):
            a = ramp(t, self.times[i], 0.5)
            if a <= 0:
                continue
            c.text_fitted(lab, (row.x0, row.cy - lab.height / 2), rgba(INK, a))
            x0 = row.x0 + self.label_w
            full = (row.x1 - x0 - 140) * val / self.vmax
            c.rect((x0, row.cy - row.h * 0.3, x0 + max(6, full * a), row.cy + row.h * 0.3), fill=rgba(self.accent, a), radius=8)
            num = f"{val:g}{(' ' + self.unit) if self.unit else ''}"
            c.text(num, (x0 + full * a + 14, row.cy), int(min(30, row.h * 0.4)), rgba(MUTED, a), anchor="lm", register=False)


class FullscreenHeadline(DataScene):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 70
        self.keep("headline", Rect(margin, self.H * 0.2, self.W - margin, self.H * 0.8), "headline")
        self.statement = fit_text(str(self.visual.get("statement", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.56, max_size=86, min_size=40, max_lines=4)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.3, 0.6)
        s = self.statement
        c.text_fitted(s, (self.W / 2 - s.width / 2, self.H / 2 - s.height / 2), rgba(INK, a), align="center", box_width=s.width)
        c.rect((self.W / 2 - 80, self.H / 2 + s.height / 2 + 24, self.W / 2 + 80, self.H / 2 + s.height / 2 + 32), fill=rgba(self.accent, a))


class Hierarchy(DataScene):
    """root + children: a two-level tree."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.children = list(self.visual.get("children", []))[:4]
        n = max(1, len(self.children))
        margin, gap = 44, 22
        rw = self.W * 0.5
        self.root_box = self.keep("root", Rect((self.W - rw) / 2, self.H * 0.08, (self.W + rw) / 2, self.H * 0.3), "tree")
        self.root_fit = fit_text(str(self.visual.get("root", "")), family="display", max_width=rw - 40, max_height=self.root_box.h - 20, max_size=40, min_size=22, max_lines=2, variation="SemiBold")
        cw = (self.W - 2 * margin - (n - 1) * gap) / n
        self.boxes = [self.keep(f"child{i}", Rect(margin + i * (cw + gap), self.H * 0.52, margin + i * (cw + gap) + cw, self.H * 0.9), "tree") for i in range(n)]
        self.fits = [fit_text(str(ch.get("text", ch) if isinstance(ch, dict) else ch), family="body_semibold", max_width=cw - 30, max_height=self.boxes[0].h - 24, max_size=30, min_size=17, max_lines=4, variation="Regular", leading=0.98) for ch in self.children]
        self.times = self.reveal_times([ch if isinstance(ch, dict) else {} for ch in self.children], start=1.0)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a0 = ramp(t, 0.3, 0.5)
        r = self.root_box
        c.rect(r.tuple(), fill=rgba(PANEL, a0), outline=rgba(self.accent, a0), width=3, radius=18)
        c.text_fitted(self.root_fit, (r.cx - self.root_fit.width / 2, r.cy - self.root_fit.height / 2), rgba(INK, a0), align="center", box_width=self.root_fit.width)
        for i, (box, fit) in enumerate(zip(self.boxes, self.fits)):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                continue
            c.line([(r.cx, r.y1), (r.cx, (r.y1 + box.y0) / 2), (box.cx, (r.y1 + box.y0) / 2), (box.cx, box.y0)], rgba(STEEL, a), 4)
            c.rect(box.tuple(), fill=rgba(PANEL, a), outline=rgba(CYAN, a), width=2, radius=16)
            c.text_fitted(fit, (box.cx - fit.width / 2, box.cy - fit.height / 2), rgba(INK, a), align="center", box_width=fit.width)


class LabeledDiagram(DataScene):
    """center + labels arranged around it (concept map). No invented parts: labels are grounded text."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.labels = list(self.visual.get("labels", []))[:6]
        n = max(1, len(self.labels))
        cw, chh = self.W * 0.34, self.H * 0.22
        self.center = self.keep("center", Rect((self.W - cw) / 2, (self.H - chh) / 2, (self.W + cw) / 2, (self.H + chh) / 2), "diagram")
        self.center_fit = fit_text(str(self.visual.get("center", "")), family="display", max_width=cw - 30, max_height=chh - 20, max_size=40, min_size=22, max_lines=2, variation="SemiBold")
        bw, bh = self.W * 0.26, self.H * 0.16
        rx, ry = self.W * 0.36, self.H * 0.34
        self.boxes, self.fits = [], []
        for i in range(n):
            ang = -math.pi / 2 + 2 * math.pi * i / n
            cx, cy = self.W / 2 + rx * math.cos(ang), self.H / 2 + ry * math.sin(ang)
            cx = min(max(cx, bw / 2 + 20), self.W - bw / 2 - 20)
            cy = min(max(cy, bh / 2 + 20), self.H - bh / 2 - 20)
            self.boxes.append(self.keep(f"label{i}", Rect(cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), "labels"))
            lab = self.labels[i]
            self.fits.append(fit_text(str(lab.get("text", lab) if isinstance(lab, dict) else lab), family="body_semibold", max_width=bw - 24, max_height=bh - 16, max_size=28, min_size=16, max_lines=3, variation="Regular", leading=0.98))
        self.times = self.reveal_times([lab if isinstance(lab, dict) else {} for lab in self.labels], start=0.9)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a0 = ramp(t, 0.3, 0.5)
        r = self.center
        for i, box in enumerate(self.boxes):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                continue
            c.line([(r.cx, r.cy), (box.cx, box.cy)], rgba(STEEL, 0.6 * a), 3)
        c.rect(r.tuple(), fill=rgba(PANEL, a0), outline=rgba(self.accent, a0), width=3, radius=22)
        c.text_fitted(self.center_fit, (r.cx - self.center_fit.width / 2, r.cy - self.center_fit.height / 2), rgba(INK, a0), align="center", box_width=self.center_fit.width)
        for i, (box, fit) in enumerate(zip(self.boxes, self.fits)):
            a = ramp(t, self.times[i], 0.45)
            if a <= 0:
                continue
            c.rect(box.tuple(), fill=rgba(PANEL, a), outline=rgba(CYAN, a), width=2, radius=14)
            c.text_fitted(fit, (box.cx - fit.width / 2, box.cy - fit.height / 2), rgba(INK, a), align="center", box_width=fit.width)


class MapCallout(DataScene):
    """place + detail with a location pin. Not a geographic map (no invented geography)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 70
        self.keep("pin", Rect(self.W / 2 - 60, self.H * 0.08, self.W / 2 + 60, self.H * 0.34), "map")
        self.place = fit_text(str(self.visual.get("place", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.2, max_size=64, min_size=30, max_lines=2)
        detail = str(self.visual.get("detail", "")).strip()
        self.detail = fit_text(detail, family="body_semibold", max_width=self.W - 2 * margin, max_height=self.H * 0.24, max_size=32, min_size=20, max_lines=3, variation="Regular") if detail else None

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, 0.3, 0.5)
        cx, cy, r = self.W / 2, self.H * 0.2, 40
        c.circle(cx, cy, r, fill=rgba(self.accent, a))
        c.polygon([(cx - r * 0.7, cy + r * 0.6), (cx + r * 0.7, cy + r * 0.6), (cx, cy + r * 2.0)], fill=rgba(self.accent, a))
        c.circle(cx, cy, r * 0.4, fill=rgba(PANEL, a))
        y = self.H * 0.42
        c.text_fitted(self.place, (self.W / 2 - self.place.width / 2, y), rgba(INK, ramp(t, 0.6, 0.5)), align="center", box_width=self.place.width)
        if self.detail is not None:
            c.text_fitted(self.detail, (self.W / 2 - self.detail.width / 2, y + self.place.height + 26), rgba(MUTED, ramp(t, 1.2, 0.5)), align="center", box_width=self.detail.width)


class ConceptIllustration(DataScene):
    """statement with a row of up to 4 icons (abstract, non-factual illustration)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 70
        self.icons = [str(i) for i in list(self.visual.get("icons", []))[:4]] or [str(self.visual.get("icon", "bulb"))]
        self.keep("icons", Rect(margin, self.H * 0.1, self.W - margin, self.H * 0.38), "concept")
        self.statement = fit_text(str(self.visual.get("statement", "")), family="display", max_width=self.W - 2 * margin, max_height=self.H * 0.4, max_size=60, min_size=30, max_lines=3)

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        n = len(self.icons)
        for i, name in enumerate(self.icons):
            a = ramp(t, 0.3 + 0.25 * i, 0.4)
            cx = self.W / 2 + (i - (n - 1) / 2) * 170
            c.circle(cx, self.H * 0.24, 66, fill=rgba(mix(PANEL, self.accent, 0.18), a))
            draw_icon(c, name, cx, self.H * 0.24, 40, self.accent, alpha=a, t=t)
        s = self.statement
        c.text_fitted(s, (self.W / 2 - s.width / 2, self.H * 0.46), rgba(INK, ramp(t, 0.9, 0.5)), align="center", box_width=s.width)


class ImagePlaceholder(DataScene):
    """Marks where licensed footage/imagery must be added. Checks block rendering while a placeholder remains."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        margin = 70
        self.box = self.keep("frame", Rect(margin, margin, self.W - margin, self.H - margin), "placeholder")
        self.label = fit_text("TEST PLACEHOLDER - NOT FOR PUBLICATION", family="display", max_width=self.box.w - 80, max_height=70, max_size=40, min_size=24, max_lines=1)
        self.desc = fit_text(str(self.visual.get("description", "")), family="body_semibold", max_width=self.box.w - 80, max_height=self.box.h * 0.4, max_size=34, min_size=20, max_lines=4, variation="Regular")

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        b = self.box
        for k in range(0, int(b.w), 40):  # dashed frame
            c.line([(b.x0 + k, b.y0), (b.x0 + min(k + 22, b.w), b.y0)], rgba(AMBER), 3)
            c.line([(b.x0 + k, b.y1), (b.x0 + min(k + 22, b.w), b.y1)], rgba(AMBER), 3)
        c.text_fitted(self.label, (b.cx - self.label.width / 2, b.y0 + 40), rgba(AMBER), align="center", box_width=self.label.width)
        c.text_fitted(self.desc, (b.cx - self.desc.width / 2, b.cy - self.desc.height / 2 + 30), rgba(MUTED), align="center", box_width=self.desc.width)


DOMAIN_TYPES = {
    "timeline": Timeline,
    "quote_card": QuoteCard,
    "statistic_card": StatisticCard,
    "icon_grid": IconGrid,
    "simple_chart": SimpleChart,
    "fullscreen_headline": FullscreenHeadline,
    "hierarchy": Hierarchy,
    "labeled_diagram": LabeledDiagram,
    "map_callout": MapCallout,
    "concept_illustration": ConceptIllustration,
    "image_placeholder": ImagePlaceholder,
    # structural aliases of the existing long-form scenes
    "process_flow": Flow,
    "cause_effect": Flow,
    "sequence": Flow,
    "before_after": Comparison,
}

_ = (BLUE, GREEN)  # palette names re-exported for theme patching
