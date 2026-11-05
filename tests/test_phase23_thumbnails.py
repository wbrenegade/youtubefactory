"""Phase 23.1: custom thumbnails — an uploaded image or a frame grabbed in the player, made YouTube-ready, with a reset."""
from __future__ import annotations

import io
import unittest

from PIL import Image

from saas.jobs import Worker
from saas.models import Asset, Video
from saas.thumbnails import CUSTOM, YOUTUBE_MAX_BYTES, youtube_ready
from tests.saas_helpers import SaasEnv

YT = "UCthumbXXXXXXXXXXXXXXXXX"


def image_bytes(size=(1920, 1080), mode="RGB", fmt="PNG", color=(200, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color if mode == "RGB" else (*color, 0)).save(buf, fmt)
    return buf.getvalue()


class ThumbnailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("t@example.com", workspace="T")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, YT)
        self.video = self.env.ready_video(self.c, self.ch)
        with self.env.platform.db.session() as s:
            self.original = s.get(Video, self.video).thumbnail_asset_id
        self.assertIsNotNone(self.original)

    def tearDown(self) -> None:
        self.env.close()

    def upload(self, data: bytes, client=None) -> str:
        r = (client or self.c).post("/api/uploads?kind=image", content=data, headers={"x-file-name": "mine.png"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def set_thumb(self, upload_id: str, client=None):
        return (client or self.c).post(f"/api/videos/{self.video}/thumbnail", json={"uploadId": upload_id})

    def current(self) -> Asset:
        with self.env.platform.db.session() as s:
            a = s.get(Asset, s.get(Video, self.video).thumbnail_asset_id)
            s.expunge(a)
            return a

    def test_upload_becomes_a_1280x720_jpeg_and_reset_restores_the_original(self) -> None:
        self.assertFalse(self.c.get(f"/api/videos/{self.video}").json()["customThumbnail"])
        r = self.set_thumb(self.upload(image_bytes((1000, 1000))))     # square: cropped to 16:9
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["customThumbnail"])
        a = self.current()
        self.assertEqual((a.kind, a.content_type, a.original_name, a.video_id), ("thumbnail", "image/jpeg", CUSTOM, self.video))
        with self.env.platform.storage.open(a.storage_key) as fh:
            data = fh.read()
        self.assertLessEqual(len(data), YOUTUBE_MAX_BYTES)
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual((im.format, im.size), ("JPEG", (1280, 720)))
        pkg = self.c.get(f"/api/videos/{self.video}/package").json()
        self.assertIn(".jpg", pkg["thumbnailDownloadUrl"])                  # saved with the right extension
        with self.env.platform.db.session() as s:                           # the raw upload was only a carrier
            self.assertEqual([x.deleted_at is not None for x in s.query(Asset).filter_by(kind="upload")], [True])

        first = a.id
        self.assertEqual(self.set_thumb(self.upload(image_bytes(color=(10, 200, 10)))).status_code, 200)
        with self.env.platform.db.session() as s:
            self.assertIsNotNone(s.get(Asset, first).deleted_at)            # a replaced custom thumbnail is retired

        r = self.c.delete(f"/api/videos/{self.video}/thumbnail")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["customThumbnail"])
        self.assertEqual(self.current().id, self.original)
        self.assertIn(".png", self.c.get(f"/api/videos/{self.video}/package").json()["thumbnailDownloadUrl"])

    def test_transparent_png_and_webp_are_accepted(self) -> None:
        self.assertEqual(self.set_thumb(self.upload(image_bytes(mode="RGBA"))).status_code, 200)
        self.assertEqual(self.set_thumb(self.upload(image_bytes(fmt="WEBP"))).status_code, 200)

    def test_bad_images_and_other_workspaces_uploads_are_refused(self) -> None:
        r = self.set_thumb(self.upload(image_bytes((200, 100))))
        self.assertEqual(r.status_code, 422)
        self.assertIn("too small", r.json()["detail"])
        broken = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64                      # passes the sniff, not a real image
        self.assertEqual(self.set_thumb(self.upload(broken)).status_code, 422)
        self.assertEqual(self.set_thumb("00000000-0000-0000-0000-000000000000").status_code, 404)
        other = self.env.signup("o@example.com", workspace="O")
        foreign = self.upload(image_bytes(), client=other)
        self.assertEqual(self.set_thumb(foreign).status_code, 404)         # someone else's upload
        self.assertEqual(self.set_thumb(self.upload(image_bytes()), client=other).status_code, 404)   # someone else's video
        self.assertEqual(self.current().id, self.original)

    def test_reset_without_a_custom_thumbnail_is_harmless(self) -> None:
        self.assertEqual(self.c.delete(f"/api/videos/{self.video}/thumbnail").status_code, 200)
        self.assertEqual(self.current().id, self.original)

    def test_posted_video_uses_the_custom_thumbnail_and_is_then_locked(self) -> None:
        self.assertEqual(self.set_thumb(self.upload(image_bytes())).status_code, 200)
        r = self.c.post(f"/api/videos/{self.video}/publish", json={"title": "Dripping faucet", "visibility": "private", "requestId": "thumb-0001"})
        self.assertEqual(r.status_code, 202, r.text)
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(list(self.env.google.thumbnails.values()), ["image/jpeg"])
        r = self.set_thumb(self.upload(image_bytes()))
        self.assertEqual(r.status_code, 409)
        self.assertIn("YouTube Studio", r.json()["detail"])

    def test_youtube_ready_shrinks_noisy_images_under_2mb(self) -> None:
        import os

        noisy = Image.frombytes("RGB", (3840, 2160), os.urandom(3840 * 2160 * 3))
        buf = io.BytesIO()
        noisy.save(buf, "PNG")
        out = youtube_ready(buf.getvalue())
        self.assertLessEqual(len(out), YOUTUBE_MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
