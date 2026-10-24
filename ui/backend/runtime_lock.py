"""Production singleton lock (Phase 13.2): only ONE YouTubeFactory backend may run the production automation scheduler.

Mechanism: an OS byte-range lock on an open file handle (Windows: msvcrt.locking / LockFile; POSIX: fcntl.flock). The operating system
owns the lock: it is held for as long as the owning process keeps the handle open and is released automatically when that process
exits for any reason (clean shutdown, crash, kill), so a dead owner can never block a new instance. A small sidecar JSON records the
owner (pid, start time) for diagnostics; it is removed on clean release, so finding it at acquisition time means the previous owner
terminated abnormally ("stale_recovered").

Identities are explicit: the production runtime uses identity "production" in ui/backend/data/runtime/; tests and temporary runtimes
pass their own identity and directory, so they never block (or are blocked by) production.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PRODUCTION_IDENTITY = "production"


class RuntimeLockHeld(RuntimeError):
    """Another live process owns this runtime lock."""


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True  # cannot tell: assume alive (fail safe)
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _try_os_lock(fd: int) -> bool:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _os_unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


class RuntimeLock:
    def __init__(self, identity: str, lock_dir: Path):
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in identity)[:64] or "runtime"
        self.identity = safe
        self.lock_dir = Path(lock_dir)
        self.lock_path = self.lock_dir / f"{safe}.lock"
        self.owner_path = self.lock_dir / f"{safe}.owner.json"
        self._fd: int | None = None
        self._mutex = threading.Lock()
        self.stale_recovered = False

    # ---------------------------------------------------------------- state
    @property
    def held(self) -> bool:
        return self._fd is not None

    def _owner(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.owner_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def status(self) -> dict[str, Any]:
        """For health output: no host names, paths or pids."""
        if self.held:
            return {"held": True, "owner_status": "self", "stale_recovered": self.stale_recovered}
        return {"held": False, "owner_status": self.probe(), "stale_recovered": False}

    def probe(self) -> str:
        """'none' (free), 'other' (a live process holds it). Never takes the lock for longer than the probe itself."""
        if self.held:
            return "self"
        if not self.lock_path.exists():
            return "none"
        fd = os.open(str(self.lock_path), os.O_RDWR | os.O_CREAT)
        try:
            if _try_os_lock(fd):
                _os_unlock(fd)
                return "none"
            return "other"
        finally:
            os.close(fd)

    # ---------------------------------------------------------------- acquire / release
    def acquire(self) -> dict[str, Any]:
        """Take the lock or raise RuntimeLockHeld. Idempotent for the owner."""
        with self._mutex:
            if self._fd is not None:
                return self.status()
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.lock_path), os.O_RDWR | os.O_CREAT)
            if not _try_os_lock(fd):
                os.close(fd)
                owner = self._owner() or {}
                live = "a live process" if _pid_alive(int(owner.get("pid") or 0)) else "another process"
                raise RuntimeLockHeld(f"The YouTubeFactory {self.identity} runtime is already running ({live} owns the runtime lock). "
                                      "Refusing to start a second scheduler.")
            previous = self._owner()
            self.stale_recovered = bool(previous and int(previous.get("pid") or 0) != os.getpid())
            self._fd = fd
            record = {"pid": os.getpid(), "identity": self.identity, "acquired_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "recovered_from": {"pid": previous.get("pid"), "acquired_at": previous.get("acquired_at")} if self.stale_recovered else None}
            tmp = self.owner_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            os.replace(tmp, self.owner_path)
            return self.status()

    def release(self) -> None:
        with self._mutex:
            fd, self._fd = self._fd, None
            if fd is None:
                return
            try:
                owner = self._owner()
                if owner and int(owner.get("pid") or 0) == os.getpid():
                    self.owner_path.unlink(missing_ok=True)  # clean release: no sidecar left = nothing to recover
            finally:
                _os_unlock(fd)
                os.close(fd)
            self.stale_recovered = False


def production_lock(backend_data: Path) -> RuntimeLock:
    return RuntimeLock(PRODUCTION_IDENTITY, Path(backend_data) / "runtime")
