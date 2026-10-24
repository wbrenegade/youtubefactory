"""Phase 2 thumbnail: 1280x720, zone-based layout with automatic bounds/overlap/contrast checks."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from .gfx import AMBER, CYAN, RED, WHITE, Canvas, battery, car_side, mix, rgba
from .layout import Rect, draw_text_lines, fit_text, font, measure

TW, TH = 1280, 720
SAFE = Rect(48, 40, TW - 48, TH - 40)
TEXT_ZONE = Rect(64, 92, 700, 628)
ART_ZONE = Rect(736, 64, TW - 56, TH - 64)
MIN_HEADLINE_PX = 96
MIN_TAGLINE_PX = 30


def _luminance(rgb: tuple[float, float, float]) -> float:
    def ch(c: float) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def render_thumbnail_v2(video_spec: dict[str, Any], output_path: Path) -> dict[str, Any]:
    cfg = video_spec.get("thumbnail", {})
    line1 = str(cfg.get("line_1", "BATTERY DEAD")).upper()
    line2 = str(cfg.get("line_2", "OVERNIGHT?")).upper()
    tagline = str(cfg.get("tagline", "")).upper()
    # optional overrides (Phase 3.4); defaults reproduce the original layout exactly
    footer_text = str(cfg.get("footer", "TEST FIRST. REPLACE ONLY WHAT FAILS.")).upper()
    head_max = int(cfg.get("headline_max_px", 132))
    tag_max = int(cfg.get("tagline_max_px", 44))
    errors: list[str] = []
    warnings: list[str] = []
    S = 2
    img = Image.new("RGB", (TW * S, TH * S), (0, 0, 0))
    c = Canvas(img, S)

    # background: night gradient, grid, red glow behind the battery
    for i in range(60):
        y0 = TH * i / 60
        c.rect((0, y0, TW, y0 + TH / 60 + 1), fill=rgba(mix((6, 10, 20), (20, 28, 42), i / 60)))
    rng = random.Random(11)
    for _ in range(70):
        x, y = rng.uniform(ART_ZONE.x0, TW), rng.uniform(0, TH * 0.55)
        c.circle(x, y, rng.uniform(1, 2.2), fill=rgba(WHITE, rng.uniform(0.25, 0.7)))
    glow_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gc = Canvas(glow_layer, S)
    gc.circle(980, 260, 230, fill=rgba(RED, 0.42))
    img = Image.alpha_composite(img.convert("RGBA"), glow_layer.filter(ImageFilter.GaussianBlur(70 * S))).convert("RGB")
    c = Canvas(img, S)
    ground = 640
    c.rect((0, ground, TW, TH), fill=rgba((10, 13, 17)))
    c.line([(0, ground), (TW, ground)], rgba((60, 76, 90)), 2, joint=None)

    # art: big low battery + parked car (no overlap, all inside ART_ZONE)
    batt = Rect(812, 150, 1150, 350)
    battery(c, batt, level=0.12, level_color=RED, show_cells=False)
    c.text("LOW", (batt.cx, batt.cy - 8), 78, rgba(RED), anchor="mm", register=False)
    car_w = 470
    car_x = ART_ZONE.x1 - car_w
    car_side(c, car_x, ground, car_w)
    art_boxes = {"battery": Rect(batt.x0, batt.y0 - 46, batt.x1, batt.y1), "car": Rect(car_x, ground - car_w * 0.3, car_x + car_w, ground + 10)}

    # text column: two headline lines share one size so they read as a single phrase
    line_h = max(150, int(head_max * 1.14))
    f1 = fit_text(line1, family="display", max_width=TEXT_ZONE.w, max_height=line_h, max_size=head_max, min_size=MIN_HEADLINE_PX, max_lines=1, variation="Bold SemiCondensed")
    f2 = fit_text(line2, family="display", max_width=TEXT_ZONE.w, max_height=line_h, max_size=head_max, min_size=MIN_HEADLINE_PX, max_lines=1, variation="Bold SemiCondensed")
    size = min(f1.size, f2.size)
    f1 = fit_text(line1, family="display", max_width=TEXT_ZONE.w, max_height=line_h, max_size=size, min_size=size, max_lines=1, variation="Bold SemiCondensed")
    f2 = fit_text(line2, family="display", max_width=TEXT_ZONE.w, max_height=line_h, max_size=size, min_size=size, max_lines=1, variation="Bold SemiCondensed")
    tag = fit_text(tagline, family="display", max_width=TEXT_ZONE.w - 56, max_height=max(60, int(tag_max * 1.36)), max_size=tag_max, min_size=MIN_TAGLINE_PX, max_lines=1, variation="SemiBold") if tagline else None

    plan: list[tuple[str, Any, tuple[int, ...], tuple[float, float]]] = []
    y = TEXT_ZONE.y0
    if not footer_text:  # no footer: center the headline block vertically in the text zone
        block = f1.height + 6 + f2.height + ((40 + tag.height + 30) if tag else 0)
        y = TEXT_ZONE.y0 + max(0.0, (TEXT_ZONE.h - block) / 2)
    plan.append((line1, f1, WHITE, (TEXT_ZONE.x0, y)))
    y += f1.height + 6
    plan.append((line2, f2, AMBER, (TEXT_ZONE.x0, y)))
    y += f2.height + 40
    tag_box = None
    if tag:
        tag_box = Rect(TEXT_ZONE.x0, y, TEXT_ZONE.x0 + tag.width + 56, y + tag.height + 30)
        plan.append((tagline, tag, (8, 12, 16), (TEXT_ZONE.x0 + 28, y + 15)))
    if footer_text:
        footer = fit_text(footer_text, family="body_bold", max_width=TEXT_ZONE.w, max_height=50, max_size=34, min_size=26, max_lines=1, variation="Regular")
        footer_y = TEXT_ZONE.y1 - footer.height
        plan.append((footer_text, footer, (200, 214, 224), (TEXT_ZONE.x0, footer_y)))

    background_only = img.resize((TW, TH), Image.LANCZOS).convert("RGB")
    if tag_box:
        c.rect(tag_box.tuple(), fill=rgba(CYAN), radius=tag_box.h / 2)
    d = ImageDraw.Draw(img, "RGBA")
    records = []
    for text, fitted, color, origin in plan:
        rect = draw_text_lines(d, fitted, origin, color + (255,) if len(color) == 3 else color, scale=S, shadow=(0, 0, 0, 170) if color != (8, 12, 16) else None)
        records.append((text, fitted, color, rect))

    # ---- automatic checks
    sample_base = img.resize((TW, TH), Image.LANCZOS).convert("RGB") if tag_box else background_only
    checks = []
    for text, fitted, color, rect in records:
        entry = {"text": text, "font_px": fitted.size, "box": [round(v) for v in rect.tuple()], "lines": len(fitted.lines)}
        if not fitted.fits:
            errors.append(f"'{text}' does not fit at minimum size")
        if not SAFE.contains(rect):
            errors.append(f"'{text}' {entry['box']} leaves the safe area")
        if not TEXT_ZONE.contains(rect):
            errors.append(f"'{text}' {entry['box']} leaves the text zone")
        for name, box in art_boxes.items():
            if rect.intersects(box):
                errors.append(f"'{text}' overlaps the {name} graphic")
        if text in (line1, line2) and fitted.size < MIN_HEADLINE_PX:
            errors.append(f"headline '{text}' is {fitted.size}px; minimum for mobile is {MIN_HEADLINE_PX}px")
        if text != line1 and text != line2 and fitted.size < MIN_TAGLINE_PX:
            warnings.append(f"'{text}' is small for mobile ({fitted.size}px)")
        region = (background_only if color != (8, 12, 16) else sample_base).crop(tuple(int(v) for v in rect.tuple()))
        region = region.resize((1, 1), Image.BOX).getpixel((0, 0)) if color != (8, 12, 16) else CYAN
        ratio = contrast_ratio(color[:3], region)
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
    if art_boxes["battery"].intersects(art_boxes["car"]):
        errors.append("battery graphic overlaps car graphic")

    out = img.resize((TW, TH), Image.LANCZOS).convert("RGB")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(output_path, optimize=True)
    with Image.open(output_path) as saved:
        if saved.size != (TW, TH):
            errors.append(f"saved thumbnail is {saved.size}, expected {(TW, TH)}")
    return {"path": str(output_path), "size": [TW, TH], "text": checks, "errors": errors, "warnings": warnings}
