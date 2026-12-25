"""Phase 8 profile-aware thumbnail engine (1280x720). No vehicle/battery artwork: abstract shapes + profile icons.

Compositions: subject_headline, split_comparison, concept_diagram, icon_focal, timeline_focal, statistic_focal,
question_answer. Rules: at most 2 text ideas, dominant headline preferably 2-5 words, no footer slogan unless
explicitly allowed. Automatic checks: safe area, text zone, text/text and text/art overlap, contrast >= 4.5:1,
minimum text size, output size. Colors come from the active theme (gfx module values at render time).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from . import gfx
from .gfx import Canvas, mix, rgba
from .layout import Rect, draw_text_lines, fit_text
from .scenes_generic import draw_icon
from .thumbnail_v2 import contrast_ratio

TW, TH = 1280, 720
SAFE = Rect(48, 40, TW - 48, TH - 40)
TEXT_ZONE = Rect(64, 92, 700, 628)
ART_ZONE = Rect(736, 64, TW - 56, TH - 64)
MIN_HEADLINE_PX = 84
MIN_SECOND_PX = 40
KNOWN_KEYS = {"engine", "style", "headline", "subtext", "value", "icon", "left_icon", "right_icon", "highlight", "footer", "allow_footer", "photo"}
STYLES = ("subject_headline", "split_comparison", "concept_diagram", "icon_focal", "timeline_focal", "statistic_focal", "question_answer")
# 2026-11-28: covers built on one of the video's own pictures (`photo`, chosen by visuals.attach.cover_photo); the look picks the layout
PHOTO_COVERS = ("photo_full", "photo_right", "photo_left", "photo_band")
PHOTO_TEXT_ZONES = {"photo_full": Rect(64, 92, 760, 628), "photo_right": Rect(64, 92, 600, 628), "photo_left": Rect(680, 92, TW - 64, 628),
                    "photo_band": Rect(80, 438, TW - 80, 640)}


def _cover_fit(path: str, w: int, h: int) -> Image.Image:
    with Image.open(path) as im:
        im = im.convert("RGB")
        scale = max(w / im.width, h / im.height)
        im = im.resize((max(w, round(im.width * scale)), max(h, round(im.height * scale))), Image.LANCZOS)
        x, y = (im.width - w) // 2, (im.height - h) // 2
        return im.crop((x, y, x + w, y + h))


def _photo_cover(layout: str, photo: str, S: int) -> tuple[Image.Image, Rect, tuple[int, int, int]]:
    """(2x background with the picture placed for `layout`, the text zone, the headline colour). Text always sits on a darkened or solid
    area so the contrast check passes; the picture is colour graded like the video's shots."""
    from .visuals.compositor import grade

    W, H = TW * S, TH * S
    base = Image.new("RGB", (W, H))
    for i in range(60):
        ImageDraw.Draw(base).rectangle((0, H * i / 60, W, H * (i + 1) / 60 + 1), fill=mix(gfx.BG_TOP, gfx.BG_BOTTOM, i / 60))
    zone = PHOTO_TEXT_ZONES[layout]
    if layout in ("photo_full", "photo_band"):
        pic = grade(_cover_fit(photo, W, H))
        base = pic.copy()
        shade = Image.new("L", (W, 1), 0)
        for x in range(W):
            if layout == "photo_full":   # dark on the left where the headline sits, clear on the right
                a = max(0.0, 1 - x / (W * 0.72)) ** 1.15 * 0.88
                shade.putpixel((x, 0), int(255 * a))
        if layout == "photo_full":
            base = Image.composite(Image.new("RGB", (W, H), (6, 6, 10)), base, shade.resize((W, H)))
        else:   # a solid accent band across the bottom with the headline on it
            d = ImageDraw.Draw(base)
            d.rectangle((0, int(410 * S), W, int(668 * S)), fill=mix(gfx.BG_TOP, (0, 0, 0), 0.35))
            d.rectangle((0, int(410 * S), W, int(422 * S)), fill=gfx.BLUE)
        return base, zone, gfx.WHITE
    split = int(W * 0.47)
    pic = grade(_cover_fit(photo, W - split + int(160 * S), H))
    mask = Image.new("L", (pic.width, 1), 255)
    for x in range(int(160 * S)):   # soft edge into the solid side
        mask.putpixel((x if layout == "photo_right" else pic.width - 1 - x, 0), int(255 * (x / (160 * S)) ** 1.4))
    px = split - int(160 * S) if layout == "photo_right" else 0
    base.paste(pic, (px, 0), mask.resize(pic.size))
    return base, zone, gfx.WHITE


