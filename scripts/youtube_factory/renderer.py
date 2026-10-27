from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageDraw, ImageFilter, ImageFont


BG = (13, 17, 22)
PANEL = (21, 29, 36)
PANEL_2 = (27, 38, 47)
TEXT = (236, 243, 247)
MUTED = (154, 170, 181)
BLUE = (31, 168, 255)
BLUE_2 = (89, 207, 255)
GREEN = (62, 211, 143)
YELLOW = (255, 196, 79)
RED = (255, 89, 106)
WHITE = (255, 255, 255)


@dataclass(frozen=True)
class CaptionCue:
    start: float
    end: float
    text: str


class FontBook:
    def __init__(self) -> None:
        self._cache: dict[tuple[str, int], ImageFont.ImageFont] = {}

    def regular(self, size: int) -> ImageFont.ImageFont:
        return self._load("regular", size)

    def bold(self, size: int) -> ImageFont.ImageFont:
        return self._load("bold", size)

    def mono(self, size: int) -> ImageFont.ImageFont:
        return self._load("mono", size)

    def _load(self, style: str, size: int) -> ImageFont.ImageFont:
        key = (style, size)
        if key in self._cache:
            return self._cache[key]

        candidates = {
            "regular": [
                Path("C:/Windows/Fonts/segoeui.ttf"),
                Path("C:/Windows/Fonts/arial.ttf"),
                Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            ],
            "bold": [
                Path("C:/Windows/Fonts/segoeuib.ttf"),
                Path("C:/Windows/Fonts/arialbd.ttf"),
                Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            ],
            "mono": [
                Path("C:/Windows/Fonts/consolab.ttf"),
                Path("C:/Windows/Fonts/consola.ttf"),
                Path("/usr/share/fonts/truetype/liberation2/LiberationMono-Bold.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
            ],
        }[style]

        font: ImageFont.ImageFont | None = None
        for candidate in candidates:
            if candidate.exists():
                font = ImageFont.truetype(str(candidate), size=size)
                break

        if font is None:
            font = ImageFont.load_default()

        self._cache[key] = font
        return font


def render_scene_frames(
    *,
    video_spec: dict[str, Any],
    scene: dict[str, Any],
    scene_number: int,
    scene_count: int,
    duration: float,
    output_dir: Path,
) -> int:
    width = int(video_spec["width"])
    height = int(video_spec["height"])
    fps = int(video_spec["fps"])
    frame_count = max(1, math.ceil(duration * fps))
    output_dir.mkdir(parents=True, exist_ok=True)

    fonts = FontBook()
    cues = build_caption_cues(scene["captions"], duration)
    base = build_scene_base(video_spec, scene, scene_number, scene_count, fonts)

    for frame_index in range(frame_count):
        t = frame_index / fps
        progress = min(1.0, t / max(duration, 0.001))
        image = base.copy()
        draw_motion(image, scene["visual_type"], t, progress)
        draw_scene_progress(image, scene_number, scene_count, progress, fonts)
        active = active_caption(cues, t)
        if active:
            draw_caption(image, active, fonts)
        draw_fade(image, t, duration)
        image.convert("RGB").save(
            output_dir / f"frame_{frame_index + 1:05d}.jpg",
            quality=88,
            subsampling=1,
        )

    return frame_count


def render_thumbnail(video_spec: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fonts = FontBook()
    width, height = 1280, 720
    image = Image.new("RGBA", (width, height), BG + (255,))
    draw = ImageDraw.Draw(image, "RGBA")

    draw_background_grid(draw, width, height, scale=0.75)
    draw.rounded_rectangle((52, 52, 1228, 668), radius=24, outline=BLUE + (105,), width=3)
    draw.rounded_rectangle((82, 82, 1198, 638), radius=18, outline=(255, 255, 255, 30), width=1)

    draw_text_block(
        draw,
        "BATTERY DIES",
        (84, 96),
        fonts.bold(92),
        WHITE,
        max_width=720,
        line_gap=6,
    )
    draw_text_block(
        draw,
        "OVERNIGHT?",
        (84, 194),
        fonts.bold(92),
        BLUE_2,
        max_width=760,
        line_gap=6,
    )
    draw_text_block(
        draw,
        "Weak battery  |  parasitic draw  |  charging fault",
        (92, 330),
        fonts.bold(31),
        TEXT,
        max_width=760,
        line_gap=4,
    )

    draw_battery(draw, (825, 140), 310, 190, level=0.24, weak=True, label="LOW")
    draw_current_path(draw, [(990, 360), (1025, 448), (894, 520), (744, 474)], width=7)
    draw_lightning(draw, (736, 394), scale=1.4)
    draw_meter(draw, (860, 458), 184, "DRAW", "KEY OFF")
    draw.rounded_rectangle((84, 516, 654, 595), radius=12, fill=(11, 16, 20, 225))
    draw.text((112, 536), "TEST FIRST. REPLACE ONLY WHAT FAILS.", font=fonts.bold(31), fill=WHITE)

    image.convert("RGB").save(output_path, quality=94)


def build_caption_cues(captions: list[str], duration: float) -> list[CaptionCue]:
    cleaned = [caption.strip() for caption in captions if caption.strip()]
    if not cleaned:
        return []

    intro = min(0.4, duration * 0.08)
    outro = min(0.2, duration * 0.04)
    available = max(0.8, duration - intro - outro)
    weights = [max(3, len(caption.split())) for caption in cleaned]
    weight_total = sum(weights)

    cues: list[CaptionCue] = []
    cursor = intro
    for caption, weight in zip(cleaned, weights):
        span = available * (weight / weight_total)
        cues.append(CaptionCue(start=cursor, end=min(duration, cursor + span), text=caption))
        cursor += span

    if cues:
        cues[-1] = CaptionCue(cues[-1].start, max(cues[-1].end, duration - outro), cues[-1].text)
    return cues


def active_caption(cues: list[CaptionCue], t: float) -> str | None:
    for cue in cues:
        if cue.start <= t <= cue.end:
            return cue.text
    return None


def build_scene_base(
    video_spec: dict[str, Any],
    scene: dict[str, Any],
    scene_number: int,
    scene_count: int,
    fonts: FontBook,
) -> Image.Image:
    width = int(video_spec["width"])
    height = int(video_spec["height"])
    image = Image.new("RGBA", (width, height), BG + (255,))
    draw = ImageDraw.Draw(image, "RGBA")

    draw_background_grid(draw, width, height)
    draw.text((90, 60), f"{scene_number:02d}/{scene_count:02d}", font=fonts.mono(27), fill=BLUE_2)
    draw.text((90, 98), "BATTERY DIAGNOSTICS", font=fonts.bold(27), fill=MUTED)

    visual_type = scene["visual_type"]
    if visual_type == "overnight_failure":
        draw_overnight_scene(draw, scene, fonts)
    elif visual_type == "weak_battery":
        draw_weak_battery_scene(draw, scene, fonts)
    elif visual_type == "parasitic_draw":
        draw_parasitic_draw_scene(draw, scene, fonts)
    elif visual_type == "charging_system":
        draw_charging_system_scene(draw, scene, fonts)
    elif visual_type == "diagnostic_path":
        draw_diagnostic_path_scene(draw, scene, fonts)
    elif visual_type == "summary_flow":
        draw_summary_flow_scene(draw, scene, fonts)
    else:
        draw_generic_scene(draw, scene, fonts)

    return image


def draw_background_grid(draw: ImageDraw.ImageDraw, width: int, height: int, scale: float = 1.0) -> None:
    spacing = int(88 * scale)
    for x in range(0, width + spacing, spacing):
        alpha = 24 if x % (spacing * 4) else 42
        draw.line((x, 0, x, height), fill=(61, 82, 96, alpha), width=1)
    for y in range(0, height + spacing, spacing):
        alpha = 20 if y % (spacing * 4) else 36
        draw.line((0, y, width, y), fill=(61, 82, 96, alpha), width=1)
    draw.rectangle((0, 0, width, height), fill=(0, 0, 0, 26))


def draw_headline(
    draw: ImageDraw.ImageDraw,
    scene: dict[str, Any],
    fonts: FontBook,
    *,
    x: int = 105,
    y: int = 210,
    max_width: int = 760,
) -> None:
    draw_text_block(draw, scene["headline"], (x, y), fonts.bold(82), WHITE, max_width=max_width, line_gap=6)
    draw_text_block(draw, scene["subhead"], (x, y + 205), fonts.regular(38), MUTED, max_width=max_width, line_gap=7)


def draw_overnight_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=780)
    draw_car_outline(draw, (1020, 560), 590, 180)
    draw_battery(draw, (1120, 266), 370, 218, level=0.19, weak=True, label="LOW")
    draw_clock(draw, (1500, 245), 132, "AM")
    draw_current_path(draw, [(1324, 502), (1438, 588), (1320, 704), (1048, 666)], width=8)
    draw.text((1118, 778), "overnight drain", font=fonts.bold(35), fill=BLUE_2)
    draw_lightning(draw, (998, 374), scale=1.2)


def draw_weak_battery_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=760)
    panel = (930, 190, 1690, 810)
    draw.rounded_rectangle(panel, radius=22, fill=PANEL + (238,), outline=(255, 255, 255, 34), width=2)
    draw.text((978, 232), "LOAD TEST VIEW", font=fonts.bold(32), fill=BLUE_2)
    draw_battery(draw, (1010, 332), 430, 245, level=0.46, weak=True, label="NO LOAD")
    draw_meter(draw, (1480, 350), 160, "SAG", "UNDER LOAD")
    draw_current_path(draw, [(1190, 628), (1315, 690), (1510, 690)], width=7)
    draw.rounded_rectangle((1014, 688, 1314, 756), radius=12, fill=(255, 89, 106, 50), outline=RED + (170,), width=2)
    draw.text((1046, 708), "voltage drops", font=fonts.bold(34), fill=WHITE)


