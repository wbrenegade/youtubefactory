"""Media scenes (sections 15-18): a licensed image or clip fills the stage; text becomes a slim headline strip plus captions.

MediaSceneRuntime reuses SceneRuntime entirely (kicker/headline, captions, top bar, progress bar, layout QC records) with the
'focus' layout (slim title strip + full-width stage) and replaces ONLY the stage drawing. Scenes without a 'media' key never reach
this module, so legacy renders are byte-identical.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter

from . import motion as M

LETTERBOX_TOLERANCE = 0.30  # aspect difference beyond which we letterbox instead of cropping (never crop the subject away)


def fit_plan(src_w: int, src_h: int, dst_w: int, dst_h: int, focus: tuple[float, float] | None = None) -> dict[str, Any]:
    src_a, dst_a = src_w / src_h, dst_w / dst_h
    if abs(src_a - dst_a) / dst_a > LETTERBOX_TOLERANCE:
        return {"mode": "letterbox", "focus": focus or (0.5, 0.5)}
    return {"mode": "cover", "focus": focus or (0.5, 0.5)}


def _cover(img: Image.Image, w: int, h: int, focus: tuple[float, float], zoom: float, dx: float, dy: float) -> Image.Image:
    sw, sh = img.size
    scale = max(w / sw, h / sh) * zoom
    cw, ch = w / scale, h / scale
    cx = min(max(focus[0] * sw + dx * sw, cw / 2), sw - cw / 2)
    cy = min(max(focus[1] * sh + dy * sh, ch / 2), sh - ch / 2)
    box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
    return img.resize((w, h), Image.BICUBIC, box=box)


_LETTERBOX_LAST: list = []   # [(source, background, size key), frame]: the most recent letterboxed frame


def _letterbox(img: Image.Image, bg: Image.Image, w: int, h: int, zoom: float) -> Image.Image:
    sw, sh = img.size
    scale = min(w / sw, h / sh) * min(zoom, 1.03)
    fw, fh = max(1, int(sw * scale)), max(1, int(sh * scale))
    if _LETTERBOX_LAST and _LETTERBOX_LAST[0][0] is img and _LETTERBOX_LAST[0][1] is bg and _LETTERBOX_LAST[0][2] == (fw, fh, w, h):
        return _LETTERBOX_LAST[1].copy()   # the slow push-in grows the photo by a pixel only every ~10 frames: reuse the identical frame
    out = bg.copy()
    out.paste(img.resize((fw, fh), Image.BICUBIC), ((w - fw) // 2, (h - fh) // 2))
    _LETTERBOX_LAST[:] = [(img, bg, (fw, fh, w, h)), out.copy()]
    return out


class MediaSource:
    """Pre-scaled stills (or extracted clip frames) for fast per-frame compositing."""

    def __init__(self, media: dict[str, Any], w: int, h: int, fps: int = 30) -> None:
        self.media, self.w, self.h, self.fps = media, w, h, fps
        self.kind = media.get("kind", "image")
        self.move = media.get("motion", "push_in")
        self.frames: list[Path] = []
        focus = tuple(media.get("focus") or (0.5, 0.5))
        if self.kind == "video":
            need = min(float(media["duration"]), float(media.get("clip_duration") or media["duration"]))
            self.frames = clip_frames(Path(media["path"]), Path(media["frames_dir"]), float(media.get("start", 0.0)), need, fps, w, h)
            first = Image.open(self.frames[0]).convert("RGB")
            self.plan = {"mode": "cover", "focus": (0.5, 0.5)}
            self.base = first
        else:
            src = Image.open(media["path"]).convert("RGB")
            self.plan = fit_plan(src.width, src.height, w, h, focus)  # type: ignore[arg-type]
            limit = (int(w * M.MAX_ZOOM * 1.25), int(h * M.MAX_ZOOM * 1.25))
            if src.width > limit[0] * 1.5:
                src.thumbnail((limit[0] * 1.5, limit[1] * 4), Image.LANCZOS)
            self.base = src
            if self.plan["mode"] == "letterbox":
                bg = _cover(src, w, h, (0.5, 0.5), 1.15, 0, 0).filter(ImageFilter.GaussianBlur(28))
                self.bg = Image.blend(bg, Image.new("RGB", bg.size, (12, 16, 24)), 0.45)

    def frame(self, t: float, duration: float) -> Image.Image:
        if self.kind == "video":  # real speed: never stretched into slow motion; a short clip loops only when selection allowed it
            i = int(t * self.fps)
            if self.media.get("hold") and not self.media.get("loop") and i >= len(self.frames):   # an AI clip ended: its last frame drifts on
                played = len(self.frames) / self.fps
                if not hasattr(self, "last"):
                    self.last = Image.open(self.frames[-1]).convert("RGB")
                z, dx, dy = M.window(self.media["hold"], max(0.0, min(1.0, (t - played) / max(0.01, duration - played))))
                return _cover(self.last, self.w, self.h, (0.5, 0.5), z, dx, dy)
            i = i % len(self.frames) if self.media.get("loop") else min(i, len(self.frames) - 1)
            img = Image.open(self.frames[i]).convert("RGB")
            return img if img.size == (self.w, self.h) else img.resize((self.w, self.h), Image.BICUBIC)
        z, dx, dy = M.window(self.move, max(0.0, min(1.0, t / max(0.01, duration))))
        if self.plan["mode"] == "letterbox":
            return _letterbox(self.base, self.bg, self.w, self.h, z)
        return _cover(self.base, self.w, self.h, self.plan["focus"], z, dx, dy)


def shot_timeline(shots: list[dict[str, Any]], duration: float, min_shot: float = 3.5) -> list[tuple[float, float]]:
    """(start, length) per shot across a scene of `duration` s. A clip shot is never longer than its footage (no frozen frame while
    others wait); the time it leaves goes to the stills. Shots that would get less than `min_shot` are dropped from the end."""
    n = len(shots)
    while n > 1 and duration / n < min_shot:
        n -= 1
    shots = shots[:n]
    lengths = [duration / n] * n
    for _ in range(3):   # cap clips at their own length; spread the rest over the shots that can take it
        caps = [float(s.get("clip_duration") or 0) if s.get("kind") == "video" and not s.get("loop") and not s.get("hold") else 0.0 for s in shots]
        spare = sum(max(0.0, lengths[i] - caps[i]) for i in range(n) if caps[i] and lengths[i] > caps[i])
        if spare <= 1e-6:
            break
        lengths = [min(lengths[i], caps[i]) if caps[i] else lengths[i] for i in range(n)]
        free = [i for i in range(n) if not caps[i] or lengths[i] < caps[i] - 1e-6]
        if not free:
            lengths[-1] += spare
            break
        for i in free:
            lengths[i] += spare / len(free)
    out, t = [], 0.0
    for length in lengths:
        out.append((t, length))
        t += length
    return out


FADE_SECONDS = 0.4


class ShotSequence:
    """Several MediaSources one after another in one scene, with a short crossfade (or a hard cut) between them."""

    def __init__(self, shots: list[dict[str, Any]], duration: float, w: int, h: int, fps: int, frames_root: Path | None, scene_id: str,
                 transition: str = "fade") -> None:
        self.timeline = shot_timeline(shots, duration)
        self.transition = transition
        self.sources: list[MediaSource] = []
        for k, ((_start, length), shot) in enumerate(zip(self.timeline, shots)):
            m = dict(shot, duration=length)
            if m.get("kind") == "video":
                root = Path(m.get("frames_root") or frames_root or ".")
                m["frames_dir"] = str(root / f"{scene_id}_s{k}_{str(m.get('sha256', ''))[:10]}_{length:.2f}_{w}x{h}")
            self.sources.append(MediaSource(m, w, h, fps))

    def _at(self, k: int, t: float) -> Image.Image:
        start, length = self.timeline[k]
        return self.sources[k].frame(max(0.0, min(length, t - start)), length)

    def frame(self, t: float, duration: float) -> Image.Image:
        k = 0
        while k + 1 < len(self.timeline) and t >= self.timeline[k + 1][0]:
            k += 1
        img = self._at(k, t)
        if self.transition == "fade" and k + 1 < len(self.timeline):
            nxt = self.timeline[k + 1][0]
            if t > nxt - FADE_SECONDS:
                a = (t - (nxt - FADE_SECONDS)) / FADE_SECONDS
                img = Image.blend(img.convert("RGB"), self._at(k + 1, nxt).convert("RGB"), max(0.0, min(1.0, a)))
        return img


_LUT: list[Any] = [None, None]
_OVERLAYS: dict[tuple[int, int, int, int], Image.Image] = {}


def full_overlay(w: int, h: int, top: int, bottom: int) -> Image.Image:
    """Dark gradients (a light design: its background colour) behind the top bar/title (above `top`) and the captions (below `bottom`) of a full-frame picture."""
    from .. import renderer_v2 as R
    from ..core.themes import active_style

    shade = tuple(R.BG_TOP) if active_style().get("light") else (0, 0, 0)
    key = (w, h, top, bottom, shade)
    if key not in _OVERLAYS:
        col = Image.new("L", (1, h), 0)
        for y in range(h):
            a = 0.0
            if y < top + 40:
                a = 0.78 * (1 - y / (top + 40)) ** 0.8 + 0.12
            elif y > bottom - 80:
                a = 0.82 * ((y - (bottom - 80)) / (h - (bottom - 80))) ** 0.9
            col.putpixel((0, y), int(255 * min(1.0, a)))
        _OVERLAYS[key] = Image.merge("RGBA", (*[Image.new("L", (w, h), v) for v in shade], col.resize((w, h))))
    return _OVERLAYS[key]


def grade(img: Image.Image) -> Image.Image:
    """The active theme's colour grade on a picture: contrast, warmth, a colour tint and saturation. Neutral returns img unchanged."""
    from ..core.themes import active_style

    g = active_style().get("grade") or {}
    contrast, warmth = float(g.get("contrast", 1.0)), float(g.get("warmth", 0.0))
    tint, amount, sat = list(g.get("tint") or [0, 0, 0]), float(g.get("tint_amount", 0.0)), float(g.get("saturation", 1.0))
    if contrast == 1.0 and warmth == 0.0 and amount == 0.0 and sat == 1.0:
        return img
    img = img.convert("RGB")
    key = (contrast, warmth, tuple(tint), amount)
    if _LUT[0] != key:
        lut = []
        for ch, shift in enumerate((1 + warmth * 0.5, 1.0, 1 - warmth * 0.5)):
            for v in range(256):
                x = ((v / 255.0 - 0.5) * contrast + 0.5) * shift
                x = x * (1 - amount) + (tint[ch] / 255.0) * amount
                lut.append(max(0, min(255, int(round(x * 255)))))
        _LUT[:] = [key, lut]
    img = img.point(_LUT[1]) if (contrast, warmth, amount) != (1.0, 0.0, 0.0) else img
    if sat != 1.0:
        gray = img.convert("L").convert("RGB")
        img = Image.blend(gray, img, max(0.0, min(2.0, sat)))
    return img