def _art(c: Canvas, style: str, cfg: dict[str, Any]) -> dict[str, Rect]:
    accent, second, warm, ink = gfx.BLUE, gfx.CYAN, gfx.AMBER, gfx.INK
    a = ART_ZONE
    boxes: dict[str, Rect] = {}
    if style in ("subject_headline", "icon_focal"):
        r = 170 if style == "icon_focal" else 150
        cx, cy = a.cx, a.cy
        c.circle(cx, cy, r + 18, outline=rgba(accent, 0.55), width=6)
        c.circle(cx, cy, r, fill=rgba(mix(gfx.CARD, accent, 0.22)))
        draw_icon(c, str(cfg.get("icon", "bulb")), cx, cy, r * 0.55, ink if style == "subject_headline" else accent)
        boxes["focal"] = Rect(cx - r - 24, cy - r - 24, cx + r + 24, cy + r + 24)
    elif style == "split_comparison":
        w = (a.w - 40) / 2
        for k, (icon, tone) in enumerate(((cfg.get("left_icon", "cross"), gfx.RED), (cfg.get("right_icon", "check"), gfx.GREEN))):
            box = Rect(a.x0 + k * (w + 40), a.y0 + 70, a.x0 + k * (w + 40) + w, a.y1 - 70)
            c.rect(box.tuple(), fill=rgba(gfx.CARD), outline=rgba(tone), width=5, radius=26)
            draw_icon(c, str(icon), box.cx, box.cy, min(80, w * 0.32), tone)
            boxes[f"panel{k}"] = box
        c.text("VS", (a.cx, a.cy), 44, rgba(ink), anchor="mm", register=False)
    elif style == "concept_diagram":
        cx, cy = a.cx, a.cy
        sat = [(cx + 175 * math.cos(t), cy + 190 * math.sin(t)) for t in (-math.pi / 2 + k * math.pi / 2 for k in range(4))]
        for (x, y) in sat:
            c.line([(cx, cy), (x, y)], rgba(gfx.STEEL), 6)
        for i, (x, y) in enumerate(sat):
            c.circle(x, y, 46, fill=rgba(gfx.CARD), outline=rgba(second), width=5)
            boxes[f"node{i}"] = Rect(x - 52, y - 52, x + 52, y + 52)
        c.circle(cx, cy, 86, fill=rgba(mix(gfx.CARD, accent, 0.3)), outline=rgba(accent), width=6)
        draw_icon(c, str(cfg.get("icon", "chip")), cx, cy, 46, ink)
        boxes["center"] = Rect(cx - 92, cy - 92, cx + 92, cy + 92)
    elif style == "timeline_focal":
        y = a.cy
        xs = [a.x0 + 72 + (a.w - 144) * k / 4 for k in range(5)]  # endpoints keep the highlight ring inside the art zone
        c.line([(xs[0], y), (xs[-1], y)], rgba(gfx.STEEL), 8)
        hi = int(cfg.get("highlight", 3)) % 5
        for k, x in enumerate(xs):
            rr = 34 if k == hi else 18
            c.circle(x, y, rr, fill=rgba(warm if k == hi else second))
        c.circle(xs[hi], y, 58, outline=rgba(warm, 0.6), width=5)
        boxes["timeline"] = Rect(xs[0] - 64, y - 64, xs[-1] + 64, y + 64)
    elif style == "question_answer":
        c.circle(a.cx - 40, a.cy, 175, fill=rgba(mix(gfx.CARD, accent, 0.2)))
        c.text("?", (a.cx - 40, a.cy + 8), 260, rgba(accent), anchor="mm", register=False)
        boxes["question"] = Rect(a.cx - 220, a.cy - 180, a.cx + 140, a.cy + 180)
        draw_icon(c, str(cfg.get("icon", "bulb")), a.x1 - 80, a.y0 + 90, 46, warm)
        boxes["hint"] = Rect(a.x1 - 136, a.y0 + 34, a.x1 - 24, a.y0 + 146)
    elif style == "statistic_focal":
        c.rect((a.x0 + 20, a.y0 + 60, a.x1 - 20, a.y1 - 60), fill=rgba(gfx.CARD), outline=rgba(accent), width=5, radius=30)
        boxes["stat_panel"] = Rect(a.x0 + 20, a.y0 + 60, a.x1 - 20, a.y1 - 60)
    return boxes