def draw_parasitic_draw_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=790)
    draw_car_outline(draw, (945, 468), 650, 205)
    draw_battery(draw, (960, 234), 296, 165, level=0.38, weak=False, label="KEY OFF")
    draw_meter(draw, (1335, 205), 170, "mA", "DRAW")
    draw_current_path(draw, [(1115, 410), (1220, 488), (1390, 488), (1508, 434)], width=8)
    draw.rounded_rectangle((1414, 372, 1644, 470), radius=16, fill=PANEL_2 + (240,), outline=YELLOW + (150,), width=2)
    draw.text((1444, 395), "awake", font=fonts.bold(33), fill=YELLOW)
    draw.text((1444, 430), "module", font=fonts.bold(33), fill=WHITE)
    draw.rounded_rectangle((1012, 742, 1638, 822), radius=14, fill=(11, 16, 20, 230))
    draw.text((1048, 763), "Key off does not mean zero current.", font=fonts.bold(34), fill=TEXT)


def draw_charging_system_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=760)
    draw.rounded_rectangle((908, 184, 1694, 826), radius=24, fill=PANEL + (238,), outline=(255, 255, 255, 34), width=2)
    draw_alternator(draw, (1085, 475), 170, fonts)
    draw_battery(draw, (1360, 384), 260, 158, level=0.62, weak=False, label="CHARGE")
    draw_current_path(draw, [(1194, 476), (1300, 476), (1360, 476)], width=9)
    draw.line((936, 690, 1250, 434, 1598, 684), fill=(114, 128, 137, 170), width=8)
    draw.text((946, 724), "belt", font=fonts.bold(30), fill=MUTED)
    draw.text((1288, 724), "cables", font=fonts.bold(30), fill=MUTED)
    draw.text((1478, 724), "regulation", font=fonts.bold(30), fill=MUTED)


