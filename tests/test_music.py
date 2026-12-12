"""2026-12-11: background music beds written by FaceFree itself (no license, no Content ID), ducked under the narrator."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

FFMPEG = shutil.which("ffmpeg")


class MoodTests(unittest.TestCase):
    def test_auto_follows_the_video_type_then_the_profile(self) -> None:
        from scripts.youtube_factory.music import music_spec, pick_mood

        self.assertEqual(pick_mood("list"), "upbeat")
        self.assertEqual(pick_mood("news"), "tense")
        self.assertEqual(pick_mood("story"), "mystery")
        self.assertEqual(pick_mood("commentary"), "none")   # the footage has its own sound
        self.assertEqual(pick_mood("explainer", "personal_finance"), "calm")
        self.assertEqual(pick_mood(None, "unknown_profile"), "documentary")
        self.assertIsNone(music_spec("auto", fmt="commentary"))
        self.assertIsNone(music_spec("none", fmt="list"))
        self.assertEqual(music_spec(None, fmt="list"), {"mood": "upbeat", "volume": 0.16, "chosen": "auto"})
        self.assertEqual(music_spec("calm", fmt="news")["mood"], "calm")   # a picked bed beats the type
        self.assertEqual(music_spec("bogus", fmt="news")["mood"], "tense")   # an unknown value never fails a video
        self.assertEqual(music_spec("calm", volume=5)["volume"], 0.35)

    def test_every_bed_is_a_seamless_stereo_loop(self) -> None:
        from scripts.youtube_factory.music import MOODS, RATE, build

        for mood in MOODS:
            d = build(mood)
            self.assertEqual((d.ndim, d.shape[1], d.dtype.str), (2, 2, "<i2"), mood)
            self.assertTrue(25 < d.shape[0] / RATE < 70, mood)
            self.assertEqual(d.shape[0] % 8192, 0)
            x = d.astype(float)
            self.assertGreater(np.sqrt((x ** 2).mean()), 2000, mood)                     # not silence
            self.assertLess(np.abs(x).max(), 32767)                                       # no clipping
            jump = abs(x[0] - x[-1]).max()
            typical = np.percentile(np.abs(np.diff(x, axis=0)).max(axis=1), 99.9)
            self.assertLessEqual(jump, typical + 1, mood)                                 # the wrap point is like any other sample step
        self.assertFalse(np.array_equal(build("calm")[:1000], build("upbeat")[:1000]))

    def test_every_mood_has_a_sample_to_listen_to(self) -> None:
        from scripts.youtube_factory.music import DESCRIPTIONS, LABELS, MOODS

        for m in MOODS:
            f = ROOT / "ui" / "frontend" / "public" / "assets" / "music" / f"{m}.mp3"
            self.assertTrue(f.is_file() and f.stat().st_size > 50_000, f)
            self.assertTrue(LABELS[m] and DESCRIPTIONS[m])


@unittest.skipUnless(FFMPEG, "ffmpeg not installed")
class MixTests(unittest.TestCase):
    def setUp(self) -> None:
        import os

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["YTF_MUSIC_CACHE"] = str(self.tmp / "cache")
        self.addCleanup(os.environ.pop, "YTF_MUSIC_CACHE", None)

    def narration(self, seconds: float) -> Path:
        rate = 24000
        t = np.arange(int(seconds * rate)) / rate
        talk = (t % 3.0) < 2.0   # 2 s of "speech", 1 s pause
        sig = (0.3 * np.sin(2 * np.pi * 200 * t) * talk * 32767).astype("<i2")
        p = self.tmp / "narration.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(sig.tobytes())
        return p

    def read(self, p: Path) -> tuple[np.ndarray, int]:
        with wave.open(str(p), "rb") as w:
            data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, w.getnchannels()).astype(float)
            return data, w.getframerate()

    def test_the_bed_plays_under_the_narration_for_its_whole_length(self) -> None:
        from scripts.youtube_factory.music import mix_music

        narr = self.narration(9.0)
        out = mix_music(narr, {"mood": "upbeat", "volume": 0.16}, self.tmp / "mixed.wav", duration=9.0, ffmpeg=FFMPEG)
        self.assertIsNotNone(out)
        data, rate = self.read(out)
        self.assertEqual(data.shape[1], 2)
        self.assertAlmostEqual(data.shape[0] / rate, 9.0, delta=0.1)
        pause = data[int(2.3 * rate):int(2.9 * rate)]          # narrator silent: only music
        self.assertGreater(np.sqrt((pause ** 2).mean()), 30)
        speech = data[int(0.5 * rate):int(1.5 * rate)]
        self.assertGreater(np.sqrt((speech ** 2).mean()), 4 * np.sqrt((pause ** 2).mean()))   # the narrator stays well on top
        self.assertLess(np.abs(data[-int(0.2 * rate):]).max(), np.abs(speech).max() * 0.5 + 1)

    def test_bad_input_leaves_the_narration_alone(self) -> None:
        from scripts.youtube_factory.music import mix_music

        narr = self.narration(3.0)
        self.assertIsNone(mix_music(narr, {"mood": "nope"}, self.tmp / "x.wav", duration=3.0, ffmpeg=FFMPEG))
        self.assertIsNone(mix_music(self.tmp / "missing.wav", {"mood": "calm"}, self.tmp / "y.wav", duration=3.0, ffmpeg=FFMPEG))


class RenderContentTests(unittest.TestCase):
    def test_only_topics_with_music_put_it_in_the_render(self) -> None:
        """The frozen automotive baseline never has "music" in topic.json, so its render content is unchanged."""
        import inspect

        from scripts.youtube_factory.phase3 import workflow

        src = inspect.getsource(workflow.render_content_for)
        self.assertIn('isinstance(topic.get("music"), dict)', src)
        from scripts.youtube_factory import renderer_v2

        self.assertIn('get("music")', inspect.getsource(renderer_v2.encode_video))


class SaasMusicTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("m@example.com", workspace="M")
        self.ws = self.env.workspace_id(self.c)

    def test_options_default_and_topic_choice(self) -> None:
        d = self.c.get("/api/music").json()
        self.assertEqual(d["default"], "auto")
        self.assertEqual(len(d["moods"]), 7)
        self.assertTrue(all(m["sample"].startswith("/assets/music/") for m in d["moods"]))
        self.assertEqual(self.c.put("/api/music/default", json={"music": "calm"}).json(), {"default": "calm"})
        self.assertEqual(self.c.put("/api/music/default", json={"music": "loud"}).status_code, 422)
        self.assertEqual(self.c.put("/api/music/default", json={"music": "auto"}).json(), {"default": "auto"})
        t = self.c.post("/api/topics", json={"title": "Why is the sky blue during the day?", "music": "none"}).json()
        self.assertEqual(t["music"], "none")
        self.assertEqual(self.c.post("/api/topics", json={"title": "Why do cats purr when happy?", "music": "rock"}).status_code, 422)
        self.assertEqual(self.c.put(f"/api/topics/{t['id']}/music", json={"music": "playful"}).json()["music"], "playful")
        other = self.env.signup("o@example.com", workspace="O")
        self.assertEqual(other.put(f"/api/topics/{t['id']}/music", json={"music": "calm"}).status_code, 404)

    def test_jobs_write_the_bed_into_topic_json(self) -> None:
        from saas.jobs import JobRun
        from saas.models import GenerationJob

        def run(title: str, **topic) -> JobRun:
            tid = self.c.post("/api/topics", json={"title": title, **topic}).json()["id"]
            job = self.c.post("/api/generate", json={"topicId": tid, "requestId": f"music-test-{tid}"}).json()
            assert "id" in job, job
            with self.env.platform.db.session() as s:
                row = s.get(GenerationJob, job["id"])
                row.attempt_id, row.lease_owner = "att", "w"
            jr = JobRun(self.env.platform, job["id"], "att", "w")
            with self.env.platform.db.session() as s:
                s.get(GenerationJob, job["id"]).state = "CANCELLED"
            return jr

        self.env.set_plan(self.ws, "creator")
        auto = run("Top 5 fastest animals on the planet", format="list").with_music({"question": "q", "music": {"mood": "old"}})
        self.assertEqual(auto["music"]["mood"], "upbeat")
        self.assertEqual(auto["question"], "q")
        self.assertNotIn("music", run("Why do dogs tilt their heads at sounds?", music="none").with_music({"music": {"mood": "calm"}}))
        self.c.put("/api/music/default", json={"music": "inspiring"})
        self.assertEqual(run("Why is the ocean salty but rivers are not?").with_music({})["music"]["mood"], "inspiring")
        self.assertEqual(run("How do volcanoes actually erupt?", music="mystery").with_music({})["music"]["mood"], "mystery")


if __name__ == "__main__":
    unittest.main()
