"""Download/copy selected candidates with provenance: content hash (sha256) and perceptual hashes (aHash/dHash) for images."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .models import Candidate


def safe_name(c: Candidate) -> str:
    ext = Path(c.local_path or c.download_url.split("?")[0]).suffix.lower() or (".jpg" if c.media_type == "image" else ".mp4")
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".mp4", ".webm", ".mov"):
        ext = ".jpg" if c.media_type == "image" else ".mp4"
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{c.provider}_{c.provider_asset_id}")[:80]
    return stem + ext


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def perceptual_hashes(p: Path) -> dict[str, str] | None:
    try:
        from PIL import Image

        with Image.open(p) as im:
            g = im.convert("L")
            a = g.resize((8, 8), Image.BILINEAR)
            px = list(a.getdata())
            avg = sum(px) / len(px)
            ahash = "".join("1" if v >= avg else "0" for v in px)
            d = g.resize((9, 8), Image.BILINEAR)
            dp = list(d.getdata())
            dhash = "".join("1" if dp[r * 9 + c] > dp[r * 9 + c + 1] else "0" for r in range(8) for c in range(8))
        return {"ahash": f"{int(ahash, 2):016x}", "dhash": f"{int(dhash, 2):016x}"}
    except Exception:  # noqa: BLE001
        return None


def rust_fraction(p: Path) -> float | None:
    """Share of rust-coloured pixels (orange-brown hue, moderate saturation) in the central 60% of an image. A review HINT only."""
    try:
        from PIL import Image

        with Image.open(p) as im:
            w, h = im.size
            box = (int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8))
            hsv = im.convert("RGB").crop(box).resize((64, 64)).convert("HSV")
            px = list(hsv.getdata())
        hits = sum(1 for hh, s, v in px if 4 <= hh <= 21 and s >= 90 and 50 <= v <= 210)
        return round(hits / len(px), 3)
    except Exception:  # noqa: BLE001
        return None


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def fetch(provider: Any, c: Candidate, dest_dir: Path, max_bytes: int) -> dict[str, Any]:
    dest = dest_dir / safe_name(c)
    declared = int((c.raw_metadata or {}).get("bytes") or 0)
    if c.media_type == "video" and declared > max_bytes:
        raise ValueError(f"declared size {declared / 1e6:.0f} MB exceeds the {max_bytes / 1e6:.0f} MB limit (not downloaded)")
    if not dest.exists():
        provider.download(c, dest, max_bytes)
    info: dict[str, Any] = {"path": str(dest), "sha256": sha256_file(dest), "bytes": dest.stat().st_size}
    if c.media_type == "image":
        info["phash"] = perceptual_hashes(dest)
        info["rust_fraction"] = rust_fraction(dest)
        try:
            from PIL import Image

            with Image.open(dest) as im:
                info["width"], info["height"] = im.size
        except Exception as exc:  # noqa: BLE001
            info["error"] = f"not a readable image: {exc}"
    return info
