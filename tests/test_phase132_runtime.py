"""Phase 13.2: production singleton runtime lock + Start With Windows (Task Scheduler). No network, no paid calls.

Task Scheduler is ALWAYS faked here (FakeSchtasks): no test can create, change or delete a real Windows task. Runtime locks use
isolated identities/directories; the production lock directory and the production automation DB are never opened by these tests."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fastapi.testclient import TestClient  # noqa: E402

from ui.backend import windows_startup as ws  # noqa: E402
from ui.backend.automation import AutomationStore, configure_windows_startup, windows_startup_status  # noqa: E402
from ui.backend.runtime_lock import RuntimeLock, RuntimeLockHeld  # noqa: E402

ORIGIN = {"Origin": "http://127.0.0.1:8765"}
PY = getattr(sys, "_base_executable", None) or sys.executable  # the real interpreter (a venv python.exe is a launcher that spawns a child)


class FakeSchtasks:
    """In-memory Task Scheduler: records every command, never runs schtasks.exe."""

    def __init__(self, user: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.tasks: dict[str, str] = {}
        self.created_xml: list[bytes] = []
        self.user = user

    def run(self, args: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(args))
        if args[0] == "whoami":
            return 0, '"laptop\\\\niels","S-1-5-21-1-2-3-1001"\n', ""
        assert args[0] == "schtasks", args
        op = args[1]
        name = args[args.index("/TN") + 1] if "/TN" in args else None
        if op == "/Create":
            raw = Path(args[args.index("/XML") + 1]).read_bytes()  # read before install() deletes the temp file
            self.created_xml.append(raw)
            self.tasks[name] = raw.decode("utf-16")
            return 0, f'SUCCESS: The scheduled task "{name}" has successfully been created.', ""
        if op == "/Delete":
            if name in self.tasks:
                del self.tasks[name]
                return 0, f'SUCCESS: The scheduled task "{name}" was successfully deleted.', ""
            return 1, "", "ERROR: The system cannot find the file specified."
        if op == "/Query":
            if name not in self.tasks:
                return 1, "", "ERROR: The system cannot find the file specified."
            return 0, (self.tasks[name] if "/XML" in args else f"{name}  Ready"), ""
        return 1, "", f"unsupported {op}"


def _hold_lock_in_subprocess(identity: str, lock_dir: Path) -> subprocess.Popen:
    code = ("import sys,time; sys.path.insert(0, sys.argv[3]); from ui.backend.runtime_lock import RuntimeLock; "
            "import os; l = RuntimeLock(sys.argv[1], sys.argv[2]); l.acquire(); print('HELD', os.getpid(), flush=True); time.sleep(120)")
    proc = subprocess.Popen([PY, "-c", code, identity, str(lock_dir), str(ROOT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    assert line.startswith("HELD "), (line, proc.stderr.read() if proc.poll() is not None else "")
    proc.lock_pid = int(line.split()[1])  # the pid that really owns the lock
    return proc


def _kill(proc: subprocess.Popen) -> None:
    proc.kill()  # abnormal termination: no release, sidecar left behind
    proc.wait(timeout=10)


class RuntimeLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "runtime"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_first_acquires_second_rejected_release_reopens(self) -> None:
        a, b = RuntimeLock("t1", self.dir), RuntimeLock("t1", self.dir)
        self.assertEqual(a.acquire(), {"held": True, "owner_status": "self", "stale_recovered": False})
        with self.assertRaises(RuntimeLockHeld):
            b.acquire()
        self.assertEqual(b.probe(), "other")
        a.release()
        self.assertFalse((self.dir / "t1.owner.json").exists())  # clean release leaves nothing to "recover"
        self.assertEqual(b.probe(), "none")
        self.assertFalse(b.acquire()["stale_recovered"])
        b.release()

    def test_second_process_rejected_then_stale_recovery_after_crash(self) -> None:
        holder = _hold_lock_in_subprocess("t2", self.dir)
        mine = RuntimeLock("t2", self.dir)
        self.addCleanup(mine.release)
        try:
            self.assertEqual(mine.probe(), "other")
            with self.assertRaises(RuntimeLockHeld) as cm:
                mine.acquire()
            self.assertIn("already running", str(cm.exception))
        finally:
            _kill(holder)
        st = mine.acquire()  # the OS released the dead owner's lock
        self.assertTrue(st["held"])
        self.assertTrue(st["stale_recovered"])
        owner = json.loads((self.dir / "t2.owner.json").read_text(encoding="utf-8"))
        self.assertEqual(owner["pid"], os.getpid())
        self.assertEqual(owner["recovered_from"]["pid"], holder.lock_pid)
        mine.release()

    def test_identities_are_isolated(self) -> None:
        a, b = RuntimeLock("production", self.dir), RuntimeLock("test-x", self.dir)
        a.acquire()
        self.assertTrue(b.acquire()["held"])  # a different identity never conflicts
        a.release()
        b.release()

    def test_status_exposes_no_host_details(self) -> None:
        lk = RuntimeLock("t3", self.dir)
        st = lk.acquire()
        self.assertEqual(set(st), {"held", "owner_status", "stale_recovered"})
        lk.release()


class RuntimeLifecycleTests(unittest.TestCase):
    """The FastAPI lifespan acquires the runtime lock BEFORE opening the automation DB; refuses a second instance; releases on shutdown."""

    def setUp(self) -> None:
        import ui.backend.app as backend

        from test_phase131_hardening import OpenedDatabases

        self.backend = backend
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.db = self.t / "automation.db"
        self.audit = OpenedDatabases().__enter__()

    def tearDown(self) -> None:
        self.backend.stop_automation_runtime()
        self.backend.app.state.automation = None
        self.audit.__exit__(None, None, None)
        self.assertFalse(self.audit.touched_production(), "a test opened the production automation.db")
        self.assertEqual(sum(1 for th in threading.enumerate() if th.name == "ytf-automation-scheduler" and th.is_alive()), 0)
        self.tmp.cleanup()

    def _cfg(self, identity: str = "it-lock") -> dict:
        return {"db_path": self.db, "classification": "Test", "interval_seconds": 3600.0,
                "runtime_lock": {"identity": identity, "lock_dir": self.t / "runtime"}}

    def test_lifespan_holds_lock_and_releases_on_clean_shutdown(self) -> None:
        self.backend.app.state.automation = self._cfg()
        with TestClient(self.backend.app) as client:
            h = client.get("/api/health").json()["automation"]
            self.assertTrue(h["scheduler_running"])
            self.assertEqual(h["scheduler_thread_count"], 1)
            self.assertEqual(h["production_runtime_lock"]["scope"], "Test")  # a test runtime is never the production lock
            self.assertTrue(h["production_runtime_lock"]["isolated_lock"]["held"])
            self.assertEqual(RuntimeLock("it-lock", self.t / "runtime").probe(), "other")
        self.assertEqual(RuntimeLock("it-lock", self.t / "runtime").probe(), "none")  # released on shutdown

    def test_second_instance_refused_before_db_is_opened(self) -> None:
        holder = _hold_lock_in_subprocess("it-lock", self.t / "runtime")
        try:
            self.backend.app.state.automation = self._cfg()
            with self.assertRaises(RuntimeLockHeld):
                with TestClient(self.backend.app):
                    pass
            self.assertFalse(self.db.exists())  # refused before the automation DB was even created
            self.assertIsNone(self.backend.automation_engine)
        finally:
            _kill(holder)

    def test_production_code_path_with_production_lock(self) -> None:
        """Exercise the real Production branch inside a temp directory (patched paths): production lock taken, second refused."""
        fake_data = self.t / "data"
        with patch.object(self.backend, "BACKEND_DATA", fake_data), patch.object(self.backend, "AUTOMATION_DB_PATH", fake_data / "automation.db"):
            eng = self.backend.start_automation_runtime(start_scheduler=True, interval_seconds=3600.0)
            h = self.backend.automation_health()
            self.assertEqual(h["automation_db_path_classification"], "Production")
            self.assertEqual(h["production_runtime_lock"], {"held": True, "owner_status": "self", "stale_recovered": False, "scope": "Production"})
            self.assertIs(self.backend.start_automation_runtime(), eng)  # idempotent: still exactly one scheduler
            self.assertEqual(h["scheduler_thread_count"], 1)
            other = RuntimeLock("production", fake_data / "runtime")
            with self.assertRaises(RuntimeLockHeld):
                other.acquire()
            self.assertTrue(self.backend.stop_automation_runtime())
            self.assertEqual(other.probe(), "none")

    def test_production_refused_when_another_backend_owns_lock_and_test_runtime_unaffected(self) -> None:
        fake_data = self.t / "data"
        holder = _hold_lock_in_subprocess("production", fake_data / "runtime")
        try:
            with patch.object(self.backend, "BACKEND_DATA", fake_data), patch.object(self.backend, "AUTOMATION_DB_PATH", fake_data / "automation.db"):
                with self.assertRaises(RuntimeLockHeld):
                    self.backend.start_automation_runtime(interval_seconds=3600.0)
                self.assertFalse((fake_data / "automation.db").exists())
                self.assertIsNone(self.backend.automation_engine)
                # a temporary/test runtime takes no production lock: it starts fine while production is owned elsewhere
                eng = self.backend.start_automation_runtime(db_path=self.db, classification="Test", interval_seconds=3600.0)
                self.assertIsNotNone(eng)
                self.assertEqual(self.backend.automation_health()["production_runtime_lock"]["owner_status"], "none")
        finally:
            _kill(holder)

    def test_stale_production_lock_recovered_after_crash(self) -> None:
        fake_data = self.t / "data"
        _kill(_hold_lock_in_subprocess("production", fake_data / "runtime"))  # previous backend crashed
        with patch.object(self.backend, "BACKEND_DATA", fake_data), patch.object(self.backend, "AUTOMATION_DB_PATH", fake_data / "automation.db"):
            self.backend.start_automation_runtime(interval_seconds=3600.0)
            lock = self.backend.automation_health()["production_runtime_lock"]
            self.assertTrue(lock["held"])
            self.assertTrue(lock["stale_recovered"])
            self.assertTrue(self.backend.stop_automation_runtime())


class WindowsStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = AutomationStore(Path(self.tmp.name) / "a.db")
        self.fake = FakeSchtasks()
        self.supported = patch.object(ws, "supported", return_value=True)
        self.supported.start()
        self.env = patch.dict(os.environ, {"USERDOMAIN": "LAPTOP", "USERNAME": "niels"})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.supported.stop()
        self.tmp.cleanup()

    def test_task_definition(self) -> None:
        xml = ws.build_task_xml(ROOT, user="LAPTOP\\niels", minimized=False)
        self.assertIn("<LogonTrigger>", xml)
        self.assertIn("<UserId>LAPTOP\\niels</UserId>", xml)
        self.assertIn(f"<Command>{ROOT.resolve() / '.venv' / 'Scripts' / 'pythonw.exe'}</Command>", xml)
        self.assertIn(f"<WorkingDirectory>{ROOT.resolve()}</WorkingDirectory>", xml)
        self.assertIn(str(ROOT.resolve() / "ui" / "backend" / "launcher.py"), xml)
        self.assertNotIn("--minimized", xml)
        self.assertIn("<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>", xml)  # Task Scheduler never starts a duplicate
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)  # the backend is not killed after 72 h
        self.assertIn("<WakeToRun>false</WakeToRun>", xml)
        self.assertNotIn("CalendarTrigger", xml)
        self.assertIn("<LogonType>InteractiveToken</LogonType>", xml)
        self.assertIn("<RunLevel>LeastPrivilege</RunLevel>", xml)

    def test_run_minimized_and_optional_wake(self) -> None:
        xml = ws.build_task_xml(ROOT, user="LAPTOP\\niels", minimized=True, wake=True, wake_time="06:45")
        self.assertIn("--minimized</Arguments>", xml)
        self.assertIn("<WakeToRun>true</WakeToRun>", xml)
        self.assertIn("<StartBoundary>2026-01-01T06:45:00</StartBoundary>", xml)
        with self.assertRaises(ValueError):
            ws.build_task_xml(ROOT, user="u", minimized=True, wake=True, wake_time="25:00")

    def test_no_secret_values_in_task_definition(self) -> None:
        secrets = [v for k, v in os.environ.items() if re.search(r"(KEY|TOKEN|SECRET|PASSWORD)", k, re.I) and v and len(v) >= 8]
        env_file = ROOT / ".env"
        if env_file.exists():  # values are compared in memory only, never printed
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    v = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if len(v) >= 8:
                        secrets.append(v)
        for minimized in (False, True):
            xml = ws.build_task_xml(ROOT, user="LAPTOP\\niels", minimized=minimized, wake=True)
            self.assertFalse([s for s in secrets if s in xml], "a secret value appears in the task definition")
            self.assertIsNone(re.search(r"(api[_-]?key|oauth|access[_-]?token|refresh[_-]?token|bearer|client[_-]?secret|password|sk-[A-Za-z0-9])", xml, re.I))

    def test_install_creates_utf16_xml_and_verifies(self) -> None:
        ok, _msg = ws.install(self.fake, ROOT, minimized=True)
        self.assertTrue(ok)
        create = next(c for c in self.fake.calls if c[1] == "/Create")
        self.assertEqual(create[:4], ["schtasks", "/Create", "/TN", ws.TASK_NAME])
        self.assertTrue(self.fake.created_xml[0].startswith(b"\xff\xfe"))  # UTF-16 LE with BOM
        self.assertFalse(Path(create[create.index("/XML") + 1]).exists())  # temp XML removed
        st = ws.query(self.fake, ROOT)
        self.assertEqual(st["taskStatus"], "Installed")
        self.assertTrue(st["taskMatchesExpected"] and st["taskEnabled"] and st["taskRunMinimized"])
        self.assertFalse(st["taskWakeToRun"])

    def test_query_detects_mismatches(self) -> None:
        good = ws.build_task_xml(ROOT, user="LAPTOP\\niels", minimized=False)
        cases = {
            "other repo": good.replace(str(ROOT.resolve()), "C:\\Elsewhere\\Repo"),
            "disabled": good.replace("<Enabled>true</Enabled>\n    <Hidden>", "<Enabled>false</Enabled>\n    <Hidden>"),
            "other user": good.replace("LAPTOP\\niels", "LAPTOP\\someone"),
        }
        for label, xml in cases.items():
            self.fake.tasks[ws.TASK_NAME] = xml
            st = ws.query(self.fake, ROOT)
            self.assertEqual(st["taskStatus"], "Error", label)
            self.assertTrue(st["problems"], label)
        self.fake.tasks[ws.TASK_NAME] = good.replace("<UserId>LAPTOP\\niels</UserId>", "<UserId>S-1-5-21-1-2-3-1001</UserId>")
        self.assertEqual(ws.query(self.fake, ROOT)["taskStatus"], "Installed")  # SID of the current user is accepted
        self.fake.tasks.clear()
        self.assertEqual(ws.query(self.fake, ROOT)["taskStatus"], "Not Installed")

    def test_removal(self) -> None:
        ws.install(self.fake, ROOT, minimized=False)
        self.fake.tasks[ws.LEGACY_TASK_NAME] = "<Task/>"
        ok, _ = ws.remove(self.fake)
        self.assertTrue(ok)
        self.assertEqual(self.fake.tasks, {})
        n = len(self.fake.calls)
        ok, msg = ws.remove(self.fake)  # nothing installed: no delete issued
        self.assertTrue(ok)
        self.assertFalse([c for c in self.fake.calls[n:] if c[1] == "/Delete"])

    def test_preference_is_not_an_installed_task(self) -> None:
        st = configure_windows_startup(ROOT, self.store, start_with_windows=True, run_minimized=True, apply_os_task=False, adapter=self.fake)
        self.assertTrue(st["startWithWindows"])
        self.assertEqual(st["taskStatus"], "Not Installed")
        self.assertFalse(st["preferenceMatchesTask"])
        self.assertFalse([c for c in self.fake.calls if c[1] in ("/Create", "/Delete")])  # preference only: OS untouched
        st = configure_windows_startup(ROOT, self.store, start_with_windows=True, run_minimized=True, apply_os_task=True, adapter=self.fake)
        self.assertEqual(st["taskStatus"], "Installed")
        self.assertTrue(st["preferenceMatchesTask"])
        st = configure_windows_startup(ROOT, self.store, start_with_windows=False, apply_os_task=True, adapter=self.fake)
        self.assertEqual(st["taskStatus"], "Not Installed")
        self.assertFalse(st["startWithWindows"])
        self.assertTrue(st["preferenceMatchesTask"])

    def test_api_enable_disable_with_fake_task_scheduler(self) -> None:
        import ui.backend.app as backend

        engine = type("E", (), {"scheduler_running": False, "scheduler_alive": lambda self: False})()
        with patch.object(backend, "automation_store", self.store), patch.object(backend, "automation_engine", engine), \
                patch.object(backend, "WINDOWS_TASKS", self.fake):
            c = TestClient(backend.app)
            r = c.get("/api/automation/windows-startup").json()
            self.assertEqual((r["startWithWindows"], r["taskStatus"]), (False, "Not Installed"))
            self.assertIn("only while this PC and YouTubeFactory are available", r["availabilityNote"])
            self.assertIn("production_runtime_lock", r["runtime"])
            r = c.post("/api/automation/windows-startup", json={"startWithWindows": True, "runMinimized": True, "applyOsTask": True},
                       headers=ORIGIN).json()
            self.assertEqual((r["startWithWindows"], r["taskStatus"], r["taskRunMinimized"], r["taskWakeToRun"]), (True, "Installed", True, False))
            r = c.post("/api/automation/windows-startup", json={"startWithWindows": False, "applyOsTask": True}, headers=ORIGIN).json()
            self.assertEqual((r["startWithWindows"], r["taskStatus"]), (False, "Not Installed"))
            bad = c.post("/api/automation/windows-startup", json={"startWithWindows": True, "applyOsTask": True, "wakeForAutomation": True,
                                                                   "wakeTime": "7am"}, headers=ORIGIN)
            self.assertEqual(bad.status_code, 422)
        self.assertTrue(all(call[0] in ("schtasks", "whoami") for call in self.fake.calls))


class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        from ui.backend import launcher

        self.launcher = launcher
        self.patches = [patch.object(launcher, "_redirect_output", lambda: None), patch.object(launcher.os, "chdir", lambda p: None)]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()

    def test_already_running_exits_cleanly_without_second_backend(self) -> None:
        with patch.object(self.launcher, "_healthy", return_value=True), patch("uvicorn.run") as run, \
                patch.object(self.launcher.webbrowser, "open") as browser:
            self.assertEqual(self.launcher.main(["--minimized"]), 0)
            browser.assert_not_called()  # minimized: no window
            self.assertEqual(self.launcher.main([]), 0)
            browser.assert_called_once()  # normal: just show the running instance
        run.assert_not_called()

    def test_lock_owned_elsewhere_exits_cleanly(self) -> None:
        with patch.object(self.launcher, "_healthy", return_value=False), patch("uvicorn.run") as run, \
                patch("ui.backend.runtime_lock.RuntimeLock.probe", return_value="other"):
            self.assertEqual(self.launcher.main(["--minimized"]), 0)
        run.assert_not_called()

    def test_starts_production_backend_once_with_lifespan_on(self) -> None:
        with patch.object(self.launcher, "_healthy", return_value=False), patch("uvicorn.run") as run, \
                patch("ui.backend.runtime_lock.RuntimeLock.probe", return_value="none"), patch.object(self.launcher.webbrowser, "open"):
            self.assertEqual(self.launcher.main(["--minimized"]), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], "ui.backend.app:app")
        self.assertEqual(run.call_args.kwargs["lifespan"], "on")  # a refused runtime lock stops startup (never "lifespan unsupported")
        self.assertEqual((run.call_args.kwargs["host"], run.call_args.kwargs["port"]), ("127.0.0.1", 8765))


if __name__ == "__main__":
    unittest.main()
