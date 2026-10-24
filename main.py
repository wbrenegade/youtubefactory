from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts.youtube_factory.errors import PipelineError


def main() -> int:
    project_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="YouTubeFactory renderer")
    parser.add_argument("--content", type=Path, default=None, help="Scene script JSON (default: content/video_001_v2.json, or content/video_001.json with --legacy)")
    parser.add_argument("--legacy", action="store_true", help="Run the original Phase 1 pipeline (SAPI voice, per-scene JPEG frames)")
    parser.add_argument("--workers", type=int, default=None, help="Frame render processes for Phase 2 (default: CPU count - 2, max 10)")
    args = parser.parse_args()

    try:
        if args.legacy:
            from scripts.youtube_factory.pipeline import run_pipeline

            content_path = (args.content or project_root / "content" / "video_001.json").resolve()
            result = run_pipeline(project_root=project_root, content_path=content_path)
            print()
            print("Render complete (Phase 1 legacy)")
            print(f"Video: {result.video_path}")
            print(f"Thumbnail: {result.thumbnail_path}")
            print(f"Duration: {result.duration_seconds:.2f}s")
            print(f"Resolution: {result.width}x{result.height}")
            print(f"Audio: {result.audio_codec}")
            return 0

        from scripts.youtube_factory.pipeline_v2 import run_pipeline_v2

        content_path = (args.content or project_root / "content" / "video_001_v2.json").resolve()
        result = run_pipeline_v2(project_root=project_root, content_path=content_path, workers=args.workers)
    except PipelineError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ERROR: Render interrupted by user.", file=sys.stderr)
        return 130

    print()
    print("Render complete (Phase 2)")
    print(f"Video: {result.video_path}")
    print(f"Thumbnail: {result.thumbnail_path}")
    print(f"Duration: {result.duration_seconds:.2f}s")
    print(f"Narration engine: {result.engine}")
    print(f"QC: {'PASSED' if result.qc_passed else 'FAILED'} ({result.warnings} warnings) -> {result.qc_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
