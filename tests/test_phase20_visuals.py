"""Phase 20: visuals in SaaS videos by plan (stock for every plan, AI images on Creator/Pro, recurring AI characters on Pro)."""

from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.saas_helpers import SaasEnv


def png_bytes(color: str = "teal") -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeImageAPI:
    """Stands in for the OpenAI image endpoints: records each request and returns a small PNG with a usage block."""

    def __init__(self, status: int = 200) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status = status

    def __call__(self, url: str, *, data: bytes, headers: dict[str, str], timeout: float, retries: int) -> tuple[int, dict[str, str], bytes]:
        self.calls.append({"url": url, "content_type": headers.get("Content-Type", ""), "data": data})
        if self.status != 200:
            return self.status, {}, b'{"error": {"message": "rejected by the safety system"}}'
        body = {"data": [{"b64_json": base64.b64encode(png_bytes()).decode()}],
                "usage": {"input_tokens": 50, "output_tokens": 1000, "input_tokens_details": {"text_tokens": 50, "image_tokens": 0},
                          "output_tokens_details": {"image_tokens": 1000}}}
        return 200, {}, json.dumps(body).encode()


class PlanFeatureTests(unittest.TestCase):
    def test_visual_tiers(self) -> None:
        plans = {p["key"]: p["features"] for p in json.loads(Path("saas/plans.json").read_text(encoding="utf-8"))["plans"]}
        self.assertTrue(all(f["stock_visuals"] for f in plans.values()))
        self.assertEqual({k for k, f in plans.items() if f["ai_visuals_allowed"]}, {"creator", "pro"})
        self.assertEqual({k for k, f in plans.items() if f["ai_characters"]}, {"pro"})


