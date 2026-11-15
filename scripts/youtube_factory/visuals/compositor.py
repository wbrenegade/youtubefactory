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
            return Image.open(self.frames[i]).convert("RGB")
        z, dx, dy = M.window(self.move, max(0.0, min(1.0, t / max(0.01, duration))))
        if self.plan["mode"] == "letterbox":
            return _letterbox(self.base, self.bg, self.w, self.h, z)
        return _cover(self.base, self.w, self.h, self.plan["focus"], z, dx, dy)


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
            if media.get("kind") == "video":
                media["frames_dir"] = str(Path(media["frames_root"]) / f"{scene['id']}_{media.get('sha256', '')[:10]}_{timing.duration:.2f}")
            self.media = MediaSource(media, int(self.stage_rect.w), int(self.stage_rect.h), int(video_spec.get("fps", 30)))

        def stage_frame(self, t: float) -> Image.Image:
            out = self.media.frame(max(0.0, min(self.timing.duration, t)), self.timing.duration).convert("RGBA")
            out.putalpha(self._mask)
            return out

    return MediaSceneRuntime
