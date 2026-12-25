"""Phase 2 scene visuals. One class per visual_type.

Every stage is drawn in logical stage coordinates (stage width W x height H). Animations are
keyed to narration timing via SceneTiming.cue("phrase"), so a reveal happens when the narrator
says the thing it illustrates.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from .gfx import (
    AMBER, BG_TOP, BLUE, CARD, CYAN, DIM, GREEN, INK, MUTED, RED, STEEL, WHITE,
    Canvas, battery, bulb_icon, calendar_icon, car_side, check_mark, chip_icon, clamp01,
    cross_mark, crystal_icon, current_dots, ease_in_out, ease_out, gauge, key_icon, label_chip,
    lerp, magnifier_icon, mix, partial_polyline, pulley, pulse, ramp, relay_icon, rgba, snowflake,
    tangent_belt, wire,
)
from .layout import Rect, fit_text
from .narration import SentenceSpan


@dataclass
class SceneTiming:
    duration: float
    sentences: list[SentenceSpan]

    def s(self, index: int, frac: float = 0.0) -> float:
        index = max(0, min(index, len(self.sentences) - 1))
        span = self.sentences[index]
        return span.start + (span.end - span.start) * frac

    @property
    def speech_end(self) -> float:
        return self.sentences[-1].end

    def cue(self, phrase: str, fallback: float = 0.5) -> float:
        """Estimated time the narrator starts saying `phrase` (character-proportional within its sentence)."""
        needle = phrase.lower()
        for span in self.sentences:
            pos = span.text.lower().find(needle)
            if pos >= 0:
                return span.start + (span.end - span.start) * (pos / max(1, len(span.text)))
        return self.speech_end * fallback


@dataclass
class CamKey:
    t: float
    focus: Rect
    move: float = 1.6


@dataclass
class Keepout:
    name: str
    rect: Rect
    group: str = ""


class StageScene:
    layout = "split"
    max_zoom = 1.10
    accent = BLUE

    def __init__(self, scene: dict[str, Any], timing: SceneTiming, stage_w: float, stage_h: float) -> None:
        self.scene = scene
        self.T = timing
        self.W = stage_w
        self.H = stage_h
        self.keepouts: list[Keepout] = []

    @property
    def full(self) -> Rect:
        return Rect(0, 0, self.W, self.H)

    def draw_background(self, c: Canvas) -> None:
        c.rect((0, 0, self.W, self.H), fill=rgba(CARD))
        from .core.themes import active_style

        if not active_style().get("grid", True):
            return
        step = 48
        for x in range(0, int(self.W) + step, step):
            c.line([(x, 0), (x, self.H)], rgba((70, 92, 108), 0.10 if x % (step * 4) else 0.2), 1, joint=None)
        for y in range(0, int(self.H) + step, step):
            c.line([(0, y), (self.W, y)], rgba((70, 92, 108), 0.10 if y % (step * 4) else 0.2), 1, joint=None)

    def draw_static(self, c: Canvas) -> None:
        pass

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        pass

    def camera_keys(self) -> list[CamKey]:
        return [CamKey(0.0, self.full, 0.01)]

    def keep(self, name: str, rect: Rect, group: str = "") -> Rect:
        self.keepouts.append(Keepout(name, rect, group))
        return rect


# ---------------------------------------------------------------- scene 1: overnight failure

class OvernightFailure(StageScene):
    layout = "hero"
    max_zoom = 1.14

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.ground = H * 0.83
        self.car_x, self.car_w = W * 0.44, W * 0.44
        self.clock = (W * 0.66, H * 0.2, 58)
        self.batt = Rect(W * 0.80, H * 0.31, W * 0.80 + 170, H * 0.31 + 92)
        self.t_dark = 0.3
        self.t_night_end = max(2.5, self.T.s(0, 1.0))
        self.t_suspects = self.T.cue("Three systems", 0.55)
        self.t_tests = self.T.cue("different test", 0.85)
        self.suspect_panel = self.keep("suspects", Rect(W * 0.03, H * 0.5, W * 0.03 + 560, H * 0.5 + 250), "hud")
        rng = random.Random(7)
        self.stars = [(rng.uniform(0, W), rng.uniform(0, self.ground * 0.7), rng.uniform(1.0, 2.6), rng.uniform(0, 6.28)) for _ in range(140)]
        self.keep("car", Rect(self.car_x, self.ground - self.car_w * 0.3, self.car_x + self.car_w, self.ground + 10), "car")
        self.keep("battery_icon", self.batt.inset(-6, -40), "hud")
        self.keep("clock", Rect(self.clock[0] - 70, self.clock[1] - 70, self.clock[0] + 70, self.clock[1] + 140), "hud")

    def draw_background(self, c: Canvas) -> None:
        W, H = self.W, self.H
        bands = 48
        for i in range(bands):
            y0 = H * i / bands
            col = mix((6, 10, 22), (22, 32, 48), i / bands)
            c.rect((0, y0, W, y0 + H / bands + 1), fill=rgba(col))
        mx, my = W * 0.93, H * 0.13
        for r, a in ((90, 0.035), (62, 0.06)):
            c.circle(mx, my, r, fill=rgba((200, 220, 255), a))
        c.circle(mx, my, 36, fill=rgba((226, 232, 240)))
        c.circle(mx + 14, my - 9, 32, fill=rgba(mix((6, 10, 22), (22, 32, 48), (my - 9) / H)))
        rng = random.Random(3)
        x = 0.0
        while x < W:
            bw = rng.uniform(60, 150)
            bh = rng.uniform(40, 150)
            c.rect((x, self.ground - bh, x + bw, self.ground), fill=rgba((24, 32, 46)))
            c.line([(x, self.ground - bh), (x + bw, self.ground - bh)], rgba((48, 62, 80)), 2, joint=None)
            for wy in range(int(self.ground - bh + 14), int(self.ground - 10), 22):
                for wx in range(int(x + 10), int(x + bw - 10), 20):
                    if rng.random() < 0.12:
                        c.rect((wx, wy, wx + 7, wy + 9), fill=rgba((255, 210, 140), 0.35))
            x += bw + rng.uniform(4, 30)
        c.rect((0, self.ground, W, H), fill=rgba((12, 15, 19)))
        c.line([(0, self.ground), (W, self.ground)], rgba((60, 76, 90), 0.8), 2, joint=None)
        for k in range(12):
            x0 = k * W / 12 + 30
            c.rect((x0, self.ground + 46, x0 + 70, self.ground + 52), fill=rgba((80, 90, 100), 0.35))
        lx = W * 0.40
        c.line([(lx, self.ground), (lx, self.ground - 300)], rgba((50, 60, 70)), 8, joint=None)
        c.line([(lx, self.ground - 300), (lx + 70, self.ground - 300)], rgba((50, 60, 70)), 8)
        c.polygon([(lx + 50, self.ground - 296), (lx + 90, self.ground - 296), (lx + 150, self.ground), (lx - 10, self.ground)], fill=rgba((255, 220, 160), 0.05))
        c.circle(lx + 70, self.ground - 292, 10, fill=rgba((255, 225, 170), 0.9))

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        W, H = self.W, self.H
        for sx, sy, sr, ph in self.stars:
            c.circle(sx, sy, sr, fill=rgba(WHITE, 0.35 + 0.45 * pulse(t * 0.35 + ph)))
        lights = 1 - ramp(t, self.t_dark, 0.6)
        anchors = car_side(c, self.car_x, self.ground, self.car_w, lights_on=lights)

        night = clamp01((t - 0.6) / max(0.5, self.t_night_end - 0.6))
        night_e = ease_in_out(night)
        cx, cy, r = self.clock
        c.circle(cx, cy, r + 8, fill=rgba((8, 12, 18), 0.92), outline=rgba(CYAN, 0.8), width=3)
        for k in range(12):
            a = k * math.tau / 12
            c.line([(cx + math.cos(a) * r * 0.78, cy + math.sin(a) * r * 0.78), (cx + math.cos(a) * r * 0.92, cy + math.sin(a) * r * 0.92)], rgba(MUTED), 3, joint=None)
        hours = 22 + 8 * night_e
        ha = math.radians((hours % 12) * 30 - 90)
        ma = math.radians((hours % 1) * 360 - 90)
        c.line([(cx, cy), (cx + math.cos(ha) * r * 0.5, cy + math.sin(ha) * r * 0.5)], rgba(INK), 6)
        c.line([(cx, cy), (cx + math.cos(ma) * r * 0.78, cy + math.sin(ma) * r * 0.78)], rgba(CYAN), 3)
        c.circle(cx, cy, 6, fill=rgba(INK))
        hour = int(hours) % 24
        label = f"{(hour % 12) or 12} {'PM' if hour >= 12 else 'AM'}"
        label_chip(c, label, (cx, cy + r + 42), size=26, edge=CYAN)

        level = lerp(0.86, 0.12, night_e)
        color = RED if level < 0.3 else (AMBER if level < 0.6 else GREEN)
        ex, ey = anchors["engine_bay"]
        c.line([(ex, ey - 10), (self.batt.cx, self.batt.y1 + 2)], rgba(color, 0.55), 3, joint=None)
        c.circle(ex, ey - 10, 7, fill=rgba(color))
        battery(c, self.batt, level=level, level_color=color, show_cells=False)
        c.text(f"{int(round(level * 100))}%", (self.batt.cx, self.batt.cy - 6), 34, rgba(INK), anchor="mm")

        if t >= self.t_suspects - 0.2:
            # three suspects, each paired with the test that separates it
            suspects = [("WEAK BATTERY", "LOAD TEST", RED), ("PARASITIC DRAW", "KEY-OFF DRAW", AMBER), ("CHARGING FAULT", "CHARGING VOLTAGE", CYAN)]
            panel = self.suspect_panel
            pa = ramp(t, self.t_suspects - 0.2, 0.4)
            c.rect(panel.tuple(), fill=rgba((6, 10, 16), 0.82 * pa), outline=rgba((60, 80, 100), 0.8 * pa), width=2, radius=18)
            c.text("THREE SUSPECTS", (panel.x0 + 28, panel.y0 + 30), 22, rgba(MUTED, pa), variation="SemiBold", anchor="lm")
            for i, (name, test, col) in enumerate(suspects):
                a = ramp(t, self.t_suspects + i * 0.45, 0.5)
                if a <= 0:
                    continue
                y = panel.y0 + 82 + i * 64
                x = panel.x0 + 28 + (1 - a) * -20
                c.circle(x + 15, y, 15, fill=rgba(col, a))
                c.text(str(i + 1), (x + 15, y + 1), 20, rgba((8, 12, 16), a), anchor="mm")
                c.text(name, (x + 44, y + 1), 28, rgba(INK, a), variation="SemiBold", anchor="lm")
                q = ramp(t, self.t_tests + i * 0.25, 0.4)
                if q > 0:
                    c.text(test, (panel.x1 - 28, y + 1), 20, rgba(col, q), variation="SemiBold", anchor="rm")

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        return [
            CamKey(0.0, self.full, 0.01),
            CamKey(0.8, Rect(W * 0.38, H * 0.04, W, H * 0.98), 2.6),
            CamKey(self.t_suspects - 0.6, Rect(0, 0, W, H), 1.6),
        ]


# ---------------------------------------------------------------- scene 2: weak battery

class WeakBattery(StageScene):
    accent = RED

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.batt = self.keep("battery", Rect(W * 0.07, H * 0.32, W * 0.07 + W * 0.39, H * 0.32 + H * 0.33), "left")
        self.g = (W * 0.75, H * 0.33, H * 0.2)
        self.keep("gauge", Rect(self.g[0] - self.g[2] - 12, self.g[1] - self.g[2] - 12, self.g[0] + self.g[2] + 12, self.g[1] + self.g[2] + 12), "right")
        self.starter = self.keep("starter", Rect(W * 0.62, H * 0.72, W * 0.88, H * 0.86), "right")
        self.t_load = self.T.cue("collapse", 0.5) - 0.35
        self.t_load_end = self.T.s(2, 0.0) - 0.1
        self.t_age = self.T.cue("Age", 0.75)
        self.t_sulf = self.T.cue("sulfation", 0.8)
        self.t_cold = self.T.cue("cold", 0.88)

    def _wire_path(self) -> list[tuple[float, float]]:
        b, s = self.batt, self.starter
        post_x = b.x1 - b.w * 0.16 - b.w * 0.055
        return [(post_x, b.y0 - b.h * 0.1), (post_x, self.H * 0.14), (self.W * 0.53, self.H * 0.14), (self.W * 0.53, s.cy), (s.x0, s.cy)]

    def draw_static(self, c: Canvas) -> None:
        wire(c, self._wire_path(), STEEL, 6, alpha=0.6)
        s = self.starter
        c.rect(s.tuple(), fill=rgba((28, 36, 44)), outline=rgba(STEEL), width=3, radius=s.h / 2)
        c.rect((s.x0 + s.w * 0.08, s.y0 - s.h * 0.42, s.x0 + s.w * 0.55, s.y0 + 4), fill=rgba((34, 44, 54)), outline=rgba(STEEL), width=3, radius=10)
        for k in range(5):
            x = s.x0 + s.w * (0.62 + k * 0.07)
            c.line([(x, s.y0 + 8), (x, s.y1 - 8)], rgba(DIM), 3, joint=None)
        c.text("STARTER", (s.cx, s.y1 + 26), 24, rgba(MUTED), variation="SemiBold", anchor="mm")
        c.text("12 V BATTERY  ·  6 CELLS", (self.batt.cx, self.batt.y1 + 34), 24, rgba(MUTED), variation="SemiBold", anchor="mm")

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        loading = ramp(t, self.t_load, 0.35) * (1 - ramp(t, self.t_load_end, 0.6))
        sulf = ramp(t, self.t_sulf, 0.8)
        battery(c, self.batt, level=lerp(0.62, 0.34, loading), level_color=mix(AMBER, RED, loading), sulfation=sulf)
        path = self._wire_path()
        if loading > 0.02:
            wire(c, path, CYAN, 6, alpha=loading)
            current_dots(c, path, t, CYAN, speed=0.9, count=9, alpha=loading)
            s = self.starter
            spin = t * 14
            for k in range(3):
                a = spin + k * 2.1
                c.circle(s.x1 + 14 + math.cos(a) * 6, s.cy + math.sin(a) * 14, 4, fill=rgba(CYAN, loading))
        wobble = math.sin(t * 9) * 0.03 * loading
        needle = lerp(0.6, 0.2, loading) + wobble
        state = "UNDER LOAD" if loading > 0.5 else "NO LOAD"
        gauge(
            c, self.g[:2], self.g[2], value=needle, title="VOLTAGE",
            zones=[(0.0, 0.38, RED), (0.38, 0.78, GREEN), (0.78, 1.0, AMBER)],
            zone_labels=[(0.15, "LOW"), (0.58, "OK")],
            readout=state, readout_color=RED if loading > 0.5 else GREEN,
        )
        if loading > 0.05:
            label_chip(c, "VOLTAGE SAGS", (self.g[0], self.g[1] + self.g[2] + 52), size=24, edge=RED, alpha=loading)
        factors = [(self.t_age, "AGE", calendar_icon), (self.t_sulf, "SULFATION", crystal_icon), (self.t_cold, "COLD", snowflake)]
        for i, (start, name, icon) in enumerate(factors):
            a = ramp(t, start, 0.45)
            if a <= 0:
                continue
            x = self.batt.x0 + self.batt.w * (0.17 + i * 0.33)
            y = self.H * 0.83
            icon(c, x, y - (1 - a) * 16, 24, CYAN if name != "SULFATION" else WHITE, alpha=a)
            c.text(name, (x, y + 46), 22, rgba(INK, a), variation="SemiBold", anchor="mm")

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        return [
            CamKey(0.0, self.full, 0.01),
            CamKey(0.5, Rect(0, H * 0.05, W * 0.62, H * 0.95), 2.0),
            CamKey(self.t_load - 0.2, Rect(W * 0.45, 0, W, H), 1.2),
            CamKey(self.t_age - 0.3, Rect(0, H * 0.15, W * 0.6, H), 1.4),
        ]


# ---------------------------------------------------------------- scene 3: parasitic draw

class ParasiticDraw(StageScene):
    accent = AMBER

    LOADS = [
        ("RADIO", "sleep", None),
        ("BODY MODULE", "sleep", None),
        ("GLOVE BOX LIGHT", "culprit", "glove box"),
        ("RELAY", "culprit", "stuck relay"),
        ("TELEMATICS MODULE", "culprit", "never goes"),
    ]

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.batt = self.keep("battery", Rect(W * 0.07, H * 0.16, W * 0.31, H * 0.38), "left")
        self.dmm = self.keep("ammeter", Rect(W * 0.07, H * 0.5, W * 0.31, H * 0.76), "left")
        self.bus_x = W * 0.5
        self.rows: list[Rect] = []
        top, row_h, gap = H * 0.12, H * 0.13, H * 0.035
        for i in range(len(self.LOADS)):
            y0 = top + i * (row_h + gap)
            self.rows.append(self.keep(f"load{i}", Rect(W * 0.56, y0, W * 0.93, y0 + row_h), "loads"))
        self.t_keyoff = 0.35
        self.t_sleep = [self.T.s(0, 0.85), self.T.s(1, 0.12)]
        self.t_culprit = [self.T.cue(cue, 0.6 + i * 0.1) for i, (_, kind, cue) in enumerate(self.LOADS) if kind == "culprit"]

    def _row_state(self, i: int, t: float) -> tuple[str, float, tuple[int, int, int]]:
        name, kind, _ = self.LOADS[i]
        if kind == "sleep":
            asleep = ramp(t, self.t_sleep[i], 0.5)
            return ("ASLEEP" if asleep > 0.5 else "AWAKE"), 1 - asleep, (GREEN if asleep > 0.5 else CYAN)
        ci = i - 2
        flagged = t >= self.t_culprit[ci] - 0.1
        status = {"GLOVE BOX LIGHT": "STAYS ON", "RELAY": "STUCK CLOSED", "TELEMATICS MODULE": "NEVER SLEEPS"}[name]
        return (status if flagged else "AWAKE"), 1.0, (AMBER if flagged else CYAN)

    def draw_static(self, c: Canvas) -> None:
        b, d = self.batt, self.dmm
        neg_x = b.x0 + b.w * 0.16 + b.w * 0.055
        pos_x = b.x1 - b.w * 0.16 - b.w * 0.055
        wire(c, [(neg_x, b.y0 - 10), (neg_x, b.y0 - 34), (self.W * 0.035, b.y0 - 34), (self.W * 0.035, d.cy), (d.x0, d.cy)], STEEL, 5, alpha=0.7)
        gx = d.x1 + 44
        wire(c, [(d.x1, d.cy), (gx, d.cy), (gx, self.H * 0.86)], STEEL, 5, alpha=0.7)
        for k in range(3):
            w = 30 - k * 10
            c.line([(gx - w, self.H * 0.86 + k * 9), (gx + w, self.H * 0.86 + k * 9)], rgba(STEEL), 4, joint=None)
        c.text("CHASSIS GROUND", (gx - 44, self.H * 0.875), 20, rgba(DIM), variation="SemiBold", anchor="rm")
        wire(c, [(pos_x, b.y0 - 10), (pos_x, self.H * 0.06), (self.bus_x, self.H * 0.06), (self.bus_x, self.rows[-1].cy)], STEEL, 5, alpha=0.7)
        for row in self.rows:
            c.line([(self.bus_x, row.cy), (row.x0, row.cy)], rgba(STEEL, 0.7), 5, joint=None)
        c.text("BATTERY", (b.cx, b.y1 + 30), 22, rgba(MUTED), variation="SemiBold", anchor="mm")
        c.rect(d.tuple(), fill=rgba((26, 32, 22)), outline=rgba(AMBER), width=3, radius=14)
        c.rect((d.x0 + 14, d.y0 + 14, d.x1 - 14, d.y0 + d.h * 0.55), fill=rgba((12, 16, 10)), radius=8)
        c.text("AMMETER IN SERIES", (d.cx, d.y1 + 30), 22, rgba(MUTED), variation="SemiBold", anchor="mm")

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        battery(c, self.batt, level=lerp(0.7, 0.45, clamp01(t / self.T.duration)), level_color=AMBER, show_cells=False)
        a = ramp(t, self.t_keyoff, 0.4)
        chip = label_chip(c, "KEY OFF", (self.W * 0.8, self.H * 0.035 + 2), size=22, edge=AMBER, alpha=a, pad=(42, 6))
        key_icon(c, chip.x0 + 22, chip.cy, 12, AMBER, alpha=a)
        awake_total = 0.0
        for i, row in enumerate(self.rows):
            status, awake, col = self._row_state(i, t)
            awake_total += awake
            highlight = 0.0
            if self.LOADS[i][1] == "culprit":
                ti = self.t_culprit[i - 2]
                highlight = ramp(t, ti - 0.1, 0.3) * (0.55 + 0.45 * pulse(t, 1.4))
            c.rect(row.tuple(), fill=rgba(mix((16, 22, 28), (60, 44, 12), highlight * 0.6)), outline=rgba(col, 0.55 + 0.45 * max(awake * 0.6, highlight)), width=2 + 2 * highlight, radius=12)
            ix, iy = row.x0 + 40, row.cy
            name = self.LOADS[i][0]
            if name == "GLOVE BOX LIGHT":
                bulb_icon(c, ix, iy, 20, on=1.0)
            elif name == "RELAY":
                relay_icon(c, ix, iy, 20, closed=1.0 if t > self.t_culprit[1] - 0.2 else 0.6, color=col)
            else:
                chip_icon(c, ix, iy, 20, col)
            c.text(name, (row.x0 + 80, row.y0 + row.h * 0.36), 24, rgba(INK), variation="SemiBold", anchor="lm")
            c.text(status, (row.x0 + 80, row.y0 + row.h * 0.74), 20, rgba(col), variation="SemiBold", anchor="lm")
            if status == "ASLEEP":
                c.text("z z", (row.x1 - 24, row.cy), 26, rgba(GREEN, 0.7), anchor="rm", register=False)
            if awake > 0.2:
                current_dots(c, [(self.bus_x, row.cy), (row.x0, row.cy)], t + i * 0.2, CYAN if status in ("AWAKE",) else AMBER, speed=0.8, count=2, radius=5, alpha=min(1.0, awake))
        b = self.batt
        pos_x = b.x1 - b.w * 0.16 - b.w * 0.055
        trunk = [(pos_x, b.y0 - 10), (pos_x, self.H * 0.06), (self.bus_x, self.H * 0.06), (self.bus_x, self.rows[-1].cy)]
        current_dots(c, trunk, t, AMBER, speed=0.3, count=int(3 + awake_total), radius=6)

        d = self.dmm
        screen = Rect(d.x0 + 14, d.y0 + 14, d.x1 - 14, d.y0 + d.h * 0.55)
        level = 0.92 - 0.42 * ramp(t, self.t_sleep[0], 0.5) - 0.18 * ramp(t, self.t_sleep[1], 0.5)
        level += 0.015 * math.sin(t * 7)
        normal_line = 0.22
        bars = 14
        for k in range(bars):
            bx0 = screen.x0 + 12 + k * (screen.w - 24) / bars
            on = (k + 0.5) / bars <= level
            col = RED if (k + 0.5) / bars > normal_line * 1.6 else GREEN
            c.rect((bx0, screen.y0 + 14, bx0 + (screen.w - 24) / bars - 4, screen.y1 - 34), fill=rgba(col, 0.9 if on else 0.12), radius=2)
        nx = screen.x0 + 12 + (screen.w - 24) * normal_line * 1.6
        c.line([(nx, screen.y0 + 8), (nx, screen.y1 - 30)], rgba(WHITE, 0.8), 2, joint=None)
        c.text("mA", (screen.x1 - 14, screen.y1 - 16), 20, rgba(AMBER), anchor="rm")
        verdict = "TOO HIGH" if t > self.t_culprit[0] else "SETTLING"
        c.text(verdict, (screen.x0 + 14, screen.y1 - 16), 20, rgba(RED if verdict == "TOO HIGH" else MUTED), variation="SemiBold", anchor="lm")
        c.text("KEY-OFF DRAW", (d.cx, d.y0 + d.h * 0.78), 22, rgba(INK), variation="SemiBold", anchor="mm")

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        return [
            CamKey(0.0, self.full, 0.01),
            CamKey(0.4, Rect(0, 0, W * 0.6, H), 2.0),
            CamKey(self.t_culprit[0] - 0.5, Rect(W * 0.45, H * 0.3, W, H), 1.4),
        ]


# ---------------------------------------------------------------- scene 4: charging system

class ChargingSystem(StageScene):
    accent = CYAN

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.crank = (W * 0.24, H * 0.72, H * 0.13)
        self.alt_p = (W * 0.32, H * 0.3, H * 0.07)
        self.alt = self.keep("alternator", Rect(W * 0.32, H * 0.18, W * 0.52, H * 0.42), "engine")
        self.batt = self.keep("battery", Rect(W * 0.66, H * 0.5, W * 0.92, H * 0.74), "battery")
        self.t_bad = self.T.s(1, 0.0)
        self.flags = [
            ("BELT", self.T.cue("slipping belt", 0.55)),
            ("CABLES", self.T.cue("poor cable", 0.65)),
            ("ALTERNATOR", self.T.cue("failing alternator", 0.72)),
            ("REGULATOR", self.T.cue("voltage regulation", 0.8)),
        ]
        self.t_under = self.T.cue("undercharged", 0.9)

    def _cable(self) -> list[tuple[float, float]]:
        b = self.batt
        post_x = b.x1 - b.w * 0.16 - b.w * 0.055
        return [(self.alt.x1, self.alt.cy), (post_x, self.alt.cy), (post_x, b.y0 - b.h * 0.1)]

    def draw_static(self, c: Canvas) -> None:
        a = self.alt
        c.rect(a.tuple(), fill=rgba((30, 38, 46)), outline=rgba(STEEL), width=3, radius=a.h * 0.3)
        for k in range(7):
            x = a.x0 + a.w * (0.18 + k * 0.11)
            c.line([(x, a.y0 + 10), (x, a.y1 - 10)], rgba(DIM), 4, joint=None)
        c.text("CRANK PULLEY", (self.crank[0], self.crank[1] + self.crank[2] + 36), 22, rgba(MUTED), variation="SemiBold", anchor="mm")
        c.text("BATTERY", (self.batt.cx, self.batt.y1 + 34), 22, rgba(MUTED), variation="SemiBold", anchor="mm")
        wire(c, self._cable(), STEEL, 7, alpha=0.6)

    def _flag(self, name: str, t: float) -> float:
        for flag_name, start in self.flags:
            if flag_name == name:
                return ramp(t, start - 0.15, 0.35)
        return 0.0

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        belt_flag = self._flag("BELT", t)
        cable_flag = self._flag("CABLES", t)
        alt_flag = self._flag("ALTERNATOR", t)
        reg_flag = self._flag("REGULATOR", t)
        under = ramp(t, self.t_under - 0.2, 1.2)
        slip = belt_flag * (0.5 + 0.5 * math.sin(t * 3.0))
        crank_angle = t * 4.0
        ratio = self.crank[2] / self.alt_p[2]
        alt_angle = crank_angle * ratio * (1 - 0.45 * belt_flag) - slip * 0.6
        tangent_belt(c, self.crank, self.alt_p, mix((70, 76, 82), RED, belt_flag * 0.8), 9, t * 3.0 * (1 - 0.35 * belt_flag), slip=belt_flag)
        pulley(c, *self.crank, crank_angle, STEEL)
        pulley(c, *self.alt_p, alt_angle, mix(STEEL, RED, belt_flag))
        a = self.alt
        if alt_flag > 0:
            c.rect(a.inset(-6).tuple(), outline=rgba(RED, alt_flag * (0.6 + 0.4 * pulse(t, 1.2))), width=4, radius=a.h * 0.32)
        chip_icon(c, a.x1 - a.w * 0.16, a.y0 + a.h * 0.32, 18, mix(CYAN, RED, reg_flag))
        health = 1 - 0.75 * max(belt_flag, cable_flag, alt_flag, reg_flag) * 0.6 - 0.25 * under
        cable = self._cable()
        wire(c, cable, mix(GREEN, AMBER, 1 - health), 7, alpha=0.9)
        current_dots(c, cable, t, mix(GREEN, AMBER, 1 - health), speed=0.55 * max(0.25, health), count=7, alpha=0.6 + 0.4 * health)
        px, py = cable[-1]
        if cable_flag > 0:
            c.circle(px, py, 18 + 6 * pulse(t, 2.0), outline=rgba(RED, cable_flag), width=4)
        level = lerp(0.55, 0.85, ramp(t, 0.3, max(0.5, self.t_bad - 0.3))) - 0.5 * under
        level_col = mix(GREEN, AMBER, under)
        battery(c, self.batt, level=level, level_color=level_col, show_cells=False)
        status = "UNDERCHARGED" if under > 0.5 else ("CHARGING" if t < self.t_bad + 0.3 else "CHECK SYSTEM")
        status_col = AMBER if under > 0.5 else (GREEN if status == "CHARGING" else CYAN)
        label_chip(c, status, (self.batt.cx, self.batt.y1 + 88), size=24, edge=status_col)

        b = self.batt
        spots = {
            "BELT": (self.W * 0.1, self.H * 0.44),
            "CABLES": (px - 96, (self.alt.cy + b.y0) / 2 + 6),
            "ALTERNATOR": (a.cx + 64, a.y1 + 34),
            "REGULATOR": (a.x1 + 92, a.y0 - 30),
        }
        for n, (name, start) in enumerate(self.flags, start=1):
            f = ramp(t, start - 0.15, 0.4)
            x, y = spots[name]
            if f <= 0:
                c.text(name, (x, y), 22, rgba(MUTED), variation="SemiBold", anchor="mm")
            else:
                label_chip(c, f"{n}  {name}", (x, y), size=22, edge=AMBER, alpha=1.0, fill=mix((10, 15, 20), (64, 44, 10), f))

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        keys = [CamKey(0.0, self.full, 0.01), CamKey(0.4, Rect(W * 0.05, H * 0.05, W * 0.75, H * 0.95), 2.2)]
        keys.append(CamKey(self.flags[0][1] - 0.4, Rect(0, H * 0.1, W * 0.6, H), 1.0))
        keys.append(CamKey(self.flags[1][1] - 0.3, Rect(W * 0.4, H * 0.1, W, H), 1.0))
        keys.append(CamKey(self.flags[2][1] - 0.3, Rect(W * 0.2, 0, W * 0.8, H * 0.7), 1.0))
        keys.append(CamKey(self.t_under - 0.4, Rect(W * 0.4, H * 0.3, W, H), 1.2))
        return keys


# ---------------------------------------------------------------- scene 5: diagnostic path

class DiagnosticPath(StageScene):
    accent = GREEN

    STEPS = [
        ("STATE OF CHARGE", "Voltmeter or battery tester, engine off", "state of charge"),
        ("LOAD TEST", "Load or conductance tester", "load test"),
        ("KEY-OFF DRAW", "Ammeter in series, modules asleep", "key off draw"),
        ("CHARGING + CONNECTIONS", "Charging voltage, voltage drop on cables", "charging voltage"),
    ]

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.t_switch = self.T.s(1, 0.0) - 0.15
        self.t_steps = [self.T.cue(cue, 0.55 + i * 0.1) for i, (_, _, cue) in enumerate(self.STEPS)]
        top, card_h, gap = H * 0.08, H * 0.18, H * 0.04
        self.cards = [Rect(W * 0.07, top + i * (card_h + gap), W * 0.93, top + i * (card_h + gap) + card_h) for i in range(4)]
        self.parts = [Rect(W * (0.1 + i * 0.29), H * 0.2, W * (0.32 + i * 0.29), H * 0.62) for i in range(3)]
        self.fits = [
            (fit_text(title, family="display", max_width=self.cards[0].w - 220, max_height=44, max_size=34, min_size=24, max_lines=1, variation="SemiBold"),
             fit_text(tool, family="body", max_width=self.cards[0].w - 220, max_height=34, max_size=24, min_size=18, max_lines=1, variation="Regular"))
            for title, tool, _ in self.STEPS
        ]

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        out = ramp(t, self.t_switch - 0.5, 0.45)
        if out < 1:
            alpha = 1 - out
            names = ["BATTERY", "ALTERNATOR", "MODULE"]
            for i, (rect, name) in enumerate(zip(self.parts, names)):
                a = ramp(t, 0.25 + i * 0.45, 0.4) * alpha
                if a <= 0:
                    continue
                r = rect.offset(0, -out * 30)
                c.rect(r.tuple(), fill=rgba((20, 27, 34), a), outline=rgba(DIM, a), width=2, radius=16)
                icx, icy = r.cx, r.y0 + r.h * 0.4
                if name == "BATTERY":
                    battery(c, Rect(icx - 70, icy - 40, icx + 70, icy + 40), level=0.5, level_color=AMBER, show_cells=False, alpha=a)
                elif name == "ALTERNATOR":
                    pulley(c, icx, icy, 50, t * 2, STEEL, alpha=a)
                else:
                    chip_icon(c, icx, icy, 44, CYAN, alpha=a)
                c.text(name, (r.cx, r.y1 - 74), 24, rgba(INK, a), variation="SemiBold", anchor="mm")
                c.text("NEW  $$$", (r.cx, r.y1 - 36), 22, rgba(AMBER, a), variation="SemiBold", anchor="mm")
                x_a = ramp(t, 0.6 + i * 0.45, 0.3) * alpha
                if x_a > 0:
                    cross_mark(c, r.x1 - 26, r.y0 + 26, 22, RED, alpha=x_a)
            ga = ramp(t, self.T.cue("symptoms overlap", 0.6), 0.4) * alpha
            if ga > 0:
                label_chip(c, "SYMPTOMS OVERLAP  ·  GUESSING MISSES THE FAULT", (self.W / 2, self.H * 0.76), size=24, edge=RED, alpha=ga)
        if out <= 0:
            return
        spine_x = self.cards[0].x0 + 56
        for i, (card, (title_fit, tool_fit)) in enumerate(zip(self.cards, self.fits)):
            a = ramp(t, self.t_switch + 0.05 + i * 0.12, 0.45)
            if a <= 0:
                continue
            done = t >= self.t_steps[i] + 0.25
            active = self.t_steps[i] - 0.15 <= t < (self.t_steps[i + 1] - 0.15 if i + 1 < 4 else self.T.duration + 1)
            r = card.offset((1 - a) * 40, 0)
            edge = GREEN if done else (CYAN if active else DIM)
            c.rect(r.tuple(), fill=rgba(mix((18, 25, 32), (16, 40, 34), 0.6 if active else 0), a), outline=rgba(edge, a), width=3 if active else 2, radius=16)
            c.circle(spine_x + (1 - a) * 40, r.cy, 26, fill=rgba(edge, a))
            c.text(str(i + 1), (spine_x + (1 - a) * 40, r.cy + 1), 28, rgba((8, 14, 18), a), anchor="mm")
            tx = r.x0 + 110
            c.text_fitted(title_fit, (tx, r.cy - title_fit.height - 2), rgba(INK, a))
            c.text_fitted(tool_fit, (tx, r.cy + 6), rgba(MUTED, a))
            if done:
                check_mark(c, r.x1 - 52, r.cy, 26, GREEN, amount=ramp(t, self.t_steps[i] + 0.25, 0.35), alpha=a)
            if i < 3:
                nxt = self.cards[i + 1]
                c.line([(spine_x, r.y1 + 4), (spine_x, nxt.y0 - 4)], rgba(GREEN if done else DIM, a), 4, joint=None)

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        return [
            CamKey(0.0, self.full, 0.01),
            CamKey(0.3, Rect(W * 0.05, H * 0.1, W * 0.95, H * 0.85), 1.8),
            CamKey(self.t_switch, Rect(0, 0, W, H * 0.6), 1.2),
            CamKey(self.t_steps[2] - 0.4, Rect(0, H * 0.4, W, H), 1.6),
        ]


# ---------------------------------------------------------------- scene 6: summary flow

class SummaryFlow(StageScene):
    layout = "wide"
    max_zoom = 1.08
    accent = GREEN

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        W, H = self.W, self.H
        self.root = self.keep("root", Rect(W / 2 - 300, H * 0.05, W / 2 + 300, H * 0.05 + 66), "flow")
        cols = [W * 0.2, W * 0.5, W * 0.8]
        self.tests = [self.keep(f"test{i}", Rect(x - 190, H * 0.3, x + 190, H * 0.3 + 60), "flow") for i, x in enumerate(cols)]
        self.results = [self.keep(f"result{i}", Rect(x - 190, H * 0.52, x + 190, H * 0.52 + 60), "flow") for i, x in enumerate(cols)]
        self.repair = self.keep("repair", Rect(W / 2 - 250, H * 0.78, W / 2 + 250, H * 0.78 + 72), "flow")
        self.t_root = 0.3
        self.t_branch = self.T.cue("not a diagnosis", 0.4)
        self.t_tests = self.T.cue("Follow the tests", 0.55)
        self.t_fix = self.T.cue("fix the system", 0.7)
        self.t_start = self.T.cue("start reliably", 0.85)

    def _node(self, c: Canvas, r: Rect, text: str, edge: tuple[int, int, int], a: float, fill: tuple[int, int, int] = (16, 23, 30), size: int = 26) -> None:
        c.rect(r.tuple(), fill=rgba(fill, a), outline=rgba(edge, a), width=3, radius=r.h / 2)
        c.text(text, (r.cx, r.cy + 1), size, rgba(INK, a), variation="SemiBold", anchor="mm")

    def draw_dynamic(self, c: Canvas, t: float) -> None:
        a = ramp(t, self.t_root, 0.5)
        self._node(c, self.root, "DEAD AFTER SITTING OVERNIGHT", CYAN, a, size=28)
        magnifier_icon(c, self.root.x0 + 40, self.root.cy, 18, CYAN, alpha=a)
        test_names = ["LOAD TEST", "KEY-OFF DRAW TEST", "CHARGING TEST"]
        result_names = [("WEAK BATTERY", RED), ("PARASITIC DRAW", AMBER), ("CHARGING FAULT", CYAN)]
        for i in range(3):
            grow = ramp(t, self.t_branch + i * 0.2, 0.8)
            src = (self.root.cx + (i - 1) * 120, self.root.y1)
            dst = (self.tests[i].cx, self.tests[i].y0)
            path = [src, (src[0], (src[1] + dst[1]) / 2), (dst[0], (src[1] + dst[1]) / 2), dst]
            pts = partial_polyline(path, grow)
            if len(pts) >= 2:
                c.line(pts, rgba(STEEL, 0.9), 4)
            ta = ramp(t, self.t_branch + i * 0.2 + 0.6, 0.4)
            if ta > 0:
                lit = ramp(t, self.t_tests + i * 0.35, 0.3)
                self._node(c, self.tests[i], test_names[i], mix(DIM, BLUE, lit), ta)
            ra = ramp(t, self.t_fix + i * 0.25, 0.4)
            if ra > 0:
                c.line([(self.tests[i].cx, self.tests[i].y1), (self.results[i].cx, self.results[i].y0)], rgba(STEEL, ra), 4)
                name, col = result_names[i]
                self._node(c, self.results[i], name, col, ra)
                ca = ramp(t, self.t_fix + 0.8 + i * 0.15, 0.6)
                if ca > 0:
                    src = (self.results[i].cx, self.results[i].y1)
                    dst = (self.repair.cx + (i - 1) * 140, self.repair.y0)
                    mid = (src[1] + dst[1]) / 2
                    pts = partial_polyline([src, (src[0], mid), (dst[0], mid), dst], ca)
                    if len(pts) >= 2:
                        c.line(pts, rgba(col, 0.85), 4)
        rp = ramp(t, self.t_fix + 1.4, 0.5)
        if rp > 0:
            self._node(c, self.repair, "VERIFIED REPAIR", GREEN, rp, fill=(14, 36, 28), size=30)
        sa = ramp(t, self.t_start, 0.5)
        if sa > 0:
            check_mark(c, self.repair.x1 + 52, self.repair.cy, 28, GREEN, amount=ramp(t, self.t_start, 0.5), alpha=sa)
            c.text("STARTS RELIABLY", (self.repair.x1 + 96, self.repair.cy + 1), 26, rgba(GREEN, sa), variation="SemiBold", anchor="lm")

    def camera_keys(self) -> list[CamKey]:
        W, H = self.W, self.H
        return [
            CamKey(0.0, Rect(W * 0.2, 0, W * 0.8, H * 0.6), 0.01),
            CamKey(self.t_branch - 0.2, Rect(0, 0, W, H * 0.75), 1.6),
            CamKey(self.t_fix + 0.6, self.full, 1.6),
        ]


SCENE_TYPES: dict[str, type[StageScene]] = {
    "overnight_failure": OvernightFailure,
    "weak_battery": WeakBattery,
    "parasitic_draw": ParasiticDraw,
    "charging_system": ChargingSystem,
    "diagnostic_path": DiagnosticPath,
    "summary_flow": SummaryFlow,
}


class GenericScene(StageScene):
    """Fallback for unknown visual types: headline-only layout with a clean card."""


def scene_class(visual_type: str) -> type[StageScene]:
    if visual_type in SCENE_TYPES:
        return SCENE_TYPES[visual_type]
    from .scenes_domain import DOMAIN_TYPES  # domain-neutral types (Phase 7)
    from .scenes_generic import GENERIC_TYPES  # data-driven long-form types (Phase 3)
    from .scenes_p34 import P34_TYPES  # render-only compositions selected by a visual plan (Phase 3.4)

    return GENERIC_TYPES.get(visual_type) or DOMAIN_TYPES.get(visual_type) or P34_TYPES.get(visual_type, GenericScene)


def supported_visual_types() -> list[str]:
    from .scenes_domain import DOMAIN_TYPES
    from .scenes_generic import GENERIC_TYPES

    return sorted(set(SCENE_TYPES) | set(GENERIC_TYPES) | set(DOMAIN_TYPES))
