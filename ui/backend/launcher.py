"""Supported production launcher for the YouTubeFactory Control Center (used by the Start With Windows task).

    .venv\\Scripts\\pythonw.exe ui\\backend\\launcher.py [--minimized]

- Runs the production backend (uvicorn, 127.0.0.1:8765) in this process; pythonw.exe means no console window at all.
- --minimized: start silently in the background (no browser window). Without it, the Control Center opens in the browser once ready.
- Exits cleanly (code 0) when YouTubeFactory is already running: a healthy backend answers on the port, or another process owns the
  production runtime lock. The FastAPI lifespan acquires the same lock before opening the automation database, so two launches can
  never run two production schedulers even if they race.
- Contains no secrets; the backend loads its configuration (.env etc.) exactly as when started by start_ui.ps1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DATA = ROOT / "ui" / "backend" / "data"


def _log(msg: str) -> None:
    print(f"[launcher {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def _healthy(url: str, timeout: float = 2.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost only, never via a proxy
    try:
        with opener.open(f"{url}/api/health", timeout=timeout) as r:
            data = json.loads(r.read())
            return data.get("app") == "YouTubeFactory" and bool(data.get("ok"))
    except Exception:
        return False


def _redirect_output() -> None:
    """pythonw has no console: send output to the same logs start_ui.ps1 uses."""
    BACKEND_DATA.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or not getattr(sys.stdout, "isatty", lambda: False)():
        sys.stdout = open(BACKEND_DATA / "server.log", "a", encoding="utf-8", buffering=1)
    if sys.stderr is None or not getattr(sys.stderr, "isatty", lambda: False)():
        sys.stderr = open(BACKEND_DATA / "server-error.log", "a", encoding="utf-8", buffering=1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="YouTubeFactory Control Center launcher")
    ap.add_argument("--minimized", action="store_true", help="start in the background without opening the browser")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)

    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    _redirect_output()
    url = f"http://{args.host}:{args.port}"

    if _healthy(url):
        _log("YouTubeFactory is already running; not starting a second instance.")
        if not args.minimized:
            webbrowser.open(url)
        return 0

    from ui.backend.runtime_lock import production_lock

    if production_lock(BACKEND_DATA).probe() == "other":
        _log("Another YouTubeFactory production backend owns the runtime lock; exiting cleanly (no second scheduler).")
        return 0

    if not args.minimized:
        def open_when_ready() -> None:
            for _ in range(120):
                if _healthy(url, timeout=1.0):
                    webbrowser.open(url)
                    return
                time.sleep(0.5)

        threading.Thread(target=open_when_ready, name="ytf-open-browser", daemon=True).start()

    import uvicorn

    _log(f"Starting YouTubeFactory Control Center on {url} ({'minimized' if args.minimized else 'normal'}).")
    uvicorn.run("ui.backend.app:app", host=args.host, port=args.port, lifespan="on", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
