"""Phase 4 tests: topic discovery metrics, clustering, scoring, catalog, cache/quota, queue and next-topic.

No network: the YouTube API is replaced by a fake transport.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase4 import analysis  # noqa: E402
from scripts.youtube_factory.phase4.catalog import overlap, scan_catalog  # noqa: E402
from scripts.youtube_factory.phase4.discovery import DiscoveryRefused, run_discovery  # noqa: E402
from scripts.youtube_factory.phase4.taxonomy import BY_ID, classify  # noqa: E402
from scripts.youtube_factory.phase4.topic_queue import QueueError, TopicQueue, next_topic  # noqa: E402
from scripts.youtube_factory.phase4.youtube_api import DiscoveryClient, QuotaExceeded, ResponseCache, YouTubeApiError, parse_error  # noqa: E402

NOW = datetime(2026, 10, 5, tzinfo=timezone.utc)
BATTERY_TITLE = "Car Battery Keeps Dying? 3 Real Causes (And How to Test Them)"


def iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


def video(vid, title, views, days, channel="UC1", likes=100, comments=10, duration="PT8M"):
    stats = {"viewCount": str(views)}
    if likes is not None:
        stats["likeCount"] = str(likes)
    if comments is not None:
        stats["commentCount"] = str(comments)
    return {"id": vid, "snippet": {"title": title, "channelId": channel, "channelTitle": channel + " title", "publishedAt": iso(days), "description": "d",
                                   "thumbnails": {"high": {"url": f"https://i.ytimg.com/{vid}.jpg"}}},
            "statistics": stats, "contentDetails": {"duration": duration}}


def channel(cid, subs=None, hidden=False, videos=100, views=1_000_000):
    stats = {"videoCount": str(videos), "viewCount": str(views), "hiddenSubscriberCount": hidden}
    if subs is not None and not hidden:
        stats["subscriberCount"] = str(subs)
    return {"id": cid, "statistics": stats}


def row(vid="v", title="Engine cranks but won't start", views=100_000, days=400, subs=10_000, ch_videos=100, ch_views=1_000_000, hidden=False, likes=100, comments=10):
    ch = channel("UC1", subs=subs, hidden=hidden, videos=ch_videos, views=ch_views)
    return analysis.video_row(video(vid, title, views, days, likes=likes, comments=comments), ch, NOW, ["q"])


class FakeTransport:
    """Serves search/videos/channels from in-memory fixtures; counts calls; can simulate quota exhaustion."""

    def __init__(self, searches, videos, channels, quota_after=None):
        self.searches, self.videos, self.channels = searches, videos, channels
        self.calls = []
        self.quota_after = quota_after

    def __call__(self, endpoint, params):
        if self.quota_after is not None and len(self.calls) >= self.quota_after:
            raise QuotaExceeded(403, "quotaExceeded", "The request cannot be completed because you have exceeded your quota.")
        self.calls.append((endpoint, dict(params)))
        if endpoint == "search":
            return {"pageInfo": {"totalResults": 1000}, "items": [{"id": {"videoId": v}, "snippet": {"title": "", "channelId": ""}} for v in self.searches.get(params["q"], [])]}
        ids = params["id"].split(",")
        assert len(ids) <= 50, "batching must cap at 50 ids"
        src = self.videos if endpoint == "videos" else self.channels
        return {"items": [src[i] for i in ids if i in src]}


def fixture_world():
    vids = {
        "a1": video("a1", "Engine Cranks But Won't Start? Do This First", 900_000, 1500, "UCbig"),
        "a2": video("a2", "Car turns over but won't start - easy fix", 250_000, 200, "UCsmall"),
        "a3": video("a3", "Cranks but no start diagnosis", 80_000, 120, "UCmid"),
        "a4": video("a4", "Crank no start - fuel or spark?", 60_000, 900, "UChidden"),
        "b1": video("b1", "Why Your Car Battery Keeps Dying", 500_000, 700, "UCbig"),
        "b2": video("b2", "Battery draining overnight? Parasitic draw test", 120_000, 300, "UCmid"),
        "b3": video("b3", "Car battery keeps dying - 5 causes", 90_000, 100, "UCsmall"),
        "s1": video("s1", "car won't start #shorts", 2_000_000, 30, "UCsmall", duration="PT45S"),
    }
    chans = {"UCbig": channel("UCbig", 2_000_000), "UCsmall": channel("UCsmall", 5_000, videos=50, views=400_000),
             "UCmid": channel("UCmid", 150_000), "UChidden": channel("UChidden", hidden=True, videos=20, views=200_000)}
    searches = {"car cranks but won't start": ["a1", "a2", "a3", "a4", "s1"], "car battery problems": ["b1", "b2", "b3", "a1"]}
    return searches, vids, chans


def make_root(tmp: Path, *, battery=True) -> Path:
    (tmp / "data").mkdir(parents=True)
    (tmp / "content").mkdir()
    (tmp / "projects").mkdir()
    (tmp / "data" / "discovery_seeds.json").write_text(json.dumps({"max_results_per_search": 50, "seeds": [
        {"area": "cranks", "query": "car cranks but won't start"}, {"area": "battery", "query": "car battery problems"},
        {"area": "battery", "query": "Car Battery Problems"},  # identical search must not run twice
    ]}), encoding="utf-8")
    if battery:
        (tmp / "youtube_publish.json").write_text(json.dumps({"title": BATTERY_TITLE}), encoding="utf-8")
    return tmp


# ---------------------------------------------------------------- metrics

class MetricTests(unittest.TestCase):
    def test_age_calculation(self):
        self.assertAlmostEqual(analysis.age_days(iso(10), NOW), 10.0, places=3)
        self.assertEqual(analysis.age_days(iso(0.1), NOW), 1.0)  # floored at one day
        self.assertEqual(analysis.age_days("2026-10-04T00:00:00Z", NOW), 1.0)

    def test_views_per_day(self):
        self.assertEqual(analysis.views_per_day(3650, 365.0), 10.0)
        self.assertIsNone(analysis.views_per_day(None, 10))
        r = row(views=36_500, days=365)
        self.assertAlmostEqual(r["views_per_day"], 100.0, places=1)
        self.assertAlmostEqual(r["views_per_month"], 3044.0, places=0)

    def test_duration_parse(self):
        self.assertEqual(analysis.parse_duration("PT1H2M3S"), 3723)
        self.assertEqual(analysis.parse_duration("PT45S"), 45)
        self.assertEqual(analysis.parse_duration("P1DT1S"), 86401)
        self.assertIsNone(analysis.parse_duration(None))

    def test_channel_adjusted_performance(self):
        r = row(views=100_000, subs=10_000, ch_videos=100, ch_views=1_000_000)
        self.assertEqual(r["views_per_subscriber"], 10.0)
        self.assertEqual(r["channel_avg_views_per_video"], 10_000.0)
        self.assertEqual(r["views_vs_channel_avg"], 10.0)

    def test_missing_subscriber_counts(self):
        r = row(hidden=True)
        self.assertIsNone(r["channel_subscribers"])
        self.assertTrue(r["channel_subscribers_hidden"])
        self.assertIsNone(r["views_per_subscriber"])
        out = analysis.outlier_score(r, peer_median_vpd=50)
        self.assertNotIn("vs_subscribers", out["signals"])
        self.assertIn("vs_channel_average", out["signals"])
        self.assertIsNotNone(out["score"])
        r2 = analysis.video_row(video("x", "t", 1000, 10), None, NOW, [])  # channel not returned at all
        self.assertIsNone(r2["channel_subscribers"])
        self.assertIsNone(r2["views_vs_channel_avg"])

    def test_missing_likes_comments(self):
        r = row(likes=None, comments=None)
        self.assertIsNone(r["like_count"])
        self.assertIsNone(r["comment_count"])
        self.assertIsNone(r["engagement_rate"])
        m = analysis.cluster_metrics([r, row(vid="w")])
        self.assertIsNotNone(m["median_engagement_rate"])  # only from videos that have both

    def test_outlier_scoring(self):
        big = row(views=5_000_000, subs=50_000, ch_videos=100, ch_views=10_000_000)  # 100x subs, 50x channel avg
        normal = row(views=100_000, subs=200_000, ch_videos=100, ch_views=10_000_000)
        self.assertGreater(analysis.outlier_score(big, 50)["score"], 0.9)
        self.assertLess(analysis.outlier_score(normal, 1000)["score"], 0.1)
        tiny = row(views=900, subs=10, ch_videos=5, ch_views=1000)  # huge ratios but negligible views
        self.assertEqual(analysis.outlier_score(tiny, 1)["score"], 0.0)
        bare = analysis.video_row(video("x", "t", 50_000, 10), None, NOW, [])
        self.assertIsNone(analysis.outlier_score(bare, None)["score"])  # no signals -> None, not a guess


# ---------------------------------------------------------------- clustering

class ClusteringTests(unittest.TestCase):
    def test_equivalent_phrasings_cluster_together(self):
        titles = ["car cranks but won't start", "Engine Cranks But Won't Start", "Car turns over but won't start", "Crank no start diagnosis",
                  "Truck cranks fine but wont start", "Cranking but not starting? Check this"]
        self.assertEqual({classify(t).concept.id for t in titles}, {"cranks_no_start"})

    def test_technically_different_problems_stay_apart(self):
        cases = {
            "Car clicks but won't start": "clicks_no_start",
            "Car won't crank, no click": "no_crank",
            "Car starts then dies immediately": "starts_then_dies",
            "Engine cranks but won't start": "cranks_no_start",
            "Why your car battery keeps dying overnight": "battery_drain",
            "Bad alternator symptoms": "alternator",
            "Battery or alternator? How to tell": "battery_vs_alternator",
            "White smoke from exhaust": "white_smoke",
            "Blue smoke from exhaust on startup": "blue_smoke",
            "P0300 random misfire fix": "obd_p0300",
            "P0420 catalyst efficiency explained": "obd_p0420",
            "Overheating at idle but fine while driving": "overheating_idle",
            "Brakes squealing when stopping": "brake_squeal",
            "Steering wheel shakes when braking": "brake_vibration",
            "Steering wheel shakes at highway speed": "vibration_highway",
        }
        for title, expected in cases.items():
            self.assertEqual(classify(title).concept.id, expected, title)

    def test_single_cylinder_codes_share_a_cluster_but_not_p0300(self):
        self.assertEqual(classify("P0301 cylinder 1 misfire").concept.id, "obd_p030x")
        self.assertEqual(classify("P0304 misfire cylinder 4").concept.id, "obd_p030x")
        self.assertNotEqual(classify("P0300 misfire").concept.id, "obd_p030x")

    def test_avoid_overly_broad_clusters(self):
        # specific beats generic even when the generic phrase appears first
        self.assertEqual(classify("Won't start? Cranks but no start - fuel pressure").concept.specificity >= 3, True)
        self.assertEqual(classify("Transmission problems: shifting hard into 2nd").concept.id, "hard_shifting")
        self.assertEqual(classify("Car won't start").concept.id, "car_wont_start")
        self.assertEqual(BY_ID["car_wont_start"].specificity, 1)
        rows = [row(vid=f"g{i}", title=t) for i, t in enumerate(["Car won't start", "Car cranks but won't start", "Car clicks but won't start", "Car starts then dies"])]
        clusters, _, _ = analysis.assign_clusters(rows)
        self.assertEqual(len(clusters), 4)
        self.assertTrue(all(len(v) == 1 for v in clusters.values()))

    def test_exclusions(self):
        rows = [row(vid="r1", title="Best OBD2 scanner review 2026"), row(vid="r2", title="Random vlog")]
        short = analysis.video_row(video("s", "Car won't start #shorts", 10_000, 5, duration="PT30S"), None, NOW, [])
        clusters, _, excluded = analysis.assign_clusters(rows + [short])
        self.assertEqual(clusters, {})
        self.assertEqual((excluded["off_topic"], excluded["unclassified"], excluded["short"]), (1, 1, 1))

    def test_review_regressions(self):
        from scripts.youtube_factory.phase4.taxonomy import is_off_topic
        self.assertFalse(is_off_topic("Engine Cranks But Won't Start - Top 5 Causes"))  # "top N causes" is troubleshooting
        self.assertTrue(is_off_topic("Riding mower cranks but won't start"))  # small engines are not this channel
        self.assertTrue(is_off_topic("RV battery not charging"))
        self.assertEqual(classify("7 Causes Car Battery Won't Hold A Charge").concept.id, "battery_failing")
        self.assertEqual(classify("4 Signs Your Car Battery is About to Die").concept.id, "battery_failing")
        self.assertEqual(classify("Car cranks too long before it starts").concept.id, "hard_start")


# ---------------------------------------------------------------- scoring

class ScoringTests(unittest.TestCase):
    def strong_rows(self):
        return [row(vid=f"s{i}", views=v, days=d, subs=s) for i, (v, d, s) in enumerate(
            [(900_000, 1600, 30_000), (400_000, 1400, 2_000_000), (150_000, 200, 8_000), (60_000, 90, 3_000), (40_000, 300, 500_000)])]

    def test_components_are_bounded_and_stored(self):
        m = analysis.cluster_metrics(self.strong_rows())
        comps = analysis.score_components(m, BY_ID["cranks_no_start"])
        self.assertEqual(set(comps), {"demand_evidence", "recent_performance", "outlier_strength", "competition_opportunity", "evergreen_value", "channel_relevance"})
        for c in comps.values():
            self.assertGreaterEqual(c["points"], 0)
            self.assertLessEqual(c["points"], c["max"])
            self.assertIn("inputs", c)
        self.assertEqual(sum(c["max"] for c in comps.values()), 100)
        total, penalty = analysis.total_score(comps, "none")
        self.assertEqual(penalty, 0)
        self.assertAlmostEqual(total, round(sum(c["points"] for c in comps.values()), 1), places=1)

    def test_duplicate_penalty(self):
        comps = analysis.score_components(analysis.cluster_metrics(self.strong_rows()), BY_ID["battery_drain"])
        clean, _ = analysis.total_score(comps, "none")
        dup, pen = analysis.total_score(comps, "duplicate")
        rel, _ = analysis.total_score(comps, "related")
        self.assertEqual(pen, analysis.PENALTIES["duplicate"])
        self.assertLess(dup, rel)
        self.assertLess(rel, clean)

    def test_more_demand_scores_higher_and_empty_competition_is_not_free(self):
        weak = [row(vid=f"w{i}", views=500, days=900, subs=100) for i in range(4)]
        m_weak, m_strong = analysis.cluster_metrics(weak), analysis.cluster_metrics(self.strong_rows())
        c_weak = analysis.score_components(m_weak, BY_ID["cranks_no_start"])
        c_strong = analysis.score_components(m_strong, BY_ID["cranks_no_start"])
        self.assertLess(c_weak["demand_evidence"]["points"], c_strong["demand_evidence"]["points"])
        self.assertLess(c_weak["competition_opportunity"]["points"], 1.0)  # no demand -> little competition credit

    def test_big_videos_alone_do_not_win(self):
        saturated = [row(vid=f"b{i}", views=3_000_000, days=200, subs=5_000_000, ch_videos=500, ch_views=2_000_000_000) for i in range(14)]
        stale = [row(vid=f"o{i}", views=v, days=d, subs=s) for i, (v, d, s) in enumerate([(2_000_000, 2000, 40_000), (900_000, 1800, 20_000), (500_000, 1500, 60_000), (80_000, 150, 4_000)])]
        sat = analysis.score_components(analysis.cluster_metrics(saturated), BY_ID["cranks_no_start"])["competition_opportunity"]["points"]
        opp = analysis.score_components(analysis.cluster_metrics(stale), BY_ID["cranks_no_start"])["competition_opportunity"]["points"]
        self.assertGreater(opp, sat)
        self.assertEqual(analysis.cluster_metrics(stale)["stale_leaders"], 1.0)

    def test_broad_concept_gets_lower_relevance(self):
        m = analysis.cluster_metrics(self.strong_rows())
        specific = analysis.score_components(m, BY_ID["cranks_no_start"])["channel_relevance"]["points"]
        broad = analysis.score_components(m, BY_ID["car_wont_start"])["channel_relevance"]["points"]
        self.assertGreater(specific, broad)


# ---------------------------------------------------------------- catalog / duplicates

class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make_root(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_battery_video_is_recognized(self):
        self.assertEqual(classify(BATTERY_TITLE).concept.id, "battery_drain")
        cat = scan_catalog(self.tmp)
        self.assertTrue(any(c["concept_id"] == "battery_drain" and c["status"] == "uploaded" for c in cat))

    def test_real_repository_catalog_contains_battery_video(self):
        cat = scan_catalog(ROOT)
        battery = [c for c in cat if c["concept_id"] == "battery_drain"]
        self.assertTrue(battery, cat)
        self.assertFalse(any(c["id"].startswith("projects/fixture_") for c in cat))

    def test_duplicate_topic_detection(self):
        cat = scan_catalog(self.tmp)
        self.assertEqual(overlap("battery_drain", ["Car Battery Keeps Dying"], cat)["status"], "duplicate")
        self.assertEqual(overlap("alternator", ["Bad Alternator"], cat)["status"], "related")
        self.assertEqual(overlap("brake_squeal", ["Brakes Squealing When Stopping"], cat)["status"], "none")

    def test_title_similarity_duplicate_even_if_concept_differs(self):
        cat = [{"id": "x", "title": "Why does my car battery keep dying overnight", "concept_id": None, "concepts": []}]
        self.assertEqual(overlap("something_else", ["Why does my car battery keep dying overnight?"], cat)["status"], "duplicate")


# ---------------------------------------------------------------- cache + quota

class CacheQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cache_hit_avoids_api_call(self):
        searches, vids, chans = fixture_world()
        t = FakeTransport(searches, vids, chans)
        c1 = DiscoveryClient(t, self.tmp, now=lambda: NOW)
        c1.search("car cranks but won't start")
        c1.save()
        c2 = DiscoveryClient(t, self.tmp, now=lambda: NOW + timedelta(hours=1))
        res = c2.search("car cranks but won't start")
        self.assertTrue(res["from_cache"])
        self.assertEqual(len([c for c in t.calls if c[0] == "search"]), 1)
        self.assertEqual(c2.units, 0)
        self.assertEqual(c2.search_cache.hits, 1)

    def test_cache_expiry(self):
        cache = ResponseCache(self.tmp / "c.json", max_age_hours=24, now=lambda: NOW)
        cache.put("k", {"v": 1})
        self.assertEqual(cache.get("k"), {"v": 1})
        later = ResponseCache(self.tmp / "c.json", 24, now=lambda: NOW + timedelta(hours=25))
        cache.save()
        later = ResponseCache(self.tmp / "c.json", 24, now=lambda: NOW + timedelta(hours=25))
        self.assertIsNone(later.get("k"))
        self.assertEqual(later.expired, 1)
        self.assertIn("fetched_at", later.entries["k"])

    def test_refresh_bypasses_cache_and_counts_units(self):
        searches, vids, chans = fixture_world()
        t = FakeTransport(searches, vids, chans)
        c1 = DiscoveryClient(t, self.tmp, now=lambda: NOW)
        c1.search("car cranks but won't start")
        c1.save()
        c2 = DiscoveryClient(t, self.tmp, refresh=True, now=lambda: NOW)
        self.assertFalse(c2.search("car cranks but won't start")["from_cache"])
        self.assertEqual(c2.units, 100)

    def test_batching_videos(self):
        vids = {f"v{i}": video(f"v{i}", "t", 1, 1) for i in range(120)}
        t = FakeTransport({}, vids, {})
        c = DiscoveryClient(t, self.tmp, now=lambda: NOW)
        out = c.videos(list(vids))
        self.assertEqual(len(out), 120)
        self.assertEqual(c.calls["videos"], 3)  # 50 + 50 + 20
        self.assertEqual(c.units, 3)

    def test_quota_exceeded_is_clean(self):
        searches, vids, chans = fixture_world()
        t = FakeTransport(searches, vids, chans, quota_after=0)
        c = DiscoveryClient(t, self.tmp, now=lambda: NOW)
        with self.assertRaises(QuotaExceeded):
            c.search("car cranks but won't start")
        self.assertTrue(c.quota_exceeded)
        with self.assertRaises(QuotaExceeded):  # no further calls once exhausted
            c.search("car battery problems")
        self.assertEqual(len(t.calls), 0)

    def test_parse_quota_error_body(self):
        body = json.dumps({"error": {"code": 403, "message": "quota", "errors": [{"reason": "quotaExceeded"}]}}).encode()
        self.assertEqual(parse_error(body)[0], "quotaExceeded")

    def test_discovery_run_partial_on_quota(self):
        root = make_root(self.tmp / "r")
        searches, vids, chans = fixture_world()
        run_discovery(root, transport=FakeTransport(searches, vids, chans), now=lambda: NOW, progress=lambda *_: None)
        # second run with refresh: quota dies immediately -> falls back to stale cache, marked partial
        res = run_discovery(root, transport=FakeTransport(searches, vids, chans, quota_after=0), refresh=True, now=lambda: NOW, progress=lambda *_: None)
        self.assertTrue(res["run"]["partial"])
        self.assertTrue(res["run"]["ledger"]["quota_exceeded"])
        self.assertGreater(res["doc"]["stats"]["videos_analyzed"], 0)

    def test_expensive_run_refused(self):
        root = make_root(self.tmp / "r")
        searches, vids, chans = fixture_world()
        t = FakeTransport(searches, vids, chans)
        with self.assertRaises(DiscoveryRefused):
            run_discovery(root, transport=t, max_quota=150, now=lambda: NOW, progress=lambda *_: None)
        self.assertEqual(t.calls, [])

    def test_key_never_in_url_or_cache(self):
        from scripts.youtube_factory.phase4 import youtube_api
        captured = {}

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"items": []}'

        def fake_urlopen(req, timeout):
            captured["url"], captured["headers"] = req.full_url, dict(req.header_items())
            return Resp()

        orig = youtube_api.urllib.request.urlopen
        youtube_api.urllib.request.urlopen = fake_urlopen
        try:
            youtube_api.http_transport("SECRET-KEY-123")("videos", {"part": "id", "id": "x"})
        finally:
            youtube_api.urllib.request.urlopen = orig
        self.assertNotIn("SECRET-KEY-123", captured["url"])
        self.assertIn("SECRET-KEY-123", captured["headers"].values())


# ---------------------------------------------------------------- end-to-end, queue, next-topic

class QueueAndNextTopicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_root(self.tmp)
        searches, vids, chans = fixture_world()
        self.transport = FakeTransport(searches, vids, chans)
        self.result = run_discovery(self.root, transport=self.transport, now=lambda: NOW, progress=lambda *_: None)
        self.doc = self.result["doc"]
        self.settings = Settings(root=self.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cand(self, topic_id):
        return next(c for c in self.doc["candidates"] if c["topic_id"] == topic_id)

    def test_outputs_written(self):
        for name in ("topic_candidates.json", "topic_candidates.csv", "topic_report.md", "topic_videos.json", "discovery_runs.json"):
            self.assertTrue((self.root / "data" / name).exists(), name)
        self.assertEqual([c[0] for c in self.transport.calls].count("search"), 2)  # duplicate seed searched once
        self.assertEqual(self.doc["stats"]["excluded"]["short"], 1)
        self.assertEqual(self.result["run"]["quota_units_used"], 202)
        report = (self.root / "data" / "topic_report.md").read_text(encoding="utf-8")
        self.assertIn("Engine Cranks But Won't Start", report)

    def test_battery_cluster_marked_duplicate(self):
        b = self.cand("battery_drain")
        self.assertEqual(b["overlap"]["status"], "duplicate")
        self.assertFalse(b["eligible"])
        self.assertEqual(b["penalty"], analysis.PENALTIES["duplicate"])

    def test_cranks_cluster_merges_phrasings(self):
        c = self.cand("cranks_no_start")
        self.assertEqual(c["supporting_video_count"], 4)
        self.assertTrue(c["eligible"], c["ineligible_reasons"])

    def test_next_topic_selection(self):
        res = next_topic(self.settings)
        self.assertEqual(res["candidate"]["topic_id"], "cranks_no_start")
        pdir = Path(res["project_dir"])
        self.assertTrue((pdir / "discovery_evidence.json").exists())
        ev = json.loads((pdir / "discovery_evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ev["supporting_videos"]), 4)
        rec = TopicQueue(self.root).find("cranks_no_start")
        self.assertEqual(rec["status"], "researching")
        self.assertEqual(rec["project_slug"], pdir.name)
        for key in ("topic", "working_title", "score", "score_breakdown", "reason_selected", "source_search_phrases", "created_at", "project_slug", "status"):
            self.assertIn(key, rec)
        self.assertFalse((pdir / "script.json").exists())  # nothing beyond preparation
        # second call must not pick the same topic again; nothing else eligible here
        with self.assertRaises(QueueError):
            next_topic(self.settings)

    def test_next_topic_dry_run_creates_nothing(self):
        res = next_topic(self.settings, dry_run=True)
        self.assertFalse((self.root / "projects" / res["slug"]).exists())
        self.assertFalse((self.root / "queue" / "topics.json").exists())

    def test_queue_status_handling(self):
        q = TopicQueue(self.root)
        with self.assertRaises(QueueError):
            q.add(self.cand("battery_drain"))  # duplicate without override
        q.add(self.cand("battery_drain"), allow_duplicate="test override")
        rec = q.add(self.cand("cranks_no_start"), status="candidate")
        self.assertEqual(rec["status"], "candidate")
        q.set_status("cranks_no_start", "queued")
        with self.assertRaises(QueueError):
            q.set_status("cranks_no_start", "researching")  # needs a project
        with self.assertRaises(QueueError):
            q.set_status("cranks_no_start", "uploaded")  # illegal jump
        with self.assertRaises(QueueError):
            q.set_status("cranks_no_start", "bogus")
        q.set_status("cranks_no_start", "failed", note="test")
        q.set_status("cranks_no_start", "queued")
        q.save()
        self.assertEqual(TopicQueue(self.root).find("cranks_no_start")["status"], "queued")

    def test_approved_status_requires_real_approval(self):
        next_topic(self.settings)
        q = TopicQueue(self.root)
        q.set_status("cranks_no_start", "scripted")
        q.set_status("cranks_no_start", "review")
        with self.assertRaises(QueueError):
            q.set_status("cranks_no_start", "approved")

    def test_rediscovery_treats_in_production_topic_as_covered(self):
        next_topic(self.settings)
        doc = run_discovery(self.root, transport=self.transport, now=lambda: NOW, progress=lambda *_: None)["doc"]
        c = next(x for x in doc["candidates"] if x["topic_id"] == "cranks_no_start")
        self.assertEqual(c["overlap"]["status"], "duplicate")


if __name__ == "__main__":
    unittest.main()
