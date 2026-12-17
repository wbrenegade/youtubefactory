"""Clip audio is mixed under the narration only for YouTube clips, and only when YTF_YOUTUBE_CLIPS=1."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.youtube_factory.visuals import audio_mix


class ClipAudioGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.clip = self.tmp / "clip.mp4"
        self.clip.write_bytes(b"x")
        self.job = {"scenes": [{"duration": 4.0}]}

    def spec(self, provider):
        return {"scenes": [{"id": "scene_001", "media": {"kind": "video", "path": str(self.clip), "provider": provider}}]}

    def run_mix(self, provider, flag):
        env = {"YTF_YOUTUBE_CLIPS": "1"} if flag else {}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(audio_mix, "_has_audio", return_value=True) as has_audio, \
             mock.patch.object(audio_mix.subprocess, "run") as run:
            if not flag:
                os.environ.pop("YTF_YOUTUBE_CLIPS", None)
            out = audio_mix.build_audio_mix(self.spec(provider), self.job, self.tmp / "n.wav", self.tmp / "o.m4a", "ffmpeg", "ffprobe")
        return out, has_audio, run

    def test_stock_clip_audio_never_mixed(self):
        for provider in ("pixabay", "pexels", "fal"):
            out, has_audio, run = self.run_mix(provider, flag=True)
            self.assertIsNone(out)
            has_audio.assert_not_called()
            run.assert_not_called()

    def test_youtube_clip_audio_off_without_flag(self):
        out, has_audio, run = self.run_mix("youtube", flag=False)
        self.assertIsNone(out)
        has_audio.assert_not_called()
        run.assert_not_called()

    def test_youtube_clip_audio_mixed_with_flag(self):
        with mock.patch.object(audio_mix, "_gain", return_value=6.0):
            out, has_audio, run = self.run_mix("youtube", flag=True)
        has_audio.assert_called_once()
        self.assertTrue(run.called)


if __name__ == "__main__":
    unittest.main()
