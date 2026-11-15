"""Drawing toolkit for the Phase 2 renderer.

All diagram drawing goes through Canvas, which works in logical (1x) coordinates and draws
onto a supersampled image. Downsampling the stage afterwards gives antialiased lines and
lets the camera zoom without softening the artwork.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFilter

from .layout import FittedText, Rect, TextRecord, TextRegistry, draw_text_lines, fit_text, font, measure

# Dark automotive documentary palette
BG_TOP = (10, 14, 19)
BG_BOTTOM = (17, 23, 30)
CARD = (18, 25, 33)
CARD_EDGE = (44, 58, 70)
INK = (236, 242, 246)
MUTED = (148, 163, 175)
DIM = (82, 98, 110)
STEEL = (112, 128, 140)
BLUE = (38, 160, 255)
CYAN = (96, 214, 255)
GREEN = (58, 210, 140)
AMBER = (255, 184, 64)
RED = (255, 84, 96)
WHITE = (255, 255, 255)
# Phase 8.1 theme tokens for surfaces that were hard-coded in scene code (values = the original automotive look)
PANEL = (16, 22, 29)
PANEL_ALT = (18, 25, 32)
PANEL_ACTIVE = (20, 34, 46)
NODE_FILL = (16, 23, 30)
ICON_FILL = (12, 18, 24)
ICON_INK = (14, 20, 27)
ICON_DARK = (14, 16, 19)
ICON_BODY = (30, 40, 52)
BADGE_INK = (8, 14, 18)
HERO_EDGE = (40, 54, 70)
SUBHEAD_INK = (190, 205, 216)
BLACK = (0, 0, 0)

Color = tuple[int, ...]


def rgba(color: Sequence[int], alpha: float = 1.0) -> Color:
    return (int(color[0]), int(color[1]), int(color[2]), int(max(0, min(255, round(255 * alpha)))))


def mix(a: Sequence[int], b: Sequence[int], t: float) -> Color:
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


# ---------------------------------------------------------------- easing / timing

def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def ease_in_out(t: float) -> float:
    t = clamp01(t)
    return t * t * (3 - 2 * t)


def ease_out(t: float) -> float:
    t = clamp01(t)
    return 1 - (1 - t) ** 3


def ease_in_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def ramp(t: float, start: float, length: float = 0.45) -> float:
    """0 before start, eases to 1 over length seconds."""
    return ease_out((t - start) / max(1e-6, length))


def pulse(t: float, hz: float = 1.0) -> float:
    return 0.5 + 0.5 * math.sin(t * math.tau * hz)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


# ---------------------------------------------------------------- canvas

class Canvas:
    """ImageDraw wrapper: logical coordinates scaled by `s` on the backing image."""

    def __init__(self, image: Image.Image, scale: float, registry: TextRegistry | None = None, owner: str = "", zone: Rect | None = None,
                 *, measure_only: bool = False) -> None:
        self.image = image
        self.s = scale
        self.measure_only = measure_only   # layout probe: record text boxes without rasterizing glyphs (same boxes, far faster)
        self.d = ImageDraw.Draw(image, "RGBA")
        self.registry = registry
        self.owner = owner
        self.zone = zone or Rect(0, 0, image.width / scale, image.height / scale)

    def _p(self, pts: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(x * self.s, y * self.s) for x, y in pts]

    def _box(self, box: Sequence[float]) -> list[float]:
        return [v * self.s for v in box]

    def line(self, pts: Sequence[tuple[float, float]], fill: Color, width: float, joint: str | None = "curve") -> None:
        if len(pts) >= 2:
            self.d.line(self._p(pts), fill=fill, width=max(1, int(round(width * self.s))), joint=joint)
            if joint and width >= 3:
                r = width * self.s / 2
                for x, y in self._p([pts[0], pts[-1]]):
                    self.d.ellipse((x - r, y - r, x + r, y + r), fill=fill)

    def rect(self, box: Sequence[float], fill: Color | None = None, outline: Color | None = None, width: float = 1, radius: float = 0) -> None:
        if radius > 0:
            self.d.rounded_rectangle(self._box(box), radius=radius * self.s, fill=fill, outline=outline, width=max(1, int(round(width * self.s))) if outline else 0)
        else:
            self.d.rectangle(self._box(box), fill=fill, outline=outline, width=max(1, int(round(width * self.s))) if outline else 0)

    def ellipse(self, box: Sequence[float], fill: Color | None = None, outline: Color | None = None, width: float = 1) -> None:
        self.d.ellipse(self._box(box), fill=fill, outline=outline, width=max(1, int(round(width * self.s))) if outline else 0)

    def circle(self, cx: float, cy: float, r: float, fill: Color | None = None, outline: Color | None = None, width: float = 1) -> None:
        self.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill, outline=outline, width=width)

    def arc(self, box: Sequence[float], start: float, end: float, fill: Color, width: float) -> None:
        self.d.arc(self._box(box), start, end, fill=fill, width=max(1, int(round(width * self.s))))

    def pieslice(self, box: Sequence[float], start: float, end: float, fill: Color) -> None:
        self.d.pieslice(self._box(box), start, end, fill=fill)

    def polygon(self, pts: Sequence[tuple[float, float]], fill: Color | None = None, outline: Color | None = None, width: float = 1) -> None:
        self.d.polygon(self._p(pts), fill=fill, outline=outline, width=max(1, int(round(width * self.s))) if outline else 0)

    def text(
        self,
        text: str,
        xy: tuple[float, float],
        size: int,
        fill: Color,
        *,
        family: str = "display",
        variation: str = "Bold",
        anchor: str = "la",
        register: bool = True,
        appear: float = 0.0,
        stroke: float = 0,
        stroke_fill: Color | None = None,
    ) -> Rect:
        fnt = font(family, size, variation)
        x0, y0, x1, y1 = self.d.textbbox((xy[0] * self.s, xy[1] * self.s), text, font=font(family, int(round(size * self.s)), variation), anchor=anchor)
        if not self.measure_only:
            self.d.text((xy[0] * self.s, xy[1] * self.s), text, font=font(family, int(round(size * self.s)), variation), fill=fill, anchor=anchor, stroke_width=int(round(stroke * self.s)), stroke_fill=stroke_fill)
        rect = Rect(x0 / self.s, y0 / self.s, x1 / self.s, y1 / self.s)
        if register and self.registry is not None:
            self.registry.add(TextRecord(self.owner, text, rect, self.zone, self.zone.contains(rect), "stage", appear))
        del fnt
        return rect

    def text_fitted(self, fitted: FittedText, origin: tuple[float, float], fill: Color, *, align: str = "left", box_width: float | None = None, register: bool = True, appear: float = 0.0) -> Rect:
        rect = draw_text_lines(None if self.measure_only else self.d, fitted, origin, fill, align=align, box_width=box_width, scale=self.s)
        if register and self.registry is not None:
            self.registry.add(TextRecord(self.owner, " / ".join(fitted.lines), rect, self.zone, fitted.fits and self.zone.contains(rect), "stage", appear))
        return rect


def new_layer(width: float, height: float, scale: float) -> Image.Image:
    return Image.new("RGBA", (int(round(width * scale)), int(round(height * scale))), (0, 0, 0, 0))


def glow(image: Image.Image, radius: float) -> Image.Image:
    """Soft bloom of a layer (used sparingly for lit elements)."""
    return image.filter(ImageFilter.GaussianBlur(radius))


# ---------------------------------------------------------------- shared diagram parts

def polyline_point(points: Sequence[tuple[float, float]], phase: float) -> tuple[float, float]:
    if len(points) == 1:
        return points[0]
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
    total = sum(lengths)
    if total <= 0:
        return points[0]
    target = clamp01(phase) * total
    cursor = 0.0
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if cursor + length >= target:
            local = (target - cursor) / max(length, 1e-6)
            return (a[0] + (b[0] - a[0]) * local, a[1] + (b[1] - a[1]) * local)
        cursor += length
    return points[-1]


def partial_polyline(points: Sequence[tuple[float, float]], amount: float) -> list[tuple[float, float]]:
    """The first `amount` (0..1) of a polyline, for draw-on animations."""
    amount = clamp01(amount)
    if amount <= 0:
        return []
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
    target = sum(lengths) * amount
    out = [points[0]]
    cursor = 0.0
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if cursor + length >= target:
            local = (target - cursor) / max(length, 1e-6)
            out.append((a[0] + (b[0] - a[0]) * local, a[1] + (b[1] - a[1]) * local))
            return out
        out.append(b)
        cursor += length
    return out


def wire(c: Canvas, pts: Sequence[tuple[float, float]], color: Color, width: float = 7, alpha: float = 1.0) -> None:
    c.line(pts, rgba(color, 0.18 * alpha), width + 10)
    c.line(pts, rgba(color, 0.95 * alpha), width)


def current_dots(c: Canvas, pts: Sequence[tuple[float, float]], t: float, color: Color, *, speed: float = 0.35, count: int = 6, radius: float = 7, alpha: float = 1.0) -> None:
    """Electrons-as-dots flowing along a wire; direction shows conventional current."""
    if alpha <= 0.01:
        return
    for i in range(count):
        phase = (t * speed + i / count) % 1.0
        x, y = polyline_point(pts, phase)
        edge = min(1.0, phase / 0.08, (1 - phase) / 0.08)
        c.circle(x, y, radius * 2.0, fill=rgba(color, 0.16 * alpha * edge))
        c.circle(x, y, radius, fill=rgba(WHITE, 0.9 * alpha * edge))
        c.circle(x, y, radius * 0.62, fill=rgba(color, alpha * edge))


def label_chip(c: Canvas, text: str, center: tuple[float, float], *, size: int = 26, color: Color = INK, edge: Color = CYAN, fill: Color = (10, 15, 20), alpha: float = 1.0, appear: float = 0.0, pad: tuple[float, float] = (18, 10)) -> Rect:
    fnt = font("display", size, "SemiBold")
    x0, y0, x1, y1 = measure(text, fnt)
    w = x1 + pad[0] * 2
    h = size * 1.0 + pad[1] * 2
    box = (center[0] - w / 2, center[1] - h / 2, center[0] + w / 2, center[1] + h / 2)
    c.rect(box, fill=rgba(fill, 0.92 * alpha), outline=rgba(edge, 0.85 * alpha), width=2, radius=h / 2)
    c.text(text, (center[0], center[1] + 1), size, rgba(color, alpha), variation="SemiBold", anchor="mm", register=False)
    rect = Rect(*box)
    if c.registry is not None:  # register the whole pill so camera/overlap QC protects its outline too
        c.registry.add(TextRecord(c.owner, text, rect, c.zone, c.zone.contains(rect), "stage", appear))
    return rect


def battery(c: Canvas, box: Rect, *, level: float, level_color: Color, cells: int = 6, label: str | None = None, alpha: float = 1.0, sulfation: float = 0.0, show_cells: bool = True) -> None:
    """12 V lead-acid battery, front cutaway: six 2 V cells, two posts, charge bar."""
    x0, y0, x1, y1 = box.tuple()
    post_w = box.w * 0.11
    post_h = box.h * 0.1
    for px, mark, col in ((x0 + box.w * 0.16, "-", STEEL), (x1 - box.w * 0.16 - post_w, "+", RED)):
        c.rect((px, y0 - post_h, px + post_w, y0 + 4), fill=rgba(mix(col, BLACK, 0.25), alpha), outline=rgba(col, alpha), width=2, radius=4)
        c.text(mark, (px + post_w / 2, y0 - post_h - 20), int(box.h * 0.14), rgba(col, alpha), anchor="mm", register=False)
    c.rect(box.tuple(), fill=rgba((24, 33, 42), alpha), outline=rgba(STEEL, alpha), width=3, radius=14)
    c.rect((x0, y0, x1, y0 + box.h * 0.16), fill=rgba((34, 46, 57), alpha), radius=14)
    inner = Rect(x0 + 16, y0 + box.h * 0.24, x1 - 16, y1 - box.h * 0.26)
    if show_cells:
        cell_w = inner.w / cells
        for i in range(cells):
            cx0 = inner.x0 + i * cell_w + 4
            c.rect((cx0, inner.y0, cx0 + cell_w - 8, inner.y1), fill=rgba((12, 18, 24), alpha), outline=rgba(DIM, alpha), width=1.5, radius=5)
            plates = 5
            for p in range(plates):
                px = cx0 + 8 + p * (cell_w - 24) / (plates - 1)
                c.line([(px, inner.y0 + 10), (px, inner.y1 - 10)], rgba(STEEL if p % 2 else (150, 120, 90), 0.7 * alpha), 3, joint=None)
            if sulfation > 0:
                for k in range(7):
                    sx = cx0 + 10 + ((k * 37 + i * 19) % int(max(10, cell_w - 24)))
                    sy = inner.y0 + 12 + ((k * 53 + i * 29) % int(max(10, inner.h - 24)))
                    r = 3.5 + (k % 3)
                    c.circle(sx, sy, r, fill=rgba((235, 235, 245), 0.85 * alpha * sulfation))
    bar = Rect(x0 + 16, y1 - box.h * 0.18, x1 - 16, y1 - box.h * 0.07)
    c.rect(bar.tuple(), fill=rgba((8, 12, 16), alpha), radius=bar.h / 2)
    fill_w = max(bar.h, bar.w * clamp01(level))
    c.rect((bar.x0, bar.y0, bar.x0 + fill_w, bar.y1), fill=rgba(level_color, alpha), radius=bar.h / 2)
    if label:
        c.text(label, (box.cx, y1 + 30), 26, rgba(MUTED, alpha), variation="SemiBold", anchor="mm")


def gauge(
    c: Canvas,
    center: tuple[float, float],
    radius: float,
    *,
    value: float,
    title: str,
    zones: Sequence[tuple[float, float, Color]],
    zone_labels: Sequence[tuple[float, str]] = (),
    readout: str | None = None,
    readout_color: Color = INK,
    alpha: float = 1.0,
) -> None:
    """Analog meter. value and zone bounds are 0..1 across a 240 degree sweep. No fake numeric specs."""
    cx, cy = center
    start, sweep = 150.0, 240.0
    c.circle(cx, cy, radius + 10, fill=rgba((8, 12, 16), alpha), outline=rgba(CARD_EDGE, alpha), width=3)
    c.circle(cx, cy, radius, fill=rgba((14, 20, 27), alpha))
    band = radius * 0.86
    for z0, z1, col in zones:
        c.arc((cx - band, cy - band, cx + band, cy + band), start + sweep * z0, start + sweep * z1, rgba(col, 0.9 * alpha), radius * 0.11)
    for i in range(11):
        a = math.radians(start + sweep * i / 10)
        r0 = radius * (0.66 if i % 5 == 0 else 0.71)
        c.line([(cx + math.cos(a) * r0, cy + math.sin(a) * r0), (cx + math.cos(a) * radius * 0.76, cy + math.sin(a) * radius * 0.76)], rgba(MUTED, 0.8 * alpha), 3 if i % 5 == 0 else 2, joint=None)
    a = math.radians(start + sweep * clamp01(value))
    tip = (cx + math.cos(a) * radius * 0.8, cy + math.sin(a) * radius * 0.8)
    tail = (cx - math.cos(a) * radius * 0.14, cy - math.sin(a) * radius * 0.14)
    c.line([tail, tip], rgba(BLACK, 0.4 * alpha), 8)
    c.line([tail, tip], rgba(AMBER, alpha), 5)
    c.circle(cx, cy, radius * 0.08, fill=rgba(INK, alpha))
    for pos, text in zone_labels:  # drawn above the needle with a dark outline so it never hides them
        za = math.radians(start + sweep * pos)
        c.text(text, (cx + math.cos(za) * radius * 0.52, cy + math.sin(za) * radius * 0.52), int(radius * 0.13), rgba(MUTED, alpha), variation="SemiBold", anchor="mm", stroke=4, stroke_fill=rgba((14, 20, 27), alpha))
    c.text(title, (cx, cy + radius * 0.42), int(radius * 0.15), rgba(MUTED, alpha), variation="SemiBold", anchor="mm")
    if readout:
        c.text(readout, (cx, cy + radius * 0.68), int(radius * 0.17), rgba(readout_color, alpha), anchor="mm")


def car_side(c: Canvas, x: float, y: float, w: float, *, body: Color = (30, 40, 52), edge: Color = (90, 120, 145), alpha: float = 1.0, lights_on: float = 0.0, wheel_angle: float = 0.0) -> dict[str, tuple[float, float]]:
    """Side profile sedan. (x, y) = rear bumper at ground line. Returns anchor points."""
    h = w * 0.3
    def P(px: float, py: float) -> tuple[float, float]:
        return (x + px * w, y - py * h)
    shell = [P(0.0, 0.22), P(0.02, 0.52), P(0.12, 0.6), P(0.27, 0.66), P(0.36, 0.98), P(0.62, 1.0), P(0.76, 0.66), P(0.93, 0.6), P(1.0, 0.45), P(1.0, 0.22), P(0.96, 0.12), P(0.04, 0.12)]
    c.polygon(shell, fill=rgba(body, alpha))
    c.line(shell + [shell[0]], rgba(edge, alpha), 3)
    glass = [P(0.385, 0.92), P(0.6, 0.93), P(0.715, 0.66), P(0.31, 0.66)]
    c.polygon(glass, fill=rgba((40, 62, 82), 0.85 * alpha))
    c.line([P(0.5, 0.93), P(0.5, 0.66)], rgba(body, alpha), 6, joint=None)
    c.line([P(0.08, 0.5), P(0.95, 0.5)], rgba(edge, 0.35 * alpha), 2, joint=None)
    c.line([P(0.5, 0.64), P(0.5, 0.18)], rgba(edge, 0.3 * alpha), 2, joint=None)
    if lights_on > 0:
        hx, hy = P(0.985, 0.42)
        c.polygon([(hx, hy - 8), (hx + w * 0.22, hy - 40), (hx + w * 0.22, hy + 40), (hx, hy + 8)], fill=rgba((255, 240, 200), 0.10 * lights_on * alpha))
    c.rect((*P(0.965, 0.47), *P(0.995, 0.38)), fill=rgba(mix((60, 60, 50), (255, 245, 210), lights_on), alpha), radius=3)
    c.rect((*P(0.0, 0.47), *P(0.025, 0.36)), fill=rgba((120, 30, 36), alpha), radius=3)
    wheels = {}
    for name, wx in (("rear", 0.2), ("front", 0.8)):
        cx, cy = P(wx, 0.12)
        r = h * 0.3
        c.circle(cx, cy, r + 6, fill=rgba(BG_TOP, alpha))
        c.circle(cx, cy, r, fill=rgba((14, 16, 19), alpha), outline=rgba((70, 80, 90), alpha), width=3)
        c.circle(cx, cy, r * 0.58, fill=rgba((60, 70, 80), alpha))
        for k in range(5):
            a = wheel_angle + k * math.tau / 5
            c.line([(cx, cy), (cx + math.cos(a) * r * 0.55, cy + math.sin(a) * r * 0.55)], rgba((30, 36, 42), alpha), 4, joint=None)
        c.circle(cx, cy, r * 0.14, fill=rgba(STEEL, alpha))
        wheels[name] = (cx, cy)
    return {"engine_bay": P(0.86, 0.5), "hood": P(0.86, 0.62), "cabin": P(0.5, 0.78), "dash": P(0.68, 0.58), "trunk": P(0.08, 0.55), **wheels}


def check_mark(c: Canvas, cx: float, cy: float, r: float, color: Color, amount: float = 1.0, alpha: float = 1.0) -> None:
    c.circle(cx, cy, r, fill=rgba(color, alpha * 0.95))
    pts = [(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.1, cy + r * 0.36), (cx + r * 0.48, cy - r * 0.34)]
    c.line(partial_polyline(pts, amount) or [pts[0], pts[0]], rgba((8, 14, 18), alpha), r * 0.22)


def cross_mark(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    c.circle(cx, cy, r, fill=rgba(color, alpha * 0.95))
    k = r * 0.38
    c.line([(cx - k, cy - k), (cx + k, cy + k)], rgba((8, 14, 18), alpha), r * 0.22)
    c.line([(cx + k, cy - k), (cx - k, cy + k)], rgba((8, 14, 18), alpha), r * 0.22)


def snowflake(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    for k in range(6):
        a = k * math.pi / 3
        ex, ey = cx + math.cos(a) * r, cy + math.sin(a) * r
        c.line([(cx, cy), (ex, ey)], rgba(color, alpha), 4, joint=None)
        for side in (-1, 1):
            b = a + side * 0.6
            mx, my = cx + math.cos(a) * r * 0.6, cy + math.sin(a) * r * 0.6
            c.line([(mx, my), (mx + math.cos(b) * r * 0.3, my + math.sin(b) * r * 0.3)], rgba(color, alpha), 3, joint=None)


def calendar_icon(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    c.rect((cx - r, cy - r * 0.8, cx + r, cy + r), fill=rgba((12, 18, 24), alpha), outline=rgba(color, alpha), width=3, radius=6)
    c.rect((cx - r, cy - r * 0.8, cx + r, cy - r * 0.35), fill=rgba(color, alpha), radius=6)
    for i in range(3):
        for j in range(2):
            c.rect((cx - r * 0.7 + i * r * 0.5, cy - r * 0.1 + j * r * 0.45, cx - r * 0.4 + i * r * 0.5, cy + r * 0.15 + j * r * 0.45), fill=rgba(color, 0.7 * alpha), radius=2)


def crystal_icon(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    for dx, dy, s in ((-0.4, 0.2, 0.55), (0.35, 0.25, 0.6), (0.0, -0.25, 0.75)):
        x, y, k = cx + dx * r, cy + dy * r, s * r
        c.polygon([(x, y - k), (x + k * 0.55, y), (x, y + k * 0.7), (x - k * 0.55, y)], fill=rgba(color, 0.85 * alpha), outline=rgba(WHITE, 0.6 * alpha), width=2)


def bulb_icon(c: Canvas, cx: float, cy: float, r: float, on: float, alpha: float = 1.0) -> None:
    lit = mix((70, 76, 84), (255, 214, 120), on)
    if on > 0.05:
        c.circle(cx, cy - r * 0.15, r * 1.6, fill=rgba(AMBER, 0.16 * on * alpha))
    c.circle(cx, cy - r * 0.15, r * 0.7, fill=rgba(lit, alpha))
    c.rect((cx - r * 0.32, cy + r * 0.45, cx + r * 0.32, cy + r * 0.8), fill=rgba(STEEL, alpha), radius=3)


def relay_icon(c: Canvas, cx: float, cy: float, r: float, closed: float, color: Color, alpha: float = 1.0) -> None:
    c.rect((cx - r, cy - r * 0.75, cx + r, cy + r * 0.75), fill=rgba((12, 18, 24), alpha), outline=rgba(color, alpha), width=3, radius=6)
    for k in range(4):
        y = cy - r * 0.45 + k * r * 0.22
        c.arc((cx - r * 0.75, y - r * 0.1, cx - r * 0.35, y + r * 0.1), 270, 90, rgba(STEEL, alpha), 3)
    pivot = (cx + r * 0.05, cy + r * 0.35)
    angle = lerp(-0.55, -0.05, closed)
    tip = (pivot[0] + math.cos(angle) * r * 0.75, pivot[1] + math.sin(angle) * r * 0.75)
    c.line([pivot, tip], rgba(color, alpha), 4)
    c.circle(pivot[0] + r * 0.75, pivot[1] - r * 0.04, 5, fill=rgba(INK, alpha))


def chip_icon(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    c.rect((cx - r * 0.7, cy - r * 0.7, cx + r * 0.7, cy + r * 0.7), fill=rgba((12, 18, 24), alpha), outline=rgba(color, alpha), width=3, radius=5)
    for k in range(4):
        o = -r * 0.45 + k * r * 0.3
        for side in (-1, 1):
            c.line([(cx + side * r * 0.7, cy + o), (cx + side * r, cy + o)], rgba(color, alpha), 3, joint=None)
            c.line([(cx + o, cy + side * r * 0.7), (cx + o, cy + side * r)], rgba(color, alpha), 3, joint=None)
    c.rect((cx - r * 0.3, cy - r * 0.3, cx + r * 0.3, cy + r * 0.3), fill=rgba(color, 0.35 * alpha), radius=3)


def key_icon(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    c.circle(cx - r * 0.5, cy, r * 0.42, outline=rgba(color, alpha), width=4)
    c.line([(cx - r * 0.1, cy), (cx + r, cy)], rgba(color, alpha), 5, joint=None)
    c.line([(cx + r * 0.7, cy), (cx + r * 0.7, cy + r * 0.3)], rgba(color, alpha), 5, joint=None)
    c.line([(cx + r * 0.45, cy), (cx + r * 0.45, cy + r * 0.24)], rgba(color, alpha), 5, joint=None)


def magnifier_icon(c: Canvas, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
    c.circle(cx - r * 0.15, cy - r * 0.15, r * 0.6, fill=rgba((12, 18, 24), alpha), outline=rgba(color, alpha), width=5)
    c.line([(cx + r * 0.28, cy + r * 0.28), (cx + r * 0.85, cy + r * 0.85)], rgba(color, alpha), 9)


def pulley(c: Canvas, cx: float, cy: float, r: float, angle: float, color: Color, alpha: float = 1.0, ribs: int = 8) -> None:
    c.circle(cx, cy, r, fill=rgba((20, 27, 34), alpha), outline=rgba(color, alpha), width=4)
    c.circle(cx, cy, r * 0.72, outline=rgba(DIM, alpha), width=2)
    for k in range(ribs):
        a = angle + k * math.tau / ribs
        c.line([(cx + math.cos(a) * r * 0.25, cy + math.sin(a) * r * 0.25), (cx + math.cos(a) * r * 0.68, cy + math.sin(a) * r * 0.68)], rgba(STEEL, 0.8 * alpha), 4, joint=None)
    c.circle(cx, cy, r * 0.2, fill=rgba(STEEL, alpha))
    mx, my = cx + math.cos(angle) * r * 0.86, cy + math.sin(angle) * r * 0.86
    c.circle(mx, my, max(4, r * 0.07), fill=rgba(AMBER, alpha))


def tangent_belt(c: Canvas, a: tuple[float, float, float], b: tuple[float, float, float], color: Color, width: float, phase: float, alpha: float = 1.0, slip: float = 0.0) -> None:
    """Open belt around two pulleys (cx, cy, r). Moving dashes show belt travel."""
    (x1, y1, r1), (x2, y2, r2) = a, b
    d = math.dist((x1, y1), (x2, y2))
    base = math.atan2(y2 - y1, x2 - x1)
    off = math.acos(max(-1.0, min(1.0, (r1 - r2) / d)))
    for sign in (1, -1):
        ang = base + sign * off
        p1 = (x1 + math.cos(ang) * r1, y1 + math.sin(ang) * r1)
        p2 = (x2 + math.cos(ang) * r2, y2 + math.sin(ang) * r2)
        c.line([p1, p2], rgba((26, 30, 34), alpha), width + 4)
        c.line([p1, p2], rgba(color, alpha), width)
        segs = 9
        for k in range(segs):
            f = ((k + phase * (1 if sign > 0 else -1)) / segs) % 1.0
            px, py = p1[0] + (p2[0] - p1[0]) * f, p1[1] + (p2[1] - p1[1]) * f
            c.circle(px, py, width * 0.22, fill=rgba(mix(color, WHITE, 0.5), 0.8 * alpha))
    for cx, cy, r in (a, b):
        c.circle(cx, cy, r + width * 0.5, outline=rgba(color, alpha), width=width)
    if slip > 0:
        c.circle(x2, y2, r2 + width * 1.6, outline=rgba(RED, 0.6 * slip * alpha), width=3)
