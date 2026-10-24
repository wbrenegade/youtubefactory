from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .content import load_video_spec
from .errors import PipelineError
from .ffmpeg_tools import (
    concat_segments,
    encode_scene_video,
    require_executable,
    validate_mp4,
)
from .managed_dirs import prepare_managed_dir
from .renderer import render_scene_frames, render_thumbnail
from .tts import SapiPowerShellTTS


@dataclass(frozen=True)
class PipelineResult:
    video_path: Path
    thumbnail_path: Path
    duration_seconds: float
    width: int
    height: int
    video_codec: str
    audio_codec: str
    manifest_path: Path


def run_pipeline(*, project_root: Path, content_path: Path) -> PipelineResult:
    try:
        import PIL  # noqa: F401
    except ImportError as exc:
        raise PipelineError(
            "Required Python package Pillow is not installed. "
            "Run: .\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt"
        ) from exc

    ffmpeg = require_executable("ffmpeg")
    ffprobe = require_executable("ffprobe")
    video_spec = load_video_spec(content_path)

    video_id = video_spec["id"]
    width = int(video_spec["width"])
    height = int(video_spec["height"])
    fps = int(video_spec["fps"])
    if (width, height) != (1920, 1080):
        raise PipelineError(f"Phase 1 renderer expects 1920x1080 scenes, got {width}x{height}.")
    if fps < 12 or fps > 60:
        raise PipelineError(f"FPS must be between 12 and 60 for this renderer, got {fps}.")

    audio_dir = project_root / "audio" / video_id
    text_dir = project_root / "logs" / video_id / "narration_text"
    frames_root = project_root / "assets" / "generated" / video_id / "frames"
    build_dir = project_root / "videos" / ".build" / video_id
    manifest_path = project_root / "logs" / f"{video_id}_manifest.json"
    video_path = project_root / "videos" / f"{video_id}.mp4"
    thumbnail_path = project_root / "thumbnails" / f"{video_id}.png"

    prepare_managed_dir(frames_root)
    prepare_managed_dir(build_dir)
    audio_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    tts_config = video_spec.get("tts", {})
    tts = SapiPowerShellTTS(
        script_path=project_root / "scripts" / "sapi_speak.ps1",
        voice_name=str(tts_config.get("voice", "")),
        rate=int(tts_config.get("rate", 0)),
        volume=int(tts_config.get("volume", 100)),
    )

    print("Checking tools and rendering narration...")
    scene_manifests: list[dict[str, Any]] = []
    segments: list[Path] = []

    for scene_number, scene in enumerate(video_spec["scenes"], start=1):
        scene_id = scene["id"]
        wav_path = audio_dir / f"{scene_id}.wav"
        narration_text_path = text_dir / f"{scene_id}.txt"
        duration = tts.synthesize(
            text=scene["narration"],
            output_path=wav_path,
            text_path=narration_text_path,
        )

        print(f"Scene {scene_number:02d}: audio {duration:.2f}s, rendering frames...")
        frame_dir = frames_root / scene_id
        frame_count = render_scene_frames(
            video_spec=video_spec,
            scene=scene,
            scene_number=scene_number,
            scene_count=len(video_spec["scenes"]),
            duration=duration,
            output_dir=frame_dir,
        )

        segment_path = build_dir / f"{scene_id}.mp4"
        encode_scene_video(
            ffmpeg=ffmpeg,
            project_root=project_root,
            frame_pattern=frame_dir / "frame_%05d.jpg",
            fps=fps,
            audio_path=wav_path,
            output_path=segment_path,
        )
        segments.append(segment_path)
        scene_manifests.append(
            {
                "id": scene_id,
                "audio_path": str(wav_path),
                "segment_path": str(segment_path),
                "actual_duration_seconds": round(duration, 3),
                "frame_count": frame_count,
                "captions": scene["captions"],
            }
        )

    print("Rendering thumbnail...")
    render_thumbnail(video_spec, thumbnail_path)
    if not thumbnail_path.exists():
        raise PipelineError(f"Thumbnail was not created: {thumbnail_path}")

    print("Assembling MP4...")
    concat_segments(
        ffmpeg=ffmpeg,
        project_root=project_root,
        segments=segments,
        list_path=build_dir / "concat.txt",
        output_path=video_path,
    )

    validation = validate_mp4(ffprobe, project_root, video_path)
    manifest = {
        "video_id": video_id,
        "title": video_spec["title"],
        "content_path": str(content_path),
        "video_path": str(video_path),
        "thumbnail_path": str(thumbnail_path),
        "width": validation["width"],
        "height": validation["height"],
        "fps": fps,
        "duration_seconds": round(validation["duration"], 3),
        "video_codec": validation["video_codec"],
        "audio_codec": validation["audio_codec"],
        "audio_channels": validation["audio_channels"],
        "scenes": scene_manifests,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return PipelineResult(
        video_path=video_path,
        thumbnail_path=thumbnail_path,
        duration_seconds=float(validation["duration"]),
        width=int(validation["width"]),
        height=int(validation["height"]),
        video_codec=str(validation["video_codec"]),
        audio_codec=str(validation["audio_codec"]),
        manifest_path=manifest_path,
    )
