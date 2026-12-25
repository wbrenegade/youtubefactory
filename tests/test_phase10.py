"""Phase 10 visual-media engine. Offline: fake transports, synthetic images, a locally generated clip. No paid calls, no network."""

from __future__ import annotations

import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402
from scripts.youtube_factory.visuals import licensing, motion  # noqa: E402
from scripts.youtube_factory.visuals.ai_fallback import AIGenerationRefused, AIImageProvider, generate_video  # noqa: E402
from scripts.youtube_factory.visuals.compositor import fit_plan, media_runtime_class  # noqa: E402
from scripts.youtube_factory.visuals.models import Candidate, load_policy  # noqa: E402
from scripts.youtube_factory.visuals.planner import build_plan  # noqa: E402
from scripts.youtube_factory.visuals.providers import StockProvider, WikimediaCommonsProvider  # noqa: E402
from scripts.youtube_factory.visuals.visual_qc import compute  # noqa: E402

POLICY = load_policy(ROOT)
POLICY["providers"]["ai_image"]["enabled"] = False  # hermetic: never the live paid AI config
BRAKE = "why_does_my_car_shake_when_braking"


def img_bytes(seed: int, size=(1920, 1080), fmt="JPEG") -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", size, tuple(rnd.randrange(256) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        d.ellipse((x, y, x + rnd.randrange(80, 500), y + rnd.randrange(80, 500)), fill=tuple(rnd.randrange(256) for _ in range(3)))
    b = io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


def page(pid, title, lic, artist="Jane Doe", w=1920, h=1080, mime="image/jpeg", attr=None, restrictions=""):
    em = {"LicenseShortName": {"value": lic}, "Artist": {"value": f"<a href='x'>{artist}</a>"}, "ImageDescription": {"value": title}}
    if attr is not None:
        em["AttributionRequired"] = {"value": attr}
    if restrictions:
        em["Restrictions"] = {"value": restrictions}
    return {"pageid": pid, "index": pid, "title": f"File:{title}.jpg",
            "imageinfo": [{"url": f"https://upload.example/{pid}.jpg", "thumburl": f"https://upload.example/{pid}_thumb.jpg", "descriptionurl": f"https://commons.example/{pid}",
                           "width": w, "height": h, "thumbwidth": w, "thumbheight": h, "mime": mime, "extmetadata": em}]}


PAGES = [page(1, "Disc brake rotor close up", "CC0"), page(2, "Brake caliper and rotor detail", "CC BY 4.0", attr="true"),
         page(3, "Brake rotor noncommercial", "CC BY-NC 2.0"), page(4, "Brake rotor unknown rights", ""),
         page(5, "Brake rotor share alike", "CC BY-SA 4.0", attr="true"), page(6, "Brake rotor logo watermark", "CC0"),
         page(7, "Disc brake rotor same image", "CC0")]


