"""Start With Windows (Phase 13.2): a per-user Windows Task Scheduler task that launches the YouTubeFactory Control Center at log on.

The task runs `<repo>\\.venv\\Scripts\\pythonw.exe <repo>\\ui\\backend\\launcher.py [--minimized]` in the repo directory (pythonw has no
console window). The launcher exits cleanly when YouTubeFactory is already running; the production runtime lock (runtime_lock.py)
guarantees a single scheduler even if two launches race. The task definition contains no API keys, OAuth tokens or other secrets:
the backend loads them itself from its usual configuration.

The saved preference ("Start With Windows: ON") is never reported as an installed task: status() queries Task Scheduler and verifies
that the task exists, is enabled, belongs to the current user and launches this repo's launcher with this repo's .venv.

All Task Scheduler / OS calls go through an adapter object so tests never touch the real Task Scheduler.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

TASK_NAME = "YouTubeFactory Control Center"
LEGACY_TASK_NAME = "YouTubeFactoryControlCenter"  # Phase 13 name (preference-only era); removed on disable if present
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
AVAILABILITY_NOTE = "Scheduled automation runs only while this PC and YouTubeFactory are available."
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SchtasksAdapter:
    """The only place that executes Windows commands. Tests substitute a fake with the same run() signature."""

    def run(self, args: list[str]) -> tuple[int, str, str]:
        proc = subprocess.run(args, capture_output=True, timeout=30, shell=False)
        return proc.returncode, _decode(proc.stdout), _decode(proc.stderr)


def _decode(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8", "mbcs" if os.name == "nt" else "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def supported() -> bool:
    return sys.platform == "win32"


def current_user() -> str:
    return f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")


def expected_action(root: Path, *, minimized: bool) -> dict[str, str]:
    root = Path(root).resolve()
    launcher = root / "ui" / "backend" / "launcher.py"
    return {"command": str(root / ".venv" / "Scripts" / "pythonw.exe"),
            "arguments": f'"{launcher}"' + (" --minimized" if minimized else ""),
            "working_directory": str(root), "launcher": str(launcher)}


def build_task_xml(root: Path, *, user: str, minimized: bool, wake: bool = False, wake_time: str = "07:30") -> str:
    """Task definition. Contains paths and switches only: never an API key, token or other secret."""
    if wake and not HHMM.match(wake_time or ""):
        raise ValueError("wake_time must be HH:MM (24-hour).")
    act = expected_action(root, minimized=minimized)
    wake_trigger = (f"""
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{wake_time}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>""" if wake else "")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts the YouTubeFactory Control Center (local backend and automation scheduler) after log on. Contains no credentials.</Description>
    <URI>\\{escape(TASK_NAME)}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
      <Delay>PT30S</Delay>
    </LogonTrigger>{wake_trigger}
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>{"true" if wake else "false"}</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(act["command"])}</Command>
      <Arguments>{escape(act["arguments"])}</Arguments>
      <WorkingDirectory>{escape(act["working_directory"])}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def install(adapter: Any, root: Path, *, minimized: bool, wake: bool = False, wake_time: str = "07:30") -> tuple[bool, str]:
    """Register (or replace) the task for the current user. Explicit user action only."""
    if not supported():
        return False, "Start With Windows is only available on Windows."
    xml = build_task_xml(root, user=current_user(), minimized=minimized, wake=wake, wake_time=wake_time)
    fd, tmp = tempfile.mkstemp(prefix="ytf-task-", suffix=".xml")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml.encode("utf-16"))  # schtasks /XML expects UTF-16 (with BOM)
        code, out, err = adapter.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", tmp, "/F"])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return code == 0, (out or err).strip()[:300]


def remove(adapter: Any) -> tuple[bool, str]:
    if not supported():
        return True, "not applicable"
    messages, ok = [], True
    for name in (TASK_NAME, LEGACY_TASK_NAME):
        code, _o, _e = adapter.run(["schtasks", "/Query", "/TN", name])
        if code != 0:
            continue  # not installed
        code, out, err = adapter.run(["schtasks", "/Delete", "/TN", name, "/F"])
        ok = ok and code == 0
        messages.append((out or err).strip()[:200])
    return ok, "; ".join(messages) or "no task was installed"


def _current_sid(adapter: Any) -> str | None:
    code, out, _e = adapter.run(["whoami", "/user", "/fo", "csv", "/nh"])
    if code != 0 or not out.strip():
        return None
    parts = [p.strip().strip('"') for p in out.strip().splitlines()[0].split(",")]
    return parts[1] if len(parts) > 1 and parts[1].startswith("S-") else None


def query(adapter: Any, root: Path) -> dict[str, Any]:
    """Live Task Scheduler state, verified against what this repo expects. Never inferred from the saved preference."""
    if not supported():
        return {"taskStatus": "Unsupported", "taskInstalled": False, "problems": ["Windows Task Scheduler is not available on this system."]}
    code, out, err = adapter.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"])
    if code != 0:
        text = (err or out).lower()
        if "cannot find" in text or "does not exist" in text or "not exist" in text:
            return {"taskStatus": "Not Installed", "taskInstalled": False, "problems": []}
        return {"taskStatus": "Error", "taskInstalled": False, "problems": [f"Task Scheduler query failed: {(err or out).strip()[:200]}"]}
    try:
        body = re.sub(r"^\s*<\?xml[^>]*\?>", "", out.lstrip("﻿"))
        doc = ET.fromstring(body)
    except ET.ParseError as exc:
        return {"taskStatus": "Error", "taskInstalled": True, "problems": [f"Unreadable task definition: {exc}"]}
    problems: list[str] = []
    exe = doc.find("t:Actions/t:Exec", NS)
    command = (exe.findtext("t:Command", "", NS) if exe is not None else "").strip().strip('"')
    arguments = (exe.findtext("t:Arguments", "", NS) if exe is not None else "").strip()
    workdir = (exe.findtext("t:WorkingDirectory", "", NS) if exe is not None else "").strip().strip('"')
    minimized = "--minimized" in arguments
    exp = expected_action(root, minimized=minimized)
    norm = lambda p: os.path.normcase(os.path.normpath(p)) if p else ""  # noqa: E731
    if norm(command) != norm(exp["command"]):
        problems.append("The task does not launch this repo's .venv Python (pythonw.exe).")
    if norm(exp["launcher"]) not in norm(arguments.replace('"', "")):
        problems.append("The task does not launch this repo's ui/backend/launcher.py.")
    if norm(workdir) != norm(exp["working_directory"]):
        problems.append("The task's working directory is not this repo.")
    enabled_text = (doc.findtext("t:Settings/t:Enabled", "true", NS) or "true").strip().lower()
    task_enabled = enabled_text != "false"
    if not task_enabled:
        problems.append("The task is disabled in Task Scheduler.")
    user_ids = [u.strip() for u in [doc.findtext("t:Principals/t:Principal/t:UserId", "", NS),
                                    doc.findtext("t:Triggers/t:LogonTrigger/t:UserId", "", NS)] if u and u.strip()]
    me, sid = current_user().lower(), None
    def mine(u: str) -> bool:
        nonlocal sid
        if u.lower() == me or (u.lower().split("\\")[-1] == me.split("\\")[-1] and "\\" not in u):
            return True
        if u.upper().startswith("S-1-"):
            sid = sid or _current_sid(adapter)
            return bool(sid) and u.upper() == sid.upper()
        return False
    if not user_ids or not all(mine(u) for u in user_ids):
        problems.append("The task is not configured for the current Windows user.")
    if doc.find("t:Triggers/t:LogonTrigger", NS) is None:
        problems.append("The task has no 'At log on' trigger.")
    wake = (doc.findtext("t:Settings/t:WakeToRun", "false", NS) or "false").strip().lower() == "true"
    cal = doc.findtext("t:Triggers/t:CalendarTrigger/t:StartBoundary", "", NS)
    return {"taskStatus": "Installed" if not problems else "Error", "taskInstalled": True, "taskEnabled": task_enabled,
            "taskMatchesExpected": not problems, "taskRunMinimized": minimized, "taskWakeToRun": wake,
            "taskWakeTime": cal[11:16] if wake and len(cal) >= 16 else None, "problems": problems}
