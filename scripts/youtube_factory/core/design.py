"""Custom video design (2026-12-24): the customer's own colours, fonts, layout and motion on top of a look (themes/*.json).

A design is a small dict of choices (OPTIONS, FONTS, COLORS). normalize() cleans what the customer sent; themed() turns a look plus a
design into a complete theme (palette + style) that core.themes.apply_theme() activates like any other. Everything left out keeps the
look's own value. Colours that would be hard to read are moved toward black or white, never refused.
"""

from __future__ import annotations

import copy
import re
from typing import Any

RGB = tuple[int, int, int]

COLORS = ("background", "background2", "panel", "accent", "accent2", "text")
# id: (name, CSS family for the web preview, theme "fonts"). The files ship in the SaaS image (deploy/Dockerfile.saas fonts-*).
FONTS: dict[str, tuple[str, str, dict[str, str]]] = {
    "classic": ("Classic", "Liberation Sans, Arial", {"display": "LiberationSans-Bold.ttf", "body": "LiberationSans-Regular.ttf", "body_semibold": "LiberationSans-Bold.ttf"}),
    "inter": ("Inter", "Inter", {"display": "InterDisplay-ExtraBold.otf", "body": "Inter-Regular.otf", "body_semibold": "Inter-SemiBold.otf", "body_bold": "Inter-Bold.otf"}),
    "manrope": ("Manrope", "Manrope", {"display": "Manrope-ExtraBold.ttf", "body": "Manrope-Regular.ttf", "body_semibold": "Manrope-SemiBold.ttf", "body_bold": "Manrope-Bold.ttf"}),
    "lato": ("Lato", "Lato", {"display": "Lato-Black.ttf", "body": "Lato-Regular.ttf", "body_semibold": "Lato-Semibold.ttf", "body_bold": "Lato-Bold.ttf"}),
    "cabin": ("Cabin", "Cabin", {"display": "Cabin-Bold.otf", "body": "Cabin-Regular.otf", "body_semibold": "Cabin-SemiBold.otf", "body_bold": "Cabin-Bold.otf"}),
    "bebas": ("Bebas Neue", "Bebas Neue", {"display": "BebasNeue-Bold.otf"}),   # capitals only: titles
    "spartan": ("League Spartan", "League Spartan", {"display": "LeagueSpartan-ExtraBold.otf"}),
    "slab": ("Roboto Slab", "Roboto Slab", {"display": "RobotoSlab-Bold.otf", "body": "RobotoSlab-Regular.otf", "body_semibold": "RobotoSlab-Bold.otf"}),
    "vollkorn": ("Vollkorn", "Vollkorn", {"display": "Vollkorn-Bold.ttf", "body": "Vollkorn-Regular.ttf", "body_semibold": "Vollkorn-SemiBold.ttf", "body_bold": "Vollkorn-Bold.ttf"}),
    "comfortaa": ("Comfortaa", "Comfortaa", {"display": "Comfortaa-Bold.ttf", "body": "Comfortaa-Regular.ttf", "body_semibold": "Comfortaa-Bold.ttf"}),
}
TITLE_FONTS = tuple(FONTS)
BODY_FONTS = tuple(k for k, f in FONTS.items() if "body" in f[2])