class FakeNet:
    """Fake HTTP transport: Wikimedia API -> fixture pages; upload URLs -> synthetic images. Records every URL."""

    def __init__(self, pages=PAGES, fail_api=False, same=(1, 7)):
        self.pages, self.fail_api, self.same, self.urls = pages, fail_api, same, []

    def __call__(self, url, data=None, headers=None, timeout=30.0, retries=3, backoff=1.5):
        self.urls.append(url)
        if "api.php" in url:
            if self.fail_api:
                return 503, {}, b"down"
            return 200, {"content-type": "application/json"}, json.dumps({"query": {"pages": {str(p["pageid"]): p for p in self.pages}}}).encode()
        pid = int(url.rsplit("/", 1)[1].split("_")[0].split(".")[0])
        seed = self.same[0] if pid in self.same else pid
        return 200, {"Content-Type": "image/jpeg"}, img_bytes(seed)


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp())
    for d in ("profiles", "data", "themes", "content"):
        if (ROOT / d).exists():
            shutil.copytree(ROOT / d, tmp / d)
    vp = tmp / "data" / "visual_policy.json"  # no politeness pacing against the fake transport
    pol = json.loads(vp.read_text(encoding="utf-8"))
    pol["providers"]["wikimedia"].update(min_interval_seconds=0, download_interval_seconds=0)
    pol["providers"]["ai_image"]["enabled"] = False  # hermetic: tests opt in to (fake) AI explicitly; never the live paid config
    vp.write_text(json.dumps(pol), encoding="utf-8")
    pdir = tmp / "projects" / "x"
    pdir.mkdir(parents=True)
    scenes = [
        {"id": "scene_001", "narration": "As the rotor passes through the caliper, thickness variation moves the caliper piston.", "claim_ids": ["C1"],
         "chapter": {"index": 1, "title": "How Pulsation Reaches You", "kind": "mechanism"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 10.0},
        {"id": "scene_002", "narration": "Inspect the brake rotor and the brake caliper before deciding what to replace.", "claim_ids": ["C2"],
         "chapter": {"index": 2, "title": "Diagnose It in Order", "kind": "diagnosis"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 12.0},
        {"id": "scene_003", "narration": "Brake pedal pulsation is often misdiagnosed as a warped rotor.", "claim_ids": ["C3"],
         "chapter": {"index": 3, "title": "Do Not Assume Warped Rotors", "kind": "misconception"}, "visual": {"type": "flow"}, "visual_type": "flow", "estimated_seconds": 8.0},
        {"id": "scene_004", "narration": "So, why does it shake?", "claim_ids": [],
         "chapter": {"index": 4, "title": "Measure Before Replacing", "kind": "ending"}, "visual": {"type": "callout"}, "visual_type": "callout", "estimated_seconds": 4.0},
    ]
    (pdir / "storyboard.json").write_text(json.dumps({"topic": "Why does my car shake when braking?", "scenes": scenes}), encoding="utf-8")
    (pdir / "topic.json").write_text(json.dumps({"domain": "automotive", "idea": "Why does my car shake when braking?", "question": "Why does my car shake when braking?"}), encoding="utf-8")
    (pdir / "script.json").write_text(json.dumps({"sections": []}), encoding="utf-8")
    return tmp


class PlannerTests(unittest.TestCase):
    def test_brake_plan_is_deterministic_and_safe(self):
        p = Project(ROOT, BRAKE)
        a, b = build_plan(ROOT, p), build_plan(ROOT, p)
        strip = lambda pl: [{k: v for k, v in s.items()} for s in pl["scenes"]]  # noqa: E731
        self.assertEqual(strip(a), strip(b))
        for s in a["scenes"]:
            self.assertTrue(2 <= len(s["search_queries"]) <= 5, s["scene_id"])
            self.assertFalse([q for q in s["search_queries"] if "warp" in q.lower()], s["scene_id"])
            self.assertNotRegex(s["ai_prompt"], r"\d+(\.\d+)?\s*(mm|inch|degrees|%)")  # no specs invented
            self.assertIn(s["purpose"], ("symptom_example", "physical_component", "mechanical_explanation", "diagnostic_action", "comparison", "misconception",
                                         "process", "environment", "historical_context", "scientific_concept", "technology_concept", "location", "data/statistic",
                                         "summary", "warning", "transition"))
        mis = [s for s in a["scenes"] if s["purpose"] == "misconception"]
        self.assertTrue(mis and all("warped" in s["must_not_show"] for s in mis))
        self.assertTrue(all(s["evidence_sensitive"] for s in mis))
        self.assertEqual(len(a["editorial_rules"]), 1)
        self.assertEqual([s["scene_id"] for s in a["scenes"]], [s["id"] for s in p.read("storyboard.json")["scenes"]])

    def test_plan_has_no_new_claims(self):
        a = build_plan(ROOT, Project(ROOT, BRAKE))
        for s in a["scenes"]:
            self.assertEqual(s["narration"], next(x["narration"] for x in Project(ROOT, BRAKE).read("storyboard.json")["scenes"] if x["id"] == s["scene_id"]))
            self.assertIn("Do not depict damage", s["ai_prompt"]) if s["evidence_sensitive"] else None
            self.assertIn("no", s["ai_prompt"].lower())

    def test_non_automotive_plan(self):
        a = build_plan(ROOT, Project(ROOT, "why_does_wi_fi_get_slower_at_night"))  # in memory only; the protected project is not written
        words = " ".join(q for s in a["scenes"] for q in s["search_queries"]).lower()
        for w in ("brake", "rotor", "car ", "mechanic"):
            self.assertNotIn(w, words)
        self.assertFalse((ROOT / "projects" / "why_does_wi_fi_get_slower_at_night" / "visuals").exists())


class LicensingTests(unittest.TestCase):
    def cand(self, lic, **kw):
        return Candidate(provider="wikimedia", provider_asset_id="1", media_type="image", source_page_url="https://x", license_name=lic, creator=kw.pop("creator", "A"), **kw)

    def test_rights_table(self):
        cases = {"CC0": "approved", "Public domain": "approved", "CC BY 4.0": "needs_attribution", "CC BY-SA 4.0": "human_review",
                 "CC BY-NC 2.0": "rejected", "CC BY-ND 4.0": "rejected", "All rights reserved": "rejected", "": "human_review", "Some custom license": "human_review"}
        for lic, want in cases.items():
            self.assertEqual(licensing.classify(self.cand(lic), POLICY)["status"], want, lic)

    def test_downloadable_is_not_evidence_and_contradictions_go_to_review(self):
        self.assertEqual(licensing.classify(self.cand("CC0", commercial_use_status="not_allowed"), POLICY)["status"], "human_review")
        self.assertEqual(licensing.classify(self.cand("CC0", restrictions=["trademarked"]), POLICY)["status"], "human_review")
        nosrc = Candidate(provider="wikimedia", provider_asset_id="1", media_type="image", license_name="CC0")
        self.assertEqual(licensing.classify(nosrc, POLICY)["status"], "human_review")
        self.assertEqual(licensing.classify(self.cand("CC BY 4.0", creator=""), POLICY)["status"], "human_review")


class ProviderTests(unittest.TestCase):
    def test_wikimedia_parse(self):
        p = WikimediaCommonsProvider(POLICY["providers"]["wikimedia"], transport=FakeNet())
        p.policy = POLICY
        res = p.search_images("brake rotor")
        self.assertEqual(len(res), 7)
        c = res[1]
        self.assertEqual((c.license_name, c.creator, c.attribution_required, c.commercial_use_status), ("CC BY 4.0", "Jane Doe", True, "allowed"))
        self.assertTrue(c.download_url.endswith("_thumb.jpg"))

    def test_stock_unavailable_without_key_and_review_without_declaration(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("PEXELS_API_KEY", None)
            self.assertFalse(StockProvider(POLICY["providers"]["stock"]).available()[0])
        s = StockProvider(POLICY["providers"]["stock"])
        c = s.parse_images({"photos": [{"id": 9, "url": "https://stock/9", "alt": "brake rotor", "width": 1920, "height": 1080, "photographer": "P",
                                        "src": {"large2x": "https://stock/9.jpg"}}]})[0]
        self.assertEqual(licensing.classify(c, POLICY)["status"], "human_review")


class GatherTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.s = Settings(root=self.root)
        self.p = Project(self.root, "x")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_gather(self, net, **kw):
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        return gather(self.s, self.p, web=True, local=kw.pop("local", False), transport=net, progress=lambda m: None, **kw)

    def test_selection_rights_attribution_and_duplicates(self):
        net = FakeNet()
        r = self.run_gather(net, videos=False)
        sel = {s["scene_id"]: s for s in r["selection"]["scenes"]}
        chosen = {k: (v["selected"] or {}).get("provider_asset_id") for k, v in sel.items()}
        for k, v in sel.items():
            if v["selected"]:
                self.assertIn(v["selected"]["rights"]["status"], ("approved", "needs_attribution"))
                self.assertNotIn(v["selected"]["provider_asset_id"], ("3", "4", "5", "6"))
        self.assertNotEqual(chosen["scene_001"], chosen["scene_002"])  # no same image in adjacent scenes
        self.assertFalse({chosen["scene_001"], chosen["scene_002"]} == {"1", "7"})  # 1 and 7 are identical pixels
        self.assertEqual(sel["scene_004"]["purpose"], "transition")  # closing question: text-first allowed
        self.assertTrue(all("near-duplicate" in " ".join(c["final"]["reasons"]) for c in sel["scene_004"]["candidates"] if c.get("final")))
        self.assertEqual(sel["scene_003"]["fallback"], "existing motion_graphic (flow)")  # no distinct asset left: existing graphic, not text
        self.assertTrue(any(k.endswith(":5") for k in sel["scene_001"]["human_review"]))
        reasons = " ".join(" ".join(c["prescore"]["reasons"]) for c in sel["scene_001"]["candidates"])
        self.assertIn("rights rejected", reasons)
        self.assertIn("watermark/logo", reasons)
        att = (self.root / "projects" / "x" / "visuals" / "ATTRIBUTION.txt").read_text(encoding="utf-8")
        if any(v["selected"] and v["selected"]["rights"]["status"] == "needs_attribution" for v in sel.values()):
            self.assertIn("Jane Doe", att)
        man = json.loads((self.root / "projects" / "x" / "visuals" / "asset_manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(all(a["sha256"] and a["source_page_url"] and a["license_name"] for a in man["assets"]))
        downloads = [u for u in net.urls if "upload.example" in u]
        self.assertFalse([u for u in downloads if any(f"/{i}" in u for i in (3, 4, 5, 6))])  # never downloaded unusable rights
        n = len(net.urls)
        self.run_gather(net, videos=False)
        self.assertEqual(len([u for u in net.urls[n:] if "api.php" in u]), 0)  # cached: reruns make no API calls

    def test_provider_failure_continues(self):
        r = self.run_gather(FakeNet(fail_api=True), videos=False)
        self.assertTrue(r["selection"]["errors"])
        self.assertTrue(all(s["selected"] is None for s in r["selection"]["scenes"]))
        self.assertTrue(any("text fallback" in (s["fallback"] or "") or "existing" in (s["fallback"] or "") for s in r["selection"]["scenes"]))

    def test_local_library_sidecar(self):
        lib = self.root / "assets" / "library" / "brakes"
        lib.mkdir(parents=True)
        (lib / "rotor_closeup.jpg").write_bytes(img_bytes(42))
        (lib / "rotor_closeup.json").write_text(json.dumps({"license": "Owner photo", "creator": "Tyler", "commercial_use_status": "allowed",
                                                            "modification_status": "allowed", "tags": ["brake rotor", "rotor", "brake"]}), encoding="utf-8")
        (lib / "no_sidecar_rotor.jpg").write_bytes(img_bytes(43))
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        r = gather(self.s, self.p, web=False, local=True, progress=lambda m: None)
        picked = [s["selected"]["provider_asset_id"] for s in r["selection"]["scenes"] if s["selected"]]
        self.assertIn("brakes/rotor_closeup.jpg", picked)
        self.assertNotIn("brakes/no_sidecar_rotor.jpg", picked)  # unknown rights never auto-selected


class LiveRunRegressionTests(unittest.TestCase):
    """Cases seen in the first live Wikimedia run: unsafe, damage-implying and off-topic media must never be auto-selected."""

    def scene(self, narration="As the rotor passes through the caliper, thickness variation moves the caliper piston."):
        return {"scene_id": "scene_001", "narration": narration, "subjects": ["brake rotor", "brake caliper"], "duration": 10.0,
                "subject_aliases": {"brake rotor": ["brake rotor", "rotor", "brake disc"], "brake caliper": ["brake caliper", "caliper"]},
                "search_queries": ["car brake rotor close up", "brake rotor detail"], "must_not_show": ["warped"], "preferred_media": ["image", "video"]}

    def cand(self, title, desc="", tags=()):
        return Candidate(provider="wikimedia", provider_asset_id=title, media_type="image", source_page_url="https://x", title=title, description=desc,
                         tags=list(tags), width=1920, height=1080, license_name="CC0", creator="A", query="car brake rotor close up")

    def rate(self, c, scene=None):
        from scripts.youtube_factory.visuals.selector import score

        return score(c, licensing.classify(c, POLICY), None, scene or self.scene(), policy=POLICY, trust=0.8, used={}, prev_hashes=[])

    def test_sensitive_content_rejected(self):
        r = self.rate(self.cand("Bodycam Footage of Police Officers", "car steering wheel brake rotor visible"))
        self.assertTrue(r["rejected"])
        self.assertIn("sensitive content", " ".join(r["reasons"]))

    def test_damage_rejected_unless_narration_states_it(self):
        rusty = self.cand("Rusty brake disc seen on a car in a garage")
        self.assertIn("does not state", " ".join(self.rate(rusty)["reasons"]))
        ok = self.rate(rusty, self.scene("Rust on the hub mating surface is a leading cause of runout at the brake disc."))
        self.assertFalse([x for x in ok["reasons"] if "does not state" in x])

    def test_generic_words_are_not_relevance(self):
        r = self.rate(self.cand("Porsche 356 Carrera Cabriolet", "a classic car, close up detail"))
        self.assertTrue(r["rejected"])
        self.assertIn("none of the scene's subjects", " ".join(r["reasons"]))
        good = self.rate(self.cand("Disc brake rotor and caliper", "front brake rotor of a passenger car"))
        self.assertFalse(good["rejected"])

    def test_wrong_vehicle_context_and_description_only_matches_rejected(self):
        sc = dict(self.scene(), exclude_terms=["train", "amtrak", "bicycle"])
        self.assertIn("wrong context", " ".join(self.rate(self.cand("Amtrak Amfleet coach disk brakes and rotor"), sc)["reasons"]))
        self.assertTrue(self.rate(self.cand("1964 Morris Mini Cooper", "four-seat car with front disc brake rotor"))["rejected"])  # only the description mentions it

    def test_rate_limit_skips_provider_without_crashing(self):
        root = make_root()
        try:
            from scripts.youtube_factory.phase3.net import FetchError
            from scripts.youtube_factory.visuals.planner import write_plan
            from scripts.youtube_factory.visuals.search import gather

            def limited(url, **kw):
                raise FetchError(f"request failed after 3 attempts: {url}: HTTP Error 429: Too Many Requests")

            p = Project(root, "x")
            write_plan(root, p)
            r = gather(Settings(root=root), p, web=True, local=False, videos=False, transport=limited, progress=lambda m: None)
            self.assertTrue(any("rate limited" in e for e in r["selection"]["errors"]))
            self.assertEqual(len(r["selection"]["scenes"]), 4)  # the run finished every scene
        finally:
            shutil.rmtree(root, ignore_errors=True)


class MotionCropTests(unittest.TestCase):
    def test_motion_deterministic_and_not_repeated(self):
        scenes = [{"scene_id": f"scene_{i:03d}", "purpose": "process"} for i in range(1, 30)]
        a, b = motion.plan_motion(scenes), motion.plan_motion(scenes)
        self.assertEqual(a, b)
        seq = [a[s["scene_id"]] for s in scenes]
        self.assertFalse([i for i in range(1, len(seq)) if seq[i] == seq[i - 1]])
        for m in motion.MOVES:
            for p in (0, 0.5, 1):
                z, dx, dy = motion.window(m, p)
                self.assertTrue(1.0 <= z <= motion.MAX_ZOOM + 1e-9 and abs(dx) <= motion.MAX_PAN + 1e-9 and abs(dy) <= motion.MAX_PAN + 1e-9)

    def test_crop_policy(self):
        self.assertEqual(fit_plan(1920, 1080, 1728, 632)["mode"], "letterbox" if abs(1920 / 1080 - 1728 / 632) / (1728 / 632) > 0.3 else "cover")
        self.assertEqual(fit_plan(1080, 1920, 1728, 632)["mode"], "letterbox")
        self.assertEqual(fit_plan(2400, 900, 1728, 632)["mode"], "cover")


class MediaRuntimeTests(unittest.TestCase):
    def test_media_scene_renders_and_passes_layout_qc(self):
        from scripts.youtube_factory.narration import SentenceSpan
        from scripts.youtube_factory.phase3.workflow import render_content_for
        from scripts.youtube_factory.qc import QCReport, check_layout
        from scripts.youtube_factory.renderer_v2 import CAPTION_ZONE, LAYOUTS, SAFE, TOPBAR, SceneRuntime, build_background
        from scripts.youtube_factory.scenes_v2 import SceneTiming

        p = Project(ROOT, BRAKE)
        content = render_content_for(Settings(root=ROOT), p, p.read("storyboard.json"), video_id="t")
        tmp = Path(tempfile.mkdtemp())
        try:
            path = tmp / "a.jpg"
            path.write_bytes(img_bytes(5))
            scene = dict(content["scenes"][5], media={"kind": "image", "path": str(path), "motion": "push_in", "sha256": "x"})
            timing = SceneTiming(6.0, [SentenceSpan(0.0, 3.0, "First sentence here."), SentenceSpan(3.0, 6.0, "Second one here.")])
            rt = media_runtime_class()(content, scene, 5, len(content["scenes"]), timing)
            self.assertEqual(rt.layout, "focus")
            self.assertEqual(rt.report.stage_text, [])
            bg = build_background()
            f0, f1 = rt.render(0.2, bg), rt.render(5.5, bg)
            self.assertEqual(f0.size, (1920, 1080))
            self.assertNotEqual(f0.tobytes(), f1.tobytes())  # subtle motion
            rep = QCReport()
            check_layout(rep, [rt], 10, SAFE, LAYOUTS, CAPTION_ZONE, TOPBAR)
            self.assertEqual(rep.errors, [])
            plain = SceneRuntime(content, content["scenes"][5], 5, len(content["scenes"]), timing)  # scenes without media are untouched
            self.assertNotEqual(type(plain).__name__, "MediaSceneRuntime")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_video_clip_real_speed_no_audio(self):
        from scripts.youtube_factory.visuals.compositor import MediaSource

        tmp = Path(tempfile.mkdtemp())
        try:
            clip = tmp / "c.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30", "-f", "lavfi", "-i", "sine=frequency=440",
                            "-t", "2", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True, capture_output=True)
            ms = MediaSource({"kind": "video", "path": str(clip), "frames_dir": str(tmp / "f"), "duration": 4.0, "clip_duration": 2.0, "loop": True}, 640, 236, 10)
            self.assertEqual(len(ms.frames), 20)  # 2 s at 10 fps: real speed, not stretched to 4 s
            self.assertEqual(ms.frame(0.1, 4.0).size, (640, 236))
            self.assertEqual(ms.frame(2.05, 4.0).tobytes(), ms.frame(0.05, 4.0).tobytes())  # recorded loop
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AttachAndQCTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.s = Settings(root=self.root)
        self.p = Project(self.root, "x")
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        write_plan(self.root, self.p)
        self.r = gather(self.s, self.p, web=True, local=False, videos=False, transport=FakeNet(), progress=lambda m: None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def content(self):
        return {"scenes": [{"id": s["id"]} for s in self.p.read("storyboard.json")["scenes"]]}

    def approve_all(self):
        from scripts.youtube_factory.visuals.visual_review import decide

        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        decide(self.p, sel, approve=[s["scene_id"] for s in sel["scenes"] if s["selected"]], reject=[], reviewer="Tyler")

    def test_pending_review_is_never_attached(self):
        from scripts.youtube_factory.visuals.attach import attach_media

        rep = attach_media(self.root, self.p, self.content())
        self.assertEqual(rep["attached"], [])
        self.assertTrue(any("human visual review: pending" in x or "visual package not approved" in x for x in rep["skipped"]))
        self.assertTrue(any("await human visual review" in w for w in rep["qc"]["warnings"]))

    def test_rejected_asset_is_never_selected_again(self):
        from scripts.youtube_factory.visuals.search import gather
        from scripts.youtube_factory.visuals.visual_review import decide

        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        first = next(s for s in sel["scenes"] if s["selected"])
        bad = first["selected"]["provider_asset_id"]
        decide(self.p, sel, approve=[], reject=[first["scene_id"]], reviewer="Tyler")
        r = gather(self.s, self.p, web=True, local=False, videos=False, transport=FakeNet(), progress=lambda m: None, offline=True)
        again = next(s for s in r["selection"]["scenes"] if s["scene_id"] == first["scene_id"])
        self.assertNotEqual((again["selected"] or {}).get("provider_asset_id"), bad)

    def test_offline_reselection_makes_no_requests(self):
        from scripts.youtube_factory.visuals.search import gather

        def boom(*a, **k):
            raise AssertionError("offline mode must not use the network")

        r = gather(self.s, self.p, web=True, local=False, videos=False, transport=boom, progress=lambda m: None, offline=True)
        self.assertTrue(any(s["selected"] for s in r["selection"]["scenes"]))

    def test_changed_file_needs_new_review(self):
        from scripts.youtube_factory.visuals.visual_review import load, status_for

        self.approve_all()
        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        a = dict(next(s for s in sel["scenes"] if s["selected"])["selected"])
        self.assertEqual(status_for(a, load(self.p), POLICY), "approved")
        a["sha256"] = "0" * 64
        self.assertEqual(status_for(a, load(self.p), POLICY), "pending")
        self.assertEqual(status_for(dict(a, origin="local"), load(self.p), POLICY), "not_required")

    def test_contact_sheet(self):
        from scripts.youtube_factory.visuals.visual_review import contact_sheet

        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        path, rows = contact_sheet(self.p, sel, POLICY)
        self.assertTrue(path.exists() and rows)
        self.assertTrue(all(r["status"] == "pending" for r in rows if r["media_type"]))

    def test_attach_only_when_storyboard_matches(self):
        from scripts.youtube_factory.visuals.attach import attach_media

        self.approve_all()
        from scripts.youtube_factory.visuals.ai_plan import approve_package

        approve_package(self.s, self.p, "Tyler")
        c = self.content()
        rep = attach_media(self.root, self.p, c)
        self.assertTrue(rep["attached"])
        self.assertTrue(all(sc.get("media", {}).get("rights") in ("approved", "needs_attribution") for sc in c["scenes"] if sc.get("media")))
        sb = json.loads(self.p.path("storyboard.json").read_text(encoding="utf-8"))
        sb["scenes"][0]["narration"] += " Changed."
        self.p.path("storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
        with mock.patch.dict(os.environ, {"YTF_YOUTUBE_CLIPS": "1"}):  # clips re-link by scene id
            rep2 = attach_media(self.root, self.p, self.content())
        self.assertTrue(rep2["attached"])
        self.assertIn("scene list unchanged", rep2["skipped"][0])
        with mock.patch.dict(os.environ, {"YTF_YOUTUBE_CLIPS": "0"}):  # stock and clips off: strict again
            rep3 = attach_media(self.root, self.p, self.content())
        self.assertEqual(rep3["attached"], [])
        self.assertIn("stale", rep3["skipped"][0])
    def test_scene_id_reattach_only_with_youtube_clips_enabled(self):
        from unittest import mock

        from scripts.youtube_factory.visuals.ai_plan import approve_package
        from scripts.youtube_factory.visuals.attach import attach_media

        self.approve_all()
        approve_package(self.s, self.p, "Tyler")
        sb = json.loads(self.p.path("storyboard.json").read_text(encoding="utf-8"))
        sb["scenes"][0]["narration"] += " Changed."
        self.p.path("storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
        with mock.patch.dict(os.environ, {"YTF_YOUTUBE_CLIPS": "1"}):
            rep = attach_media(self.root, self.p, self.content())
        self.assertTrue(rep["attached"])
        self.assertIn("re-attached by scene id", rep["skipped"][0])

    def test_tampered_or_bad_rights_selection_blocks(self):
        from scripts.youtube_factory.visuals.attach import attach_media

        sel = json.loads((self.p.dir / "visuals" / "selection_report.json").read_text(encoding="utf-8"))
        first = next(s for s in sel["scenes"] if s["selected"])
        Path(first["selected"]["selected_path"]).write_bytes(img_bytes(99))  # file changed after selection
        (self.p.dir / "visuals" / "selection_report.json").write_text(json.dumps(sel), encoding="utf-8")
        rep = attach_media(self.root, self.p, self.content())
        self.assertTrue(rep["qc"]["errors"])
        self.assertEqual(rep["attached"], [])

    def test_coverage_warnings(self):
        plan = json.loads((self.p.dir / "visuals" / "visual_plan.json").read_text(encoding="utf-8"))
        qc = compute(plan, None, POLICY, check_files=False)
        self.assertTrue(qc["warnings"])  # nothing gathered: text-heavy
        self.assertEqual(qc["errors"], [])  # warnings only


class AITests(unittest.TestCase):
    def test_disabled_by_default_and_no_video(self):
        ai = AIImageProvider(POLICY["providers"]["ai_image"])
        self.assertFalse(ai.available()[0])
        with self.assertRaises(AIGenerationRefused):
            ai.generate_image("x", project=None, scene_id="s", dest=Path("x.png"), used_images=0, used_cost=0, run_budget=1)
        with self.assertRaises(NotImplementedError):
            generate_video()

    def test_enabled_respects_budgets_and_records_origin(self):
        import base64
        import os

        cfg = dict(POLICY["providers"]["ai_image"], enabled=True, model="test-image-model", estimated_cost_per_image=0.2, max_images_per_project=2, max_cost_per_project=0.3,
                   quality="medium", pricing_per_million_tokens=None, license_declaration=None)
        calls = []

        def fake(url, data=None, headers=None, **kw):
            calls.append(url)
            return 200, {}, json.dumps({"data": [{"b64_json": base64.b64encode(img_bytes(7, (1536, 1024), "PNG")).decode()}]}).encode()

        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
                ai = AIImageProvider(cfg, settings=None, transport=fake)
                proj = type("P", (), {"slug": "x"})()
                c = ai.generate_image("prompt", project=proj, scene_id="scene_001", dest=tmp / "a.png", used_images=0, used_cost=0.0, run_budget=1.0)
                self.assertEqual(c.origin, "ai_generated")
                self.assertEqual((c.raw_metadata["model"], c.raw_metadata["scene"], c.raw_metadata["cost_usd"]), ("test-image-model", "scene_001", 0.2))
                self.assertTrue(c.raw_metadata["sha256"])
                self.assertEqual(licensing.classify(c, POLICY)["status"], "human_review")  # provider terms not declared
                with self.assertRaises(AIGenerationRefused):  # per-project cost cap
                    ai.generate_image("p", project=proj, scene_id="s2", dest=tmp / "b.png", used_images=1, used_cost=0.2, run_budget=1.0)
                with self.assertRaises(AIGenerationRefused):  # run budget
                    ai.generate_image("p", project=proj, scene_id="s2", dest=tmp / "b.png", used_images=0, used_cost=0.0, run_budget=0.1)
            self.assertEqual(len(calls), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CommandTests(unittest.TestCase):
    def test_commands_offline(self):
        import contextlib
        from argparse import Namespace

        import factory

        root = make_root()
        try:
            def boom(*a, **k):
                raise AssertionError("no network in local commands")

            with mock.patch("scripts.youtube_factory.phase3.net.http_request", boom):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(factory.cmd_visual_plan(Settings(root=root), Namespace(slug="x", show=True)), 0)
                    self.assertEqual(factory.cmd_gather_assets(Settings(root=root), Namespace(slug="x", images=False, videos=False, web=False, local=False,
                                                                                            allow_ai=False, budget=0.0, preview=False)), 0)
                    self.assertEqual(factory.cmd_visual_status(Settings(root=root), Namespace(slug="x")), 0)
            out = buf.getvalue()
            self.assertIn("VISUAL MEDIA STATUS", out)
            self.assertIn("AI spend:", out)
            from scripts.youtube_factory.phase3.project import ApprovalError

            with self.assertRaises(ApprovalError):  # web gathering is downstream of approval
                factory.cmd_gather_assets(Settings(root=root), Namespace(slug="x", images=False, videos=False, web=True, local=False, allow_ai=False, budget=0.0, preview=False))
            with self.assertRaises(ApprovalError):  # AI needs a budget
                factory.cmd_gather_assets(Settings(root=root), Namespace(slug="x", images=False, videos=False, web=False, local=True, allow_ai=True, budget=0.0, preview=False))
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
