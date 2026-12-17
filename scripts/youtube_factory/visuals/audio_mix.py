"""Mix each clip's own audio under the narration for clip scenes (the narration ducks out while a clip plays)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

DUCK = 0.07      # narration level while a clip's own audio plays
PAD = 0.35       # clip audio runs this far past the scene end (a natural tail)
TARGET = -15.0   # clip mean-level target (dBFS)
CEIL = -1.5      # never let a clip peak above this
MAX_GAIN = 30.0  # sanity cap on any single lift

_MEAN = re.compile(r"mean_volume:\s*(-?[\d.]+) dB")
_MAX = re.compile(r"max_volume:\s*(-?[\d.]+) dB")


def _has_audio(ffprobe: str, path: Path) -> bool:
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return "audio" in r.stdout


def _gain(ffmpeg: str, path: Path, offset: float, take: float) -> float:
    """Measured fixed gain: lift the clip's mean to TARGET without letting its peak pass CEIL."""
    r = subprocess.run([ffmpeg, "-v", "info", "-ss", f"{offset:.3f}", "-t", f"{take:.3f}", "-i", str(path),
                        "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    txt = r.stderr or ""
    mean = _MEAN.search(txt)
    peak = _MAX.search(txt)
    if not mean:
        return 12.0
    gain = TARGET - float(mean.group(1))
    if peak:
        gain = min(gain, CEIL - float(peak.group(1)))
    return max(0.0, min(gain, MAX_GAIN))


def build_audio_mix(spec: dict, job: dict, narration_path: Path, out_path: Path, ffmpeg: str,
                    ffprobe: str = "ffprobe") -> Path | None:
    """None when the video has no clip with usable audio (the caller keeps the plain narration track)."""
    from .youtube_clips import clips_enabled

    if not clips_enabled():
        return None  # stock and AI clips never bring their own audio; only YouTube clips do, and only when enabled
    scenes = job["scenes"]
    cursor, windows, inputs, filters = 0.0, [], ["-i", str(narration_path)], []
    filters.append("[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[nar0]")
    n = 1
    for i, sc in enumerate(spec.get("scenes", [])):
        media = sc.get("media") or {}
        dur = float(scenes[i]["duration"])
        start = cursor
        cursor += dur
        path = media.get("path")
        if media.get("kind") != "video" or media.get("provider") != "youtube" or not path or not Path(path).is_file():
            continue
        if not _has_audio(ffprobe, Path(path)):
            continue
        offset = float(media.get("start") or 0.0)
        take = dur + PAD
        gain = _gain(ffmpeg, Path(path), offset, take)
        print(f"  clip audio {sc.get('id')}: +{gain:.1f} dB")
        inputs += ["-ss", f"{offset:.3f}", "-t", f"{take:.3f}", "-i", str(path)]
        ms = int(round(start * 1000))
        filters.append(f"[{n}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,aresample=48000,"
                       f"volume={gain:.1f}dB,adelay={ms}|{ms},atrim=0:{start + take:.3f},asetpts=N/SR/TB[c{n}]")
        windows.append((start, start + dur))
        n += 1
    if not windows:
        return None
    label = "nar0"
    for k, (a, b) in enumerate(windows):
        filters.append(f"[{label}]volume=volume={DUCK}:enable='between(t,{a:.3f},{b:.3f})'[nar{k + 1}]")
        label = f"nar{k + 1}"
    clips = "".join(f"[c{i}]" for i in range(1, n))
    filters.append(f"[{label}]{clips}amix=inputs={n}:duration=longest:normalize=0,alimiter=limit=0.95[aout]")
    cmd = [ffmpeg, "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[aout]",
           "-c:a", "aac", "-b:a", "192k", str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("  audio mix failed, keeping narration only: " + (r.stderr or "")[-300:])
        return None
    return out_path
