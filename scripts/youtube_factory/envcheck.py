"""Phase 8.2.2: catch the "wrong Python" mistake early (e.g. system Python instead of the project's .venv).

Only reports a problem when packages the factory needs are actually missing, so any environment that has them
(venv, conda, system site-packages, CI) keeps working. Set YTF_SKIP_ENV_CHECK=1 to bypass.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

REQUIRED = {"PIL": "Pillow", "numpy": "numpy"}


def venv_python(root: Path) -> Path | None:
    for rel in (Path(".venv") / "Scripts" / "python.exe", Path(".venv") / "bin" / "python"):
        if (root / rel).exists():
            return rel
    return None


def environment_problem(root: Path, find_spec=importlib.util.find_spec, executable: str | None = None) -> str | None:
    if os.environ.get("YTF_SKIP_ENV_CHECK") == "1":
        return None
    missing = [pkg for mod, pkg in REQUIRED.items() if find_spec(mod) is None]
    if not missing:
        return None
    exe = Path(executable or sys.executable)
    venv = venv_python(root)
    using_venv = venv is not None and (root / venv).resolve() == exe.resolve()
    lines = [f"Missing Python packages: {', '.join(missing)} (interpreter: {exe})."]
    if venv is not None and not using_venv:
        lines += ["You appear to be running YouTubeFactory outside its project virtual environment. Use:",
                  f"  {venv} factory.py ...".replace("/", "\\") if venv.parts[1] == "Scripts" else f"  {venv} factory.py ..."]
    else:
        lines += ["Install the requirements into this environment:", "  python -m pip install -r requirements.txt"]
    lines.append("(Set YTF_SKIP_ENV_CHECK=1 to skip this check.)")
    return "\n".join(lines)
