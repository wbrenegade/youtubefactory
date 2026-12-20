"""2026-12-19: Edit Scene: customers change scenes of a finished video and it is rendered again
(scripts/youtube_factory/scene_edits.py, narration.narrate_changed_scenes, saas/scene_edit.py)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def board() -> dict:
    def sc(i, chapter, title, visual):
        return {"id": f"scene_{i:03d}", "headline": f"Headline {i}", "narration": f"This is scene {i}. It says something useful.",
                "chapter": {"index": chapter, "title": title}, "visual": visual, "visual_type": visual["type"]}
    callout = lambda n: {"type": "callout", "statement": f"Card {n}", "icon": "bulb"}  # noqa: E731
    return {"scenes": [sc(1, 0, "Intro", callout(1)), sc(2, 0, "Intro", {"type": "bullet_list", "items": [{"text": "a"}]}),
                       sc(3, 1, "Middle", callout(3)), sc(4, 1, "Middle", callout(4)), sc(5, 2, "End", callout(5))]}


class FactoryEditTests(unittest.TestCase):
    def setUp(self) -> None:
        from scripts.youtube_factory.phase3.project import Project

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.p = Project(self.tmp, "demo")
        self.p.write("topic.json", {"question": "Demo"})
        self.p.write("storyboard.json", board())

    def content(self) -> dict:
        import copy

        scenes = copy.deepcopy(board()["scenes"])
        scenes[0]["media"] = {"kind": "image", "path": "stock.jpg", "provider": "pexels"}
        scenes[2]["section_start"] = True
        scenes[4]["section_start"] = True
        return {"scenes": scenes}

    def test_merge_validates_and_drops_unchanged_values(self) -> None:
        from scripts.youtube_factory.scene_edits import EditError, merge_edits

        data = merge_edits(self.p, [{"id": "scene_001", "narration": "  A new line  ", "headline": "Headline 1"},
                                    {"id": "scene_003", "card": "Shorter card"}])
        self.assertEqual(data["scenes"], {"scene_001": {"narration": "A new line."}, "scene_003": {"card": "Shorter card"}})
        # putting a scene back the way it was removes its edit
        data = merge_edits(self.p, [{"id": "scene_001", "narration": "This is scene 1. It says something useful."}])
        self.assertNotIn("scene_001", data["scenes"])
        for bad, why in (({"id": "scene_002", "card": "x"}, "diagram"), ({"id": "scene_001", "headline": "x" * 40}, "too long"),
                         ({"id": "scene_001", "narration": "  "}, "empty"), ({"id": "scene_009", "headline": "x"}, "no scene"),
                         ({"id": "scene_001", "picture": "mine"}, "upload")):
            with self.assertRaisesRegex(EditError, why):
                merge_edits(self.p, [bad])
        with self.assertRaisesRegex(EditError, "at least 3"):
            merge_edits(self.p, [{"id": f"scene_00{i}", "removed": True} for i in (1, 2, 3)])
        self.assertEqual(merge_edits(self.p, [{"id": "scene_003", "reset": True}])["scenes"], {})

    def test_apply_changes_text_pictures_and_removes_scenes(self) -> None:
        from scripts.youtube_factory.scene_edits import apply_scene_edits, merge_edits, scene_list

        img = self.p.path("edits/scene_004.jpg")
        img.parent.mkdir(parents=True)
        img.write_bytes(b"\xff\xd8\xff fake jpeg")
        merge_edits(self.p, [{"id": "scene_001", "picture": "none", "headline": "New title"}, {"id": "scene_003", "removed": True},
                             {"id": "scene_004", "picture": "mine", "card": "My card"}], images={"scene_004": img})
        c = self.content()
        changed = apply_scene_edits(self.p, c)
        self.assertEqual(sorted(changed), ["scene_001", "scene_003", "scene_004"])
        by = {s["id"]: s for s in c["scenes"]}
        self.assertNotIn("scene_003", by)
        self.assertNotIn("media", by["scene_001"])
        self.assertEqual(by["scene_001"]["headline"], "New title")
        from scripts.youtube_factory.scene_edits import narration_captions

        caps = narration_captions("Short one. " + "word " * 30 + "end.")
        self.assertEqual(caps[0], "Short one.")
        self.assertTrue(all(len(c) <= 64 for c in caps))
        self.assertEqual(" ".join(caps[1:]).split()[-1], "end.")
        self.assertEqual((by["scene_004"]["media"]["provider"], by["scene_004"]["media"]["rights"]), ("customer_upload", "approved"))
        self.assertEqual(by["scene_004"]["visual"]["statement"], "My card")
        # the removed scene started a section: the next scene of that section starts it now
        self.assertTrue(by["scene_004"].get("section_start"))
        self.assertFalse(by["scene_001"].get("section_start"))
        # the approved storyboard is never written
        self.assertEqual(self.p.read("storyboard.json"), board())
        rows = {r["id"]: r for r in scene_list(self.p, self.tmp)}
        self.assertEqual((rows["scene_004"]["card"], rows["scene_004"]["picture"], rows["scene_003"]["removed"]), ("My card", "mine", True))
        self.assertFalse(rows["scene_002"]["cardEditable"])

    def test_render_content_applies_edits(self) -> None:
        """workflow.render_content_for runs the overlay after media is attached."""
        from scripts.youtube_factory.phase3 import workflow
        from scripts.youtube_factory.scene_edits import merge_edits

        merge_edits(self.p, [{"id": "scene_005", "headline": "Edited end"}])
        settings = mock.Mock(root=self.tmp)
        with mock.patch.object(workflow, "to_render_content", lambda board, **kw: {"scenes": [dict(s) for s in board["scenes"]], "thumbnail": {}}):
            c = workflow.render_content_for(settings, self.p, self.p.read("storyboard.json"), video_id="v")
        self.assertEqual(c["scenes"][-1]["headline"], "Edited end")


class FakeTTS:
    name = "kokoro"

    def __init__(self) -> None:
        self.said: list[str] = []

    def synthesize(self, sentence: str):
        import numpy as np

        self.said.append(sentence)
        return (np.sin(np.linspace(0, 400, 24000 * (1 + len(sentence) // 20))) * 0.5).astype("float32"), 24000


class NarrationReuseTests(unittest.TestCase):
    def test_only_changed_scenes_are_voiced_again(self) -> None:
        from scripts.youtube_factory import narration as N

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        spec = {"tts": {"engine": "kokoro"}, "scenes": [{"id": f"scene_00{i}", "narration": f"Scene {i} says hello. Then goodbye."} for i in (1, 2, 3)]}
        tts = FakeTTS()
        with mock.patch.object(N, "build_engine", lambda *a, **k: tts):
            first = N.narrate_scenes(video_spec=spec, project_root=tmp, audio_dir=tmp / "audio", text_dir=tmp / "text", log=lambda m: None)
        manifest = {"narration_engine": "kokoro", "scenes": [{"id": n.scene_id, "audio_path": str(n.wav_path), "duration_seconds": round(n.duration, 3),
                                                              "sentences": [{"start": s.start, "end": s.end, "text": s.text} for s in n.sentences]} for n in first]}
        mpath = tmp / "prev.json"
        mpath.write_text(json.dumps(manifest), encoding="utf-8")
        spec["scenes"][1]["narration"] = "Scene two is new now."
        tts.said.clear()
        with mock.patch.object(N, "build_engine", lambda *a, **k: tts):
            again = N.narrate_changed_scenes(video_spec=spec, project_root=tmp, audio_dir=tmp / "audio", text_dir=tmp / "text", manifest_path=mpath,
                                             log=lambda m: None)
        self.assertEqual(tts.said, ["Scene two is new now."])
        self.assertEqual([round(a.duration, 3) for a in (again[0], again[2])], [round(first[0].duration, 3), round(first[2].duration, 3)])
        # a different narrator than the last render: every scene is voiced again
        manifest["narration_engine"] = "fal_elevenlabs"
        mpath.write_text(json.dumps(manifest), encoding="utf-8")
        tts.said.clear()
        with mock.patch.object(N, "build_engine", lambda *a, **k: tts):
            N.narrate_changed_scenes(video_spec=spec, project_root=tmp, audio_dir=tmp / "audio", text_dir=tmp / "text", manifest_path=mpath, log=lambda m: None)
        self.assertEqual(len(tts.said), 5)


class SceneEditApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from saas.scene_edit import FakeEditEngine
        from saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("u@example.com", workspace="U")
        self.ws = self.env.workspace_id(self.c)
        self.edit_engine = FakeEditEngine(Path(self.env.tmp.name) / "edits")
        self.env.platform.edit_engine_factory = lambda: self.edit_engine
        self.vid = self.env.ready_video(self.c, None)
        self.set_project(self.vid)

    def set_project(self, vid: str) -> None:
        from saas.models import GenerationJob

        with self.env.platform.db.session() as s:
            j = s.query(GenerationJob).filter_by(video_id=vid, kind="generate").one()
            j.cost_estimate = {**(j.cost_estimate or {}), "meta": {**((j.cost_estimate or {}).get("meta") or {}), "project": "demo-project"}}

    def work(self) -> None:
        from saas.jobs import Worker

        Worker(self.env.platform, "w-edit").run_once()

    def rid(self) -> str:
        import uuid

        return "edit-" + uuid.uuid4().hex[:10]

    def test_load_then_edit_renders_again_without_a_credit(self) -> None:
        view = self.c.get(f"/api/videos/{self.vid}/scenes").json()
        self.assertEqual((view["editable"], view["scenes"], view["editsLeft"]), (True, None, 5))
        r = self.c.post(f"/api/videos/{self.vid}/scenes/load", json={"requestId": self.rid()})
        self.assertEqual(r.status_code, 202, r.text)
        self.work()
        view = self.c.get(f"/api/videos/{self.vid}/scenes").json()
        self.assertEqual(len(view["scenes"]), 4)
        self.assertEqual(view["editsLeft"], 5)   # loading the scenes isn't an edit
        before = self.c.get(f"/api/videos/{self.vid}").json()
        credits = self.c.get("/api/usage").json()
        up = self.c.post("/api/uploads?kind=image", content=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, headers={"content-type": "image/png"}).json()
        r = self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [
            {"id": "scene_002", "headline": "Better title", "narration": "A fresh line."}, {"id": "scene_003", "picture": "mine", "imageUploadId": up["id"]}]})
        self.assertEqual(r.status_code, 202, r.text)
        # nothing can be posted or edited again while the edit is being made
        self.assertEqual(self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [{"id": "scene_001", "removed": True}]}).status_code, 409)
        self.work()
        req = self.edit_engine.requests[-1]
        self.assertEqual(req.project, "demo-project")
        self.assertEqual(self.edit_engine.image_bytes["scene_003"][:4], b"\x89PNG")
        after = self.c.get(f"/api/videos/{self.vid}").json()
        self.assertNotEqual(after["videoUrl"].split("?")[0], before["videoUrl"].split("?")[0])
        self.assertFalse(after["accepted"])          # watched and approved again
        self.assertEqual(after["durationSeconds"], 300.0)
        view = self.c.get(f"/api/videos/{self.vid}/scenes").json()
        self.assertEqual(({s["id"]: s["headline"] for s in view["scenes"]}["scene_002"], view["editsLeft"], view["job"]["state"]), ("Better title", 4, "READY"))
        self.assertEqual(self.c.get("/api/usage").json().get("videoCreditsRemaining"), credits.get("videoCreditsRemaining"))
        from saas.models import Asset

        with self.env.platform.db.session() as s:
            live = s.query(Asset).filter(Asset.video_id == self.vid, Asset.deleted_at.is_(None)).all()
            self.assertEqual(sorted(a.kind for a in live if a.kind in ("video", "thumbnail", "scenes", "captions", "metadata")),
                             ["captions", "metadata", "scenes", "thumbnail", "video"])

    def test_refused_edit_leaves_the_video_as_it_was(self) -> None:
        self.edit_engine.refuse = "Some of your new text doesn't fit on screen."
        before = self.c.get(f"/api/videos/{self.vid}").json()
        self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [{"id": "scene_001", "headline": "x"}]})
        self.work()
        after = self.c.get(f"/api/videos/{self.vid}").json()
        self.assertEqual((after["videoUrl"].split("?")[0], after["accepted"]), (before["videoUrl"].split("?")[0], True))
        job = self.c.get(f"/api/videos/{self.vid}/scenes").json()["job"]
        self.assertEqual(job["state"], "NEEDS_ATTENTION")
        self.assertIn("left as it was", job["message"])
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 409)

    def test_limits_and_refusals(self) -> None:
        from saas.models import Video

        bad = self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [{"id": "scene_001", "headline": "x" * 40}]})
        self.assertEqual(bad.status_code, 422)
        with mock.patch("saas.scene_edit.MAX_EDITS_PER_VIDEO", 1):
            self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [{"id": "scene_001", "headline": "One"}]})
            self.work()
            r = self.c.post(f"/api/videos/{self.vid}/scenes", json={"requestId": self.rid(), "changes": [{"id": "scene_001", "headline": "Two"}]})
            self.assertEqual(r.status_code, 409)
        with self.env.platform.db.session() as s:
            v = s.get(Video, self.vid)
            v.status, v.youtube_video_id = "published", "abc123"
        view = self.c.get(f"/api/videos/{self.vid}/scenes").json()
        self.assertFalse(view["editable"])
        self.assertIn("YouTube", view["reason"])
        other = self.env.signup("o@example.com", workspace="O")
        self.assertEqual(other.get(f"/api/videos/{self.vid}/scenes").status_code, 404)


if __name__ == "__main__":
    unittest.main()
