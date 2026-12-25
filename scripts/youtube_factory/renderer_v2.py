"""Phase 2 compositor.

Frame = background + camera-driven stage (supersampled diagram) + screen-space text sprites
(headline column, captions, top bar) + crossfade transitions. Frames are rendered in a process
pool and piped straight into FFmpeg, so no intermediate JPEGs are written.
"""

from __future__ import annotations

import math
import multiprocessing as mp
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from .errors import PipelineError
from .gfx import (
    BG_BOTTOM, BG_TOP, BLUE, CARD_EDGE, CYAN, DIM, HERO_EDGE, INK, MUTED, SUBHEAD_INK, WHITE,
    Canvas, clamp01, ease_in_out, ease_in_out_cubic, ease_out, mix, rgba,
)
from .layout import FittedText, Rect, TextRecord, TextRegistry, draw_text_lines, fit_text, font, measure
from .narration import SentenceSpan
from .scenes_v2 import CamKey, SceneTiming, StageScene, scene_class

WIDTH, HEIGHT = 1920, 1080
SS = 2.0  # stage supersampling factor
SAFE = Rect(96, 54, WIDTH - 96, HEIGHT - 54)  # 5% action/title-safe area
TOPBAR = Rect(96, 46, WIDTH - 96, 110)
CAPTION_ZONE = Rect(240, 866, WIDTH - 240, HEIGHT - 60)
TRANSITION = 0.7
FADE_IN = 0.6
FADE_OUT = 1.0

LAYOUTS = {
    "split": {"text": Rect(96, 150, 742, 836), "stage": Rect(786, 150, WIDTH - 96, 836)},
    # 2026-11-28: looks with style side "right" mirror the split (same sizes, so every scene class draws the same)
    "split_right": {"text": Rect(WIDTH - 742, 150, WIDTH - 96, 836), "stage": Rect(96, 150, WIDTH - 786, 836)},
    "hero": {"text": Rect(140, 186, 1000, 470), "stage": Rect(96, 136, WIDTH - 96, 846)},
    "wide": {"text": Rect(96, 136, WIDTH - 96, 304), "stage": Rect(96, 320, WIDTH - 96, 846)},
    # Phase 3.4: slim title strip + full-width stage for full-screen diagrams / minimal-text scenes
    "focus": {"text": Rect(96, 124, WIDTH - 96, 200), "stage": Rect(96, 214, WIDTH - 96, 846)},
}


@dataclass
class Sprite:
    image: Image.Image
    x: int
    y: int
    appear: float
    vanish: float = math.inf
    slide: float = 14.0
    fade: float = 0.45


@dataclass
class CameraState:
    cx: float
    cy: float
    w: float
    h: float

    def window(self) -> Rect:
        return Rect(self.cx - self.w / 2, self.cy - self.h / 2, self.cx + self.w / 2, self.cy + self.h / 2)


@dataclass
class SceneLayoutReport:
    scene_id: str
    screen_text: list[TextRecord] = field(default_factory=list)
    stage_text: list[TextRecord] = field(default_factory=list)
    keepouts: list[Any] = field(default_factory=list)
    stage_rect: Rect | None = None
    camera_states: list[tuple[float, float, CameraState]] = field(default_factory=list)


# ---------------------------------------------------------------- background

