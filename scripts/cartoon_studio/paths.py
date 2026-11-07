"""Writable cache for the cartoon renderer (generated music loops). FaceFree points it at a per-worker cache directory."""
import os
import tempfile
from pathlib import Path


DATA_DIR = Path(os.environ.get("CARTOON_STUDIO_HOME") or (Path(tempfile.gettempdir()) / "cartoon_studio")).expanduser().resolve()