def draw_diagnostic_path_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=740)
    steps = [
        ("01", "state of charge"),
        ("02", "battery load test"),
        ("03", "key-off draw"),
        ("04", "charging output"),
        ("05", "cables and grounds"),
    ]
    left, top = 930, 170
    for index, (number, label) in enumerate(steps):
        y = top + index * 126
        draw.rounded_rectangle((left, y, 1655, y + 88), radius=16, fill=PANEL + (238,), outline=(255, 255, 255, 36), width=2)
        draw.rounded_rectangle((left + 22, y + 19, left + 94, y + 69), radius=12, fill=BLUE + (220,))
        draw.text((left + 39, y + 29), number, font=fonts.bold(25), fill=BG)
        draw.text((left + 126, y + 25), label.upper(), font=fonts.bold(35), fill=WHITE)
        if index < len(steps) - 1:
            draw.line((left + 58, y + 88, left + 58, y + 126), fill=BLUE + (150,), width=4)
    draw_lightning(draw, (1590, 165), scale=0.75)


def draw_summary_flow_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=760)
    start = (1060, 250, 1570, 340)
    draw.rounded_rectangle(start, radius=18, fill=PANEL + (240,), outline=BLUE + (150,), width=3)
    draw.text((1100, 276), "dead after sitting overnight", font=fonts.bold(33), fill=WHITE)
    boxes = [
        ((900, 480, 1190, 610), "weak\nbattery", RED),
        ((1230, 480, 1520, 610), "parasitic\ndraw", YELLOW),
        ((1560, 480, 1850, 610), "charging\nfault", BLUE_2),
    ]
    for box, label, color in boxes:
        cx = (box[0] + box[2]) // 2
        draw.line((1315, 340, cx, box[1]), fill=BLUE + (130,), width=4)
        draw.rounded_rectangle(box, radius=18, fill=PANEL_2 + (242,), outline=color + (180,), width=3)
        lines = label.split("\n")
        draw.text((box[0] + 34, box[1] + 28), lines[0].upper(), font=fonts.bold(30), fill=WHITE)
        draw.text((box[0] + 34, box[1] + 68), lines[1].upper(), font=fonts.bold(30), fill=color)
        draw.line((cx, box[3], 1375, 738), fill=color + (120,), width=4)
    draw.rounded_rectangle((1125, 738, 1625, 832), radius=18, fill=(11, 16, 20, 238), outline=GREEN + (180,), width=3)
    draw.text((1182, 766), "verified repair", font=fonts.bold(40), fill=GREEN)


