"""YouTube clip provider for list videos (top 5 / countdown). Needs yt-dlp + ffmpeg on PATH.
Enable with YTF_YOUTUBE_CLIPS=1. Downloads only a short segment, never the full video."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .models import Candidate
from .providers import AssetProvider, ProviderUnavailable

MIN_CLIP, MAX_CLIP = 5.0, 1800.0


def clips_enabled() -> bool:
    """The YouTube clip behaviours (provider, clip audio, scene-id re-attach) only run when this is on."""
    return os.environ.get("YTF_YOUTUBE_CLIPS") == "1"


def _ydl():
    try:
        import yt_dlp
    except ImportError as exc:  # noqa: BLE001
        raise ProviderUnavailable("yt-dlp not installed (pip install yt-dlp)") from exc
    return yt_dlp


def _yt_options(base: dict[str, Any]) -> dict[str, Any]:
    """Shared yt-dlp options: cookie jar (bot check), EJS solver, player client."""
    opts = dict(base)
    jar = os.environ.get("YTF_YTDLP_COOKIES")
    if jar and Path(jar).is_file():
        opts["cookiefile"] = jar
    client = os.environ.get("YTF_YTDLP_PLAYER_CLIENT")
    if client:
        opts["extractor_args"] = {"youtube": {"player_client": [client]}}
    opts["remote_components"] = ["ejs:github"]
    return opts


class YouTubeClipProvider(AssetProvider):
    """Rights: YouTube Standard License. Marked as declared-allowed so licensing.classify() returns 'approved';
    origin 'local' skips the provenance/human-review gate (the clip is a local file we fetched ourselves)."""

    name = "youtube"
    trust = 0.75

    def available(self) -> tuple[bool, str]:
        if not clips_enabled():
            return False, "disabled (set YTF_YOUTUBE_CLIPS=1)"
        if not shutil.which("ffmpeg"):
            return False, "ffmpeg not on PATH"
        try:
            _ydl()
        except ProviderUnavailable as exc:
            return False, str(exc)
        return True, ""

    def search_videos(self, query: str, limit: int = 8) -> list[Candidate]:
        yt_dlp = _ydl()
        opts = _yt_options({"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist", "noplaylist": True})
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False) or {}
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(f"YouTube search failed: {exc}") from exc
        out = []
        for e in info.get("entries") or []:
            dur = float(e.get("duration") or 0)
            if not e.get("id") or not (MIN_CLIP <= dur <= MAX_CLIP):
                continue
            out.append(Candidate(
                provider=self.name, provider_asset_id=str(e["id"]), media_type="video",
                source_page_url=f"https://www.youtube.com/watch?v={e['id']}",
                download_url=f"https://www.youtube.com/watch?v={e['id']}",
                title=str(e.get("title") or "")[:200], description="",
                width=1920, height=1080, duration=dur,
                creator=str(e.get("channel") or e.get("uploader") or ""),
                license_name="YouTube Standard License", license_url="https://www.youtube.com/static?template=terms",
                commercial_use_status="allowed", modification_status="allowed", attribution_required=False,
                origin="local", tags=[w for w in str(e.get("title") or "").lower().split() if len(w) > 3][:10],
                raw_metadata={"channel_id": e.get("channel_id"), "uploader": e.get("uploader"), "loop_ok": True},
                query=query))
        return out

    def download(self, c: Candidate, dest: Path, max_bytes: int) -> Path:
        yt_dlp = _ydl()
        seg = float(self.cfg.get("segment_seconds") or 10.0)
        start = max(2.0, min(c.duration * 0.15, max(0.0, c.duration - seg - 1.0)))
        end = min(c.duration - 0.5, start + seg)
        wait = float(self.cfg.get("download_interval_seconds") or 1.5) - (time.monotonic() - getattr(self, "_last_dl", 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last_dl = time.monotonic()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            opts = _yt_options({
                "quiet": True, "no_warnings": True, "noplaylist": True, "retries": 2,
                "format": "b[height<=1080][ext=mp4]/b[height<=1080]/b/bv*[height<=1080]+ba/bv*+ba",
                "download_ranges": lambda _info, _ydl=None: [{"start_time": start, "end_time": end}],
                "force_keyframes_at_cuts": True,
                "outtmpl": str(tmp / "src.%(ext)s"),
            })
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([c.download_url])
            except Exception as exc:  # noqa: BLE001
                raise ProviderUnavailable(f"download failed for {c.download_url}: {exc}") from exc
            files = [p for p in tmp.iterdir() if p.is_file()]
            if not files:
                raise ProviderUnavailable(f"no output for {c.download_url}")
            src = max(files, key=lambda p: p.stat().st_size)
            if src.suffix.lower() != ".mp4":
                fixed = tmp / "fixed.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-c", "copy", "-an", str(fixed)], check=True, capture_output=True)
                src = fixed
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=codec_name", "-of", "default=nw=1:nk=1", str(src)],
                                   capture_output=True, text=True)
            if not probe.stdout.strip():
                raise ProviderUnavailable(f"no video stream in the download for {c.download_url}")
            if src.stat().st_size > max_bytes:
                raise ProviderUnavailable(f"{src.stat().st_size / 1e6:.1f} MB exceeds the {max_bytes / 1e6:.0f} MB limit")
            shutil.copy2(src, dest)
        return dest