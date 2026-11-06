"""A video made before any channel was connected can be given a connected channel, then posted."""
from __future__ import annotations

import unittest

from saas.jobs import Worker
from saas.models import Channel, Video
from tests.saas_helpers import SaasEnv

YT = "UCvidchanXXXXXXXXXXXXXXX"


class VideoChannelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("v@example.com", workspace="V")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, YT)
        self.video = self.env.ready_video(self.c, self.ch)
        with self.env.platform.db.session() as s:
            s.get(Video, self.video).channel_id = None          # as if it was made in download-only mode
        self.c.post(f"/api/videos/{self.video}/approve")

    def tearDown(self) -> None:
        self.env.close()

    def test_unlinked_video_gets_a_channel_and_posts(self) -> None:
        r = self.c.post(f"/api/videos/{self.video}/publish", json={"title": "T", "visibility": "private", "requestId": "vidchan-0001"})
        self.assertEqual(r.status_code, 409)
        r = self.c.post(f"/api/videos/{self.video}/channel", json={"channelId": self.ch})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["channelId"], self.ch)
        r = self.c.post(f"/api/videos/{self.video}/publish", json={"title": "T", "visibility": "private", "requestId": "vidchan-0002"})
        self.assertEqual(r.status_code, 202, r.text)
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get(f"/api/videos/{self.video}").json()["status"], "published")
        r = self.c.post(f"/api/videos/{self.video}/channel", json={"channelId": self.ch})
        self.assertEqual(r.status_code, 409)                      # locked once it is on YouTube

    def test_other_workspaces_and_disconnected_channels_are_refused(self) -> None:
        other = self.env.signup("o@example.com", workspace="O")
        foreign = self.env.add_channel(self.env.workspace_id(other), "UCforeignXXXXXXXXXXXXXXX")
        self.assertEqual(self.c.post(f"/api/videos/{self.video}/channel", json={"channelId": foreign}).status_code, 404)
        self.assertEqual(other.post(f"/api/videos/{self.video}/channel", json={"channelId": foreign}).status_code, 404)
        with self.env.platform.db.session() as s:
            s.get(Channel, self.ch).status = "needs_reconnect"
        self.assertEqual(self.c.post(f"/api/videos/{self.video}/channel", json={"channelId": self.ch}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
