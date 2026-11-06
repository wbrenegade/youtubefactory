"""Phase 16: SaaS web OAuth (mocked Google), encrypted credentials, analytics tenancy, publishing ambiguity, object storage."""

from __future__ import annotations

import io
import unittest
import urllib.parse
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.jobs import Worker
from saas.models import AnalyticsDaily, Channel, OAuthState, Video, YouTubeCredential
from saas.security import verify_url_params
from saas.storage import LocalStorageBackend, S3CompatibleStorageBackend, check_key, make_key, signed_url


def start(c) -> str:
    r = c.post("/api/channels/connect")
    assert r.status_code == 200, r.text
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.json()["authUrl"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    return q["state"][0]


class OAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.a = self.env.signup("a@example.com", workspace="A")
        self.b = self.env.signup("b@example.com", workspace="B")
        self.ws_a, self.ws_b = self.env.workspace_id(self.a), self.env.workspace_id(self.b)
        self.env.set_plan(self.ws_a, "pro")
        self.env.set_plan(self.ws_b, "pro")
        self.env.google.add_authorization("code-a", refresh_token="RT-SECRET-A", channels=[{"id": "UCchanAAAAAAAAAAAAAAAAAA", "title": "Chan A", "handle": "@chana"}])

    def tearDown(self) -> None:
        self.env.close()

    def callback(self, client, state: str, code: str = "code-a"):
        return client.get(f"/api/oauth/youtube/callback?state={state}&code={code}", follow_redirects=False)

    def test_state_callback_binding_and_encryption(self) -> None:
        state = start(self.a)
        r = self.callback(self.a, state)
        self.assertEqual(r.status_code, 303)
        self.assertIn("connect=ok&added=1", r.headers["location"])
        chans = self.a.get("/api/channels").json()
        self.assertEqual([(c["youtubeChannelId"], c["status"]) for c in chans], [("UCchanAAAAAAAAAAAAAAAAAA", "connected")])
        with self.env.platform.db.session() as s:
            cred = s.scalar(select(YouTubeCredential))
            self.assertNotIn(b"RT-SECRET-A", bytes(cred.encrypted_refresh_token))          # encrypted at rest
            self.assertEqual(self.env.platform.cipher.decrypt(cred.encrypted_refresh_token), "RT-SECRET-A")
            self.assertIsNotNone(s.scalar(select(OAuthState.used_at)))
        self.assertNotIn("RT-SECRET-A", self.a.get("/api/channels").text)
        self.assertIn("connect=error", self.callback(self.a, state).headers["location"])   # state is single use

    def test_wrong_workspace_or_session_callback_is_rejected(self) -> None:
        state = start(self.a)
        r = self.callback(self.b, state)            # B's browser presents A's state
        self.assertIn("connect=error&reason=403", r.headers["location"])
        self.assertEqual(self.b.get("/api/channels").json(), [])
        self.assertEqual(self.a.get("/api/channels").json(), [])
        self.assertEqual(self.env.google.calls.count("exchange"), 0)   # code never exchanged for the wrong workspace
        other_session = self.env.client()
        other_session.post("/api/auth/login", json={"email": "a@example.com", "password": "correct-horse-battery"})
        self.assertIn("reason=403", self.callback(other_session, start(self.a)).headers["location"])  # same user, different session

    def test_expired_state(self) -> None:
        state = start(self.a)
        self.env.clock.advance(minutes=11)
        self.assertIn("connect=error&reason=400", self.callback(self.a, state).headers["location"])

    def test_channel_owned_by_another_workspace_is_not_taken_over(self) -> None:
        self.callback(self.a, start(self.a))
        self.env.google.add_authorization("code-b", refresh_token="RT-B", channels=[{"id": "UCchanAAAAAAAAAAAAAAAAAA", "title": "Chan A"}])
        r = self.callback(self.b, start(self.b), "code-b")
        self.assertIn("added=0&skipped=1", r.headers["location"])
        import urllib.parse

        why = urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers["location"]).query)["why"][0]
        self.assertEqual(why, "Chan A: already connected to another workspace")    # the page names the channel and the reason
        self.assertEqual(self.b.get("/api/channels").json(), [])

    def test_wrong_account_on_reconnect(self) -> None:
        self.callback(self.a, start(self.a))
        ch = self.a.get("/api/channels").json()[0]["id"]
        self.env.google.add_authorization("code-wrong", refresh_token="RT-W", channels=[{"id": "UCsomeoneElseXXXXXXXXXXX", "title": "Other"}])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.a.post(f"/api/channels/{ch}/reconnect").json()["authUrl"]).query)
        r = self.callback(self.a, q["state"][0], "code-wrong")
        self.assertIn("reason=409", r.headers["location"])
        with self.env.platform.db.session() as s:
            self.assertEqual(self.env.platform.cipher.decrypt(s.scalar(select(YouTubeCredential)).encrypted_refresh_token), "RT-SECRET-A")

    def test_refresh_revoked_and_disconnect(self) -> None:
        self.callback(self.a, start(self.a))
        ch_id = self.a.get("/api/channels").json()[0]["id"]
        self.env.google.analytics_rows = [["2026-10-20", 10, 20.0, 120.0, 40.0, 1, 0, 1, 0]]
        self.assertEqual(self.a.post(f"/api/analytics/{ch_id}/sync").json()["rows"], 1)   # token refresh works
        self.env.google.revoked.add("RT-SECRET-A")
        self.assertEqual(self.a.post(f"/api/analytics/{ch_id}/sync").status_code, 409)
        self.assertEqual(self.a.get("/api/channels").json()[0]["status"], "revoked")
        self.assertTrue(any(n["kind"] == "youtube_disconnected" for n in self.a.get("/api/notifications").json()))
        r = self.a.post(f"/api/channels/{ch_id}/disconnect").json()
        self.assertEqual(r["status"], "disconnected")
        with self.env.platform.db.session() as s:
            self.assertIsNone(s.scalar(select(YouTubeCredential)))           # stored credential removed
            self.assertEqual(s.scalar(select(AnalyticsDaily.id)), None)      # API-derived data purged
            self.assertIsNotNone(s.get(Channel, ch_id))                      # the channel record (history) stays; YouTube untouched

    def test_analytics_never_merges_another_channel(self) -> None:
        self.callback(self.a, start(self.a))
        ch_id = self.a.get("/api/channels").json()[0]["id"]
        self.env.google.refresh_tokens["RT-SECRET-A"]["channels"] = [{"id": "UCdifferentXXXXXXXXXXXXX", "title": "x"}]
        self.assertEqual(self.a.post(f"/api/analytics/{ch_id}/sync").status_code, 409)
        with self.env.platform.db.session() as s:
            self.assertIsNone(s.scalar(select(AnalyticsDaily.id)))

    def test_analytics_retention(self) -> None:
        from saas.youtube import apply_retention

        self.callback(self.a, start(self.a))
        ch_id = self.a.get("/api/channels").json()[0]["id"]
        self.env.google.analytics_rows = [["2026-10-20", 10, 20.0, 120.0, 40.0, 1, 0, 1, 0]]
        self.a.post(f"/api/analytics/{ch_id}/sync")
        self.env.clock.advance(days=self.env.settings.analytics_retention_days + 1)
        with self.env.platform.db.session() as s:
            self.assertEqual(apply_retention(s, self.env.platform), 1)


class PublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("p@example.com", workspace="P")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, "UCpubXXXXXXXXXXXXXXXXXXX")
        t = self.c.post("/api/topics", json={"title": "Why is my faucet dripping slowly?"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": t, "channelId": self.ch, "requestId": "pub-gen-0001"})
        Worker(self.env.platform, "w").run_once()
        self.video = self.c.get("/api/videos").json()[0]["id"]

    def tearDown(self) -> None:
        self.env.close()

    def publish(self, rid: str):
        return self.c.post(f"/api/videos/{self.video}/publish", json={"title": "Dripping faucet", "visibility": "private", "requestId": rid})

    def test_requires_human_approval_then_publishes_once(self) -> None:
        self.assertEqual(self.publish("pub-req-0001").status_code, 409)   # not approved yet: never posted automatically
        self.c.post(f"/api/videos/{self.video}/approve")
        self.assertEqual(self.publish("pub-req-0002").status_code, 202)
        Worker(self.env.platform, "w").run_once()
        v = self.c.get(f"/api/videos/{self.video}").json()
        self.assertEqual((v["status"], v["youtubeVideoId"]), ("published", "fakeVid0001"))
        self.assertEqual(self.publish("pub-req-0003").status_code, 409)   # duplicate publishing blocked

    def test_ambiguous_upload_is_never_retried(self) -> None:
        self.c.post(f"/api/videos/{self.video}/approve")
        self.env.google.upload_error = TimeoutError("connection reset after bytes were sent")
        job = self.publish("pub-req-0010").json()
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "publish_unknown")
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 409)
        self.assertEqual(self.publish("pub-req-0011").status_code, 409)
        self.assertEqual(self.env.google.calls.count("upload"), 1)


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.a = self.env.signup("s@example.com", workspace="S")
        self.ws = self.env.workspace_id(self.a)

    def tearDown(self) -> None:
        self.env.close()

    def test_upload_validation_and_tenant_paths(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        r = self.a.post("/api/uploads?kind=image", content=png, headers={"x-file-name": "../../etc/passwd.png"})
        self.assertEqual(r.status_code, 201, r.text)
        exe = b"MZ\x90\x00" + b"\x00" * 64
        self.assertEqual(self.a.post("/api/uploads?kind=image", content=exe, headers={"x-file-name": "photo.png"}).status_code, 415)
        self.assertEqual(self.a.post("/api/uploads?kind=video", content=png).status_code, 422)
        big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (self.env.settings.max_upload_bytes + 1)
        self.assertEqual(self.a.post("/api/uploads?kind=image", content=big).status_code, 413)
        from saas.models import Asset

        with self.env.platform.db.session() as s:
            a = s.scalar(select(Asset))
            self.assertTrue(a.storage_key.startswith(f"ws/{self.ws}/upload/"))
            self.assertEqual(a.original_name, "passwd.png")

    def test_keys_never_escape_and_are_tenant_bound(self) -> None:
        for bad in ("../x", f"ws/{self.ws}/../../secrets.json", "ws/abc/video/x.mp4", f"ws/{self.ws}/video/../../x.mp4", "/etc/passwd"):
            with self.assertRaises(ValueError):
                check_key(bad)
        key = make_key(self.ws, "video", ".mp4")
        with self.assertRaises(PermissionError):
            check_key(key, "00000000-0000-0000-0000-000000000000")

    def test_signed_link_expiry_and_deletion(self) -> None:
        from saas.models import Asset
        from saas.storage import store_bytes

        with self.env.platform.db.session() as s:
            a = store_bytes(s, self.env.platform.storage, workspace_id=self.ws, kind="image", data=b"\x89PNG\r\n\x1a\nimg", content_type="image/png", ext=".png")
            url = signed_url(self.env.settings, self.env.platform.storage, a, now=self.env.clock().timestamp())
            key = a.storage_key
        self.assertEqual(self.a.get(url).status_code, 200)
        anon = self.env.client()
        self.assertEqual(anon.get(url.replace("sig=", "sig=0")).status_code, 403)
        self.env.clock.advance(seconds=self.env.settings.signed_url_ttl_seconds + 1)
        self.assertEqual(self.a.get(url).status_code, 403)   # expired
        self.assertEqual(self.env.platform.storage.delete_prefix(self.ws), 1)
        self.assertFalse(self.env.platform.storage.exists(key))

    def test_s3_adapter_uses_private_presigned_urls_with_tenant_prefix(self) -> None:
        class FakeS3:
            def __init__(self):
                self.calls = []

            def put_object(self, **kw):
                self.calls.append(("put", kw))

            def generate_presigned_url(self, op, Params, ExpiresIn):
                self.calls.append(("presign", Params, ExpiresIn))
                return f"https://bucket.example/{Params['Key']}?X-Amz-Expires={ExpiresIn}"

        s3 = FakeS3()
        backend = S3CompatibleStorageBackend(bucket="private-bucket", client=s3)
        key = make_key(self.ws, "video", ".mp4")
        backend.put_bytes(key, b"x", "video/mp4")
        self.assertEqual(s3.calls[0][1]["ServerSideEncryption"], "AES256")
        url = backend.presigned_get(key, 300)
        self.assertIn(f"/ws/{self.ws}/video/", url)
        self.assertEqual(s3.calls[-1][2], 300)
        with self.assertRaises(ValueError):
            backend.presigned_get("ws/../../other", 300)


if __name__ == "__main__":
    unittest.main()