def draw_generic_scene(draw: ImageDraw.ImageDraw, scene: dict[str, Any], fonts: FontBook) -> None:
    draw_headline(draw, scene, fonts, max_width=1120)


def draw_scene_progress(
    image: Image.Image,
    scene_number: int,
    scene_count: int,
    progress: float,
    fonts: FontBook,
) -> None:
    draw = ImageDraw.Draw(image, "RGBA")
    x0, y0, x1 = 320, 78, 1800
    draw.rounded_rectangle((x0, y0, x1, y0 + 10), radius=5, fill=(255, 255, 255, 30))
    fill_width = int((x1 - x0) * (((scene_number - 1) + progress) / scene_count))
    draw.rounded_rectangle((x0, y0, x0 + fill_width, y0 + 10), radius=5, fill=BLUE + (230,))
    draw.text((1700, 98), "rendered original visuals", font=fonts.regular(24), fill=(154, 170, 181, 160))


def draw_motion(image: Image.Image, visual_type: str, t: float, progress: float) -> None:
    draw = ImageDraw.Draw(image, "RGBA")
    routes = {
        "overnight_failure": [(1048, 666), (1320, 704), (1438, 588), (1324, 502)],
        "weak_battery": [(1018, 628), (1190, 628), (1315, 690), (1510, 690)],
        "parasitic_draw": [(1115, 410), (1220, 488), (1390, 488), (1508, 434)],
        "charging_system": [(1194, 476), (1300, 476), (1360, 476), (1516, 476)],
        "diagnostic_path": [(988, 214), (988, 340), (988, 466), (988, 592), (988, 718)],
        "summary_flow": [(1315, 340), (1050, 480), (1375, 738), (1705, 480), (1375, 738)],
    }
    route = routes.get(visual_type, [(980, 540), (1500, 540)])

    pulse = 0.5 + 0.5 * math.sin(t * math.tau * 0.8)
    for offset in range(6):
        phase = (t * 0.28 + offset / 6.0) % 1.0
        x, y = point_on_polyline(route, phase)
        radius = int(8 + pulse * 4)
        draw.ellipse((x - radius * 2, y - radius * 2, x + radius * 2, y + radius * 2), fill=BLUE + (40,))
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=BLUE_2 + (230,))

    scan_x = int(900 + 860 * progress)
    draw.line((scan_x, 160, scan_x, 846), fill=BLUE + (34,), width=3)


def draw_fade(image: Image.Image, t: float, duration: float) -> None:
    fade_time = min(0.45, duration * 0.1)
    alpha = 0.0
    if t < fade_time:
        alpha = 1.0 - (t / fade_time)
    elif t > duration - fade_time:
        alpha = (t - (duration - fade_time)) / fade_time
    if alpha <= 0:
        return
    overlay = Image.new("RGBA", image.size, (0, 0, 0, int(255 * min(1.0, alpha))))
    image.alpha_composite(overlay)


