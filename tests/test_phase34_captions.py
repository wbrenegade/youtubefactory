"""2026-11-18: every finished video comes with a captions file (SRT) timed from the real narration."""

from __future__ import annotations

import re
import unittest

from scripts.youtube_factory.phase3.metadata import CAPTION_MAX_CHARS, caption_cues, captions_srt

MANIFEST = {"duration_seconds": 20.0, "scenes": [
    {"id": "s1", "start_seconds": 0.0, "sentences": [{"start": 0.2, "end": 2.0, "text": "Cats knead blankets."},
                                                     {"start": 2.1, "end": 2.4, "text": "Why?"}]},
    {"id": "s2", "start_seconds": 10.0, "sentences": [{"start": 0.0, "end": 9.0, "text": " ".join(["kittens press their paws into their mother"] * 6)}]},
]}


class CaptionTests(unittest.TestCase):
    def test_cues_use_scene_offsets_and_never_overlap(self):
        cues = caption_cues(MANIFEST)
        self.assertAlmostEqual(cues[0][0], 0.2)
        self.assertEqual(cues[0][2], "Cats knead blankets.")
        self.assertGreaterEqual(cues[1][1] - cues[1][0], 0.05)
        self.assertAlmostEqual(cues[2][0], 10.0)                  # scene 2 starts at its rendered offset
        self.assertGreaterEqual(cues[-1][1], 19.0)
        self.assertLessEqual(cues[-1][1], 20.0)                    # a short last cue is held a little, but never past the end
        for (a1, b1, _), (a2, _, _) in zip(cues, cues[1:]):
            self.assertLessEqual(b1, a2 + 1e-9)

    def test_long_sentences_are_split_into_two_line_cues(self):
        long = [c for c in caption_cues(MANIFEST) if c[0] >= 10.0]
        self.assertGreater(len(long), 1)
        for _, _, text in long:
            self.assertLessEqual(len(text.replace("\n", " ")), CAPTION_MAX_CHARS)
            self.assertLessEqual(text.count("\n"), 1)

    def test_srt_format(self):
        srt = captions_srt(MANIFEST)
        self.assertTrue(srt.startswith("1\n00:00:00,200 --> 00:00:02,"))
        self.assertTrue(re.search(r"\n00:00:10,000 --> 00:00:1\d,\d{3}\n", srt))
        self.assertEqual(captions_srt({"scenes": []}), "")


class PackageCaptionTests(unittest.TestCase):
    def test_the_download_package_offers_the_captions(self):
        from tests.saas_helpers import SaasEnv

        env = SaasEnv()
        self.addCleanup(env.close)
        c = env.signup("cap@example.com", workspace="Cap")
        env.set_plan(env.workspace_id(c), "creator")
        vid = env.ready_video(c, None, title="Why do cats knead blankets?")
        p = c.get(f"/api/videos/{vid}/package").json()
        srt = c.get(p["captionsDownloadUrl"])
        self.assertEqual(srt.status_code, 200)
        self.assertIn('filename="Why-do-cats-knead-blankets.srt"', srt.headers["content-disposition"])
        self.assertIn("00:00:00,000 --> 00:00:03,000", srt.text)
        self.assertTrue(any("Subtitles" in s for s in p["steps"]))


if __name__ == "__main__":
    unittest.main()
