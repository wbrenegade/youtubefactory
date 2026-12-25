"""2026-12-17: the customer's own clips placed into a normal video (scripts/youtube_factory/user_clips.py, saas topics/uploads)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_formats_and_footage import HAS_FFMPEG, make_clip  # noqa: E402


def countdown() -> dict:
    words = " ".join(["word"] * 10)   # ~4 s per scene

    def sc(i, idx, kind, title, extra=""):
        return {"id": f"scene_{i:03d}", "narration": f"{extra} {words}", "chapter": {"index": idx, "kind": kind, "title": title}}
    return {"scenes": [sc(1, 0, "hook", "Five Interviews Gone Sideways"),
                       sc(2, 1, "entry", "#3 Carson's Final Tonight Show", "Johnny Carson said goodbye"),
                       sc(3, 1, "entry", "#3 Carson's Final Tonight Show"),
                       sc(4, 2, "entry", "#2 Barrymore on Letterman", "Drew Barrymore danced on the desk"),
                       sc(5, 3, "entry", "#1 Obama Between Two Ferns", "Zach Galifianakis and the president"),
                       sc(6, 4, "ending", "The Perfect Interview Ambush")]}


class MatchTests(unittest.TestCase):
    def test_labels_pick_their_entry_and_the_rest_fill_in_order(self) -> None:
        from scripts.youtube_factory.user_clips import _sections, match_clips

        secs = _sections(countdown())
        titles = lambda m: {ci: secs[si]["title"] for ci, si in m.items()}  # noqa: E731
        got = titles(match_clips([{"label": "obama ferns"}, {"label": "#2"}, {"label": ""}], secs))
        self.assertEqual(got, {0: "#1 Obama Between Two Ferns", 1: "#2 Barrymore on Letterman", 2: "#3 Carson's Final Tonight Show"})
        # words from the narration count too; unlabeled clips never land on the hook or the ending while entries are free
        got = titles(match_clips([{"label": ""}, {"label": "drew barrymore dancing"}], secs))
        self.assertEqual(got, {0: "#3 Carson's Final Tonight Show", 1: "#2 Barrymore on Letterman"})
        # more clips than entries: the extras are not used
        self.assertEqual(len(match_clips([{"label": ""}] * 5, secs)), 3)

    def test_file_names_stand_in_for_missing_labels(self) -> None:
        from scripts.youtube_factory.user_clips import clip_label

        self.assertEqual(clip_label(None, "obama_between-two.ferns.mp4"), "obama between two ferns")
        self.assertEqual(clip_label("  #3   Carson ", "x.mp4"), "#3 Carson")


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class AttachTests(unittest.TestCase):
    def setUp(self) -> None:
        from scripts.youtube_factory.phase3.project import Project

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.short = make_clip(self.tmp / "carson.mp4", seconds=15, loud=(1, 3))
        self.long = make_clip(self.tmp / "ferns.mp4", seconds=60, loud=(40, 48))
        self.p = Project(self.tmp, "clips_test")
        self.p.dir.mkdir(parents=True)

    def content_with_stock(self) -> dict:
        c = countdown()
        for sc in c["scenes"]:
            sc["media"] = {"kind": "image", "path": "stock.jpg", "provider": "pixabay"}
        return c

    def test_both_keeps_faceFree_picks_where_no_clip_fits(self) -> None:
        from scripts.youtube_factory.user_clips import attach_user_clips, prepare_clips

        prepare_clips(self.p, [{"file": str(self.short), "label": "carson", "name": "carson.mp4"},
                               {"file": str(self.long), "label": "#1", "name": "ferns.mp4"}], "both", progress=lambda m: None)
        c = self.content_with_stock()
        rep = attach_user_clips(self.p, c)
        self.assertEqual(rep["attached"], ["scene_002", "scene_003", "scene_005"])
        by_id = {s["id"]: s["media"] for s in c["scenes"]}
        self.assertEqual(by_id["scene_004"]["provider"], "pixabay")              # #2 has no clip of the customer's: FaceFree's pick stays
        self.assertEqual(by_id["scene_002"]["provider"], "customer_upload")
        self.assertTrue(by_id["scene_002"]["fullscreen"] and by_id["scene_002"]["game_audio"])
        self.assertEqual((by_id["scene_002"]["start"], by_id["scene_003"]["start"]), (0.0, 5.6))   # the section continues through the clip
        self.assertTrue(30 <= by_id["scene_005"]["start"] <= 48, by_id["scene_005"])   # a long clip starts at its busiest part

    def test_mine_shows_only_the_customers_clips(self) -> None:
        from scripts.youtube_factory.user_clips import attach_user_clips, prepare_clips

        prepare_clips(self.p, [{"file": str(self.short), "label": "", "name": "a.mp4"}], "mine", progress=lambda m: None)
        c = self.content_with_stock()
        attach_user_clips(self.p, c)
        self.assertEqual([s["id"] for s in c["scenes"] if s.get("media")], ["scene_002", "scene_003"])

    def test_a_short_clip_plays_once_then_faceFree_picks_take_over(self) -> None:
        from scripts.youtube_factory.user_clips import attach_user_clips, prepare_clips

        tiny = make_clip(self.tmp / "tiny.mp4", seconds=6, loud=(1, 3))
        for mode, second in (("both", "pixabay"), ("mine", "customer_upload")):
            prepare_clips(self.p, [{"file": str(tiny), "label": "#3", "name": "tiny.mp4"}], mode, progress=lambda m: None)
            c = self.content_with_stock()
            attach_user_clips(self.p, c)
            by_id = {s["id"]: s.get("media") or {} for s in c["scenes"]}
            self.assertEqual((by_id["scene_002"]["provider"], by_id["scene_003"].get("provider")), ("customer_upload", second), mode)

    def test_no_clips_removes_an_old_clip_list(self) -> None:
        from scripts.youtube_factory.user_clips import CLIPS_FILE, prepare_clips

        prepare_clips(self.p, [{"file": str(self.short), "label": "", "name": "a.mp4"}], "both", progress=lambda m: None)
        self.assertTrue(self.p.path(CLIPS_FILE).exists())
        self.assertIsNone(prepare_clips(self.p, [], "both"))
        self.assertFalse(self.p.path(CLIPS_FILE).exists())


class NothingAttachedTests(unittest.TestCase):
    """render() refuses a video whose selected media all failed to attach, but the customer's own clips and pictures count as media."""

    def run_render(self, report: dict | None, scenes: list[dict]) -> str:
        from scripts.youtube_factory.phase3 import workflow as W
        from scripts.youtube_factory.phase3.project import Project

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        p = Project(tmp, "nothing_attached")
        (p.dir / "visuals").mkdir(parents=True)
        (p.dir / "visuals" / "selection_report.json").write_text("{}", encoding="utf-8")
        p.write("topic.json", {"question": "q"})
        p.write("storyboard.json", {"scenes": []})
        with mock.patch.object(Project, "check_render_allowed", return_value={"reviewer": "test", "approved_at": "2026-12-25"}), \
                mock.patch.object(W, "render_content_for", return_value={"scenes": scenes, "media_report": report}), \
                mock.patch("scripts.youtube_factory.pipeline_v2.run_pipeline_v2", side_effect=RuntimeError("reached the renderer")):
            try:
                W.render(mock.MagicMock(root=tmp), p, progress=lambda m: None)
            except Exception as exc:  # noqa: BLE001
                return str(exc)
        return ""

    def test_only_a_video_with_no_media_at_all_is_stopped(self) -> None:
        empty = {"attached": [], "skipped": ["scene_001: not approved"], "qc": None}
        self.assertIn("NOTHING attached", self.run_render(empty, [{"id": "scene_001"}]))
        for name, report, scenes in (
                ("customer clips", {**empty, "user_clips": {"attached": ["scene_001"]}}, [{"id": "scene_001", "media": {"kind": "video"}}]),
                ("own picture from Edit Scene", empty, [{"id": "scene_001", "media": {"kind": "image"}}]),
                ("customer took the pictures off", {**empty, "attached": ["scene_001"]}, [{"id": "scene_001"}])):
            with self.subTest(name):
                self.assertIn("reached the renderer", self.run_render(report, scenes))


class ClipApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("u@example.com", workspace="U")
        self.ws = self.env.workspace_id(self.c)
        self.data = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 10

    def test_clip_source_and_labels_need_creator(self) -> None:
        body = {"title": "Top 5 funniest celebrity interviews", "clipSource": "both"}
        self.assertEqual(self.c.post("/api/topics", json=body).status_code, 403)   # Starter / free: own clips are Creator/Pro
        plain = self.c.post("/api/topics", json={"title": "Top 5 funniest celebrity interviews"}).json()
        self.assertEqual(plain["clipSource"], "auto")
        self.env.set_plan(self.ws, "creator")
        self.assertEqual(self.c.post("/api/topics", json={**body, "clipSource": "everything"}).status_code, 422)
        r = self.c.put(f"/api/topics/{plain['id']}/clip-source", json={"clipSource": "mine"})
        self.assertEqual((r.status_code, r.json()["clipSource"]), (200, "mine"))
        with mock.patch("saas.footage.PART_SIZE", 4096):
            up = self.c.post("/api/uploads/footage", json={"topicId": plain["id"], "name": "c.mp4", "sizeBytes": len(self.data), "consent": True,
                                                         "label": "  #3   Fallon and Morgan Freeman "}).json()
            self.c.put(f"/api/uploads/footage/{up['id']}/parts/1", content=self.data, headers={"content-type": "application/octet-stream"})
            done = self.c.post(f"/api/uploads/footage/{up['id']}/complete", json={"seconds": 9}).json()
        self.assertEqual(done["label"], "#3 Fallon and Morgan Freeman")
        self.assertEqual(self.c.get("/api/formats").json()["footage"]["maxPerTopic"], 10)
        from saas.footage import fetch_clips_for_job

        with self.env.platform.db.session() as s:
            pairs = fetch_clips_for_job(s, self.env.platform, self.ws, [up["id"]], Path(tempfile.mkdtemp()))
            self.assertEqual([(f.label, p.read_bytes() == self.data) for f, p in pairs], [("#3 Fallon and Morgan Freeman", True)])


if __name__ == "__main__":
    unittest.main()
