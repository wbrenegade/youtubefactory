from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .errors import PipelineError


def require_executable(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        raise PipelineError(
            f"Required executable '{name}' was not found on PATH. "
            f"Install FFmpeg and make sure '{name}' is available in a new terminal."
        )
    return executable


def run_checked(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            args,
            cwd=str(cwd),
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise PipelineError(f"Command not found: {args[0]}") from exc

    if completed.returncode != 0:
        stderr = completed.stderr.strip() or completed.stdout.strip()
        command = " ".join(args)
        raise PipelineError(f"Command failed with exit code {completed.returncode}: {command}\n{stderr}")

    return completed


def encode_scene_video(
    *,
    ffmpeg: str,
    project_root: Path,
    frame_pattern: Path,
    fps: int,
    audio_path: Path,
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-framerate",
        str(fps),
        "-start_number",
        "1",
        "-i",
        str(frame_pattern),
        "-i",
        str(audio_path),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-shortest",
        str(output_path),
    ]
    run_checked(args, cwd=project_root)


def concat_segments(
    *,
    ffmpeg: str,
    project_root: Path,
    segments: list[Path],
    list_path: Path,
    output_path: Path,
) -> None:
    if not segments:
        raise PipelineError("No video segments were produced.")

    lines = []
    for segment in segments:
        escaped = segment.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'")

    list_path.parent.mkdir(parents=True, exist_ok=True)
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    args = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    run_checked(args, cwd=project_root)


def ffprobe_json(ffprobe: str, project_root: Path, media_path: Path) -> dict[str, Any]:
    args = [
        ffprobe,
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(media_path),
    ]
    completed = run_checked(args, cwd=project_root)
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise PipelineError(f"ffprobe returned invalid JSON for {media_path}") from exc


def validate_mp4(ffprobe: str, project_root: Path, media_path: Path) -> dict[str, Any]:
    if not media_path.exists():
        raise PipelineError(f"Expected MP4 was not created: {media_path}")

    probe = ffprobe_json(ffprobe, project_root, media_path)
    streams = probe.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if video_stream is None:
        raise PipelineError(f"MP4 has no video stream: {media_path}")
    if audio_stream is None:
        raise PipelineError(f"MP4 has no audio stream: {media_path}")

    width = int(video_stream.get("width", 0))
    height = int(video_stream.get("height", 0))
    if width != 1920 or height != 1080:
        raise PipelineError(f"Expected 1920x1080 video, got {width}x{height}.")

    duration = float(probe.get("format", {}).get("duration", 0.0))
    if duration <= 0:
        raise PipelineError("MP4 duration is missing or zero.")

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "video_codec": video_stream.get("codec_name", "unknown"),
        "audio_codec": audio_stream.get("codec_name", "unknown"),
        "audio_channels": audio_stream.get("channels", "unknown"),
    }
