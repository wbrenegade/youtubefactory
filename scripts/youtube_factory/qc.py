"""Automated quality control for Phase 2 renders.

Errors fail the pipeline; warnings are reported in logs/<id>_qc.json.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .layout import Rect, TextRecord
from .narration import SceneNarration, longest_silence_seconds, read_wav_mono

MAX_INTERNAL_SILENCE = 1.5
MIN_SPEECH_RMS_DBFS = -38.0
CLIP_TOLERANCE_S = 0.25


@dataclass
class QCReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    @property
    def passed(self) -> bool:
        return not self.errors

    def to_json(self) -> dict[str, Any]:
        return {"passed": self.passed, "errors": self.errors, "warnings": self.warnings, "checks": self.checks}


def _overlap_in_time(a: TextRecord, b: TextRecord) -> bool:
    return a.appear < b.vanish - 1e-3 and b.appear < a.vanish - 1e-3


def _fmt(r: Rect) -> str:
    return f"({r.x0:.0f},{r.y0:.0f})-({r.x1:.0f},{r.y1:.0f})"


# ---------------------------------------------------------------- layout

def check_layout(report: QCReport, runtimes: list[Any], fps: int, safe: Rect, zones: dict[str, dict[str, Rect]], caption_zone: Rect, topbar: Rect) -> None:
    for name, z in zones.items():
        for key, rect in z.items():
            if not safe.contains(rect):
                report.error(f"layout '{name}': {key} zone {_fmt(rect)} leaves the safe area {_fmt(safe)}")
        if name != "hero" and z["text"].intersects(z["stage"]):
            report.error(f"layout '{name}': text zone overlaps stage")
        for key, rect in z.items():
            if rect.intersects(caption_zone):
                report.error(f"layout '{name}': {key} zone overlaps the caption zone")
            if rect.intersects(topbar):
                report.error(f"layout '{name}': {key} zone overlaps the top bar")

    stage_label_count = 0
    partial_frames_total = 0
    for rt in runtimes:
        rep = rt.report
        sid = rep.scene_id
        for rec in rep.screen_text:
            if not rec.fits:
                report.error(f"{sid}: screen text '{rec.text[:50]}' does not fit its zone {_fmt(rec.zone)} (box {_fmt(rec.rect)})")
        screen = rep.screen_text
        for i in range(len(screen)):
            for j in range(i + 1, len(screen)):
                a, b = screen[i], screen[j]
                if a.rect.intersects(b.rect) and _overlap_in_time(a, b):
                    report.error(f"{sid}: screen text overlap '{a.text[:30]}' x '{b.text[:30]}'")

        stage = rep.stage_text
        stage_label_count += len(stage)
        for rec in stage:
            if not rec.fits:
                report.error(f"{sid}: stage label '{rec.text[:40]}' extends outside the stage {_fmt(rec.rect)}")
        for i in range(len(stage)):
            for j in range(i + 1, len(stage)):
                a, b = stage[i], stage[j]
                if a.rect.intersects(b.rect) and _overlap_in_time(a, b) and a.text != b.text:
                    report.error(f"{sid}: stage labels overlap '{a.text[:30]}' {_fmt(a.rect)} x '{b.text[:30]}' {_fmt(b.rect)}")
        for rec in stage:
            for ko in rep.keepouts:
                if rec.rect.intersects(ko.rect) and not ko.rect.contains(rec.rect):
                    report.error(f"{sid}: label '{rec.text[:30]}' {_fmt(rec.rect)} partially overlaps graphic '{ko.name}' {_fmt(ko.rect)}")
        kos = rep.keepouts
        for i in range(len(kos)):
            for j in range(i + 1, len(kos)):
                a, b = kos[i], kos[j]
                if a.rect.intersects(b.rect) and not (a.rect.contains(b.rect) or b.rect.contains(a.rect)):
                    report.error(f"{sid}: graphics overlap '{a.name}' x '{b.name}'")

        # camera vs labels, every frame
        sr = rep.stage_rect
        frames = int(math.ceil(rt.timing.duration * fps))
        runs: dict[int, int] = {}
        worst: dict[int, int] = {}
        offcam: set[int] = set()
        for f in range(frames + 1):
            t = f / fps
            cam = rt.camera(t)
            win = cam.window()
            zoom = rt.stage.W / cam.w
            for idx, rec in enumerate(stage):
                if not (rec.appear <= t < rec.vanish):
                    runs[idx] = 0
                    continue
                r = rec.rect
                s = Rect(sr.x0 + (r.x0 - win.x0) * zoom, sr.y0 + (r.y0 - win.y0) * zoom, sr.x0 + (r.x1 - win.x0) * zoom, sr.y0 + (r.y1 - win.y0) * zoom)
                inside = sr.contains(s, tol=1.0)
                outside = not sr.intersects(s)
                if inside:
                    runs[idx] = 0
                    if rt.layout == "hero":
                        for scr in rep.screen_text:
                            if scr.appear <= t < scr.vanish and scr.rect.intersects(s) and scr.owner in ("headline", "subhead", "kicker"):
                                report.error(f"{sid}: stage label '{rec.text[:30]}' moves under the headline at t={t:.2f}s")
                                break
                elif outside:
                    runs[idx] = 0
                    offcam.add(idx)
                else:
                    runs[idx] = runs.get(idx, 0) + 1
                    partial_frames_total += 1
                    worst[idx] = max(worst.get(idx, 0), runs[idx])
        for idx, n in worst.items():
            if n / fps > CLIP_TOLERANCE_S:
                report.error(f"{sid}: stage label '{stage[idx].text[:40]}' is cropped by the camera for {n / fps:.2f}s")
        for idx in offcam:
            report.warn(f"{sid}: label '{stage[idx].text[:40]}' is off-camera for part of its visible time")
    report.checks["layout"] = {"scenes": len(runtimes), "stage_labels": stage_label_count, "partially_cropped_label_frames": partial_frames_total}


# ---------------------------------------------------------------- audio

def check_narration(report: QCReport, narrations: list[SceneNarration]) -> None:
    out = []
    for n in narrations:
        samples, rate = read_wav_mono(n.wav_path)
        if samples.size == 0 or n.duration < 1.0:
            report.error(f"{n.scene_id}: narration audio missing or too short ({n.duration:.2f}s)")
            continue
        longest = longest_silence_seconds(samples, rate)
        if n.stats.get("rms_dbfs", -99) < MIN_SPEECH_RMS_DBFS:
            report.error(f"{n.scene_id}: narration too quiet ({n.stats.get('rms_dbfs')} dBFS)")
        if longest > MAX_INTERNAL_SILENCE:
            report.error(f"{n.scene_id}: {longest:.2f}s of silence inside the scene audio")
        wpm = n.stats.get("words_per_minute", 0)
        if not 110 <= wpm <= 210:
            report.warn(f"{n.scene_id}: unusual speaking rate {wpm} wpm")
        out.append({"scene": n.scene_id, "engine": n.engine, "duration": round(n.duration, 3), "longest_silence_s": round(longest, 3), **n.stats})
    report.checks["narration"] = out


# ---------------------------------------------------------------- final video

def check_video(report: QCReport, *, ffmpeg: str, ffprobe: str, video_path: Path, expected_duration: float, fps: int, fade_in: float, fade_out: float) -> None:
    if not video_path.exists() or video_path.stat().st_size < 10_000:
        report.error(f"video missing or empty: {video_path}")
        return
    probe = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video_path)], capture_output=True, text=True)
    if probe.returncode != 0:
        report.error(f"ffprobe failed: {probe.stderr.strip()}")
        return
    info = json.loads(probe.stdout)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None:
        report.error("no video stream")
    if a is None:
        report.error("no audio stream (missing audio)")
    if v is None or a is None:
        return
    duration = float(info.get("format", {}).get("duration", 0))
    v_dur = float(v.get("duration", duration))
    a_dur = float(a.get("duration", duration))
    rate = v.get("r_frame_rate", "0/1").split("/")
    actual_fps = float(rate[0]) / max(1.0, float(rate[1]))
    checks = {
        "width": v.get("width"), "height": v.get("height"), "video_codec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"),
        "fps": round(actual_fps, 3), "audio_codec": a.get("codec_name"), "audio_channels": a.get("channels"),
        "audio_sample_rate": a.get("sample_rate"), "duration": round(duration, 3), "video_duration": round(v_dur, 3),
        "audio_duration": round(a_dur, 3), "expected_duration": round(expected_duration, 3),
    }
    if (v.get("width"), v.get("height")) != (1920, 1080):
        report.error(f"resolution is {v.get('width')}x{v.get('height')}, expected 1920x1080")
    if v.get("codec_name") != "h264":
        report.error(f"video codec is {v.get('codec_name')}, expected h264")
    if a.get("codec_name") != "aac":
        report.error(f"audio codec is {a.get('codec_name')}, expected aac")
    if abs(actual_fps - fps) > 0.01:
        report.error(f"frame rate {actual_fps} != {fps}")
    if abs(duration - expected_duration) > 0.3:
        report.error(f"duration {duration:.2f}s differs from timeline {expected_duration:.2f}s")
    if abs(v_dur - a_dur) > 0.2:
        report.error(f"audio/video stream durations differ: video {v_dur:.2f}s, audio {a_dur:.2f}s")
    if not 20 <= duration <= 1200:
        report.error(f"implausible duration {duration:.2f}s")

    # silence in the final mix
    sd = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(video_path), "-af", f"silencedetect=noise=-45dB:d={MAX_INTERNAL_SILENCE}", "-f", "null", "-"], capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", sd.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", sd.stderr)]
    silences = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else duration
        silences.append((round(s, 2), round(e, 2)))
        if s > 0.8 and e < duration - 0.3:
            report.error(f"unintended silent gap {s:.2f}s-{e:.2f}s ({e - s:.2f}s) in final audio")
    vol = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(video_path), "-af", "volumedetect", "-vn", "-f", "null", "-"], capture_output=True, text=True)
    mean_db = re.search(r"mean_volume: (-?[\d.]+) dB", vol.stderr)
    max_db = re.search(r"max_volume: (-?[\d.]+) dB", vol.stderr)
    checks["silences_over_threshold"] = silences
    checks["mean_volume_db"] = float(mean_db.group(1)) if mean_db else None
    checks["max_volume_db"] = float(max_db.group(1)) if max_db else None
    if mean_db and float(mean_db.group(1)) < -35:
        report.error(f"final audio is nearly silent (mean {mean_db.group(1)} dB)")

    # blank / black frames, sampled 4x per second at low resolution
    sw, sh = 160, 90
    raw = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(video_path), "-vf", f"fps=4,scale={sw}:{sh},format=gray", "-f", "rawvideo", "-"], capture_output=True)
    if raw.returncode != 0:
        report.error("could not decode frames for blank-frame check (rendering/decoding error)")
    else:
        import numpy as np

        frames = np.frombuffer(raw.stdout, dtype=np.uint8)
        n = frames.size // (sw * sh)
        frames = frames[: n * sw * sh].reshape(n, sh, sw).astype(np.float32)
        blank = []
        for k in range(n):
            t = k / 4
            if t < fade_in or t > duration - fade_out:
                continue
            f = frames[k]
            if f.std() < 4.0 or f.mean() < 6.0:
                blank.append(round(t, 2))
        stds = frames.reshape(n, -1).std(axis=1)
        checks["sampled_frames"] = int(n)
        checks["min_frame_detail_std"] = round(float(stds.min()), 2) if n else None
        checks["blank_frames"] = blank
        if blank:
            report.error(f"{len(blank)} blank/black frames detected at t={blank[:10]}")
        if n < duration * 4 - 4:
            report.error(f"decoded only {n} sampled frames for {duration:.1f}s; stream may be truncated")
    report.checks["video"] = checks


def check_thumbnail(report: QCReport, qc: dict[str, Any]) -> None:
    report.checks["thumbnail"] = qc
    for msg in qc.get("errors", []):
        report.error(f"thumbnail: {msg}")
    for msg in qc.get("warnings", []):
        report.warn(f"thumbnail: {msg}")


def write_report(report: QCReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.to_json(), indent=2), encoding="utf-8")