class ReferenceImageRequestTests(unittest.TestCase):
    def test_reference_images_use_the_edits_endpoint_with_multipart(self) -> None:
        import os
        from types import SimpleNamespace
        from unittest.mock import patch

        from scripts.youtube_factory.visuals.ai_fallback import AIImageProvider

        api = FakeImageAPI()
        cfg = {"enabled": True, "model": "m", "estimated_cost_per_image": 0.1, "quality": "medium", "size": "1536x1024", "max_images_per_project": 5,
               "max_cost_per_project": 1.0, "pricing_per_million_tokens": {"text_input": 5, "image_input": 8, "image_output": 30}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            ref = Path(tmp) / "ref.png"
            ref.write_bytes(png_bytes("orange"))
            prov = AIImageProvider(cfg, transport=api)
            proj = SimpleNamespace(slug="p")
            prov.generate_image("a scene", project=proj, scene_id="s1", dest=Path(tmp) / "a.png", used_images=0, used_cost=0, run_budget=1)
            c = prov.generate_image("a scene", project=proj, scene_id="s2", dest=Path(tmp) / "b.png", used_images=1, used_cost=0.03, run_budget=1,
                                    reference_images=[ref])
        self.assertTrue(api.calls[0]["url"].endswith("/images/generations"))
        self.assertEqual(api.calls[0]["content_type"], "application/json")
        self.assertTrue(api.calls[1]["url"].endswith("/images/edits"))
        self.assertTrue(api.calls[1]["content_type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="image[]"; filename="ref.png"', api.calls[1]["data"])
        self.assertIn(png_bytes("orange"), api.calls[1]["data"])
        self.assertEqual(len(c.raw_metadata["reference_images"]), 1)

    def test_character_prompt_and_scene_choice(self) -> None:
        from scripts.youtube_factory.visuals.ai_plan import NO_CHARACTER_PURPOSES, character_prompt

        p = character_prompt("a person reading at a desk", {"name": "Pip", "description": "a small green robot"})
        self.assertIn("Pip, a small green robot", p)
        self.assertTrue(p.endswith("a person reading at a desk"))
        self.assertIn("data/statistic", NO_CHARACTER_PURPOSES)


class DirectorTests(unittest.TestCase):
    class FakeLLM:
        def __init__(self, answer: dict[str, Any]) -> None:
            self.answer, self.prompts = answer, []

        def generate_json(self, system: str, prompt: str, *, purpose: str, max_tokens: int, validator: Any) -> Any:
            self.prompts.append(prompt)
            assert not validator(self.answer), validator(self.answer)
            return self.answer

    def test_only_unnamed_scenes_get_directions(self) -> None:
        from types import SimpleNamespace

        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.visuals.director import DIRECTED_SOURCE, direct, validate

        plan = {"scenes": [
            {"scene_id": "scene_001", "narration": "Training data teaches the model.", "subject_source": "narration word pairs (no profile vocabulary match)",
             "allow_text_only": False, "purpose": "process", "must_not_show": [], "evidence_sensitive": False, "search_queries": ["together training"]},
            {"scene_id": "scene_002", "narration": "Check the brake rotor.", "subject_source": "scene narration", "allow_text_only": False,
             "purpose": "physical_component", "must_not_show": [], "evidence_sensitive": True, "search_queries": ["brake rotor close up"]},
            {"scene_id": "scene_003", "narration": "Thanks for watching.", "subject_source": "topic", "allow_text_only": True, "purpose": "summary",
             "must_not_show": [], "evidence_sensitive": False, "search_queries": []},
        ]}
        llm = self.FakeLLM({"scenes": [{"scene_id": "scene_001", "subject": "Data Center Servers!", "queries": ["server racks", "data center", "server racks"],
                                        "image_idea": "Rows of glowing server racks in a data center."}]})
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(Path(tmp), "p")
            project.dir.mkdir(parents=True)
            project.write("topic.json", {"question": "How does AI work?"})
            r = direct(SimpleNamespace(root=Path(tmp)), project, plan, client=llm)
            self.assertTrue((project.dir / "visuals" / "visual_plan.json").is_file())
        self.assertEqual(r["directed"], ["scene_001"])
        self.assertNotIn("brake rotor", llm.prompts[0])          # profile-vocabulary scenes are never sent
        s1, s2 = plan["scenes"][0], plan["scenes"][1]
        self.assertEqual(s1["subjects"], ["data center servers"])
        self.assertEqual(s1["search_queries"], ["server racks", "data center"])
        self.assertEqual(s1["subject_source"], DIRECTED_SOURCE)
        self.assertIn("glowing server racks", s1["ai_prompt"])
        self.assertEqual(s1["visual_goal"], "Rows of glowing server racks in a data center.")   # so the AI planner can pick the scene
        self.assertEqual(s2["search_queries"], ["brake rotor close up"])
        self.assertNotIn("visual_goal", s2)
        self.assertTrue(validate({"scenes": [{"scene_id": "scene_001", "subject": "", "queries": []}]}, ["scene_001", "scene_009"]))
        self.assertEqual(s1["subject_aliases"], {"data center servers": ["data center servers", "server racks", "data center"]})

    def test_off_topic_vocabulary_scenes_are_directed_and_lose_repair_cues(self) -> None:
        """2026-11-11: "fastest production car" matched the brake-repair vocabulary (torque -> lug nuts) and got no pictures."""
        from types import SimpleNamespace

        from scripts.youtube_factory.phase3.project import Project
        from scripts.youtube_factory.visuals.director import direct, needs_direction

        car = {"scene_id": "scene_001", "narration": "Its engine makes 1,600 lb-ft of torque.", "subject_source": "scene narration", "subjects": ["lug nut"],
               "allow_text_only": False, "purpose": "process", "must_not_show": [], "evidence_sensitive": False, "search_queries": ["torque wrench lug nuts"],
               "action_cues": ["lug_torque"], "action_prefer": ["lug nut"], "action_primary_prefer": ["lug nut"], "visual_goal": "tightening wheel lug nuts",
               "visual_goal_query": "torque wrench lug nuts car wheel"}
        self.assertTrue(needs_direction(car, "What is the fastest production car?"))
        self.assertFalse(needs_direction({**car, "subjects": ["brake rotor"]}, "Why do brake rotors warp?"))
        llm = self.FakeLLM({"scenes": [{"scene_id": "scene_001", "subject": "hypercar engine", "queries": ["hypercar engine", "supercar engine bay"],
                                        "image_idea": "A hypercar's exposed engine bay."}]})
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(Path(tmp), "p")
            project.dir.mkdir(parents=True)
            project.write("topic.json", {"question": "What is the fastest production car?"})
            plan = {"scenes": [car]}
            self.assertEqual(direct(SimpleNamespace(root=Path(tmp)), project, plan, client=llm)["directed"], ["scene_001"])
        self.assertEqual(car["search_queries"], ["hypercar engine", "supercar engine bay"])
        self.assertEqual((car["action_prefer"], car["visual_goal_query"]), ([], ""))
        self.assertEqual(car["visual_goal"], "A hypercar's exposed engine bay.")

    def test_supercar_photos_are_on_topic_in_a_supercar_video(self) -> None:
        from scripts.youtube_factory.visuals.models import load_policy
        from scripts.youtube_factory.visuals.selector import curation_flags

        policy = load_policy(Path(__file__).resolve().parents[1])
        tags = "ferrari sports car supercar racing"
        self.assertEqual(set(curation_flags(tags, "", policy)), {"PROMINENT_BRAND", "PRODUCT_SHOWCAR", "MODIFIED_RACING_PART"})  # a brake video
        video = "The fastest production car ever sold. Ferrari and others chased its top speed."
        self.assertEqual(curation_flags(tags, "", policy, video_text=video), [])
        self.assertIn("PROMINENT_BRAND", curation_flags("porsche car", "", policy, video_text=video))  # a brand the video never names

    def test_only_queries_sharing_a_subject_word_vouch_for_relevance(self) -> None:
        """Production: "stone transport river" stood in for "nile cargo boat" and a Massachusetts stone bridge scored relevance 1.0."""
        from scripts.youtube_factory.visuals.director import anchored

        self.assertFalse(anchored("stone transport river", "nile cargo boat"))
        self.assertTrue(anchored("ancient nile cargo boat", "nile cargo boat"))
        self.assertTrue(anchored("pyramids desert landscape", "egyptian pyramid"))   # plural matches singular
        self.assertFalse(anchored("ancient geometry tools", "ancient step pyramid"))  # "ancient" alone is not the subject


class ProduceVisualsTests(unittest.TestCase):
    """The visuals step never stops a video: unapprovable scenes fall back to text cards; an outage renders text-only."""

    def _project(self, tmp: str) -> Any:
        from scripts.youtube_factory.phase3.project import Project

        p = Project(Path(tmp), "p")
        (p.dir / "visuals").mkdir(parents=True)
        return p

    def test_blocked_scenes_drop_to_text_and_the_rest_is_approved(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from saas import jobs as J

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            sel = {"scenes": [{"scene_id": "scene_001", "selected": {"origin": "web"}}, {"scene_id": "scene_002", "selected": {"origin": "web"}}]}
            (project.dir / "visuals" / "selection_report.json").write_text(json.dumps(sel), encoding="utf-8")
            calls = []

            def approve(root: Any, slug: str, policy: Any, events: Any, **kw: Any) -> dict[str, Any]:
                calls.append(slug)
                cur = json.loads((project.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
                if cur["scenes"][1]["selected"]:
                    return {"approved": False, "reasons": ["scene_002: weak narration/action match"], "reason": "x"}
                return {"approved": True}

            with patch("scripts.youtube_factory.visuals.search.gather"), patch("scripts.youtube_factory.visuals.planner.write_plan", return_value={"scenes": []}), \
                    patch("scripts.youtube_factory.visuals.director.direct", return_value={"directed": [], "usd": 0.0}), \
                    patch("scripts.youtube_factory.visuals.manifest.write_manifest"):
                r = J.produce_visuals(SimpleNamespace(root=Path(tmp)), project, {}, None, ai_budget=0.0, approve=approve, progress=lambda m: None)
            self.assertEqual(r, {"approved": True, "dropped": ["scene_002"]})
            cur = json.loads((project.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
            self.assertIsNone(cur["scenes"][1]["selected"])
            self.assertTrue(cur["scenes"][1]["fallback"].startswith("text fallback"))
            self.assertEqual(len(calls), 2)

    def test_stock_outage_renders_text_only_and_is_not_retried(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from saas import jobs as J

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            with patch("scripts.youtube_factory.visuals.search.gather", side_effect=OSError("network down")), \
                    patch("scripts.youtube_factory.visuals.planner.write_plan", side_effect=OSError("x")):
                r = J.produce_visuals(SimpleNamespace(root=Path(tmp)), project, {}, None, ai_budget=0.0, approve=lambda *a, **k: {}, progress=lambda m: None)
            self.assertFalse(r["approved"])
            self.assertFalse((project.dir / "visuals").exists())
            self.assertTrue((project.dir / "visuals_unused").is_dir())   # the render hook skips visuals from now on

    def test_ai_failure_keeps_the_stock_visuals(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from saas import jobs as J

        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            seen = {}

            def failing_generate(*_a: Any, **kw: Any) -> None:
                seen.update(kw)
                raise RuntimeError("HTTP 500")

            with patch("scripts.youtube_factory.visuals.search.gather"), patch("scripts.youtube_factory.visuals.planner.write_plan", return_value={"scenes": []}), \
                    patch("scripts.youtube_factory.visuals.director.direct", return_value={"directed": [], "usd": 0.0}), \
                    patch("scripts.youtube_factory.visuals.ai_plan.generate", side_effect=failing_generate):
                r = J.produce_visuals(SimpleNamespace(root=Path(tmp)), project, {}, None, ai_budget=1.4, approve=lambda *a, **k: {"approved": True},
                                      progress=lambda m: None, character={"name": "Pip"})
            self.assertEqual(r, {"approved": True, "dropped": []})
            self.assertEqual(seen["character"], {"name": "Pip"})
            self.assertEqual(seen["budget"], 1.4)


class CharacterApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv(flags={"ai_characters": True})
        self.api = FakeImageAPI()
        self.env.platform.image_transport = self.api
        import os

        self._key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "sk-test"
        self.c = self.env.signup("pro@example.com")
        self.ws = self.env.workspace_id(self.c)

    def tearDown(self) -> None:
        import os

        if self._key is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = self._key
        self.env.close()

    def _work(self) -> None:
        from saas.jobs import Worker

        Worker(self.env.platform).run_once()

    def test_only_pro_can_create_characters(self) -> None:
        self.env.set_plan(self.ws, "creator")
        body = self.c.get("/api/characters").json()
        self.assertFalse(body["allowed"])
        self.assertIn("Pro", body["reason"])
        self.assertEqual(self.c.post("/api/characters", json={"name": "Pip", "description": "a small green robot teacher"}).status_code, 403)

    def test_feature_flag_off_blocks_characters(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.env.platform.settings.flags["ai_characters"] = False
        self.assertEqual(self.c.post("/api/characters", json={"name": "Pip", "description": "a small green robot teacher"}).status_code, 403)

    def test_draw_character_and_use_it_in_a_topic(self) -> None:
        from sqlalchemy import select

        from saas.models import Asset, GenerationJob, UsageLedger

        self.env.set_plan(self.ws, "pro")
        r = self.c.post("/api/characters", json={"name": "Pip", "description": "a small green robot teacher", "style": "cartoon"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["status"], "drawing")
        cid = r.json()["id"]
        usage_before = self.c.get("/api/workspace").json()["usage"]["videoCreditsRemaining"]
        self._work()
        ch = self.c.get("/api/characters").json()["characters"][0]
        self.assertEqual(ch["status"], "ready")
        self.assertTrue(ch["imageUrl"].startswith("/api/files/"))
        self.assertEqual(self.c.get(ch["imageUrl"]).content, png_bytes())
        self.assertTrue(self.api.calls[0]["url"].endswith("/images/generations"))
        self.assertIn(b"Pip", self.api.calls[0]["data"])
        self.assertEqual(self.c.get("/api/workspace").json()["usage"]["videoCreditsRemaining"], usage_before)   # never a video credit
        with self.env.platform.db.session() as s:
            job = s.scalar(select(GenerationJob).where(GenerationJob.kind == "character"))
            self.assertEqual(job.state, "READY")
            cost = s.scalar(select(UsageLedger).where(UsageLedger.job_id == job.id, UsageLedger.event_type == "PLATFORM_COST"))
            self.assertGreater(cost.cost_usd, 0)
            self.assertEqual(set(cost.cost_breakdown), {"ai_image"})
            self.assertEqual(s.scalar(select(Asset.kind).where(Asset.id == s.scalar(select(Asset.id).where(Asset.kind == "character")))), "character")
        t = self.c.post("/api/topics", json={"title": "How do rainbows form in the sky?", "characterId": cid})
        self.assertEqual(t.status_code, 201, t.text)
        self.assertEqual(t.json()["characterId"], cid)
        self.assertEqual(self.c.delete(f"/api/characters/{cid}").status_code, 200)
        self.assertIsNone(self.c.get("/api/topics").json()[0]["characterId"])
        self.assertEqual(self.c.get("/api/characters").json()["characters"], [])

    def test_refused_drawing_marks_the_character_failed(self) -> None:
        self.env.set_plan(self.ws, "pro")
        self.api.status = 400
        self.c.post("/api/characters", json={"name": "Pip", "description": "a small green robot teacher"})
        self._work()
        ch = self.c.get("/api/characters").json()["characters"][0]
        self.assertEqual(ch["status"], "failed")
        self.assertIn("refused", ch["message"])
        self.assertEqual(self.c.post(f"/api/characters/{ch['id']}/redraw").json()["status"], "drawing")

    def test_another_workspaces_character_cannot_be_used(self) -> None:
        self.env.set_plan(self.ws, "pro")
        cid = self.c.post("/api/characters", json={"name": "Pip", "description": "a small green robot teacher"}).json()["id"]
        other = self.env.signup("other@example.com", workspace="Other")
        self.env.set_plan(self.env.workspace_id(other), "pro")
        self.assertEqual(other.post("/api/topics", json={"title": "How do rainbows form in the sky?", "characterId": cid}).status_code, 404)
        self.assertEqual(other.delete(f"/api/characters/{cid}").status_code, 404)

    def test_character_limit(self) -> None:
        from saas.characters import MAX_CHARACTERS

        self.env.set_plan(self.ws, "pro")
        for i in range(MAX_CHARACTERS):
            self.assertEqual(self.c.post("/api/characters", json={"name": f"Pip {i}", "description": "a small green robot teacher"}).status_code, 201)
        self.assertEqual(self.c.post("/api/characters", json={"name": "One more", "description": "a small green robot teacher"}).status_code, 409)

    def test_saving_the_same_topic_twice_keeps_one(self) -> None:
        body = {"title": "How do  solar panels work", "domain": "general_education", "notes": ""}
        first = self.c.post("/api/topics", json=body).json()
        second = self.c.post("/api/topics", json={**body, "title": "How do solar panels work"}).json()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len([t for t in self.c.get("/api/topics").json() if t["title"] == "How do solar panels work"]), 1)

    def test_pictures_from_the_files_host_are_allowed(self) -> None:
        from dataclasses import replace

        from fastapi.testclient import TestClient

        from saas.web import create_app

        self.env.platform.settings = replace(self.env.settings, s3_endpoint="http://s3:8333", s3_public_endpoint="https://files.app.test/bucket")
        csp = TestClient(create_app(self.env.platform), base_url="https://app.test").get("/health").headers["Content-Security-Policy"]
        img = next(d for d in csp.split(";") if d.strip().startswith("img-src"))
        self.assertIn("https://files.app.test", img.split())
        self.assertNotIn("http://s3:8333", csp)


if __name__ == "__main__":
    unittest.main()
