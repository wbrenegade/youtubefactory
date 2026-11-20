"""Shorts cut from each finished video (2026-11-19)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.youtube_factory.phase3 import shorts as SH


def manifest(scene_lengths: list[int], sentence_seconds: float = 5.0) -> dict:
    scenes, t = [], 0.0
    for k, n in enumerate(scene_lengths):
        sents = [{"start": 0.2 + i * sentence_seconds, "end": 0.2 + (i + 1) * sentence_seconds - 0.3,
                  "text": f"Scene {k} sentence {i} explains one useful thing in plain words."} for i in range(n)]
        dur = n * sentence_seconds + 0.4
        scenes.append({"id": f"scene_{k:03d}", "start_seconds": t, "duration_seconds": dur, "sentences": sents})
        t += dur
    return {"duration_seconds": t, "scenes": scenes}


def board(m: dict, chapter_every: int = 2) -> dict:
    return {"scenes": [{"id": sc["id"], "chapter": {"index": k // chapter_every, "title": f"Chapter {k // chapter_every}"}} for k, sc in enumerate(m["scenes"])]}


class PickTests(unittest.TestCase):
    def test_segments_are_whole_sentences_under_a_minute_and_never_overlap(self):
        m = manifest([4, 5, 3, 6, 4, 5, 4, 3, 5, 4])
        segs = SH.pick_segments(m, board(m), count=3)
        self.assertEqual(len(segs), 3)
        for s in segs:
            self.assertLessEqual(s["end"] - s["start"], SH.MAX_SECONDS)
            self.assertGreaterEqual(s["end"] - s["start"], SH.MIN_SECONDS)
            self.assertTrue(s["title"].startswith("Chapter "))
        for a, b in zip(segs, segs[1:]):
            self.assertLessEqual(a["end"], b["start"])
        sents = SH._sentences(m, board(m))
        for s in segs:   # starts just before a sentence starts, ends just after one ends
            self.assertTrue(any(abs(x["start"] - SH.PAD_BEFORE - s["start"]) < 1e-6 for x in sents))
            self.assertTrue(any(abs(min(m["duration_seconds"], x["end"] + SH.PAD_AFTER) - s["end"]) < 1e-6 for x in sents))

    def test_chapter_starts_are_preferred(self):
        m = manifest([4] * 12)
        segs = SH.pick_segments(m, board(m, chapter_every=3), count=2)
        firsts = {x["first"] for x in segs}
        sents = SH._sentences(m, board(m, chapter_every=3))
        self.assertTrue(all(sents[i]["chapter_start"] for i in firsts))

    def test_a_video_too_short_for_a_short_gives_none(self):
        self.assertEqual(SH.pick_segments(manifest([2]), None), [])
        self.assertEqual(SH.pick_segments({"scenes": []}, None), [])

    def test_cues_are_shifted_and_clamped_to_the_segment(self):
        m = manifest([4, 4, 4])
        cues = SH.segment_cues(m, 10.0, 30.0)
        self.assertTrue(cues)
        self.assertGreaterEqual(cues[0][0], 0.0)
        self.assertLessEqual(cues[-1][1], 20.0)
        for a, b, text in cues:
            self.assertLessEqual(len(text.replace("\n", " ")), SH.CAPTION_CHARS)
            self.assertLess(a, b)

    def test_filter_graph_overlays_each_cue_in_its_time(self):
        g = SH.filter_graph([(0.0, 1.5, "a"), (1.5, 3.0, "b")], 30.0)
        self.assertIn("between(t,0.000,1.500)", g)
        self.assertIn("[3:v]overlay", g)
        self.assertIn("[c1]format=yuv420p[vout]", g)
        self.assertIn("afade=t=out:st=29.650", g)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class RenderTests(unittest.TestCase):
    def test_makes_a_vertical_short_with_audio(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        m = manifest([3, 3])   # 30.4 s
        src = tmp / "long.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=1920x1080:rate=30:duration={m['duration_seconds']}",
                        "-f", "lavfi", "-i", f"sine=frequency=440:duration={m['duration_seconds']}", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                        str(src)], check=True)
        made = SH.make_shorts(video=src, manifest=m, storyboard=board(m), video_title="Why test videos?", out_dir=tmp / "shorts")
        self.assertEqual(len(made), 1)   # under 2 minutes: one Short at most
        info = SH.probe(tmp / "shorts" / made[0]["file"])
        self.assertEqual((info["width"], info["height"]), (1080, 1920))
        self.assertTrue(info["audio"])
        self.assertAlmostEqual(info["duration"], made[0]["end"] - made[0]["start"], delta=1.0)
        listed = json.loads((tmp / "shorts" / "shorts.json").read_text(encoding="utf-8"))
        self.assertEqual(listed["shorts"][0]["title"], "Chapter 0")
        self.assertFalse(list((tmp / "shorts").glob("_work_*")))


class PackageShortsTests(unittest.TestCase):
    def test_the_download_package_lists_each_short(self):
        from tests.saas_helpers import SaasEnv

        env = SaasEnv()
        self.addCleanup(env.close)
        env.engine.write_shorts = 2
        c = env.signup("shorts@example.com", workspace="Shorts")
        env.set_plan(env.workspace_id(c), "creator")
        vid = env.ready_video(c, None, title="Why do cats knead blankets?")
        p = c.get(f"/api/videos/{vid}/package").json()
        self.assertEqual([x["title"] for x in p["shorts"]], ["Part 1 of Why do cats knead blankets?", "Part 2 of Why do cats knead blankets?"])
        got = c.get(p["shorts"][1]["downloadUrl"])
        self.assertEqual(got.status_code, 200)
        self.assertIn('filename="Why-do-cats-knead-blankets-short-2.mp4"', got.headers["content-disposition"])
        self.assertIn(b"fake-short", got.content)
        self.assertTrue(any("Shorts" in s for s in p["steps"]))

    def test_no_shorts_gives_an_empty_list(self):
        from tests.saas_helpers import SaasEnv

        env = SaasEnv()
        self.addCleanup(env.close)
        c = env.signup("noshorts@example.com", workspace="NoShorts")
        env.set_plan(env.workspace_id(c), "creator")
        vid = env.ready_video(c, None, title="Why is the sky blue?")
        self.assertEqual(c.get(f"/api/videos/{vid}/package").json()["shorts"], [])


class FactoryShortsTests(unittest.TestCase):
    def test_reads_the_listed_files_only(self):
        from saas.jobs import factory_shorts

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertEqual(factory_shorts(tmp), [])
        (tmp / "short_1.mp4").write_bytes(b"x")
        (tmp / "shorts.json").write_text(json.dumps({"shorts": [{"file": "short_1.mp4", "title": "One"}, {"file": "short_2.mp4", "title": "Gone"}]}), encoding="utf-8")
        self.assertEqual(factory_shorts(tmp), [(tmp / "short_1.mp4", "One")])


if __name__ == "__main__":
    unittest.main()