def build_background() -> Image.Image:
    img = Image.new("RGBA", (WIDTH, HEIGHT), BG_TOP + (255,))
    d = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        d.line([(0, y), (WIDTH, y)], fill=mix(BG_TOP, BG_BOTTOM, y / HEIGHT) + (255,))
    glow_layer = Image.new("L", (WIDTH // 4, HEIGHT // 4), 0)
    ImageDraw.Draw(glow_layer).ellipse((WIDTH // 8 - 260, -120, WIDTH // 8 + 200, 160), fill=60)
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(40)).resize((WIDTH, HEIGHT), Image.BICUBIC)
    from .core.themes import active_style

    tint = Image.new("RGBA", (WIDTH, HEIGHT), tuple(active_style().get("glow") or (30, 90, 150)) + (255,))   # a theme may colour the glow
    img = Image.composite(tint, img, glow_layer.point(lambda v: v // 3))
    if active_style().get("light"):
        return img   # dark edges look dirty on a light background
    vignette = Image.new("L", (WIDTH // 4, HEIGHT // 4), 0)
    ImageDraw.Draw(vignette).rectangle((0, 0, WIDTH // 4, HEIGHT // 4), outline=255, width=60)
    vignette = vignette.filter(ImageFilter.GaussianBlur(50)).resize((WIDTH, HEIGHT), Image.BICUBIC)
    img = Image.composite(Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 255)), img, vignette.point(lambda v: int(v * 0.55)))
    return img


def rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    big = Image.new("L", (size[0] * 2, size[1] * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, size[0] * 2 - 1, size[1] * 2 - 1), radius=radius * 2, fill=255)
    return big.resize(size, Image.LANCZOS)


# ---------------------------------------------------------------- text sprites

def text_sprite(fitted: FittedText, color: tuple[int, ...], *, align: str = "left", box_width: float | None = None) -> tuple[Image.Image, Rect]:
    pad = 8
    w = int(math.ceil((box_width or fitted.width) + pad * 2))
    h = int(math.ceil(fitted.height + pad * 2 + fitted.line_height * 0.1))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    rect = draw_text_lines(d, fitted, (pad, pad), color, align=align, box_width=box_width, shadow=None if _light() else (0, 0, 0, 150))
    return img, rect.offset(-pad, -pad)


def _light() -> bool:
    """True for a custom design on a light background: dark text without shadows, light caption boxes."""
    from .core.themes import active_style

    return bool(active_style().get("light"))


def _on_accent(color: tuple[int, ...], dark: tuple[int, int, int]) -> tuple[int, int, int]:
    from .core.design import on_accent

    return on_accent(color[:3], dark)


def chip_sprite(text: str, color: tuple[int, int, int], size: int) -> Image.Image:
    from .core.themes import active_style

    kind = active_style().get("kicker", "pill")
    fnt = font("display", size, "Bold")
    tw = measure(text, fnt)[2]
    h = int(size * 1.0 + 20)
    w = int(tw + 40)
    scale = 2
    if kind == "text":   # plain accent text over a short accent rule
        w = int(tw + 8)
    img = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    ink = rgba(color)
    if kind == "tag":    # solid square-cornered tag with dark text
        d.rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius=4 * scale, fill=rgba(color))
        ink = _on_accent(color, (10, 10, 14)) + (255,)
    elif kind == "text":
        d.rounded_rectangle((0, h * scale - 5 * scale, 46 * scale, h * scale - 1), radius=2 * scale, fill=rgba(color))
    else:
        d.rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius=h * scale // 2, fill=rgba(color, 0.16), outline=rgba(color, 0.9), width=2 * scale)
    cx = (w * scale / 2) if kind != "text" else 0
    d.text((cx, h * scale / 2 + scale - (3 * scale if kind == "text" else 0)), text, font=font("display", size * scale, "Bold"), fill=ink, anchor="mm" if kind != "text" else "lm")
    return img.resize((w, h), Image.LANCZOS)


# ---------------------------------------------------------------- per-scene runtime

class SceneRuntime:
    def __init__(self, video_spec: dict[str, Any], scene: dict[str, Any], index: int, count: int, timing: SceneTiming) -> None:
        self.spec = video_spec
        self.scene = scene
        self.index = index
        self.count = count
        self.timing = timing
        cls = scene_class(scene["visual_type"])
        self.layout = scene.get("layout") or cls.layout  # render-only override (Phase 3.4 visual plans)
        from .core.themes import active_style

        self.look = active_style()
        if self.layout == "split" and self.look.get("side") == "top" and not any(str(p.get("text", "")).strip() for p in scene.get("key_points", [])):
            self.layout = "wide"   # title above a full-width card (scenes with a point list need the column)
        zones = LAYOUTS["split_right" if self.layout == "split" and self.look.get("side") == "right" else self.layout]
        self.text_zone: Rect = zones["text"]
        self.stage_rect: Rect = zones["stage"]
        self.stage = cls(scene, timing, self.stage_rect.w, self.stage_rect.h)
        self.report = SceneLayoutReport(scene["id"], stage_rect=self.stage_rect)
        self.sprites: list[Sprite] = []
        self.captions: list[Sprite] = []
        self._static: Image.Image | None = None
        self._radius = int(self.look.get("radius", 22)) if self.layout != "hero" else max(6, int(self.look.get("radius", 22)) + 6)
        self._mask = rounded_mask((int(self.stage_rect.w), int(self.stage_rect.h)), self._radius)
        self._border = self._build_border()
        self._build_text_column()
        self._build_rank_badge()
        self._build_captions()
        self._build_topbar()
        self._probe_stage_text()
        self._solve_camera()

    # ---- layout

    def _build_border(self) -> Image.Image:
        w, h = int(self.stage_rect.w), int(self.stage_rect.h)
        img = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        edge = CARD_EDGE if self.layout != "hero" else HERO_EDGE
        accent = self.stage.accent
        border = self.look.get("border", "line")
        if border == "accent":   # a bold accent frame
            d.rounded_rectangle((2, 2, w * 2 - 3, h * 2 - 3), radius=self._radius * 2, outline=accent + (255,), width=8)
        elif border != "none":
            d.rounded_rectangle((1, 1, w * 2 - 2, h * 2 - 2), radius=self._radius * 2, outline=edge + (255,), width=4)
        if border != "accent":
            d.rounded_rectangle((60, 1, 260, 7), radius=3, fill=accent + (255,))
        return img.resize((w, h), Image.LANCZOS)

    def _register_screen(self, owner: str, text: str, rect: Rect, zone: Rect, fits: bool, appear: float = 0.0, vanish: float = math.inf) -> None:
        self.report.screen_text.append(TextRecord(owner, text, rect, zone, fits and zone.contains(rect) and SAFE.contains(rect), "screen", appear, vanish))

    def _build_rank_badge(self) -> None:
        """List videos (2026-11-28): a big "#7" badge in the stage's top-left corner of every scene of a countdown entry."""
        rank = self.scene.get("rank")
        if not isinstance(rank, int) or rank <= 0:
            return
        text = f"#{rank}"
        size = 96 if self.layout != "hero" else 120
        fnt = font("display", size, "Bold")
        tw = measure(text, fnt)[2]
        w, h = int(tw + 56), int(size * 1.18 + 24)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, w - 1, h - 1), radius=max(6, min(28, int(self.look.get("radius", 22)))), fill=rgba(self.stage.accent))
        d.text((w / 2, h / 2), text, font=fnt, fill=_on_accent(self.stage.accent, (12, 14, 18)) + (255,), anchor="mm")
        x, y = int(self.stage_rect.x0 + 28), int(self.stage_rect.y0 + 28)
        self.sprites.append(Sprite(img, x, y, 0.0))
        self._register_screen("rank", text, Rect(x, y, x + w, y + h), self.stage_rect, True)

    def _build_text_column(self) -> None:
        scene, zone = self.scene, self.text_zone
        accent = self.stage.accent
        if scene.get("tag") == "reported":
            accent = (255, 176, 32)    # news: unconfirmed reports in amber
        elif scene.get("tag") == "confirmed":
            accent = (64, 214, 120)    # news: officially confirmed in green
        kicker = "" if self.look.get("kicker") == "none" else str(scene.get("kicker", "")).upper()
        self._title = float(self.look.get("title_scale", 1.0))
        points = [p for p in scene.get("key_points", []) if str(p.get("text", "")).strip()]
        headline = str(scene["headline"]).upper() if self.look.get("uppercase_titles") else scene["headline"]
        if self.layout == "split":
            self._stack_split(zone, kicker, headline, scene["subhead"], points, accent)
        elif self.layout == "hero":
            self._stack_simple(zone, kicker, headline, scene["subhead"], accent, headline_max=104, sub_max=40)
        elif self.layout == "focus":
            self._stack_focus(zone, kicker, headline, accent)
        else:
            self._stack_wide(zone, kicker, headline, scene["subhead"], accent)

    def _stack_split(self, zone: Rect, kicker: str, headline: str, subhead: str, points: list[dict[str, Any]], accent: tuple[int, int, int]) -> None:
        for scale in (1.0, 0.92, 0.85, 0.78, 0.72):
            items: list[tuple[str, Any, float]] = []
            chip = chip_sprite(kicker, accent, int(26 * scale)) if kicker else None
            head = fit_text(headline, family="display", max_width=zone.w, max_height=240 * scale, max_size=int(96 * scale * self._title), min_size=48, max_lines=2)
            sub = fit_text(subhead, family="body_semibold", max_width=zone.w, max_height=150 * scale, max_size=int(40 * scale), min_size=26, max_lines=3, variation="Regular", leading=0.98)
            pts = [fit_text(str(p["text"]), family="body", max_width=zone.w - 74, max_height=100 * scale, max_size=int(34 * scale), min_size=24, max_lines=2, variation="Regular", leading=0.98) for p in points]
            gaps = {"chip": 26 * scale, "head": 18 * scale, "sub": 40 * scale, "rule": 34 * scale, "pt": 26 * scale}
            total = (chip.height + gaps["chip"] if chip else 0) + head.height + gaps["head"] + sub.height
            if pts:
                total += gaps["sub"] + 4 + gaps["rule"] + sum(p.height for p in pts) + gaps["pt"] * (len(pts) - 1)
            ok = head.fits and sub.fits and all(p.fits for p in pts) and total <= zone.h
            if ok or scale == 0.72:
                break
        y = zone.y0 + max(0.0, (zone.h - total) / 2) * 0.6
        if chip:
            self.sprites.append(Sprite(chip, int(zone.x0), int(y), 0.05))
            self._register_screen("kicker", kicker, Rect(zone.x0, y, zone.x0 + chip.width, y + chip.height), zone, True, 0.05)
            y += chip.height + gaps["chip"]
        img, r = text_sprite(head, INK)
        self.sprites.append(Sprite(img, int(zone.x0 - 8), int(y - 8), 0.15))
        self._register_screen("headline", headline, r.offset(zone.x0, y), zone, head.fits, 0.15)
        y += head.height + gaps["head"]
        img, r = text_sprite(sub, MUTED)
        self.sprites.append(Sprite(img, int(zone.x0 - 8), int(y - 8), 0.35))
        self._register_screen("subhead", subhead, r.offset(zone.x0, y), zone, sub.fits, 0.35)
        y += sub.height
        if not pts:
            return
        y += gaps["sub"]
        rule = Image.new("RGBA", (96, 4), accent + (255,))
        self.sprites.append(Sprite(rule, int(zone.x0), int(y), 0.5, slide=0))
        y += 4 + gaps["rule"]
        for i, (point, fitted) in enumerate(zip(points, pts)):
            appear = max(0.6, self.timing.cue(str(point.get("cue", "")), 0.3 + 0.25 * i) - 0.2) if point.get("cue") else 0.6 + i * 1.5
            marker = Image.new("RGBA", (88, 88), (0, 0, 0, 0))
            md = ImageDraw.Draw(marker)
            md.ellipse((4, 4, 84, 84), fill=accent + (255,))
            md.text((44, 46), str(i + 1), font=font("display", 48, "Bold"), fill=_on_accent(accent, (8, 12, 16)) + (255,), anchor="mm")
            marker = marker.resize((44, 44), Image.LANCZOS)
            first_line_mid = fitted.line_height / 2
            self.sprites.append(Sprite(marker, int(zone.x0), int(y + first_line_mid - 22 + 2), appear))
            img, r = text_sprite(fitted, INK)
            self.sprites.append(Sprite(img, int(zone.x0 + 74 - 8), int(y - 8), appear))
            self._register_screen(f"point{i + 1}", str(point["text"]), r.offset(zone.x0 + 74, y), zone, fitted.fits, appear)
            y += fitted.height + gaps["pt"]

    def _stack_simple(self, zone: Rect, kicker: str, headline: str, subhead: str, accent: tuple[int, int, int], *, headline_max: int, sub_max: int) -> None:
        backdrop = Image.new("L", (int(zone.w + 240) // 4, int(zone.h + 200) // 4), 0)
        ImageDraw.Draw(backdrop).rounded_rectangle((10, 10, backdrop.width - 10, backdrop.height - 10), radius=30, fill=170)
        backdrop = backdrop.filter(ImageFilter.GaussianBlur(14)).resize((int(zone.w + 240), int(zone.h + 200)), Image.BICUBIC)
        shade = Image.new("RGBA", backdrop.size, (BG_TOP if _light() else (4, 7, 14)) + (0,))
        shade.putalpha(backdrop)
        self.sprites.append(Sprite(shade, int(zone.x0 - 120), int(zone.y0 - 100), 0.0, slide=0, fade=0.6))
        y = zone.y0
        if kicker:
            chip = chip_sprite(kicker, accent, 26)
            self.sprites.append(Sprite(chip, int(zone.x0), int(y), 0.1))
            self._register_screen("kicker", kicker, Rect(zone.x0, y, zone.x0 + chip.width, y + chip.height), zone, True, 0.1)
            y += chip.height + 22
        head = fit_text(headline, family="display", max_width=zone.w, max_height=zone.y1 - y - 70, max_size=int(headline_max * self._title), min_size=56, max_lines=2)
        img, r = text_sprite(head, INK)
        self.sprites.append(Sprite(img, int(zone.x0 - 8), int(y - 8), 0.25))
        self._register_screen("headline", headline, r.offset(zone.x0, y), zone, head.fits, 0.25)
        y += head.height + 16
        sub = fit_text(subhead, family="body_semibold", max_width=zone.w, max_height=zone.y1 - y, max_size=sub_max, min_size=26, max_lines=2, variation="Regular", leading=0.98)
        img, r = text_sprite(sub, SUBHEAD_INK)
        self.sprites.append(Sprite(img, int(zone.x0 - 8), int(y - 8), 0.5))
        self._register_screen("subhead", subhead, r.offset(zone.x0, y), zone, sub.fits, 0.5)

    def _stack_wide(self, zone: Rect, kicker: str, headline: str, subhead: str, accent: tuple[int, int, int]) -> None:
        y = zone.y0 + 6
        if kicker:
            chip = chip_sprite(kicker, accent, 24)
            self.sprites.append(Sprite(chip, int(zone.x0), int(y), 0.1))
            self._register_screen("kicker", kicker, Rect(zone.x0, y, zone.x0 + chip.width, y + chip.height), zone, True, 0.1)
            y += chip.height + 14
        left_w = zone.w * 0.56
        head = fit_text(headline, family="display", max_width=left_w, max_height=zone.y1 - y, max_size=int(84 * self._title), min_size=48, max_lines=1)
        img, r = text_sprite(head, INK)
        self.sprites.append(Sprite(img, int(zone.x0 - 8), int(y - 8), 0.2))
        self._register_screen("headline", headline, r.offset(zone.x0, y), zone, head.fits, 0.2)
        sub_x = zone.x0 + left_w + 40
        sub = fit_text(subhead, family="body_semibold", max_width=zone.x1 - sub_x, max_height=zone.y1 - y, max_size=36, min_size=24, max_lines=2, variation="Regular")
        sy = y + (head.height - sub.height) / 2
        img, r = text_sprite(sub, MUTED, align="right", box_width=zone.x1 - sub_x)
        self.sprites.append(Sprite(img, int(sub_x - 8), int(sy - 8), 0.45))
        self._register_screen("subhead", subhead, r.offset(sub_x, sy), zone, sub.fits, 0.45)

    def _stack_focus(self, zone: Rect, kicker: str, headline: str, accent: tuple[int, int, int]) -> None:
        """One row: kicker chip + headline. The stage carries the scene, so the subhead is left out."""
        x = zone.x0
        if kicker:
            chip = chip_sprite(kicker, accent, 24)
            cy = zone.y0 + (zone.h - chip.height) / 2
            self.sprites.append(Sprite(chip, int(x), int(cy), 0.1))
            self._register_screen("kicker", kicker, Rect(x, cy, x + chip.width, cy + chip.height), zone, True, 0.1)
            x += chip.width + 26
        head = fit_text(headline, family="display", max_width=zone.x1 - x, max_height=zone.h, max_size=int(58 * self._title), min_size=40, max_lines=1)
        y = zone.y0 + (zone.h - head.height) / 2
        img, r = text_sprite(head, INK)
        self.sprites.append(Sprite(img, int(x - 8), int(y - 8), 0.2))
        self._register_screen("headline", headline, r.offset(x, y), zone, head.fits, 0.2)

    def _build_captions(self) -> None:
        from .core.themes import active_style

        caption_fill = tuple(active_style().get("caption_fill") or (5, 8, 11, 200))   # a theme may tint the caption box
        captions = [c.strip() for c in self.scene["captions"] if c.strip()]
        sentences = self.timing.sentences
        n, m = len(captions), len(sentences)
        starts = []
        for i in range(n):
            pos = i * m / n
            k = int(pos)
            frac = pos - k
            starts.append(sentences[k].start + (sentences[k].end - sentences[k].start) * frac)
        end_all = min(self.timing.duration - 0.05, sentences[-1].end + 0.35)
        zone = CAPTION_ZONE
        light = _light()
        words = tuple(INK) if light else tuple(WHITE)
        size = float(self.look.get("caption_scale", 1.0))
        for i, text in enumerate(captions):
            start = max(0.05, starts[i] - 0.1)
            end = (starts[i + 1] - 0.12) if i + 1 < n else end_all
            fitted = fit_text(text, family="body_semibold", max_width=zone.w - 120, max_height=zone.h - 36, max_size=int(42 * size), min_size=min(30, int(42 * size)), max_lines=2, variation="Regular", leading=0.98)
            kind = self.look.get("caption", "box")
            if kind == "bar":     # a full-width strip across the caption zone
                box_w, box_h = int(zone.w), int(fitted.height + 36)
                img = Image.new("RGBA", (box_w * 2, box_h * 2), (0, 0, 0, 0))
                d = ImageDraw.Draw(img)
                d.rectangle((0, 0, box_w * 2 - 1, box_h * 2 - 1), fill=caption_fill)
                d.rectangle((0, 0, box_w * 2 - 1, 5), fill=self.stage.accent + (255,))
                img = img.resize((box_w, box_h), Image.LANCZOS)
                draw_text_lines(ImageDraw.Draw(img), fitted, ((box_w - fitted.width) / 2, 18), words, align="center", box_width=fitted.width)
            elif kind == "clean":   # no box: bold text with a dark outline
                box_w, box_h = int(fitted.width + 40), int(fitted.height + 30)
                img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
                d = ImageDraw.Draw(img)
                for line_i, line in enumerate(fitted.lines):
                    lw = measure(line, fitted.font)[2]
                    d.text((box_w / 2 - lw / 2, 15 + line_i * fitted.line_height), line, font=fitted.font, fill=words + (255,),
                           stroke_width=max(3, fitted.size // 10), stroke_fill=(tuple(BG_TOP) if light else (0, 0, 0)) + (235,))
            else:
                box_w = int(fitted.width + 84)
                box_h = int(fitted.height + 36)
                img = Image.new("RGBA", (box_w * 2, box_h * 2), (0, 0, 0, 0))
                d = ImageDraw.Draw(img)
                d.rounded_rectangle((0, 0, box_w * 2 - 1, box_h * 2 - 1), radius=28, fill=caption_fill)
                d.rounded_rectangle((20, 26, 28, box_h * 2 - 26), radius=4, fill=self.stage.accent + (255,))
                img = img.resize((box_w, box_h), Image.LANCZOS)
                draw_text_lines(ImageDraw.Draw(img), fitted, (50, 16), words, align="center", box_width=fitted.width)
            x = int(WIDTH / 2 - box_w / 2)
            y = int(zone.y1 - box_h)
            self.captions.append(Sprite(img, x, y, start, end, slide=0, fade=0.18))
            self._register_screen(f"caption{i + 1}", text, Rect(x, y, x + box_w, y + box_h), zone, fitted.fits, start, end)

    def _build_topbar(self) -> None:
        series = str(self.spec.get("series", "")).upper()
        label = f"{series}" if series else ""
        img = Image.new("RGBA", (int(TOPBAR.w), int(TOPBAR.h)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        f_num = font("display", 26, "Bold")
        f_lab = font("display", 24, "SemiBold")
        chapter = self.scene.get("chapter")
        if isinstance(chapter, dict):
            self.bar_index, self.bar_count = int(chapter["index"]), int(chapter["count"])
            self.bar_fill = (float(chapter.get("start", 0.0)), float(chapter.get("end", 1.0)))
            label = str(chapter.get("title", label)).upper()
        else:
            self.bar_index, self.bar_count, self.bar_fill = self.index, self.count, (0.0, 1.0)
        num = f"{self.bar_index + 1:02d} / {self.bar_count:02d}"
        nw = measure(num, f_num)[2]
        if self.look.get("chapter_label", True):
            d.text((0, TOPBAR.h / 2), num, font=f_num, fill=CYAN + (255,), anchor="lm")
            d.line([(nw + 20, TOPBAR.h / 2 - 12), (nw + 20, TOPBAR.h / 2 + 12)], fill=DIM + (255,), width=2)
            d.text((nw + 40, TOPBAR.h / 2), label, font=f_lab, fill=MUTED + (255,), anchor="lm")
            self._register_screen("topbar", f"{num} {label}", Rect(TOPBAR.x0, TOPBAR.y0 + 18, TOPBAR.x0 + nw + 40 + measure(label, f_lab)[2], TOPBAR.y1 - 18), TOPBAR, True)
        self.topbar = img
        gap = 10 if self.bar_count <= 12 else 6
        seg_w = min(72.0, (560 - gap * (self.bar_count - 1)) / self.bar_count)
        if self.look.get("topbar") == "dots":
            seg_w = min(28.0, seg_w)
        total = self.bar_count * seg_w + (self.bar_count - 1) * gap
        self.seg_x0 = TOPBAR.x1 - total
        self.seg_geom = [(self.seg_x0 + i * (seg_w + gap), seg_w) for i in range(self.bar_count)]

    # ---- stage text probe + camera

    def _probe_stage_text(self) -> None:
        tiny = Image.new("RGBA", (2, 2))
        reg = TextRegistry()
        c = Canvas(tiny, 1.0, reg, self.scene["id"], self.stage.full, measure_only=True)
        self.stage.draw_background(Canvas(tiny, 1.0, None, measure_only=True))
        self.stage.draw_static(c)
        static_count = len(reg.records)
        done: list[TextRecord] = [TextRecord(r.owner, r.text, r.rect, r.zone, r.fits, "stage", 0.0, math.inf) for r in reg.records]
        open_: dict[tuple, TextRecord] = {}
        step = 0.1
        steps = int(self.timing.duration / step) + 1
        samples = sorted({min(self.timing.duration, k * step) for k in range(steps + 1)} | set(self._animation_samples()))
        for idx, t in enumerate(samples):
            step = (samples[idx + 1] - t) if idx + 1 < len(samples) else 0.1
            reg.records = []
            self.stage.draw_dynamic(c, t)
            seen = set()
            for rec in reg.records:
                key = (rec.text, tuple(round(v) for v in rec.rect.tuple()))
                seen.add(key)
                if key in open_:
                    open_[key].vanish = t + step
                else:
                    open_[key] = TextRecord(rec.owner, rec.text, rec.rect, rec.zone, rec.fits, "stage", t, t + step)
            for key in [key for key in open_ if key not in seen]:
                done.append(open_.pop(key))
        # a label still showing at the end of the scene stays until the end
        for rec in open_.values():
            rec.vanish = math.inf
            done.append(rec)
        self.report.stage_text = done
        self.report.keepouts = list(self.stage.keepouts)
        del static_count

    def _animation_samples(self) -> list[float]:
        """Phase 8.4 (generic content only): extra probe times that cover each reveal animation completely at 1/60 s,
        so geometry QC does not depend on where the narration timing puts the reveals relative to the 0.1 s grid."""
        if self.spec.get("layout_probe") != "all_states":
            return []
        starts: list[float] = []
        for name in ("times", "title_times", "t_detail"):
            val = getattr(self.stage, name, None)
            if isinstance(val, (int, float)):
                starts.append(float(val))
            elif isinstance(val, list):
                for v in val:
                    starts += [float(x) for x in (v if isinstance(v, list) else [v]) if isinstance(x, (int, float))]
        out = []
        for s0 in starts:
            for j in range(-12, 61):  # 0.2 s before (eased early reveals) to 1.0 s after each reveal start
                t = s0 + j / 60
                if 0.0 <= t <= self.timing.duration:
                    out.append(round(t, 4))
        return out

    def _visible_labels(self, t0: float, t1: float) -> list[TextRecord]:
        return [r for r in self.report.stage_text if r.appear < t1 and r.vanish > t0]

    def _solve_state(self, focus: Rect, protect: Rect | None) -> CameraState:
        W, H = self.stage.W, self.stage.H
        aspect = W / H
        zoom = min(self.stage.max_zoom, max(1.0, min(W / max(1, focus.w), H / max(1, focus.h))))
        while True:
            w, h = W / zoom, H / zoom
            lo_x, hi_x = w / 2, W - w / 2
            lo_y, hi_y = h / 2, H - h / 2
            if protect is not None:
                lo_x, hi_x = max(lo_x, protect.x1 - w / 2), min(hi_x, protect.x0 + w / 2)
                lo_y, hi_y = max(lo_y, protect.y1 - h / 2), min(hi_y, protect.y0 + h / 2)
            if (lo_x <= hi_x and lo_y <= hi_y) or zoom <= 1.0:
                if lo_x > hi_x:
                    lo_x = hi_x = W / 2
                if lo_y > hi_y:
                    lo_y = hi_y = H / 2
                cx = min(max(focus.cx, lo_x), hi_x)
                cy = min(max(focus.cy, lo_y), hi_y)
                del aspect
                return CameraState(cx, cy, w, h)
            zoom = max(1.0, zoom - 0.005)

    def _solve_camera(self) -> None:
        keys = sorted(self.stage.camera_keys(), key=lambda k: k.t)
        if not keys or keys[0].t > 0:
            keys.insert(0, CamKey(0.0, self.stage.full, 0.01))
        dur = self.timing.duration
        # gentle settle/push at the end so the frame never feels frozen
        last = keys[-1]
        if dur - last.t > 3.0:
            f = last.focus
            keys.append(CamKey(max(last.t + last.move, dur - 2.5), f.inset(f.w * 0.03, f.h * 0.03), 2.5))
        margin = 14
        states: list[tuple[float, float, CameraState]] = []
        for i, key in enumerate(keys):
            nxt_t = keys[i + 1].t + keys[i + 1].move if i + 1 < len(keys) else dur + 1
            protect = None
            for rec in self._visible_labels(key.t, nxt_t):
                r = rec.rect.inset(-margin)
                protect = r if protect is None else protect.union(r)
            states.append((key.t, key.move, self._solve_state(key.focus, protect)))
        self.cam_states = states
        self.report.camera_states = states

    def camera(self, t: float) -> CameraState:
        states = self.cam_states
        current = states[0][2]
        for start, move, target in states[1:]:
            if t <= start:
                break
            p = ease_in_out_cubic((t - start) / max(1e-6, move))
            current = CameraState(
                current.cx + (target.cx - current.cx) * p,
                current.cy + (target.cy - current.cy) * p,
                current.w + (target.w - current.w) * p,
                current.h + (target.h - current.h) * p,
            )
        return current

    # ---- rendering

    def static_stage(self) -> Image.Image:
        if self._static is None:
            img = Image.new("RGB", (int(self.stage.W * SS), int(self.stage.H * SS)), (0, 0, 0))
            c = Canvas(img, SS)
            self.stage.draw_background(c)
            self.stage.draw_static(c)
            self._static = img
        return self._static

    def stage_frame(self, t: float) -> Image.Image:
        t = max(0.0, min(self.timing.duration, t))
        img = self.static_stage().copy()
        self.stage.draw_dynamic(Canvas(img, SS), t)
        cam = self.camera(t)
        win = cam.window()
        out = img.resize((int(self.stage_rect.w), int(self.stage_rect.h)), Image.LANCZOS, box=(win.x0 * SS, win.y0 * SS, win.x1 * SS, win.y1 * SS)).convert("RGBA")
        out.putalpha(self._mask)
        return out

    def render(self, t: float, background: Image.Image) -> Image.Image:
        frame = background.copy()
        frame.alpha_composite(self.stage_frame(t), (int(self.stage_rect.x0), int(self.stage_rect.y0)))
        frame.alpha_composite(self._border, (int(self.stage_rect.x0), int(self.stage_rect.y0)))
        for sprite in self.sprites:
            composite_sprite(frame, sprite, t)
        frame.alpha_composite(self.topbar, (int(TOPBAR.x0), int(TOPBAR.y0)))
        d = ImageDraw.Draw(frame, "RGBA")
        progress = clamp01(t / max(0.01, self.timing.duration))
        local = self.bar_fill[0] + (self.bar_fill[1] - self.bar_fill[0]) * progress
        bar = self.look.get("topbar", "segments")
        # drawn on an RGBA frame, a see-through fill replaces the pixels and its alpha is lost in the video: mix the faint track colour instead
        track = tuple(mix(BG_TOP, (0, 0, 0) if self.look.get("light") else (255, 255, 255), 0.17)) + (255,)
        if bar == "none":
            pass
        elif bar == "line":   # one thin line across the whole width at the very top
            done = (self.bar_index + local) / max(1, self.bar_count)
            d.rectangle((0, 0, WIDTH, 5), fill=track)
            d.rectangle((0, 0, int(WIDTH * done), 5), fill=BLUE + (245,))
        else:
            for i, (x, w) in enumerate(self.seg_geom):
                fill = 1.0 if i < self.bar_index else (local if i == self.bar_index else 0.0)
                if bar == "dots":
                    cx, cy, r = x + w / 2, TOPBAR.cy, 7 if i == self.bar_index else 5
                    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(BLUE + (240,)) if fill > 0 else track)
                    continue
                y = TOPBAR.cy - 3
                d.rounded_rectangle((x, y, x + w, y + 6), radius=3, fill=track)
                if fill > 0:
                    d.rounded_rectangle((x, y, x + max(6, w * fill), y + 6), radius=3, fill=BLUE + (240,))
        for sprite in self.captions:
            composite_sprite(frame, sprite, t)
        return frame


_ALPHA_CACHE: dict[tuple[int, int], Image.Image] = {}


def composite_sprite(frame: Image.Image, sprite: Sprite, t: float) -> None:
    if t < sprite.appear or t > sprite.vanish + sprite.fade:
        return
    a_in = ease_out((t - sprite.appear) / sprite.fade) if sprite.fade > 0 else 1.0
    a_out = 1.0 if math.isinf(sprite.vanish) or t <= sprite.vanish else 1 - ease_out((t - sprite.vanish) / sprite.fade)
    alpha = clamp01(min(a_in, a_out))
    if alpha <= 0.01:
        return
    dy = int(round((1 - a_in) * sprite.slide))
    img = sprite.image
    if alpha < 0.995:
        level = int(alpha * 32)
        key = (id(sprite.image), level)
        cached = _ALPHA_CACHE.get(key)
        if cached is None:
            cached = sprite.image.copy()
            factor = level / 32
            cached.putalpha(sprite.image.getchannel("A").point(lambda v: int(v * factor)))
            _ALPHA_CACHE[key] = cached
        img = cached
    frame.alpha_composite(img, (sprite.x, sprite.y + dy))


# ---------------------------------------------------------------- whole-video timeline

class VideoRenderer:
    def __init__(self, job: dict[str, Any]) -> None:
        self.job = job
        self.spec = job["video_spec"]
        self.fps = int(job["fps"])
        self.scenes_info = job["scenes"]
        self.background = build_background()
        self.starts: list[float] = []
        cursor = 0.0
        for info in self.scenes_info:
            self.starts.append(cursor)
            cursor += info["duration"]
        self.total = cursor
        self.frame_count = int(math.ceil(self.total * self.fps))
        self._runtimes: dict[int, SceneRuntime] = {}

    def runtime(self, index: int) -> SceneRuntime:
        rt = self._runtimes.get(index)
        if rt is None:
            info = self.scenes_info[index]
            timing = SceneTiming(info["duration"], [SentenceSpan(*s) for s in info["sentences"]])
            scene = self.spec["scenes"][index]
            cls = SceneRuntime
            if scene.get("media"):  # Phase 10: licensed image/clip scenes (render-only); every other scene is unchanged
                from .visuals.compositor import media_runtime_class

                cls = media_runtime_class()
            rt = cls(self.spec, scene, index, len(self.scenes_info), timing)
            self._runtimes[index] = rt
        return rt

    def scene_at(self, t: float) -> int:
        for i in range(len(self.starts) - 1, -1, -1):
            if t >= self.starts[i]:
                return i
        return 0

    def render_frame(self, frame_index: int) -> Image.Image:
        t = frame_index / self.fps
        i = self.scene_at(t)
        if i != getattr(self, "_last_scene", i):
            _ALPHA_CACHE.clear()
            for k, rt in self._runtimes.items():
                if abs(k - i) > 1:
                    rt._static = None
        self._last_scene = i
        frame = self.runtime(i).render(t - self.starts[i], self.background)
        half = TRANSITION / 2
        # crossfade across scene boundaries (narration pauses sit inside this window)
        if i + 1 < len(self.starts) and t > self.starts[i + 1] - half:
            p = (t - (self.starts[i + 1] - half)) / TRANSITION
            other = self.runtime(i + 1).render(t - self.starts[i + 1], self.background)
            frame = Image.blend(frame, other, ease_in_out(p))
        elif i > 0 and t < self.starts[i] + half:
            p = (t - (self.starts[i] - half)) / TRANSITION
            other = self.runtime(i - 1).render(t - self.starts[i - 1], self.background)
            frame = Image.blend(other, frame, ease_in_out(p))
        fade = 1.0
        if t < FADE_IN:
            fade = ease_in_out(t / FADE_IN)
        elif t > self.total - FADE_OUT:
            fade = ease_in_out((self.total - t) / FADE_OUT)
        if fade < 1.0:
            frame = Image.blend(Image.new("RGBA", frame.size, (0, 0, 0, 255)), frame, max(0.0, fade))
        return frame


_WORKER: VideoRenderer | None = None


def _worker_init(job: dict[str, Any]) -> None:
    global _WORKER
    from .core.themes import activate_from_env

    activate_from_env()  # Phase 8: spawned workers re-import the default palette; re-apply the parent's theme if one is active
    _WORKER = VideoRenderer(job)


def _worker_frame(frame_index: int) -> bytes:
    assert _WORKER is not None
    return _WORKER.render_frame(frame_index).convert("RGB").tobytes()


def encode_video(*, job: dict[str, Any], ffmpeg: str, audio_path: Path, output_path: Path, log_path: Path, workers: int | None = None, progress: Any = print) -> int:
    renderer = VideoRenderer(job)
    frame_count = renderer.frame_count
    fps = renderer.fps
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if any((sc.get("media") or {}).get("game_audio") for sc in renderer.spec.get("scenes", [])):   # 2026-11-28: footage keeps its own sound
        from .footage import mix_footage_audio

        mixed = mix_footage_audio(renderer.spec["scenes"], renderer.starts, [i["duration"] for i in renderer.scenes_info], audio_path,
                                  output_path.with_name(output_path.stem + "_with_footage_audio.wav"), ffmpeg=ffmpeg)
        if mixed is not None:
            audio_path = mixed
        else:
            progress("  footage sound could not be mixed in; using the narration only")
    music = (job["video_spec"].get("audio") or {}).get("music")
    if music:   # 2026-12-11: a background bed under the narrator, ducked while they talk (music.py); without it the narration plays alone
        from .music import mix_music

        bedded = mix_music(audio_path, music, output_path.with_name(output_path.stem + "_with_music.wav"), duration=renderer.total, ffmpeg=ffmpeg)
        if bedded is not None:
            audio_path = bedded
            progress(f"  background music: {music.get('mood')}")
        else:
            progress("  background music could not be mixed in; using the narration only")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-framerate", str(fps), "-i", "pipe:0",
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        # veryfast: half the CPU of medium (the encoder cost more than drawing the frames) at SSIM 0.996 vs medium, ~20% smaller files
        "-c:v", "libx264", "-preset", os.environ.get("YTF_X264_PRESET", "veryfast"), "-crf", "18", "-tune", "animation",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-r", str(fps),
        "-af", "loudnorm=" + str((job["video_spec"].get("audio") or {}).get("loudnorm") or "I=-16:TP=-1.5:LRA=11"), "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-shortest", str(output_path),
    ]
    # measured 2026-11-14 with the veryfast encoder: 2 drawing processes beat 1 even on a 2-core server (141 s vs 158 s per 54 s of video)
    workers = workers or int(os.environ.get("YTF_RENDER_WORKERS") or 0) or max(2, min(10, (os.cpu_count() or 2) - 1))
    with open(log_path, "w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=log_file, stdout=subprocess.DEVNULL)
        written = 0
        try:
            ctx = mp.get_context("spawn")
            with ctx.Pool(workers, initializer=_worker_init, initargs=(job,)) as pool:
                for data in pool.imap(_worker_frame, range(frame_count), chunksize=6):
                    assert proc.stdin is not None
                    proc.stdin.write(data)
                    written += 1
                    if written % (fps * 10) == 0:
                        progress(f"  frames {written}/{frame_count}")
        except BrokenPipeError as exc:
            proc.kill()
            raise PipelineError(f"FFmpeg closed the frame pipe early; see {log_path}") from exc
        finally:
            if proc.stdin:
                proc.stdin.close()
            code = proc.wait()
    if code != 0:
        raise PipelineError(f"FFmpeg encode failed with exit code {code}; see {log_path}:\n{log_path.read_text(encoding='utf-8', errors='replace')[-2000:]}")
    if written != frame_count:
        raise PipelineError(f"Rendered {written} frames but expected {frame_count}.")
    return frame_count
