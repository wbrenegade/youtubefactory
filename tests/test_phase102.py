"""Phase 10.2: Pixabay provider. Fake Pixabay responses only; no live web calls. The API key used here is a dummy and must never
appear in any written file or printed output."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.net import FetchError  # noqa: E402
from scripts.youtube_factory.phase3.project import Project  # noqa: E402
from scripts.youtube_factory.visuals import licensing  # noqa: E402
from scripts.youtube_factory.visuals.models import load_policy  # noqa: E402
from scripts.youtube_factory.visuals.pixabay import PixabayCooldown, PixabayProvider  # noqa: E402
from scripts.youtube_factory.visuals.providers import ProviderUnavailable  # noqa: E402
from test_phase10 import img_bytes, make_root  # noqa: E402

KEY = "DUMMYKEY-9f3a7c"
POLICY = load_policy(ROOT)
POLICY["providers"]["ai_image"]["enabled"] = False  # hermetic: never the live paid AI config


def img_hit(i, slug, tags, w=1920, h=1080, user="anna", uid=77):
    return {"id": i, "pageURL": f"https://pixabay.com/photos/{slug}-{i}/", "type": "photo", "tags": tags, "imageWidth": w, "imageHeight": h,
            "largeImageURL": f"https://cdn.pixabay.example/img/{i}_1280.jpg", "user": user, "user_id": uid, "userImageURL": "https://x/u.jpg"}


def vid_hit(i, slug, tags, large=(3840, 2160, 90_000_000), medium=(1920, 1080, 20_000_000), small=(1280, 720, 8_000_000), duration=14):
    v = {}
    for name, dims in (("large", large), ("medium", medium), ("small", small)):
        if dims:
            v[name] = {"url": f"https://cdn.pixabay.example/vid/{i}_{name}.mp4", "width": dims[0], "height": dims[1], "size": dims[2]}
    return {"id": i, "pageURL": f"https://pixabay.com/videos/{slug}-{i}/", "type": "film", "tags": tags, "duration": duration, "videos": v, "user": "ben", "user_id": 9}


IMAGES = [img_hit(101, "disc-brake-rotor-car", "disc brake, brake rotor, car"), img_hit(102, "brake-caliper-wheel", "brake caliper, disc brake, wheel"),
          img_hit(103, "car-garage", "car, vehicle, garage, mechanic"), img_hit(104, "police-car-accident", "police, accident, brake rotor"),
          img_hit(105, "rusty-brake-disc", "rusty, brake disc, rust"), img_hit(106, "bmw-brake-rotor", "bmw, brake rotor, disc brake"),
          img_hit(107, "portrait-brake-rotor", "brake rotor", w=1080, h=2600), {"id": 108, "tags": "broken record"}]
VIDEOS = [vid_hit(201, "brake-rotor-spinning", "brake rotor, disc brake, wheel"), vid_hit(202, "4k-only-brake-rotor", "brake rotor", medium=None, small=None)]


class FakePixabay:
    def __init__(self, images=IMAGES, videos=VIDEOS, fail=None, headers=None, total=None, fail_download=()):
        self.images, self.videos, self.fail, self.calls, self.urls = images, videos, fail, [], []
        self.headers = headers if headers is not None else {"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "97", "X-RateLimit-Reset": "40"}
        self.total, self.fail_download = total, set(fail_download)

    def __call__(self, url, data=None, headers=None, timeout=30.0, retries=3, backoff=1.5):
        self.urls.append(url)
        if "cdn.pixabay.example" in url:
            if any(f"/{i}_" in url for i in self.fail_download):
                raise FetchError("request failed after 3 attempts: " + url + ": HTTP Error 503")
            return 200, {"content-type": "video/mp4" if url.endswith(".mp4") else "image/jpeg"}, (b"fakevideo" if url.endswith(".mp4") else img_bytes(int(url.split("/")[-1].split("_")[0])))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.calls.append(q)
        if self.fail == "429":
            raise FetchError(f"request failed after 1 attempts: {url}: HTTP Error 429: Too Many Requests")
        if self.fail == "badjson":
            return 200, self.headers, b"<html>oops"
        hits = self.videos if "/videos/" in url else self.images
        per, page = int(q.get("per_page", 20)), int(q.get("page", 1))
        chunk = hits[(page - 1) * per: page * per]
        return 200, self.headers, json.dumps({"total": len(hits), "totalHits": self.total or len(hits), "hits": chunk}).encode()


def provider(net, root=None, **cfg):
    c = dict(POLICY["providers"]["pixabay"], **cfg)
    c["rate_limit"] = dict(c["rate_limit"], **cfg.get("rate_limit", {}))
    tmp = root or Path(__import__("tempfile").mkdtemp())
    return PixabayProvider(c, root=tmp, transport=net, policy=POLICY, state_path=tmp / "rate.json")


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PIXABAY_API_KEY": KEY})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_image_search_normalized(self):
        net = FakePixabay()
        p = provider(net, rate_limit={"requests": 100000})
        res = p.search_images("disc brake rotor close up")
        self.assertEqual(net.calls[0]["orientation"], "horizontal")
        self.assertEqual(net.calls[0]["safesearch"], "true")
        c = next(x for x in res if x.provider_asset_id == "101")
        self.assertEqual((c.provider, c.media_type, c.source_page_url, c.creator), ("pixabay", "image", "https://pixabay.com/photos/disc-brake-rotor-car-101/", "anna"))
        self.assertEqual(c.title, "disc brake rotor car")
        self.assertIn("brake rotor", c.tags)
        self.assertEqual((c.width, c.height), (1280, 720))  # largeImageURL is max 1280 px
        self.assertEqual(c.raw_metadata["contributor_profile_url"], "https://pixabay.com/users/anna-77/")
        self.assertEqual(c.raw_metadata["policy_snapshot"], "pixabay-content-license-2026-10-17")
        self.assertTrue(c.raw_metadata["below_preferred_width"])
        self.assertEqual(licensing.classify(c, POLICY)["status"], "approved")
        self.assertEqual(p.malformed, 1)  # hit 108 has no pageURL / image URL
        self.assertNotIn("userImageURL", c.raw_metadata["pixabay"])

    def test_video_variants_prefer_1080_and_avoid_4k(self):
        p = provider(FakePixabay(), rate_limit={"requests": 100000})
        res = p.search_videos("brake rotor")
        self.assertEqual([c.provider_asset_id for c in res], ["201"])  # 202 has only a 4K variant: skipped
        c = res[0]
        self.assertEqual((c.width, c.height, c.duration, c.raw_metadata["selected_variant"]), (1920, 1080, 14.0, "medium"))
        self.assertEqual(set(c.raw_metadata["variants"]), {"large", "medium", "small"})
        self.assertEqual(c.raw_metadata["bytes"], 20_000_000)
        self.assertIsNone(p.choose_variant({"large": {"url": "u", "width": 1920, "height": 1080, "size": 900_000_000}}))  # over the size cap

    def test_zero_results_and_pagination(self):
        p = provider(FakePixabay(images=[]), rate_limit={"requests": 100000})
        self.assertEqual(p.search_images("nothing"), [])
        net = FakePixabay(images=IMAGES[:7])
        p2 = provider(net, per_page=3, pages_per_query=3, rate_limit={"requests": 100000})
        res = p2.search_images("brake")
        self.assertEqual([c["page"] for c in net.calls], ["1", "2", "3"])
        self.assertEqual(len(res), 7)

    def test_malformed_json_is_provider_unavailable(self):
        with self.assertRaises(ProviderUnavailable):
            provider(FakePixabay(fail="badjson"), rate_limit={"requests": 100000}).search_images("x")

    def test_rate_limit_headers_tracked_and_reserve_respected(self):
        tmp = Path(__import__("tempfile").mkdtemp())
        try:
            p = provider(FakePixabay(headers={"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "3", "X-RateLimit-Reset": "3600"}), root=tmp,
                         rate_limit={"requests": 100000})
            p.search_images("a")
            st = p.rate_summary()
            self.assertEqual((st["limit"], st["remaining"]), (100, 3))
            with self.assertRaises(PixabayCooldown):  # remaining <= reserve and the reset is far away: never bypassed
                p.search_images("b")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_429_cooldown_and_key_redaction(self):
        tmp = Path(__import__("tempfile").mkdtemp())
        try:
            p = provider(FakePixabay(fail="429"), root=tmp, rate_limit={"requests": 100000})
            with self.assertRaises(PixabayCooldown) as ctx:
                p.search_images("a")
            self.assertNotIn(KEY, str(ctx.exception))
            ok, why = p.available()
            self.assertFalse(ok)
            self.assertIn("cooldown", why)
            self.assertNotIn(KEY, (tmp / "rate.json").read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_api_key_is_unavailable_not_an_error(self):
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": ""}):
            ok, why = provider(FakePixabay()).available()
        self.assertFalse(ok)
        self.assertIn("PIXABAY_API_KEY", why)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PIXABAY_API_KEY": KEY})
        self.env.start()
        self.root = make_root()
        vp = self.root / "data" / "visual_policy.json"
        pol = json.loads(vp.read_text(encoding="utf-8"))
        pol["providers"]["pixabay"]["rate_limit"].update(requests=100000)
        pol["providers"]["pixabay"]["download_interval_seconds"] = 0
        vp.write_text(json.dumps(pol), encoding="utf-8")
        self.s, self.p = Settings(root=self.root), Project(self.root, "x")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def gather(self, net, **kw):
        from scripts.youtube_factory.visuals.planner import write_plan
        from scripts.youtube_factory.visuals.search import gather

        if not (self.p.dir / "visuals" / "visual_plan.json").exists():
            write_plan(self.root, self.p)
        kw.setdefault("pixabay", True)
        kw.setdefault("local", False)
        return gather(self.s, self.p, transport=net, progress=lambda m: None, **kw)

    def reasons(self, sel, sid, pid):
        sc = next(s for s in sel["scenes"] if s["scene_id"] == sid)
        c = next(c for c in sc["candidates"] if c["key"] == f"pixabay:{pid}")
        return " ".join((c.get("final") or c["prescore"])["reasons"]), (c.get("final") or c["prescore"])

    def test_filters_relevance_violence_damage_brand_portrait(self):
        r = self.gather(FakePixabay())
        sel = r["selection"]
        self.assertIn("none of the scene's subjects", self.reasons(sel, "scene_002", 103)[0])  # car/vehicle/garage/mechanic only
        self.assertIn("sensitive content", self.reasons(sel, "scene_002", 104)[0])  # police/accident
        self.assertIn("does not state", self.reasons(sel, "scene_002", 105)[0])  # rusty, not in narration
        why, sc = self.reasons(sel, "scene_002", 106)
        self.assertIn("PROMINENT_BRAND", sc.get("flags", []))
        self.assertIn("extreme portrait", self.reasons(sel, "scene_002", 107)[0])
        chosen = [s["selected"] for s in sel["scenes"] if s["selected"]]
        self.assertTrue(chosen)
        for a in chosen:
            self.assertEqual(a["provider"], "pixabay")
            self.assertEqual(a["visual_review"], "pending")  # human review is mandatory
            self.assertNotIn(a["provider_asset_id"], ("103", "104", "105", "107"))
        vids = [a for a in chosen if a["media_type"] == "video"]
        self.assertTrue(vids and vids[0]["selected_variant"] == "medium" and vids[0]["resolution"] == "1920x1080" and vids[0]["sha256"])

    def test_attribution_provenance_and_no_key_in_outputs(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.gather(FakePixabay())
        att = (self.p.dir / "visuals" / "ATTRIBUTION.txt").read_text(encoding="utf-8")
        self.assertIn("via Pixabay", att)
        self.assertIn("https://pixabay.com/", att)
        man = json.loads((self.p.dir / "visuals" / "asset_manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(all(a["creator_profile"] and a["policy_snapshot"] for a in man["attribution"] if a["provider"] == "pixabay"))
        for f in self.root.rglob("*"):
            if f.is_file() and f.suffix in (".json", ".txt", ".md", ".log"):
                self.assertNotIn(KEY, f.read_text(encoding="utf-8", errors="ignore"), str(f))
        self.assertNotIn(KEY, buf.getvalue())

    def test_cache_identical_search_and_24h_rule(self):
        net = FakePixabay()
        self.gather(net)
        n = len(net.calls)
        self.assertTrue(n > 0)
        self.gather(net)
        self.assertEqual(len(net.calls), n)  # identical searches served from cache
        old = time.time() - 25 * 3600
        for f in (self.p.dir / "visuals" / "cache").glob("pixabay_*.json"):
            os.utime(f, (old, old))
        self.gather(net)
        self.assertGreater(len(net.calls), n)  # older than 24 h: refreshed

    def test_429_mid_run_cools_down_without_crashing(self):
        r = self.gather(FakePixabay(fail="429"))
        self.assertTrue(any("rate limited" in e for e in r["selection"]["errors"]))
        self.assertEqual(len(r["selection"]["scenes"]), 4)

    def test_failed_download_is_recorded_and_run_continues(self):
        r = self.gather(FakePixabay(fail_download=(101, 201)))
        sc = next(s for s in r["selection"]["scenes"] if any(c.get("download_error") for c in s["candidates"]))
        self.assertTrue(sc)
        self.assertNotIn(KEY, json.dumps(r["selection"]))

    def test_exact_hash_approval_and_rejected_never_returns(self):
        from scripts.youtube_factory.visuals.visual_review import decide, load, status_for

        sel = self.gather(FakePixabay())["selection"]
        first = next(s for s in sel["scenes"] if s["selected"])
        decide(self.p, sel, approve=[first["scene_id"]], reject=[], reviewer="Tyler")
        self.assertEqual(status_for(first["selected"], load(self.p), POLICY), "approved")
        self.assertEqual(status_for(dict(first["selected"], sha256="f" * 64), load(self.p), POLICY), "pending")
        first_id = first["selected"]["provider_asset_id"]
        decide(self.p, sel, approve=[], reject=[first["scene_id"]], reviewer="Tyler")
        self.assertIsNone(first["selected"])  # Phase 10.4.1: the rejection vacates the scene (audit copy kept)
        self.assertEqual(first["rejected_history"][0]["provider_asset_id"], first_id)
        again = self.gather(FakePixabay(), offline=True)["selection"]
        sc = next(s for s in again["scenes"] if s["scene_id"] == first["scene_id"])
        self.assertNotEqual((sc["selected"] or {}).get("provider_asset_id"), first_id)

    def test_no_key_falls_back_cleanly(self):
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": ""}):
            r = self.gather(FakePixabay())
        st = next(x for x in r["providers"] if x["name"] == "pixabay")
        self.assertFalse(st["available"])
        self.assertTrue(all(s["selected"] is None for s in r["selection"]["scenes"]))

    def test_web_runs_pixabay_and_keeps_wikimedia_secondary(self):
        from test_phase10 import FakeNet

        pix, wiki = FakePixabay(), FakeNet()

        def both(url, **kw):
            return (wiki if "api.php" in url or "upload.example" in url else pix)(url, **kw)

        r = self.gather(both, web=True, pixabay=False)
        names = [x["name"] for x in r["providers"]]
        self.assertIn("pixabay", names)
        self.assertIn("wikimedia", names)
        wiki_calls = [u for u in wiki.urls if "api.php" in u]
        searched = {s["scene_id"] for s in r["selection"]["scenes"] if any(c["provider"] == "wikimedia" for c in s["candidates"])}
        self.assertTrue(len(searched) < 4 or not wiki_calls)  # not asked to fill every scene

    def test_dry_run_writes_nothing(self):
        from scripts.youtube_factory.visuals.search import dry_run

        before = sorted(str(p) for p in self.root.rglob("*"))
        d = dry_run(self.s, self.p, pixabay=True, local=False)
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)
        pst = next(x for x in d["providers"] if x["name"] == "pixabay")
        self.assertTrue(pst["api_configured"])
        self.assertEqual(d["cached_searches"], 0)
        self.assertGreater(d["estimated_live_requests"], 0)
        self.assertTrue(d["clean"])
        self.gather(FakePixabay())
        d2 = dry_run(self.s, self.p, pixabay=True, local=False)
        self.assertGreater(d2["cached_searches"], 0)
        self.assertLess(d2["estimated_live_requests"], d["estimated_live_requests"])


class PexelsOptionalTests(unittest.TestCase):
    def test_pexels_disabled_is_not_an_error(self):
        from scripts.youtube_factory.visuals.providers import StockProvider

        ok, why = StockProvider(POLICY["providers"]["stock"]).available()
        self.assertFalse(ok)
        self.assertIn("disabled", why)


if __name__ == "__main__":
    unittest.main()