def render_thumbnail_generic(video_spec: dict[str, Any], output_path: Path) -> dict[str, Any]:
    """The cover in the active look's colours. A custom design on a light or mid-tone background brings its own darker cover colours
    (core/design.py "cover_palette"), because the headline is white."""
    from .core.themes import active_style

    cover = {k: tuple(v) for k, v in (active_style().get("cover_palette") or {}).items() if hasattr(gfx, k)}
    before = {k: getattr(gfx, k) for k in cover}
    try:
        for k, v in cover.items():
            setattr(gfx, k, v)
        return _render_cover(video_spec, output_path)
    finally:
        for k, v in before.items():
            setattr(gfx, k, v)


def _render_cover(video_spec: dict[str, Any], output_path: Path) -> dict[str, Any]:
    cfg = dict(video_spec.get("thumbnail", {}))
    style = str(cfg.get("style", "subject_headline"))
    errors: list[str] = []
    warnings: list[str] = []
    if style not in STYLES:
        errors.append(f"unknown thumbnail style '{style}'")
        style = "subject_headline"
    headline = str(cfg.get("headline", "")).strip().upper()
    subtext = str(cfg.get("subtext", "")).strip().upper()
    value = str(cfg.get("value", "")).strip().upper() if style == "statistic_focal" else ""
    ideas = [t for t in (headline, subtext, value) if t]
    if not headline:
        errors.append("thumbnail needs a headline")
    if len(ideas) > 2:
        errors.append(f"{len(ideas)} text ideas; the maximum is 2 ({ideas})")
    words = len(headline.split())
    if words > 7:
        errors.append(f"headline has {words} words; keep it to 2-5")
    elif words > 5 or words < 2:
        warnings.append(f"headline has {words} words; 2-5 reads best")
    unknown = sorted(set(cfg) - KNOWN_KEYS)
    if unknown:
        warnings.append(f"unknown thumbnail keys ignored: {unknown}")
    footer = str(cfg.get("footer", "")).strip()
    if footer and not cfg.get("allow_footer"):
        errors.append("footer slogans are off by default (set allow_footer to use one)")

    S = 2
    from .core.themes import active_style

    cover = str(active_style().get("cover") or "classic")
    photo = str(cfg.get("photo") or "")
    use_photo = cover in PHOTO_COVERS and photo and Path(photo).is_file() and style != "statistic_focal"
    text_zone = TEXT_ZONE
    if use_photo:
        img, text_zone, _ink = _photo_cover(cover, photo, S)
        background_only = img.resize((TW, TH), Image.LANCZOS).convert("RGB")
        art_boxes: dict[str, Rect] = {}
        style = cover
    else:
        img = Image.new("RGB", (TW * S, TH * S), (0, 0, 0))
        c = Canvas(img, S)
        for i in range(60):
            y0 = TH * i / 60
            c.rect((0, y0, TW, y0 + TH / 60 + 1), fill=rgba(mix(gfx.BG_TOP, gfx.BG_BOTTOM, i / 60)))
        glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
        Canvas(glow, S).circle(ART_ZONE.cx, ART_ZONE.cy, 260, fill=rgba(gfx.BLUE, 0.35))
        img = Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(80 * S))).convert("RGB")
        background_only = img.resize((TW, TH), Image.LANCZOS).convert("RGB")
        c = Canvas(img, S)
        art_boxes = _art(c, style, cfg)

    plan: list[tuple[str, Any, tuple[int, int, int], tuple[float, float], Rect]] = []
    TZ = text_zone
    lines = 2 if style == "photo_band" else 3
    head = fit_text(headline, family="display", max_width=TZ.w, max_height=TZ.h * (0.66 if subtext else 0.9), max_size=128, min_size=MIN_HEADLINE_PX, max_lines=lines, variation="Bold SemiCondensed")
    if not head.fits and not subtext:  # wider server fonts (Liberation Sans, not Bahnschrift) can need a 4th line for a 5-word headline
        four = fit_text(headline, family="display", max_width=TZ.w, max_height=TZ.h * 0.9, max_size=128, min_size=MIN_HEADLINE_PX, max_lines=lines + 1, variation="Bold SemiCondensed")
        head = four if four.fits else head
    sub = fit_text(subtext, family="display", max_width=TZ.w, max_height=TZ.h * 0.26, max_size=60, min_size=MIN_SECOND_PX, max_lines=2, variation="SemiBold") if subtext else None
    block = head.height + ((30 + sub.height) if sub else 0)
    y = TZ.y0 + max(0.0, (TZ.h - block) / 2)
    plan.append((headline, head, gfx.WHITE, (TZ.x0, y), TZ))
    if sub:
        plan.append((subtext, sub, gfx.AMBER, (TZ.x0, y + head.height + 30), TZ))
    if value:
        panel = art_boxes["stat_panel"]
        val = fit_text(value, family="display", max_width=panel.w - 60, max_height=panel.h - 60, max_size=170, min_size=72, max_lines=2, variation="Bold SemiCondensed")
        plan.append((value, val, gfx.WHITE, (panel.cx - val.width / 2, panel.cy - val.height / 2), panel))

    d = ImageDraw.Draw(img, "RGBA")
    records = []
    for text, fitted, color, origin, zone in plan:
        rect = draw_text_lines(d, fitted, origin, color + (255,), scale=S, shadow=(0, 0, 0, 170))
        records.append((text, fitted, color, rect, zone))
    final = img.resize((TW, TH), Image.LANCZOS).convert("RGB")

    checks = []
    for text, fitted, color, rect, zone in records:
        entry = {"text": text, "font_px": fitted.size, "box": [round(v) for v in rect.tuple()], "lines": len(fitted.lines)}
        if not fitted.fits:
            errors.append(f"'{text}' does not fit at minimum size")
        if not SAFE.contains(rect):
            errors.append(f"'{text}' {entry['box']} leaves the safe area")
        if not zone.contains(rect):
            errors.append(f"'{text}' {entry['box']} leaves its zone")
        if zone is TZ:
            for name, box in art_boxes.items():
                if rect.intersects(box):
                    errors.append(f"'{text}' overlaps the {name} graphic")
        minimum = MIN_HEADLINE_PX if text == headline else MIN_SECOND_PX
        if fitted.size < minimum:
            errors.append(f"'{text}' is {fitted.size}px; minimum is {minimum}px")
        base = background_only if zone is TZ else final
        sample = base.crop(tuple(int(v) for v in rect.tuple())).resize((1, 1), Image.BOX).getpixel((0, 0))
        if zone is not TZ:
            sample = gfx.CARD  # the value sits on the stat panel
        ratio = contrast_ratio(color, sample)
        entry["contrast"] = round(ratio, 2)
        if ratio < 4.5:
            errors.append(f"'{text}' contrast {ratio:.2f}:1 is below 4.5:1")
        checks.append(entry)
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            if records[i][3].intersects(records[j][3]):
                errors.append(f"text overlap: '{records[i][0]}' x '{records[j][0]}'")
    for name, box in art_boxes.items():
        if not ART_ZONE.contains(box) or not SAFE.contains(box):
            errors.append(f"{name} graphic {[round(v) for v in box.tuple()]} leaves the art zone / safe area")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    final.save(output_path, optimize=True)
    with Image.open(output_path) as saved:
        if saved.size != (TW, TH):
            errors.append(f"saved thumbnail is {saved.size}, expected {(TW, TH)}")
    return {"path": str(output_path), "size": [TW, TH], "engine": "generic", "style": style, "cover": cover if use_photo else "classic", "text_ideas": len(ideas), "text": checks, "errors": errors, "warnings": warnings}
