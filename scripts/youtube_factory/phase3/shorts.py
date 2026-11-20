"""YouTube Shorts cut from a finished long video (2026-11-19).

The best 20-58 second stretches are picked from the real narration timings (whole sentences only, preferring chapter and scene
starts), then each is reframed to 1080x1920: a blurred fill, the original frame in the middle (with its small caption strip cropped
off), the chapter title on top and large word-timed captions below. No AI calls and no new media, so a Short can never show
anything the approved long video did not.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from .metadata import caption_cues

W, H = 1080, 1920
SAFE_X = 90                      # YouTube's Shorts buttons sit on the right edge; keep text clear of both sides
MAX_SECONDS = 58.0               # under a minute: counts as a Short everywhere, including older apps
MIN_SECONDS = 20.0
SOURCE_KEEP = 866 / 1080         # the long video's own caption strip starts at y=866 (renderer_v2.CAPTION_ZONE); crop it off
FG_H = int(round(W * 1080 * SOURCE_KEEP / 1920 / 2)) * 2
FG_Y = 640
HEADER_Y, HEADER_MAX_H = 200, 400
CAPTION_Y = FG_Y + FG_H + 70
CAPTION_CHARS = 34               # short cues: about 6 words, two lines of large text
PAD_BEFORE, PAD_AFTER = 0.30, 0.55


# ------------------------------------------------------------------ picking
def _sentences(manifest: dict[str, Any], storyboard: dict[str, Any] | None) -> list[dict[str, Any]]:
    chapter_of = {s["id"]: (s.get("chapter") or {}) for s in (storyboard or {}).get("scenes") or []}
    out: list[dict[str, Any]] = []
    seen_chapters: set[Any] = set()
    for k, sc in enumerate(manifest.get("scenes") or []):
        base = float(sc.get("start_seconds") or 0.0)
        ch = chapter_of.get(sc.get("id"), {})
        idx = ch.get("index")
        chapter_start = idx is not None and idx not in seen_chapters
        if idx is not None:
            seen_chapters.add(idx)
        sents = [s for s in sc.get("sentences") or [] if str(s.get("text") or "").strip()]
        for j, s in enumerate(sents):
            out.append({"start": base + float(s["start"]), "end": base + float(s["end"]), "text": str(s["text"]).strip(), "scene": k,
                        "scene_first": j == 0, "scene_last": j == len(sents) - 1, "chapter_start": chapter_start and j == 0,
                        "chapter_title": str(ch.get("title") or "").strip()})
    return out


def pick_segments(manifest: dict[str, Any], storyboard: dict[str, Any] | None = None, *, count: int = 3,
                  max_seconds: float = MAX_SECONDS, min_seconds: float = MIN_SECONDS) -> list[dict[str, Any]]:
    """Non-overlapping stretches of whole sentences, best first by: length close to the limit, starting a chapter or a scene,
    ending where a scene ends, opening with a question. Returned in video order."""
    sents = _sentences(manifest, storyboard)
    total = float(manifest.get("duration_seconds") or (sents[-1]["end"] if sents else 0.0))
    if not sents or count <= 0:
        return []
    candidates = []
    for scene_starts_only in (True, False):
        for i, first in enumerate(sents):
            if scene_starts_only and not first["scene_first"]:
                continue
            a = max(0.0, first["start"] - PAD_BEFORE)
            j = i
            while j + 1 < len(sents) and min(total, sents[j + 1]["end"] + PAD_AFTER) - a <= max_seconds:
                j += 1
            b = min(total, sents[j]["end"] + PAD_AFTER)
            if b - a > max_seconds or b - a < min_seconds:
                continue
            last = sents[j]
            score = (b - a) + (12 if first["chapter_start"] else 0) + (6 if first["scene_first"] else 0) + (6 if last["scene_last"] else 0) \
                + (5 if first["text"].endswith("?") else 0) - (8 if i == 0 and len(sents) > 12 else 0)   # the intro rarely stands alone
            candidates.append({"start": round(a, 3), "end": round(b, 3), "first": i, "last": j, "score": score,
                               "title": first["chapter_title"] or next((s["chapter_title"] for s in reversed(sents[:i + 1]) if s["chapter_title"]), "")})
        if candidates:
            break
    picked: list[dict[str, Any]] = []
    for c in sorted(candidates, key=lambda c: (-c["score"], c["start"])):
        if all(c["end"] <= p["start"] or c["start"] >= p["end"] for p in picked):
            picked.append(c)
        if len(picked) == count:
            break
    return sorted(picked, key=lambda c: c["start"])


def segment_cues(manifest: dict[str, Any], start: float, end: float) -> list[tuple[float, float, str]]:
    """Large-text cues inside [start, end), shifted so the Short starts at 0."""
    out = []
    for a, b, text in caption_cues(manifest, max_chars=CAPTION_CHARS):
        if a >= end or b <= start:
            continue
        a2, b2 = max(a, start) - start, min(b, end) - start
        if b2 - a2 >= 0.05:
            out.append((round(a2, 3), round(b2, 3), text))
    return out


# ------------------------------------------------------------------ drawing
def _font(size: int):
    from ..layout import font

    return font("display", size, "Bold")


def _fit_lines(draw: ImageDraw.ImageDraw, text: str, *, max_w: int, max_lines: int, sizes: range) -> tuple[Any, list[str]]:
    words = text.split()
    for size in sizes:
        fnt = _font(size)
        lines: list[str] = []
        for w in words:
            if lines and draw.textlength(f"{lines[-1]} {w}", font=fnt) <= max_w:
                lines[-1] = f"{lines[-1]} {w}"
            else:
                lines.append(w)
        if len(lines) <= max_lines and all(draw.textlength(ln, font=fnt) <= max_w for ln in lines):
            return fnt, lines
    fnt = _font(sizes[-1])
    return fnt, lines[:max_lines]


def header_image(title: str, accent: tuple[int, int, int] = (255, 196, 0)) -> Image.Image:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if not title.strip():
        return img
    d = ImageDraw.Draw(img)
    fnt, lines = _fit_lines(d, title.strip(), max_w=W - 2 * SAFE_X - 40, max_lines=3, sizes=range(76, 43, -4))
    lh = int(fnt.size * 1.12)
    block_h = lh * len(lines) + 48
    y0 = HEADER_Y + max(0, (HEADER_MAX_H - block_h) // 2)
    d.rounded_rectangle((SAFE_X - 20, y0, W - SAFE_X + 20, y0 + block_h), radius=28, fill=(8, 10, 14, 215))
    d.rounded_rectangle((SAFE_X - 20, y0, SAFE_X - 8, y0 + block_h), radius=6, fill=accent + (255,))
    for k, ln in enumerate(lines):
        d.text((W / 2, y0 + 24 + k * lh), ln, font=fnt, fill=(255, 255, 255, 255), anchor="ma")
    return img


def caption_image(text: str) -> Image.Image:
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    fnt, lines = _fit_lines(probe, " ".join(text.split()), max_w=W - 2 * SAFE_X, max_lines=2, sizes=range(84, 51, -4))
    lh = int(fnt.size * 1.15)
    img = Image.new("RGBA", (W, lh * len(lines) + 30), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for k, ln in enumerate(lines):
        d.text((W / 2, 12 + k * lh), ln, font=fnt, fill=(255, 255, 255, 255), anchor="ma", stroke_width=max(4, fnt.size // 12), stroke_fill=(0, 0, 0, 255))
    return img


# ------------------------------------------------------------------ encoding
def filter_graph(cues: list[tuple[float, float, str]], duration: float) -> str:
    keep = f"{SOURCE_KEEP:.4f}"
    parts = [
        f"[0:v]crop=iw:ih*{keep}:0:0,split=2[s1][s2]",   # the source's own caption strip is cut from both layers (no ghost text in the blur)
        f"[s1]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=7,scale={W}:{H},eq=brightness=-0.20:saturation=0.85[bg]",
        f"[s2]scale={W}:{FG_H}[fg]",
        f"[bg][fg]overlay=0:{FG_Y}[v0]",
        "[v0][1:v]overlay=0:0[v1]",
    ]
    last = "v1"
    for k, (a, b, _t) in enumerate(cues):
        parts.append(f"[{last}][{k + 2}:v]overlay=(W-w)/2:{CAPTION_Y}:enable='between(t,{a:.3f},{b:.3f})'[c{k}]")
        last = f"c{k}"
    parts.append(f"[{last}]format=yuv420p[vout]")
    fade_out = max(0.0, duration - 0.35)
    parts.append(f"[0:a]afade=t=in:d=0.15,afade=t=out:st={fade_out:.3f}:d=0.35[aout]")
    return ";".join(parts)


def render_short(*, ffmpeg: str, video: Path, start: float, end: float, title: str, cues: list[tuple[float, float, str]], out: Path, work: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = round(end - start, 3)
    header = work / "header.png"
    header_image(title).save(header)
    inputs = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(video), "-i", str(header)]
    for k, (_a, _b, text) in enumerate(cues):
        p = work / f"cue_{k:03d}.png"
        caption_image(text).save(p)
        inputs += ["-i", str(p)]
    graph = work / "graph.txt"
    graph.write_text(filter_graph(cues, duration), encoding="utf-8")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex_script", str(graph),
            "-map", "[vout]", "-map", "[aout]", "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", os.environ.get("YTF_X264_PRESET", "veryfast"), "-crf", "20", "-r", "30",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", str(out)]
    done = subprocess.run(args, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg failed for {out.name}: {(done.stderr or done.stdout)[-1500:]}")


def probe(path: Path) -> dict[str, Any]:
    done = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(path)],
                          capture_output=True, text=True)
    if done.returncode != 0:
        return {}
    data = json.loads(done.stdout or "{}")
    v = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), {})
    return {"width": v.get("width"), "height": v.get("height"), "duration": float((data.get("format") or {}).get("duration") or 0),
            "audio": any(s.get("codec_type") == "audio" for s in data.get("streams") or [])}


def short_title(segment: dict[str, Any], video_title: str) -> str:
    t = (segment.get("title") or video_title or "").strip()
    return t[:95]


def make_shorts(*, video: Path, manifest: dict[str, Any], storyboard: dict[str, Any] | None, video_title: str, out_dir: Path,
                count: int | None = None, ffmpeg: str = "ffmpeg") -> list[dict[str, Any]]:
    """Writes out_dir/short_N.mp4 plus out_dir/shorts.json and returns the list. Shorts that fail the probe are dropped."""
    count = int(os.environ.get("YTF_SHORTS_COUNT", "3")) if count is None else count
    total = float(manifest.get("duration_seconds") or 0.0)
    if total < 120:          # a video this short is nearly a Short already; one clip at most
        count = min(count, 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("short_*.mp4"):
        old.unlink()
    made: list[dict[str, Any]] = []
    for n, seg in enumerate(pick_segments(manifest, storyboard, count=count), 1):
        out = out_dir / f"short_{n}.mp4"
        title = short_title(seg, video_title)
        cues = segment_cues(manifest, seg["start"], seg["end"])
        render_short(ffmpeg=ffmpeg, video=video, start=seg["start"], end=seg["end"], title=title, cues=cues, out=out, work=out_dir / f"_work_{n}")
        info = probe(out)
        ok = info.get("width") == W and info.get("height") == H and info.get("audio") and abs(info.get("duration", 0) - (seg["end"] - seg["start"])) < 1.0
        if not ok:
            out.unlink(missing_ok=True)
            continue
        made.append({"file": out.name, "title": title, "start": seg["start"], "end": seg["end"], "seconds": round(info["duration"], 2),
                     "description": f"{title}\n\nFrom the full video: {video_title}".strip()})
    for work in out_dir.glob("_work_*"):
        for f in work.iterdir():
            f.unlink()
        work.rmdir()
    (out_dir / "shorts.json").write_text(json.dumps({"video_title": video_title, "shorts": made}, indent=2, ensure_ascii=False), encoding="utf-8")
    return made
