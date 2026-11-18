"""2026-11-17: a small vision call looks at each stock pick before it is used (wrong car, watermark, unrelated picture).

The check only rejects. When it cannot run, the tag-based pick stands exactly as before.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PIL import Image  # noqa: E402

from scripts.youtube_factory.visuals.models import Candidate  # noqa: E402


class FakeLLM:
    def __init__(self, answers: list[Any]):
        self.answers, self.calls = list(answers), []

    def generate_json(self, system, prompt, *, purpose, max_tokens, validator, repairs, images):
        self.calls.append({"prompt": prompt, "images": images})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        assert not validator(a)
        return a


class CheckerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.project = SimpleNamespace(dir=self.tmp, slug="p")
        self.img = self.tmp / "pic.jpg"
        Image.new("RGB", (1600, 900), (200, 30, 30)).save(self.img)
        self.scene = {"scene_id": "scene_001", "narration": "The S550 moved to independent rear suspension.", "subjects": ["mustang rear suspension"],
                      "broad_subjects": ["mustang"], "named_subject": "mustang"}
        self.cand = Candidate(provider="pixabay", provider_asset_id="42", media_type="image", title="red classic sports car")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def checker(self, answers, **kw):
        from scripts.youtube_factory.visuals.vision_check import VisionChecker

        return VisionChecker(SimpleNamespace(), self.project, client=FakeLLM(answers), topic="Why did the S550 Mustang switch to IRS?", **kw)

    def test_wrong_model_is_rejected_and_the_verdict_is_cached(self):
        vc = self.checker([{"shows_subject": True, "named_model_ok": False, "problems": [], "reason": "This is an AC Aceca, not a Mustang."}])
        v = vc(self.scene, self.cand, {"path": str(self.img)})
        self.assertIs(v["ok"], False)
        call = vc.llm.calls[0]
        self.assertIn("specific model: mustang", call["prompt"])
        self.assertTrue(call["images"][0].startswith("data:image/jpeg;base64,"))
        again = vc(self.scene, self.cand, {"path": str(self.img)})   # no second paid call
        self.assertEqual((again["ok"], again["cached"], len(vc.llm.calls)), (False, True, 1))
        self.assertIn("scene_001|pixabay:42", json.loads((self.tmp / "visuals" / "vision_checks.json").read_text(encoding="utf-8")))

    def test_watermark_or_unrelated_rejects_but_minor_problems_do_not(self):
        vc = self.checker([{"shows_subject": True, "named_model_ok": True, "problems": ["watermark"], "reason": "stock watermark"},
                           {"shows_subject": True, "named_model_ok": True, "problems": ["large text"], "reason": "a caption"}])
        self.assertIs(vc(self.scene, self.cand, {"path": str(self.img)})["ok"], False)
        other = Candidate(provider="pixabay", provider_asset_id="43", media_type="image", title="ford mustang")
        self.assertIs(vc(self.scene, other, {"path": str(self.img)})["ok"], True)

    def test_when_the_check_cannot_run_the_pick_stands(self):
        from scripts.youtube_factory.phase3.llm import BudgetExceeded

        vc = self.checker([BudgetExceeded("Paid call refused before sending: run cap")])
        v = vc(self.scene, self.cand, {"path": str(self.img)})
        self.assertIsNone(v["ok"])
        self.assertIn("budget", vc.disabled)
        self.assertIsNone(vc(self.scene, Candidate(provider="pixabay", provider_asset_id="9", media_type="image"), {"path": str(self.img)})["ok"])
        self.assertEqual(len(vc.llm.calls), 1)   # nothing more is tried once the budget is used up
        self.assertIsNone(self.checker([], max_checks=0)(self.scene, self.cand, {"path": str(self.img)})["ok"])
        self.assertIsNone(self.checker([])(self.scene, self.cand, {"path": str(self.tmp / "missing.jpg")})["ok"])

    def test_repeated_errors_switch_the_check_off(self):
        vc = self.checker([RuntimeError("400 model does not support images")] * 3)
        for i in range(5):
            self.assertIsNone(vc(self.scene, Candidate(provider="pixabay", provider_asset_id=str(i), media_type="image"), {"path": str(self.img)})["ok"])
        self.assertEqual(len(vc.llm.calls), 3)
        self.assertIn("off after 3 failed calls", vc.disabled)

    def test_non_openai_providers_skip_the_check(self):
        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.visuals.vision_check import VisionChecker

        vc = VisionChecker(Settings(root=self.tmp, llm_provider="ollama"), self.project)
        self.assertIn("openai_compatible", vc.disabled)
        self.assertIsNone(vc(self.scene, self.cand, {"path": str(self.img)})["ok"])


class ImageRequestTests(unittest.TestCase):
    def test_images_are_sent_as_low_detail_parts_and_counted_in_the_guard(self):
        from scripts.youtube_factory.phase3 import llm as L
        from scripts.youtube_factory.phase3.config import Settings

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        s = Settings(root=tmp, llm_provider="openai_compatible", llm_model="gpt-5.6-luna", openai_api_key="k", paid_api_enabled=True, max_spend_usd=5.0,
                     price_input_per_mtok=1.0, price_output_per_mtok=4.0)
        client = L.LLMClient(s, run_budget=L.RunBudget(cap_usd=1.0))
        sent: dict[str, Any] = {}

        def fake_post(url, payload, **kw):
            sent.update(payload)
            return {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 120, "completion_tokens": 5}}

        with mock.patch.object(L, "post_json", fake_post), mock.patch.object(client, "_guard", wraps=client._guard) as guard:
            client.generate("sys", "look", purpose="t", images=["data:image/jpeg;base64,AAAA"])
        parts = sent["messages"][1]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "look"})
        self.assertEqual(parts[1]["image_url"], {"url": "data:image/jpeg;base64,AAAA", "detail": "low"})
        self.assertGreaterEqual(guard.call_args.args[0], L.IMAGE_TOKEN_ESTIMATE)
        with mock.patch.object(L, "post_json", fake_post):
            client.generate("sys", "plain", purpose="t")
        self.assertEqual(sent["messages"][1]["content"], "plain")   # no images: the request is unchanged


class GatherVerifyTests(unittest.TestCase):
    def setUp(self):
        from test_phase10 import make_root

        from scripts.youtube_factory.phase3.config import Settings
        from scripts.youtube_factory.phase3.project import Project

        self.root = make_root()
        self.s = Settings(root=self.root)
        self.p = Project(self.root, "x")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_gather(self, verify=None):
        from test_phase10 import FakeNet

        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        r = gather(self.s, self.p, web=True, local=False, transport=FakeNet(), progress=lambda m: None, videos=False, verify=verify)
        return {s["scene_id"]: s for s in r["selection"]["scenes"]}

    def picks(self, sel):
        return {k: (v["selected"] or {}).get("provider_asset_id") for k, v in sel.items()}

    def test_a_check_that_cannot_run_changes_nothing(self):
        base = self.picks(self.run_gather())
        self.assertEqual(self.picks(self.run_gather(lambda s, c, info: {"ok": None, "reason": "offline"})), base)

    def test_a_rejected_pick_moves_on_and_rejecting_everything_leaves_no_stock(self):
        base = self.run_gather()
        first = next(k for k, v in base.items() if v["selected"])
        bad = base[first]["selected"]["provider_asset_id"]

        def verify(s, c, info):
            return {"ok": c.provider_asset_id != bad or s["scene_id"] != first, "reason": "wrong subject"}

        sel = self.run_gather(verify)
        self.assertNotEqual((sel[first]["selected"] or {}).get("provider_asset_id"), bad)
        rejected = [c for c in sel[first]["candidates"] if (c.get("vision") or {}).get("ok") is False]
        self.assertTrue(rejected and "vision check: wrong subject" in rejected[0]["final"]["notes"])
        none = self.run_gather(lambda s, c, info: {"ok": False, "reason": "no"})
        self.assertFalse([k for k, v in none.items() if v["selected"]])


if __name__ == "__main__":
    unittest.main()
