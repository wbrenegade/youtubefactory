"""Responsive layout helpers: rectangles, safe areas, auto-fitting text, and a text registry for QC."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def inset(self, dx: float, dy: float | None = None) -> "Rect":
        dy = dx if dy is None else dy
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 - dx, self.y1 - dy)

    def offset(self, dx: float, dy: float) -> "Rect":
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def contains(self, other: "Rect", tol: float = 0.5) -> bool:
        return (
            other.x0 >= self.x0 - tol
            and other.y0 >= self.y0 - tol
            and other.x1 <= self.x1 + tol
            and other.y1 <= self.y1 + tol
        )

    def intersects(self, other: "Rect") -> bool:
        return self.x0 < other.x1 and other.x0 < self.x1 and self.y0 < other.y1 and other.y0 < self.y1

    def union(self, other: "Rect") -> "Rect":
        return Rect(min(self.x0, other.x0), min(self.y0, other.y0), max(self.x1, other.x1), max(self.y1, other.y1))

    def tuple(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)


FONT_FILES = {
    "display": Path("C:/Windows/Fonts/bahnschrift.ttf"),
    "body": Path("C:/Windows/Fonts/segoeui.ttf"),
    "body_bold": Path("C:/Windows/Fonts/segoeuib.ttf"),
    "body_semibold": Path("C:/Windows/Fonts/seguisb.ttf"),
    "mono": Path("C:/Windows/Fonts/consolab.ttf"),
}
FALLBACK_FILES = {
    "display": Path("C:/Windows/Fonts/arialbd.ttf"),
    "body": Path("C:/Windows/Fonts/arial.ttf"),
    "body_bold": Path("C:/Windows/Fonts/arialbd.ttf"),
    "body_semibold": Path("C:/Windows/Fonts/arialbd.ttf"),
    "mono": Path("C:/Windows/Fonts/consola.ttf"),
}
# Linux servers (SaaS image: fonts-liberation2 + fonts-dejavu-core). Liberation Sans/Mono match Arial/Consolas metrics.
_LIB, _DJV = "/usr/share/fonts/truetype/liberation2/", "/usr/share/fonts/truetype/dejavu/"
LINUX_FILES = {
    "display": [Path(_LIB + "LiberationSans-Bold.ttf"), Path(_DJV + "DejaVuSans-Bold.ttf")],
    "body": [Path(_LIB + "LiberationSans-Regular.ttf"), Path(_DJV + "DejaVuSans.ttf")],
    "body_bold": [Path(_LIB + "LiberationSans-Bold.ttf"), Path(_DJV + "DejaVuSans-Bold.ttf")],
    "body_semibold": [Path(_LIB + "LiberationSans-Bold.ttf"), Path(_DJV + "DejaVuSans-Bold.ttf")],
    "mono": [Path(_LIB + "LiberationMono-Bold.ttf"), Path(_DJV + "DejaVuSansMono-Bold.ttf")],
}
_FONT_CACHE: dict[tuple[str, int, str, str], ImageFont.FreeTypeFont] = {}
_FONT_INDEX: dict[str, Path] = {}
STYLE_FONT_FALLBACK = {"body_bold": "body_semibold", "body_semibold": "body"}   # a look may give only some families


def _font_index() -> dict[str, Path]:
    """File name -> path for the open-licence fonts the looks use (SaaS image: fonts-* Debian packages; locally YTF_FONT_DIRS)."""
    if not _FONT_INDEX:
        import os

        dirs = [d for d in os.environ.get("YTF_FONT_DIRS", "").split(os.pathsep) if d] + ["/usr/share/fonts"]
        for d in dirs:
            root = Path(d)
            if root.is_dir():
                for f in root.rglob("*"):
                    if f.suffix.lower() in (".ttf", ".otf"):
                        _FONT_INDEX.setdefault(f.name, f)
        _FONT_INDEX.setdefault("", Path())   # scanned (even when nothing was found)
    return _FONT_INDEX


def style_font(family: str) -> Path | None:
    """The active look's font file for this family, or None (the built-in fonts; also when the file isn't installed)."""
    from .core.themes import active_style

    fonts = active_style().get("fonts") or {}
    name, fam = fonts.get(family), family
    while not name and fam in STYLE_FONT_FALLBACK:
        fam = STYLE_FONT_FALLBACK[fam]
        name = fonts.get(fam)
    if not name:
        return None
    path = _font_index().get(str(name))
    return path if path and path.is_file() else None


def font(family: str, size: int, variation: str = "Bold") -> ImageFont.FreeTypeFont:
    """family: display (Bahnschrift, variable), body, body_bold, body_semibold, mono. A look (theme style "fonts") may swap the file."""
    size = max(6, int(round(size)))
    styled = style_font(family) if family != "mono" else None
    key = (family, size, variation, str(styled or ""))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    if styled is not None:
        loaded = ImageFont.truetype(str(styled), size=size)
        _FONT_CACHE[key] = loaded
        return loaded
    path = next((p for p in (FONT_FILES[family], FALLBACK_FILES[family], *LINUX_FILES[family]) if p.exists()), FALLBACK_FILES[family])
    loaded = ImageFont.truetype(str(path), size=size)
    if family == "display" and path == FONT_FILES["display"]:
        try:
            loaded.set_variation_by_name(variation)
        except (OSError, ValueError):
            pass
    _FONT_CACHE[key] = loaded
    return loaded


_MEASURE = ImageDraw.Draw(Image.new("L", (8, 8)))


def measure(text: str, fnt: ImageFont.FreeTypeFont) -> tuple[float, float, float, float]:
    """Ink bbox of text drawn at (0, 0) with anchor 'la': (x0, y0, x1, y1)."""
    return _MEASURE.textbbox((0, 0), text, font=fnt, anchor="la")


def line_metrics(fnt: ImageFont.FreeTypeFont) -> tuple[int, int]:
    ascent, descent = fnt.getmetrics()
    return ascent, descent


def wrap(text: str, fnt: ImageFont.FreeTypeFont, max_width: float) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if measure(trial, fnt)[2] <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


@dataclass
class FittedText:
    lines: list[str]
    font: ImageFont.FreeTypeFont
    size: int
    line_height: float
    width: float
    height: float
    fits: bool


def fit_text(
    text: str,
    *,
    family: str,
    max_width: float,
    max_height: float,
    max_size: int,
    min_size: int,
    max_lines: int,
    variation: str = "Bold",
    leading: float = 1.12,
) -> FittedText:
    """Largest font size where wrapped text fits the box without breaking words mid-line."""
    size = max_size
    while True:
        fnt = font(family, size, variation)
        lines = wrap(text, fnt, max_width)
        ascent, descent = line_metrics(fnt)
        line_height = (ascent + descent) * leading
        widest = max((measure(line, fnt)[2] for line in lines), default=0)
        height = line_height * (len(lines) - 1) + ascent + descent
        word_too_wide = any(measure(word, fnt)[2] > max_width for word in text.split())
        fits = len(lines) <= max_lines and height <= max_height and widest <= max_width and not word_too_wide
        if fits or size <= min_size:
            return FittedText(lines, fnt, size, line_height, widest, height, fits)
        size -= 2


def fit_label(text: str, **kwargs: Any) -> FittedText:
    """fit_text for on-stage labels: when even the smallest size does not fit, drop trailing words and end with an ellipsis
    instead of overflowing. Only text that would otherwise fail layout QC changes (2026-11-10: a full sentence as a diagram
    label blocked a whole video). The narration still carries the full statement."""
    fitted = fit_text(text, **kwargs)
    if fitted.fits:
        return fitted
    words = text.split()
    while len(words) > 1:
        words.pop()
        fitted = fit_text(" ".join(words).rstrip(",;:—–-") + "…", **kwargs)
        if fitted.fits:
            return fitted
    return fitted


@dataclass
class TextRecord:
    owner: str
    text: str
    rect: Rect
    zone: Rect
    fits: bool
    space: str  # "screen" or "stage"
    appear: float = 0.0
    vanish: float = float("inf")


@dataclass
class TextRegistry:
    records: list[TextRecord] = field(default_factory=list)

    def add(self, record: TextRecord) -> None:
        self.records.append(record)


def draw_text_lines(
    draw: ImageDraw.ImageDraw | None,
    fitted: FittedText,
    origin: tuple[float, float],
    fill: tuple[int, ...],
    *,
    align: str = "left",
    box_width: float | None = None,
    scale: float = 1.0,
    shadow: tuple[int, ...] | None = None,
) -> Rect:
    """Draw fitted text with its top-left at origin (in unscaled units). Returns the unscaled ink-ish bounds.
    draw=None only computes the bounds (they never depend on the drawing)."""
    x, y = origin
    if draw is None:
        left = x if align == "left" or box_width is None else x + (
            (box_width - fitted.width) / 2 if align == "center" else box_width - fitted.width
        )
        return Rect(left, y, left + fitted.width, y + fitted.height)
    ascent, _ = line_metrics(fitted.font)
    scaled_font = fitted.font if scale == 1.0 else font_like(fitted.font, fitted.size * scale)
    for index, line in enumerate(fitted.lines):
        line_w = measure(line, fitted.font)[2]
        lx = x
        if align == "center" and box_width is not None:
            lx = x + (box_width - line_w) / 2
        elif align == "right" and box_width is not None:
            lx = x + box_width - line_w
        ly = y + index * fitted.line_height
        if shadow is not None:
            draw.text(((lx + 2) * scale, (ly + 3) * scale), line, font=scaled_font, fill=shadow, anchor="la")
        draw.text((lx * scale, ly * scale), line, font=scaled_font, fill=fill, anchor="la")
    left = x if align == "left" or box_width is None else x + (
        (box_width - fitted.width) / 2 if align == "center" else box_width - fitted.width
    )
    return Rect(left, y, left + fitted.width, y + fitted.height)


def font_like(fnt: ImageFont.FreeTypeFont, size: float) -> ImageFont.FreeTypeFont:
    for (family, _size, variation, _file), cached in list(_FONT_CACHE.items()):
        if cached is fnt:
            return font(family, int(round(size)), variation)
    return fnt.font_variant(size=int(round(size)))