CORNERS = {"square": 3, "soft": 18, "round": 38}
SIZES = {"small": 0.84, "normal": 1.0, "large": 1.18}
MOTION = {"calm": 0.7, "normal": 1.0, "lively": 1.45}
GRADES: dict[str, dict[str, Any]] = {
    "natural": {"contrast": 1.0, "warmth": 0.0, "tint": [0, 0, 0], "tint_amount": 0.0, "saturation": 1.0},
    "warm": {"contrast": 1.05, "warmth": 0.16, "tint": [150, 90, 40], "tint_amount": 0.07, "saturation": 1.05},
    "cool": {"contrast": 1.06, "warmth": -0.14, "tint": [40, 90, 150], "tint_amount": 0.08, "saturation": 0.95},
    "vivid": {"contrast": 1.12, "warmth": 0.0, "tint": [0, 0, 0], "tint_amount": 0.0, "saturation": 1.35},
    "muted": {"contrast": 0.96, "warmth": 0.03, "tint": [90, 90, 90], "tint_amount": 0.08, "saturation": 0.62},
    "mono": {"contrast": 1.1, "warmth": 0.0, "tint": [0, 0, 0], "tint_amount": 0.0, "saturation": 0.0},
}
OPTIONS: dict[str, tuple[str, ...]] = {
    "titlePosition": ("left", "right", "top"), "pictures": ("framed", "full"), "corners": tuple(CORNERS), "border": ("line", "accent", "none"),
    "captions": ("box", "bar", "clean"), "progress": ("segments", "dots", "line", "none"), "tag": ("pill", "tag", "text", "none"),
    "titleSize": tuple(SIZES), "captionSize": tuple(SIZES), "transition": ("fade", "cut"), "motion": tuple(MOTION), "grade": tuple(GRADES),
    "cover": ("classic", "photo_full", "photo_right", "photo_left", "photo_band"), "titleFont": TITLE_FONTS, "bodyFont": BODY_FONTS,
}
FLAGS = ("uppercase", "grid", "chapterLabel")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def normalize(raw: Any) -> dict[str, Any] | None:
    """The design to store (only known choices), or None when nothing was chosen. ValueError names what the customer must fix."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("That design could not be read.")
    out: dict[str, Any] = {}
    for key, allowed in OPTIONS.items():
        v = raw.get(key)
        if v in (None, ""):
            continue
        if v not in allowed:
            raise ValueError(f"Choose one of the listed options for {key}.")
        out[key] = v
    for key in FLAGS:
        if raw.get(key) is not None:
            if not isinstance(raw[key], bool):
                raise ValueError(f"Choose on or off for {key}.")
            out[key] = raw[key]
    colors = raw.get("colors") or {}
    if not isinstance(colors, dict):
        raise ValueError("Those colors could not be read.")
    picked = {}
    for key in COLORS:
        v = colors.get(key)
        if v in (None, ""):
            continue
        if not isinstance(v, str) or not _HEX.fullmatch(v):
            raise ValueError("Colors need to look like #1a2b3c.")
        picked[key] = v.lower()
    if picked:
        out["colors"] = picked
    return out or None


# ---------------------------------------------------------------- colour maths

def rgb(hexcolor: str) -> RGB:
    return int(hexcolor[1:3], 16), int(hexcolor[3:5], 16), int(hexcolor[5:7], 16)


def hexc(c: Any) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c[:3])


def _mix(a: Any, b: Any, t: float) -> RGB:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))  # type: ignore[return-value]


def luminance(c: Any) -> float:
    def lin(v: float) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])


def contrast(a: Any, b: Any) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable(color: RGB, on: tuple[RGB, ...], ratio: float, light: bool) -> RGB:
    """color, moved toward black (light designs) or white (dark ones) until it reaches `ratio` against every surface in `on`."""
    target = (0, 0, 0) if light else (255, 255, 255)
    for step in range(21):
        c = _mix(color, target, step / 20)
        if all(contrast(c, s) >= ratio for s in on):
            return c
    return target


def is_light(bg: Any) -> bool:
    """True when black text reads better than white on this colour."""
    return contrast(bg, (0, 0, 0)) > contrast(bg, (255, 255, 255))


def _same_side(color: RGB, bg: RGB, light: bool) -> RGB:
    """color, moved toward the background until it is light (or dark) like the background is."""
    for step in range(11):
        c = _mix(color, bg, step / 10)
        if is_light(c) == light:
            return c
    return bg


def palette_for(base: dict[str, Any], colors: dict[str, str]) -> tuple[dict[str, RGB], bool]:
    """(complete palette, light?) from the look's palette and the picked colours. Surfaces the customer can't pick follow the ones they can."""
    def pick(key: str, name: str) -> RGB:
        return rgb(colors[key]) if key in colors else tuple(base[name])  # type: ignore[return-value]

    bg = pick("background", "BG_TOP")
    light = is_light(bg)
    base_light = is_light(base["BG_TOP"])
    # a colour that was not picked follows the background when the look's own one belongs to the other kind of background
    bg2 = rgb(colors["background2"]) if "background2" in colors else (_mix(bg, (0, 0, 0) if light else (255, 255, 255), 0.07) if "background" in colors else tuple(base["BG_BOTTOM"]))
    bg2 = _same_side(bg2, bg, light)   # text has to read on both ends of the gradient
    ink0: RGB = rgb(colors["text"]) if "text" in colors else (tuple(base["INK"]) if light == base_light else ((20, 24, 32) if light else (240, 244, 250)))
    panel = rgb(colors["panel"]) if "panel" in colors else (_mix(bg, (255, 255, 255), 0.75 if light else 0.07) if "background" in colors else tuple(base["CARD"]))
    panel = _same_side(panel, bg, light)
    surfaces = (bg, bg2, panel)
    ink = readable(ink0, surfaces, 7.0, light)
    accent = readable(pick("accent", "BLUE"), surfaces, 3.6, light)
    accent2 = readable(pick("accent2", "CYAN") if "accent2" in colors or "accent" not in colors else _mix(accent, ink, 0.35), surfaces, 3.6, light)
    tone = {k: readable(tuple(base[k]), surfaces, 3.6, light) for k in ("GREEN", "AMBER", "RED")}
    p: dict[str, RGB] = {
        "BG_TOP": bg, "BG_BOTTOM": bg2, "CARD": panel, "CARD_EDGE": _mix(panel, ink, 0.24), "INK": ink,
        "MUTED": readable(_mix(ink, panel, 0.34), surfaces, 4.5, light), "DIM": _mix(ink, panel, 0.6), "STEEL": _mix(ink, panel, 0.45),
        "BLUE": accent, "CYAN": accent2, **tone, "PANEL": _mix(panel, bg, 0.45), "PANEL_ALT": _mix(panel, bg, 0.25),
        "PANEL_ACTIVE": _mix(panel, accent, 0.2), "NODE_FILL": _mix(panel, bg, 0.4), "ICON_FILL": _mix(panel, bg, 0.7), "ICON_INK": _mix(panel, bg, 0.6),
        "ICON_DARK": _mix(panel, bg, 0.8), "ICON_BODY": _mix(panel, ink, 0.14), "BADGE_INK": on_accent(accent),
        "HERO_EDGE": _mix(panel, ink, 0.28), "SUBHEAD_INK": readable(_mix(ink, panel, 0.16), surfaces, 5.5, light)}
    return p, light


def on_accent(accent: Any, dark: RGB = (8, 14, 18)) -> RGB:
    """Text colour for a solid accent fill: dark unless white reads clearly better."""
    return dark if contrast(accent, dark) >= 4.5 or contrast(accent, dark) >= contrast(accent, (255, 255, 255)) else (255, 255, 255)


def themed(theme: dict[str, Any], design: dict[str, Any] | None) -> dict[str, Any]:
    """A copy of the look with the customer's design applied (the look itself when there is none)."""
    if not design:
        return theme
    out = copy.deepcopy(theme)
    st = out["style"] = dict(out.get("style") or {})
    if design.get("colors"):
        dark_base = out["palette"]
        pal, light = palette_for(dark_base, design["colors"])
        out["palette"] = {**dark_base, **{k: list(v) for k, v in pal.items()}}
        st["glow"] = list(_mix(pal["BG_TOP"], pal["BLUE"], 0.45))
        st["caption_fill"] = [*(_mix(pal["BG_TOP"], (255, 255, 255), 0.6) if light else _mix(pal["BG_TOP"], (0, 0, 0), 0.5)), 224]
        st["light"] = light
        if light or contrast(pal["BG_TOP"], (255, 255, 255)) < 8 or contrast(pal["BG_BOTTOM"], (255, 255, 255)) < 8:
            # covers have a white headline, so they need a dark ground: a deep shade of the accent (light designs) or of the background
            ground = _mix(pal["BLUE"], (8, 10, 16), 0.82) if light else _mix(pal["BG_TOP"], (0, 0, 0), 0.55)
            cover, _ = palette_for(dark_base, {"background": hexc(ground), "accent": design["colors"].get("accent") or hexc(pal["BLUE"])})
            st["cover_palette"] = {k: list(v) for k, v in cover.items()}
    fonts = dict(st.get("fonts") or {})
    if design.get("titleFont"):
        fonts["display"] = FONTS[design["titleFont"]][2]["display"]
    if design.get("bodyFont"):
        for k in ("body", "body_semibold", "body_bold"):
            fonts.pop(k, None)
        fonts.update({k: v for k, v in FONTS[design["bodyFont"]][2].items() if k != "display"})
    st["fonts"] = fonts
    for key, name in (("titlePosition", "side"), ("pictures", "stage"), ("border", "border"), ("captions", "caption"), ("progress", "topbar"),
                      ("tag", "kicker"), ("transition", "transition"), ("cover", "cover"), ("uppercase", "uppercase_titles"),
                      ("grid", "grid"), ("chapterLabel", "chapter_label")):
        if key in design:
            st[name] = design[key]
    for key, name, table in (("corners", "radius", CORNERS), ("titleSize", "title_scale", SIZES), ("captionSize", "caption_scale", SIZES),
                             ("motion", "motion_scale", MOTION), ("grade", "grade", GRADES)):
        if key in design:
            st[name] = table[design[key]]
    return out


