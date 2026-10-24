"""Phase 17: the REAL YouTube client (saas/youtube.py HttpGoogleClient) exercised against httpx.MockTransport.

The official resumable upload protocol: session start (POST, Location header), chunked PUTs with Content-Range, 308 "resume
incomplete" with a Range header, status queries (Content-Range: bytes */total) after transient failures. Proves: resume within the
same session, AMBIGUOUS when the result cannot be confirmed, REJECTED when nothing was sent. Never touches the network."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

import saas.youtube as Y
from saas.youtube import HttpGoogleClient, TokenRevoked, UploadAmbiguous, UploadRejected

SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=SESSION123"
META = {"title": "Why does my faucet drip?", "description": "d", "tags": ["faucet"], "categoryId": "26", "visibility": "public",
        "publishAt": "2026-11-03T17:00:00Z", "madeForKids": False, "containsSyntheticMedia": True, "notifySubscribers": False}


class Script:
    """A tiny scripted Google: answers each request from a queue of handlers, records everything it saw."""

    def __init__(self, *handlers):
        self.handlers = list(handlers)
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        h = self.handlers.pop(0)
        return h(request) if callable(h) else h


def start_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"Location": SESSION})


def r308(last: int):
    return lambda req: httpx.Response(308, headers={"Range": f"bytes=0-{last}"})


def done(vid: str = "vid12345678"):
    return lambda req: httpx.Response(200, json={"id": vid, "status": {"uploadStatus": "uploaded"}})


def network_error(req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection reset", request=req)


class ResumableUploadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._chunk = Y.CHUNK_BYTES
        Y.CHUNK_BYTES = 1024
        self.tmp = tempfile.TemporaryDirectory()
        self.video = Path(self.tmp.name) / "v.mp4"
        self.video.write_bytes(bytes(range(256)) * 12)   # 3072 bytes = 3 chunks
        self.sleeps: list[float] = []

    def tearDown(self) -> None:
        Y.CHUNK_BYTES = self._chunk
        self.tmp.cleanup()

    def client(self, script: Script) -> HttpGoogleClient:
        return HttpGoogleClient("cid", "secret", transport=httpx.MockTransport(script), sleep=self.sleeps.append)

    def upload(self, script: Script) -> str:
        return self.client(script).upload_video(access_token="ya29.token", path=str(self.video), metadata=META)

    def test_happy_path_sends_metadata_and_chunks(self) -> None:
        s = Script(start_ok, r308(1023), r308(2047), done())
        self.assertEqual(self.upload(s), "vid12345678")
        init = s.seen[0]
        self.assertEqual(init.method, "POST")
        self.assertEqual(init.url.params["uploadType"], "resumable")
        self.assertEqual(init.url.params["part"], "snippet,status")
        self.assertEqual(init.url.params["notifySubscribers"], "false")
        self.assertEqual(init.headers["X-Upload-Content-Length"], "3072")
        body = json.loads(init.content)
        self.assertEqual(body["status"], {"privacyStatus": "private", "publishAt": "2026-11-03T17:00:00Z", "selfDeclaredMadeForKids": False,
                                          "containsSyntheticMedia": True})       # scheduled -> private until publishAt
        self.assertEqual(body["snippet"]["categoryId"], "26")
        self.assertEqual([r.headers["Content-Range"] for r in s.seen[1:]], ["bytes 0-1023/3072", "bytes 1024-2047/3072", "bytes 2048-3071/3072"])
        self.assertTrue(all(r.headers["Authorization"] == "Bearer ya29.token" for r in s.seen))

    def test_transient_failure_resumes_in_the_same_session(self) -> None:
        s = Script(start_ok, r308(1023), network_error, r308(1023), r308(2047), done("vidRESUMED1"))
        self.assertEqual(self.upload(s), "vidRESUMED1")
        status_query = s.seen[3]
        self.assertEqual(status_query.headers["Content-Range"], "bytes */3072")    # asked the session where it stood
        self.assertEqual(s.seen[4].headers["Content-Range"], "bytes 1024-2047/3072")   # resumed exactly there
        self.assertEqual(str(s.seen[4].url), SESSION)                              # same session; never a second upload
        self.assertEqual(self.sleeps, [2])

    def test_server_error_then_status_says_complete(self) -> None:
        s = Script(start_ok, r308(1023), r308(2047), lambda r: httpx.Response(503), done("vidLATEOK11"))
        self.assertEqual(self.upload(s), "vidLATEOK11")

    def test_lost_confirmation_is_ambiguous(self) -> None:
        s = Script(start_ok, r308(1023), r308(2047), network_error, lambda r: httpx.Response(404))
        with self.assertRaises(UploadAmbiguous):
            self.upload(s)

    def test_repeated_failures_end_ambiguous_not_in_a_new_upload(self) -> None:
        s = Script(start_ok, *([lambda r: httpx.Response(503)] * 20))
        with self.assertRaises(UploadAmbiguous):
            self.upload(s)
        self.assertEqual(sum(1 for r in s.seen if r.method == "POST"), 1)          # exactly one session was ever created

    def test_refusal_before_any_byte_is_rejected(self) -> None:
        quota = {"error": {"errors": [{"reason": "quotaExceeded"}], "status": "FORBIDDEN"}}
        with self.assertRaises(UploadRejected) as cm:
            self.upload(Script(lambda r: httpx.Response(403, json=quota)))
        self.assertIn("quotaExceeded", str(cm.exception))
        with self.assertRaises(UploadRejected):
            self.upload(Script(network_error))
        with self.assertRaises(UploadRejected):   # a session URL that is not Google's upload endpoint is never followed
            self.upload(Script(lambda r: httpx.Response(200, headers={"Location": "https://evil.example/upload"})))

    def test_auth_error_after_bytes_is_ambiguous(self) -> None:
        with self.assertRaises(UploadAmbiguous):
            self.upload(Script(start_ok, r308(1023), lambda r: httpx.Response(401)))

    def test_completion_without_video_id_is_ambiguous(self) -> None:
        with self.assertRaises(UploadAmbiguous):
            self.upload(Script(start_ok, r308(1023), r308(2047), lambda r: httpx.Response(200, json={})))


class OtherCallsTests(unittest.TestCase):
    def client(self, handler) -> HttpGoogleClient:
        return HttpGoogleClient("cid", "secret", transport=httpx.MockTransport(handler), sleep=lambda _x: None)

    def test_video_status_and_recent_uploads(self) -> None:
        def h(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/videos"):
                return httpx.Response(200, json={"items": [{"id": "vid1", "snippet": {"channelId": "UCx", "title": "T", "publishedAt": "2026-11-02T15:00:00Z"},
                                                            "status": {"privacyStatus": "private", "publishAt": "2026-11-03T17:00:00Z",
                                                                       "uploadStatus": "uploaded", "selfDeclaredMadeForKids": False,
                                                                       "containsSyntheticMedia": True},
                                                            "processingDetails": {"processingStatus": "succeeded"}}]})
            if req.url.path.endswith("/channels"):
                return httpx.Response(200, json={"items": [{"id": "UCx", "contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]})
            if req.url.path.endswith("/playlistItems"):
                assert req.url.params["playlistId"] == "UUx"
                return httpx.Response(200, json={"items": [{"snippet": {"title": "T", "publishedAt": "2026-11-02T15:00:00Z", "resourceId": {"videoId": "vid1"}},
                                                            "status": {"privacyStatus": "private"}}]})
            return httpx.Response(404)

        c = self.client(h)
        st = c.video_status(access_token="t", video_id="vid1")
        self.assertEqual((st["channelId"], st["privacyStatus"], st["publishAt"], st["containsSyntheticMedia"]), ("UCx", "private", "2026-11-03T17:00:00Z", True))
        self.assertEqual(c.recent_uploads(access_token="t"), [{"videoId": "vid1", "title": "T", "publishedAt": "2026-11-02T15:00:00Z", "channelId": "UCx",
                                                               "privacyStatus": "private"}])

    def test_thumbnail_and_token_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nx")
            seen = []

            def h(req: httpx.Request) -> httpx.Response:
                seen.append(req)
                return httpx.Response(403, json={"error": {"errors": [{"reason": "forbidden"}]}})

            with self.assertRaises(RuntimeError):
                self.client(h).set_thumbnail(access_token="t", video_id="vid1", path=str(p), content_type="image/png")
            self.assertEqual(seen[0].url.path, "/upload/youtube/v3/thumbnails/set")
            self.assertEqual(seen[0].headers["Content-Type"], "image/png")
        with self.assertRaises(TokenRevoked):
            self.client(lambda r: httpx.Response(400, json={"error": "invalid_grant"})).refresh(refresh_token="r")


if __name__ == "__main__":
    unittest.main()
