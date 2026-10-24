"""Download the Kokoro-82M ONNX model and voice pack (Apache-2.0) into models/kokoro/.

Usage:  .\\.venv\\Scripts\\python.exe scripts\\download_kokoro_models.py
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {"kokoro-v1.0.onnx": 300_000_000, "voices-v1.0.bin": 25_000_000}


def main() -> int:
    target = Path(__file__).resolve().parent.parent / "models" / "kokoro"
    target.mkdir(parents=True, exist_ok=True)
    for name, min_size in FILES.items():
        path = target / name
        if path.exists() and path.stat().st_size >= min_size:
            print(f"OK (already present): {path}")
            continue
        print(f"Downloading {name} ...")
        tmp = path.with_suffix(path.suffix + ".part")
        urllib.request.urlretrieve(BASE + name, tmp)
        if tmp.stat().st_size < min_size:
            tmp.unlink()
            print(f"ERROR: {name} download looks incomplete.", file=sys.stderr)
            return 1
        tmp.replace(path)
        print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