def clip_frames(src: Path, out_dir: Path, start: float, duration: float, fps: int, w: int, h: int) -> list[Path]:
    """Trim the needed segment, drop audio, scale/crop to the stage (no stretching), cache as JPEG frames."""
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = sorted(out_dir.glob("f_*.jpg"))
    if not frames:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps}"
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(src), "-an", "-vf", vf, "-q:v", "3", str(out_dir / "f_%05d.jpg")]
        subprocess.run(cmd, check=True, capture_output=True)
        frames = sorted(out_dir.glob("f_*.jpg"))
    if not frames:
        raise RuntimeError(f"no frames extracted from {src}")
    return frames


def media_runtime_class():
    from ..renderer_v2 import SceneRuntime

    class MediaSceneRuntime(SceneRuntime):
        def __init__(self, video_spec: dict[str, Any], scene: dict[str, Any], index: int, count: int, timing: Any) -> None:
            scene = dict(scene, layout="focus")  # slim title strip + full-width stage; text supports the visual
            super().__init__(video_spec, scene, index, count, timing)
            self.report.stage_text = []  # the original card's stage text is not drawn in a media scene
            self.report.keepouts = []
            media = dict(scene["media"], duration=timing.duration)
            w, h, fps = int(self.stage_rect.w), int(self.stage_rect.h), int(video_spec.get("fps", 30))
            from ..core.themes import active_style

            # the picture fills the whole frame behind the title and captions (always for the customer's own footage)
            self.full = active_style().get("stage") == "full" or bool(media.get("fullscreen"))
            if self.full:
                from ..renderer_v2 import HEIGHT, WIDTH

                w, h = WIDTH, HEIGHT
                self._overlay = full_overlay(WIDTH, HEIGHT, int(self.stage_rect.y0), int(self.stage_rect.y1))
                self._border = Image.new("RGBA", self._border.size, (0, 0, 0, 0))
                self._clear = Image.new("RGBA", (int(self.stage_rect.w), int(self.stage_rect.h)), (0, 0, 0, 0))
            if len(media.get("shots") or []) > 1:   # several pictures in this scene (shots.py)
                from ..core.themes import active_style

                self.media = ShotSequence(media["shots"], timing.duration, w, h, fps, None, str(scene["id"]),
                                          transition=str(active_style().get("transition") or "fade"))
                return
            if media.get("kind") == "video":
                media["frames_dir"] = str(Path(media["frames_root"]) / (f"{scene['id']}_{media.get('sha256', '')[:10]}_{timing.duration:.2f}"
                                                                     + (f"_{w}x{h}" if self.full else "")))   # frames are cut to the size drawn
            self.media = MediaSource(media, w, h, fps)

        def stage_frame(self, t: float) -> Image.Image:
            if self.full:
                return self._clear   # drawn as the background instead (render below)
            out = grade(self.media.frame(max(0.0, min(self.timing.duration, t)), self.timing.duration)).convert("RGBA")
            out.putalpha(self._mask)
            return out

        def render(self, t: float, background: Image.Image) -> Image.Image:
            if not self.full:
                return super().render(t, background)
            pic = grade(self.media.frame(max(0.0, min(self.timing.duration, t)), self.timing.duration)).convert("RGBA")
            pic.alpha_composite(self._overlay)
            return super().render(t, pic)

    return MediaSceneRuntime
