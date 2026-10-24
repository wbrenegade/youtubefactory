from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import ui.backend.app as backend


BRAKE = "why_does_my_car_shake_when_braking"
WIFI = "why_does_wi_fi_get_slower_at_night"
P0420 = "code_p0420"
CHANNEL_ID = "UCWlvSA0Pl8dR5vcouJv0l0g"


class PublishPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(backend.app)

    def test_accepted_brake_project_is_eligible_for_configured_automotive_channel(self):
        response = self.client.get(f"/api/projects/{BRAKE}/publish/preview")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["eligible"], data["blockers"])
        self.assertEqual(data["channel"]["id"], CHANNEL_ID)
        self.assertEqual(data["channel"]["title"], "Before You Replace It")
        self.assertTrue(data["qcPassed"])
        self.assertEqual(data["metadata"]["visibility"], "private")
        self.assertTrue(data["thumbnailAvailable"])
        self.assertGreater(data["sizeBytes"], 0)

    def test_technology_video_is_blocked_from_automotive_channel(self):
        data = self.client.get(f"/api/projects/{WIFI}/publish/preview").json()
        self.assertFalse(data["eligible"])
        self.assertTrue(data["blockers"])
        self.assertNotEqual(data["channel"]["id"], CHANNEL_ID)

    def test_unaccepted_script_review_project_cannot_publish(self):
        data = self.client.get(f"/api/projects/{P0420}/publish/preview").json()
        self.assertFalse(data["eligible"])
        self.assertTrue(any("not been accepted" in item for item in data["blockers"]))

    def test_failed_qc_blocks_publish_preview(self):
        summary = backend._project_summary(BRAKE).copy()
        summary["qcPassed"] = False
        with patch.object(backend, "_project_summary", return_value=summary):
            data = backend._publish_gate(BRAKE, include_attempt=False)
        self.assertFalse(data["eligible"])
        self.assertTrue(any("has not passed QC" in item for item in data["blockers"]))

    def test_existing_factory_preflight_blocker_blocks_publish_preview(self):
        with patch("scripts.youtube_factory.core.publishing.publish_blockers",
                   return_value=["synthetic factory preflight blocker"]):
            data = backend._publish_gate(BRAKE, include_attempt=False)
        self.assertFalse(data["eligible"])
        self.assertIn("synthetic factory preflight blocker", data["blockers"])

    def test_video_library_marks_only_eligible_accepted_project_ready_to_upload(self):
        rows = {x["slug"]: x for x in self.client.get("/api/videos").json()}
        self.assertEqual(rows[BRAKE]["videoStatus"], "Ready to Upload")
        self.assertTrue(rows[BRAKE]["publishEligible"])
        self.assertEqual(rows[WIFI]["videoStatus"], "Accepted")
        self.assertFalse(rows[WIFI]["publishEligible"])

    def test_publish_preview_does_not_return_oauth_secret_fields(self):
        data = self.client.get(f"/api/projects/{BRAKE}/publish/preview").json()
        serialized = json.dumps(data).lower()
        self.assertNotIn("client_secret", serialized)
        self.assertNotIn("refresh_token", serialized)
        self.assertNotIn("access_token", serialized)
        self.assertNotIn("token_path", serialized)


class PublishDraftValidationTests(unittest.TestCase):
    def _draft(self, **updates):
        body = {"title": "Brake Shake Diagnosis", "description": "A reviewed description.",
                "visibility": "private", "scheduledLocal": "", "timezone": "UTC"}
        body.update(updates)
        return body

    def test_supported_visibilities(self):
        for visibility in ("private", "unlisted", "public"):
            result = backend._normalise_publish_draft(self._draft(visibility=visibility))
            self.assertEqual(result["visibility"], visibility)
            self.assertIsNone(result["publishAt"])

    def test_rejects_invalid_visibility_and_blank_title(self):
        for body in (self._draft(visibility="friends"), self._draft(title="   ")):
            with self.assertRaises(backend.HTTPException):
                backend._normalise_publish_draft(body)

    def test_future_schedule_is_converted_to_youtube_utc_timestamp(self):
        future = (datetime.now() + timedelta(days=2)).replace(second=0, microsecond=0).isoformat(timespec="minutes")
        result = backend._normalise_publish_draft(self._draft(visibility="public", scheduledLocal=future, timezone="America/Los_Angeles"))
        self.assertTrue(result["publishAt"].endswith("Z"))
        self.assertEqual(result["schedule"]["timezone"], "America/Los_Angeles")

    def test_schedule_requires_public_and_future_time(self):
        past = "2000-01-01T12:00"
        with self.assertRaises(backend.HTTPException):
            backend._normalise_publish_draft(self._draft(visibility="private", scheduledLocal=past))
        with self.assertRaises(backend.HTTPException):
            backend._normalise_publish_draft(self._draft(visibility="public", scheduledLocal=past))

    def test_schedule_rejects_bad_timezone_and_nonexistent_dst_time(self):
        with self.assertRaises(backend.HTTPException):
            backend._normalise_publish_draft(self._draft(visibility="public", scheduledLocal="2035-01-01T12:00", timezone="Not/A_Timezone"))
        with self.assertRaises(backend.HTTPException):
            backend._normalise_publish_draft(self._draft(visibility="public", scheduledLocal="2035-03-11T02:30", timezone="America/Los_Angeles"))


class PublishJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(backend.app)

    def _isolated(self):
        temp = tempfile.TemporaryDirectory()
        base = Path(temp.name)
        manager = backend.JobManager(base)
        patchers = [
            patch.object(backend, "jobs", manager),
            patch.object(backend, "PUBLISH_DRAFT_DIR", base / "drafts"),
            patch.object(backend, "PUBLISH_HISTORY_PATH", base / "history.json"),
            patch.object(backend, "PUBLISH_ATTEMPTS_PATH", base / "attempts.json"),
        ]
        for p in patchers:
            p.start()
        return temp, manager, patchers

    def _body(self, **updates):
        body = {"title": "Brake Shake Diagnosis", "description": "Metadata approved in the preview.",
                "visibility": "private", "scheduledLocal": "", "timezone": "UTC",
                "confirmed": True, "channelId": CHANNEL_ID}
        body.update(updates)
        return body

    def _wait_job(self, manager, job_id):
        deadline = time.time() + 4
        while time.time() < deadline:
            job = manager.get(job_id)
            if job and job["status"] != "running":
                return job
            time.sleep(0.01)
        self.fail("Mock publish job did not finish in time.")

    def _cleanup(self, temp, patchers):
        for p in reversed(patchers):
            p.stop()
        temp.cleanup()

    def test_final_confirmation_is_required_and_channel_must_match(self):
        temp, manager, patchers = self._isolated()
        try:
            missing = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body(confirmed=False))
            wrong_channel = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body(channelId="wrong-channel"))
            self.assertEqual(missing.status_code, 400)
            self.assertEqual(wrong_channel.status_code, 409)
            self.assertEqual(manager.list(), [])
        finally:
            self._cleanup(temp, patchers)

    def test_mocked_success_persists_history_and_blocks_a_second_upload(self):
        temp, manager, patchers = self._isolated()
        started, finish = threading.Event(), threading.Event()

        def fake_publish(*args, **kwargs):
            started.set()
            finish.wait(3)
            return {"uploaded": True, "video_id": "MockVideo_123"}

        try:
            with patch("scripts.youtube_factory.core.pipeline.publish", side_effect=fake_publish) as mocked:
                first = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body())
                self.assertEqual(first.status_code, 200, first.text)
                job_id = first.json()["id"]
                self.assertTrue(started.wait(2))
                duplicate = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body())
                self.assertEqual(duplicate.status_code, 409)
                finish.set()
                job = self._wait_job(manager, job_id)
                self.assertEqual(job["status"], "completed", job)
                mocked.assert_called_once()
            history = json.loads((Path(temp.name) / "history.json").read_text(encoding="utf-8"))
            self.assertEqual(history[0]["videoId"], "MockVideo_123")
            self.assertEqual(history[0]["watchUrl"], "https://youtu.be/MockVideo_123")
            attempts = json.loads((Path(temp.name) / "attempts.json").read_text(encoding="utf-8"))
            self.assertEqual(attempts[0]["status"], "completed")
            self.assertFalse(attempts[0]["retryAllowed"])
        finally:
            finish.set()
            self._cleanup(temp, patchers)

    def test_failed_mock_upload_is_not_published_and_is_retryable_only_before_upload_starts(self):
        temp, manager, patchers = self._isolated()
        try:
            with patch("scripts.youtube_factory.core.pipeline.publish", side_effect=RuntimeError("mock pre-upload failure")):
                response = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body())
                self.assertEqual(response.status_code, 200, response.text)
                job = self._wait_job(manager, response.json()["id"])
                self.assertEqual(job["status"], "failed")
            attempts = json.loads((Path(temp.name) / "attempts.json").read_text(encoding="utf-8"))
            self.assertEqual(attempts[0]["status"], "failed")
            self.assertTrue(attempts[0]["retryAllowed"])
            self.assertFalse((Path(temp.name) / "history.json").exists())
            self.assertFalse(backend._project_summary(BRAKE)["published"])
        finally:
            self._cleanup(temp, patchers)

    def test_upload_retry_is_blocked_while_previous_uploader_pid_is_running(self):
        temp, manager, patchers = self._isolated()
        try:
            backend._save_publish_attempts([{"id": "prior", "slug": BRAKE, "status": "unknown", "retryAllowed": False,
                                             "uploaderPid": 99999999, "startedAt": backend.now(), "message": "Unresolved attempt."}])
            response = self.client.post(f"/api/projects/{BRAKE}/publish", json=self._body())
            self.assertEqual(response.status_code, 409)
            self.assertEqual(manager.list(), [])
        finally:
            self._cleanup(temp, patchers)


if __name__ == "__main__":
    unittest.main()