def draw_caption(image: Image.Image, text: str, fonts: FontBook) -> None:
    draw = ImageDraw.Draw(image, "RGBA")
    font = fonts.bold(46)
    max_width = 1350
    lines = wrap_text(draw, text, font, max_width)
    lines = lines[:2]
    line_height = text_bbox(draw, "Ag", font)[3] + 10
    box_height = 56 + line_height * len(lines)
    x0, x1 = 285, 1635
    y1 = 1008
    y0 = y1 - box_height
    draw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=(6, 10, 13, 224), outline=BLUE + (145,), width=2)
    draw.rounded_rectangle((x0 + 18, y0 + 22, x0 + 28, y1 - 22), radius=5, fill=BLUE_2 + (240,))

    y = y0 + 28
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_width = bbox[2] - bbox[0]
        draw.text(((1920 - line_width) / 2, y), line, font=font, fill=WHITE)
        y += line_height


def draw_text_block(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    *,
    max_width: int,
    line_gap: int,
) -> int:
    x, y = xy
    lines = wrap_text(draw, text, font, max_width)
    line_height = text_bbox(draw, "Ag", font)[3] + line_gap
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += line_height
    return y


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if text_bbox(draw, trial, font)[2] <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def text_bbox(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int, int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return (bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1])


def draw_battery(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    width: int,
    height: int,
    *,
    level: float,
    weak: bool,
    label: str,
) -> None:
    x, y = xy
    terminal_w = max(18, width // 18)
    body = (x, y, x + width, y + height)
    terminal = (x + width, y + height * 0.34, x + width + terminal_w, y + height * 0.66)
    draw.rounded_rectangle(body, radius=18, fill=PANEL_2 + (245,), outline=BLUE + (170,), width=4)
    draw.rounded_rectangle(terminal, radius=6, fill=BLUE + (160,))
    inner_margin = 18
    inner = (
        x + inner_margin,
        y + inner_margin,
        x + width - inner_margin,
        y + height - inner_margin,
    )
    draw.rounded_rectangle(inner, radius=12, fill=(7, 12, 16, 245))
    fill_color = RED if weak else GREEN
    fill_width = int((inner[2] - inner[0] - 12) * max(0.05, min(level, 1.0)))
    draw.rounded_rectangle(
        (inner[0] + 6, inner[1] + 6, inner[0] + 6 + fill_width, inner[3] - 6),
        radius=9,
        fill=fill_color + (214,),
    )
    draw.text((x + 28, y + height + 18), label, font=FontBook().bold(max(24, width // 11)), fill=WHITE)
    if weak:
        draw.line((x + width * 0.42, y + 34, x + width * 0.35, y + height - 34), fill=YELLOW + (210,), width=5)
        draw.line((x + width * 0.52, y + 34, x + width * 0.45, y + height - 34), fill=YELLOW + (180,), width=5)


def draw_car_outline(draw: ImageDraw.ImageDraw, xy: tuple[int, int], width: int, height: int) -> None:
    x, y = xy
    body = [
        (x, y + height * 0.58),
        (x + width * 0.11, y + height * 0.34),
        (x + width * 0.33, y + height * 0.22),
        (x + width * 0.68, y + height * 0.22),
        (x + width * 0.86, y + height * 0.38),
        (x + width, y + height * 0.55),
        (x + width * 0.95, y + height * 0.76),
        (x + width * 0.08, y + height * 0.76),
    ]
    draw.line(body + [body[0]], fill=BLUE + (160,), width=5, joint="curve")
    draw.arc((x + width * 0.14, y + height * 0.58, x + width * 0.32, y + height * 0.95), 180, 360, fill=TEXT + (190,), width=5)
    draw.arc((x + width * 0.68, y + height * 0.58, x + width * 0.86, y + height * 0.95), 180, 360, fill=TEXT + (190,), width=5)
    draw.line((x + width * 0.38, y + height * 0.28, x + width * 0.31, y + height * 0.52), fill=(255, 255, 255, 80), width=3)
    draw.line((x + width * 0.46, y + height * 0.28, x + width * 0.55, y + height * 0.52), fill=(255, 255, 255, 80), width=3)


def draw_clock(draw: ImageDraw.ImageDraw, center: tuple[int, int], radius: int, label: str) -> None:
    x, y = center
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=BLUE + (170,), width=5, fill=(11, 16, 20, 220))
    draw.line((x, y, x, y - radius * 0.52), fill=WHITE + (220,), width=5)
    draw.line((x, y, x + radius * 0.46, y + radius * 0.2), fill=WHITE + (220,), width=5)
    draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=BLUE_2 + (230,))
    draw.text((x - radius * 0.28, y + radius + 16), label, font=FontBook().bold(32), fill=MUTED)


def draw_meter(draw: ImageDraw.ImageDraw, center: tuple[int, int], radius: int, value: str, label: str) -> None:
    x, y = center
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(8, 13, 17, 235), outline=BLUE + (145,), width=4)
    draw.arc((x - radius + 22, y - radius + 22, x + radius - 22, y + radius - 22), 200, 340, fill=BLUE_2 + (220,), width=8)
    angle = math.radians(312)
    draw.line((x, y, x + math.cos(angle) * radius * 0.62, y + math.sin(angle) * radius * 0.62), fill=YELLOW + (230,), width=6)
    draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill=WHITE + (230,))
    font_book = FontBook()
    draw.text((x - radius * 0.38, y + radius * 0.22), value, font=font_book.bold(34), fill=WHITE)
    draw.text((x - radius * 0.48, y + radius * 0.48), label, font=font_book.bold(20), fill=MUTED)


