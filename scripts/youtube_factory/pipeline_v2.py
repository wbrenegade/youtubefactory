from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .content import load_video_spec
from .errors import PipelineError
from .ffmpeg_tools import require_executable
from .narration import narrate_scenes, read_wav_mono, reuse_narration, write_wav_mono
from .qc import QCReport, check_layout, check_narration, check_thumbnail, check_video, write_report
from .renderer_v2 import (
    CAPTION_ZONE, FADE_IN, FADE_OUT, LAYOUTS, SAFE, TOPBAR, VideoRenderer, encode_video,
)
from .thumbnail_v2 import render_thumbnail_v2

PROTECTED_IDS = {"video_001"}  # original Phase 1 outputs are never overwritten by this pipeline


@dataclass(frozen=True)
class PipelineV2Result:
    video_path: Path
    thumbnail_path: Path
    duration_seconds: float
    engine: str
    qc_path: Path
    qc_passed: bool
    warnings: int


def unresolved_placeholders(spec: dict[str, Any]) -> list[str]:
    """Scene ids whose visual is still an image/footage placeholder."""
    return [str(sc.get("id", i)) for i, sc in enumerate(spec.get("scenes", [])) if (sc.get("visual") or {}).get("type") == "image_placeholder"]


def run_pipeline_v2(*, project_root: Path, content_path: Path, workers: int | None = None, reuse_narration_from: Path | None = None,
                    output_root: Path | None = None, fixture_mode: bool = False, reuse_unchanged_from: Path | None = None) -> PipelineV2Result:
    """output_root (Phase 8): where videos/thumbnails/audio/logs are written (default: project_root, i.e. production).
    fixture_mode: allows TEST placeholders for layout validation; production renders refuse unresolved placeholders."""
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
    except ImportError as exc:
        raise PipelineError("Missing Python packages. Run: .\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt") from exc

    started = time.time()
    ffmpeg = require_executable("ffmpeg")
    ffprobe = require_executable("ffprobe")
    spec = load_video_spec(content_path)
    video_id = spec["id"]
    pending = unresolved_placeholders(spec)
    if pending and not fixture_mode:
        raise PipelineError(f"Unresolved image/footage placeholder(s) in scenes {pending}: replace them with licensed assets or diagrams before a production render.")
    if video_id in PROTECTED_IDS:
        raise PipelineError(f"Refusing to overwrite protected Phase 1 outputs for '{video_id}'. Use a new id such as '{video_id}_v2'.")
    if (int(spec["width"]), int(spec["height"])) != (1920, 1080):
        raise PipelineError("Phase 2 renders at 1920x1080 only.")
    fps = int(spec["fps"])

    out = output_root or project_root
    audio_dir = out / "audio" / video_id
    text_dir = out / "logs" / video_id / "narration_text"
    build_dir = out / "videos" / ".build" / video_id
    video_path = out / "videos" / f"{video_id}.mp4"
    thumbnail_path = out / "thumbnails" / f"{video_id}.png"
    manifest_path = out / "logs" / f"{video_id}_manifest.json"
    qc_path = out / "logs" / f"{video_id}_qc.json"
    build_dir.mkdir(parents=True, exist_ok=True)

    report = QCReport()

    print("[1/5] Narration")
    if reuse_narration_from is not None:
        narrations = reuse_narration(manifest_path=reuse_narration_from, video_spec=spec, audio_dir=audio_dir, text_dir=text_dir)
    elif reuse_unchanged_from is not None:   # Edit Scene: only the scenes whose words changed are voiced again
        from .narration import narrate_changed_scenes

        narrations = narrate_changed_scenes(video_spec=spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir,
                                            manifest_path=reuse_unchanged_from)
    else:
        narrations = narrate_scenes(video_spec=spec, project_root=project_root, audio_dir=audio_dir, text_dir=text_dir)
    engine = narrations[0].engine
    check_narration(report, narrations)

    rates = {read_wav_mono(n.wav_path)[1] for n in narrations}
    if len(rates) != 1:
        raise PipelineError(f"Scene WAVs have mixed sample rates: {rates}")
    import numpy as np

    full = np.concatenate([read_wav_mono(n.wav_path)[0] for n in narrations])
    narration_path = build_dir / "narration_full.wav"
    write_wav_mono(narration_path, full, rates.pop())

    job: dict[str, Any] = {
        "video_spec": spec,
        "fps": fps,
        "scenes": [
            {"id": n.scene_id, "duration": n.duration, "sentences": [(s.start, s.end, s.text) for s in n.sentences]}
            for n in narrations
        ],
    }

    print("[2/5] Layout + camera QC")
    renderer = VideoRenderer(job)
    runtimes = [renderer.runtime(i) for i in range(len(narrations))]
    check_layout(report, runtimes, fps, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
    if report.errors:
        write_report(report, qc_path)
        raise PipelineError("Layout QC failed before rendering:\n  " + "\n  ".join(report.errors[:25]) + f"\nFull report: {qc_path}")

    print("[3/5] Thumbnail")
    if (spec.get("thumbnail") or {}).get("engine") == "generic":  # Phase 8 profile-aware thumbnails; automotive keeps thumbnail_v2
        from .thumbnail_generic import render_thumbnail_generic

        thumb_qc = render_thumbnail_generic(spec, thumbnail_path)
        if thumb_qc["errors"] and (spec["thumbnail"].get("headline") or "").strip():
            # A headline the font cannot fit must never stop a video: retry with shorter versions of the same words.
            from .core.metadata_generic import shorter_headlines

            first = thumb_qc
            for shorter in shorter_headlines(str(spec["thumbnail"]["headline"]).strip().upper()):
                trial = dict(spec, thumbnail=dict(spec["thumbnail"], headline=shorter))
                attempt = render_thumbnail_generic(trial, thumbnail_path)
                if not attempt["errors"]:
                    attempt.setdefault("warnings", []).append(f"headline shortened to fit: '{first['text'][0]['text'] if first.get('text') else ''}' -> '{shorter}'")
                    thumb_qc = attempt
                    spec["thumbnail"]["headline"] = shorter
                    break
            else:  # nothing shorter fit either: keep the original image so the file matches the report
                render_thumbnail_generic(spec, thumbnail_path)
    else:
        thumb_qc = render_thumbnail_v2(spec, thumbnail_path)
    check_thumbnail(report, thumb_qc)
    if report.errors:  # fail before the frame render (over an hour on a small server), not in final QC after it
        write_report(report, qc_path)
        raise PipelineError("QC failed before rendering:\n  " + "\n  ".join(report.errors[:25]) + f"\nFull report: {qc_path}")

    print(f"[4/5] Rendering {renderer.frame_count} frames at {fps} fps ({renderer.total:.2f}s)")
    mix_path = narration_path
    if any((sc.get("media") or {}).get("kind") == "video" and (sc.get("media") or {}).get("provider") == "youtube" for sc in spec.get("scenes", [])):
        from .visuals.audio_mix import build_audio_mix

        mixed = build_audio_mix(spec, job, narration_path, build_dir / "mix_full.m4a", ffmpeg, ffprobe)
        if mixed is not None:
            mix_path = mixed
            print("  clip audio mixed under the narration (narration ducks while a clip plays)")
    encode_video(job=job, ffmpeg=ffmpeg, audio_path=mix_path, output_path=video_path, log_path=build_dir / "ffmpeg_encode.log", workers=workers)

    print("[5/5] Final QC (ffprobe, silence, blank frames)")
    check_video(report, ffmpeg=ffmpeg, ffprobe=ffprobe, video_path=video_path, expected_duration=renderer.total, fps=fps, fade_in=FADE_IN, fade_out=FADE_OUT)
    report.checks["render_seconds"] = round(time.time() - started, 1)
    write_report(report, qc_path)

    manifest = {
        "video_id": video_id,
        "title": spec["title"],
        "content_path": str(content_path),
        "video_path": str(video_path),
        "thumbnail_path": str(thumbnail_path),
        "narration_engine": engine,
        "tts": spec.get("tts", {}),
        "fps": fps,
        "duration_seconds": round(renderer.total, 3),
        "scenes": [
            {
                "id": n.scene_id,
                "audio_path": str(n.wav_path),
                "duration_seconds": round(n.duration, 3),
                "start_seconds": round(renderer.starts[i], 3),
                "sentences": [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text} for s in n.sentences],
            }
            for i, n in enumerate(narrations)
        ],
        "qc_report": str(qc_path),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if report.errors:
        raise PipelineError("Final QC failed:\n  " + "\n  ".join(report.errors[:25]) + f"\nFull report: {qc_path}")

    return PipelineV2Result(video_path, thumbnail_path, renderer.total, engine, qc_path, report.passed, len(report.warnings))