def _nearest(table: dict[str, float], value: float) -> str:
    return min(table, key=lambda k: abs(table[k] - value))


def design_of(theme: dict[str, Any]) -> dict[str, Any]:
    """The look written as a complete design: what the editor starts from. "grade" is left out (each look has its own)."""
    from .themes import NEUTRAL_STYLE

    st, pal = {**NEUTRAL_STYLE, **(theme.get("style") or {})}, theme["palette"]
    display, body = st["fonts"].get("display"), st["fonts"].get("body")
    return {"colors": {"background": hexc(pal["BG_TOP"]), "background2": hexc(pal["BG_BOTTOM"]), "panel": hexc(pal["CARD"]), "accent": hexc(pal["BLUE"]),
                       "accent2": hexc(pal["CYAN"]), "text": hexc(pal["INK"])},
            "titleFont": next((k for k, f in FONTS.items() if f[2]["display"] == display), "classic"),
            "bodyFont": next((k for k, f in FONTS.items() if body and f[2].get("body") == body), "classic"),
            "titlePosition": st["side"], "pictures": st.get("stage") or "framed", "corners": _nearest(CORNERS, float(st["radius"])), "border": st["border"],
            "captions": st["caption"], "progress": st["topbar"], "tag": st["kicker"], "transition": st["transition"],
            "motion": _nearest(MOTION, float(st["motion_scale"])), "cover": st["cover"], "uppercase": bool(st["uppercase_titles"]),
            "titleSize": "normal", "captionSize": "normal", "grid": True, "chapterLabel": True}


def preview_colors(theme: dict[str, Any], design: dict[str, Any] | None) -> dict[str, Any]:
    """The colours the video will really use (after the readability adjustments), for the editor's preview."""
    t = themed(theme, design)
    pal, st = t["palette"], t.get("style") or {}
    fill = st.get("caption_fill") or (5, 8, 11, 200)
    light = bool(st.get("light"))
    return {"background": hexc(pal["BG_TOP"]), "background2": hexc(pal["BG_BOTTOM"]), "panel": hexc(pal["CARD"]), "edge": hexc(pal["CARD_EDGE"]),
            "accent": hexc(pal["BLUE"]), "accent2": hexc(pal["CYAN"]), "text": hexc(pal["INK"]), "muted": hexc(pal["MUTED"]),
            "onAccent": hexc(on_accent(pal["BLUE"])), "caption": f"rgba({fill[0]},{fill[1]},{fill[2]},{fill[3] / 255:.2f})",
            "captionText": hexc(pal["INK"]) if light else "#ffffff", "light": light}