def draw_alternator(draw: ImageDraw.ImageDraw, center: tuple[int, int], radius: int, fonts: FontBook) -> None:
    x, y = center
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(8, 13, 17, 240), outline=BLUE + (170,), width=5)
    for angle in range(0, 360, 45):
        rad = math.radians(angle)
        draw.line(
            (x, y, x + math.cos(rad) * radius * 0.82, y + math.sin(rad) * radius * 0.82),
            fill=(255, 255, 255, 72),
            width=4,
        )
    draw.ellipse((x - 52, y - 52, x + 52, y + 52), fill=PANEL_2 + (245,), outline=WHITE + (80,), width=3)
    draw.text((x - 86, y + radius + 22), "ALTERNATOR", font=fonts.bold(29), fill=WHITE)
    draw.arc((x - radius - 24, y - radius - 24, x + radius + 24, y + radius + 24), 300, 80, fill=BLUE_2 + (220,), width=6)


def draw_current_path(
    draw: ImageDraw.ImageDraw,
    points: Iterable[tuple[int, int]],
    *,
    width: int,
) -> None:
    pts = list(points)
    if len(pts) < 2:
        return
    draw.line(pts, fill=BLUE + (76,), width=width + 10, joint="curve")
    draw.line(pts, fill=BLUE_2 + (200,), width=width, joint="curve")


def draw_lightning(draw: ImageDraw.ImageDraw, xy: tuple[int, int], *, scale: float) -> None:
    x, y = xy
    pts = [
        (x + 26 * scale, y),
        (x - 20 * scale, y + 96 * scale),
        (x + 32 * scale, y + 88 * scale),
        (x - 8 * scale, y + 188 * scale),
        (x + 92 * scale, y + 58 * scale),
        (x + 35 * scale, y + 66 * scale),
    ]
    draw.polygon(pts, fill=YELLOW + (228,))
    draw.line(pts + [pts[0]], fill=WHITE + (90,), width=max(2, int(3 * scale)))


def point_on_polyline(points: list[tuple[int, int]], phase: float) -> tuple[float, float]:
    if len(points) == 1:
        return points[0]
    lengths = []
    total = 0.0
    for start, end in zip(points, points[1:]):
        length = math.dist(start, end)
        lengths.append(length)
        total += length
    if total <= 0:
        return points[0]
    target = (phase % 1.0) * total
    cursor = 0.0
    for (start, end), length in zip(zip(points, points[1:]), lengths):
        if cursor + length >= target:
            local = (target - cursor) / max(length, 0.001)
            return (start[0] + (end[0] - start[0]) * local, start[1] + (end[1] - start[1]) * local)
        cursor += length
    return points[-1]
