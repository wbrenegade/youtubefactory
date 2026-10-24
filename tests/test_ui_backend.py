from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import ui.backend.app as backend


class UIRealStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(backend.app)

    def test_dashboard_reads_current_factory_state(self):
        response = self.client.get("/api/dashboard")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertGreaterEqual(data["counts"]["completed"], 2)
        self.assertGreaterEqual(data["spend"], 0)
        self.assertGreaterEqual(data["lifetimeCap"], data["spend"])

    def test_project_listing_and_accepted_brake_state(self):
        response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 200)
        rows = {x["slug"]: x for x in response.json()}
        expected = {"battery_keeps_dying_longform", "code_p0420", "why_does_wi_fi_get_slower_at_night", "why_does_my_car_shake_when_braking"}
        self.assertTrue(expected.issubset(rows))
        brake = rows["why_does_my_car_shake_when_braking"]
        self.assertEqual(brake["status"], "completed")
        self.assertTrue(brake["accepted"])
        self.assertFalse(brake["published"])

    def test_project_detail_contains_readable_review_data(self):
        response = self.client.get("/api/projects/why_does_my_car_shake_when_braking")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertGreater(data["script"]["wordCount"], 0)
        self.assertTrue(data["render"]["qcPassed"])
        self.assertTrue(any(x["label"] == "Ready" and x["state"] == "completed" for x in data["progress"]))

    def test_queue_uses_existing_records(self):
        response = self.client.get("/api/queue")
        self.assertEqual(response.status_code, 200)
        rows = {x["id"]: x for x in response.json()}
        self.assertIn("I1", rows)
        self.assertIn("I2", rows)
        self.assertEqual(rows["I2"]["projectSlug"], "why_does_my_car_shake_when_braking")
        self.assertNotIn("fixture_battery_drain_demo", {x.get("projectSlug") for x in rows.values()})

    def test_visual_and_video_reviews_read_real_accepted_project(self):
        visuals = self.client.get("/api/projects/why_does_my_car_shake_when_braking/visuals").json()
        self.assertTrue(visuals["packageApproved"])
        self.assertGreater(len(visuals["scenes"]), 0)
        self.assertEqual(visuals["counts"]["pending"], 0)
        render = self.client.get("/api/projects/why_does_my_car_shake_when_braking/render").json()
        self.assertTrue(render["qcPassed"])
        self.assertTrue(render["accepted"])
        self.assertFalse(render["published"])

    def test_settings_only_return_secret_presence_and_mask(self):
        payload = self.client.get("/api/settings").json()
        rendered = json.dumps(payload)
        env_path = backend.ROOT / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if "=" not in line or line.lstrip().startswith("#"):
                    continue
                key, value = line.split("=", 1)
                if key.strip() in {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "YOUTUBE_API_KEY", "PIXABAY_API_KEY", "PEXELS_API_KEY"}:
                    secret = value.strip().strip('"').strip("'")
                    if secret:
                        self.assertNotIn(secret, rendered)
        self.assertIn(payload["ai"]["openAiKey"]["display"], ("••••••••••", "Not configured"))
        self.assertNotIn("apiKeyValue", rendered)

    def test_invalid_project_slug_is_rejected(self):
        self.assertEqual(self.client.get("/api/projects/not-a-valid-slug!").status_code, 400)

    def test_production_frontend_is_served(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("YouTubeFactory", response.text)
        self.assertIn("/assets/", response.text)


class UIAdapterTests(unittest.TestCase):
    def make_project(self, root: Path, slug: str = "test_project") -> Path:
        path = root / "projects" / slug
        path.mkdir(parents=True)
        (path / "topic.json").write_text(json.dumps({"question": "Test project idea", "domain": "automotive"}), encoding="utf-8")
        return path

    def test_safe_command_dispatch_is_enumerated_and_shell_free(self):
        argv = backend.factory_argv("approve_script", "why_does_my_car_shake_when_braking", "Tyler")
        self.assertEqual(argv[2:6], ["approve", "why_does_my_car_shake_when_braking", "--reviewer", "Tyler"])
        with self.assertRaises(HTTPException):
            backend.factory_argv("publish", "why_does_my_car_shake_when_braking")
        with self.assertRaises(HTTPException):
            backend.factory_argv("approve_script", "safe;publish")

    def test_script_approval_calls_existing_factory_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_project(root, "test_project")
            with patch.object(backend, "ROOT", root), patch.object(backend, "_run_cli", return_value={"ok": True, "output": "approved"}) as runner:
                response = TestClient(backend.app).post("/api/projects/test_project/approve-script", json={"reviewer": "Tyler"})
                self.assertEqual(response.status_code, 200)
                argv = runner.call_args.args[0]
                self.assertIn("approve", argv)
                self.assertIn("--i-have-reviewed", argv)
                self.assertNotIn("publish", argv)

    def test_visual_decision_records_exact_selected_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = self.make_project(root, "test_project")
            visuals = project / "visuals"
            visuals.mkdir()
            asset = {"provider": "pixabay", "provider_asset_id": "asset-1", "media_type": "image", "origin": "web", "sha256": "abc123",
                     "selected_path": str(visuals / "selected.jpg"), "title": "Brake disc", "rights": {"status": "approved"}, "flags": []}
            (visuals / "selected.jpg").write_bytes(b"test-image")
            (visuals / "selection_report.json").write_text(json.dumps({"scenes": [{"scene_id": "scene_001", "selected": asset, "visual_goal": "Brake disc"}]}), encoding="utf-8")
            with patch.object(backend, "ROOT", root):
                response = TestClient(backend.app).post("/api/projects/test_project/visuals/scene_001/approve", json={"reviewer": "Tyler"})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["visuals"]["scenes"][0]["status"], "approved")
            saved = json.loads((visuals / "visual_review.json").read_text(encoding="utf-8"))
            decision = saved["decisions"]["pixabay:asset-1"]
            self.assertEqual(decision["sha256"], "abc123")
            self.assertEqual(decision["decision"], "approved")

    def test_visual_package_approval_uses_existing_safety_function(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_project(root, "test_project")
            with patch.object(backend, "ROOT", root), patch("scripts.youtube_factory.visuals.ai_plan.approve_package", return_value={"reviewer": "Tyler", "assets": {}}) as approve:
                response = TestClient(backend.app).post("/api/projects/test_project/approve-visuals", json={"reviewer": "Tyler"})
                self.assertEqual(response.status_code, 200)
                approve.assert_called_once()
                self.assertTrue(response.json()["approved"])

    def test_render_acceptance_calls_factory_gate_and_does_not_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_project(root, "test_project")
            with patch.object(backend, "ROOT", root), patch("scripts.youtube_factory.core.autopilot.accept_render", return_value={"project": "test_project", "status": "completed"}) as accept:
                response = TestClient(backend.app).post("/api/projects/test_project/accept-render", json={"reviewer": "Tyler"})
                self.assertEqual(response.status_code, 200)
                accept.assert_called_once()
                self.assertFalse(response.json()["published"])

    def test_job_lock_prevents_duplicate_heavy_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = backend.JobManager(Path(tmp))
            release = threading.Event()
            started = threading.Event()
            first = manager.start("run_one_step", lambda log: (started.set(), release.wait(2), {"ok": True})[-1])
            self.assertTrue(started.wait(1))
            with self.assertRaises(HTTPException) as caught:
                manager.start("run_one_step", lambda _log: {})
            self.assertEqual(caught.exception.status_code, 409)
            release.set()
            deadline = time.time() + 2
            while time.time() < deadline and manager.get(first["id"])["status"] == "running":
                time.sleep(0.01)
            self.assertEqual(manager.get(first["id"])["status"], "completed")


if __name__ == "__main__":
    unittest.main()
