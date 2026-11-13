"""Phase 28: YouTube Data API granular quota (Google, 1 June 2026): separate Video Uploads / General / Search buckets.

Covers: per-method costs and buckets, independent enforcement, atomic reservations (including two workers at once), failed and
retried uploads, resumable uploads counted once, ambiguous uploads never retried, waiting (not failing) when a bucket is used up,
quota errors reported by Google, 80% / 100% warnings per bucket, the daily reset at midnight America/Los_Angeles across both DST
switches, rows recorded under the old single-pool model, scheduled uploads, and the admin display. No network."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import select

import saas.quota as Q
import saas.youtube as Y
from saas.jobs import Worker
from saas.models import ApiUsage, GenerationJob, PublishAttempt, QuotaReservation, QuotaWindow, Video
from saas.youtube import UploadQuotaExceeded
from tests.saas_helpers import SaasEnv

YT = "UCquotaXXXXXXXXXXXXXXXXX"


class QuotaModelTests(unittest.TestCase):
    """Pure functions: costs, buckets, the Pacific quota day and its reset."""

    def test_costs_and_buckets_match_googles_2026_table(self) -> None:
        self.assertEqual(Q.METHOD_COSTS["videos.insert"], ("video_uploads", 1))
        self.assertEqual(Q.METHOD_COSTS["search.list"], ("search", 1))
        for m, units in (("thumbnails.set", 50), ("channels.list", 1), ("videos.list", 1), ("playlistItems.list", 1)):
            self.assertEqual(Q.METHOD_COSTS[m], ("general", units))
        self.assertEqual(Q.upload_plan(thumbnail=True), {"video_uploads": 1, "general": 52, "search": 0})
        self.assertEqual(Q.upload_plan(thumbnail=False), {"video_uploads": 1, "general": 2, "search": 0})
        self.assertFalse(hasattr(Q, "UPLOAD_UNITS"))   # the old single combined upload cost is gone

    def test_quota_day_and_reset_follow_los_angeles_across_dst(self) -> None:
        utc = timezone.utc
        # spring forward: 8 March 2026 at 02:00 PST -> 03:00 PDT
        self.assertEqual(Q.quota_day(datetime(2026, 3, 8, 7, 59, tzinfo=utc)), "2026-03-07")           # 23:59 PST
        self.assertEqual(Q.quota_day(datetime(2026, 3, 8, 8, 0, tzinfo=utc)), "2026-03-08")            # 00:00 PST
        self.assertEqual(Q.next_reset(datetime(2026, 3, 7, 12, 0, tzinfo=utc)), datetime(2026, 3, 8, 8, 0, tzinfo=utc))
        self.assertEqual(Q.next_reset(datetime(2026, 3, 8, 12, 0, tzinfo=utc)), datetime(2026, 3, 9, 7, 0, tzinfo=utc))   # PDT midnight
        self.assertEqual(Q.quota_day(datetime(2026, 3, 9, 6, 59, tzinfo=utc)), "2026-03-08")
        self.assertEqual(Q.quota_day(datetime(2026, 3, 9, 7, 0, tzinfo=utc)), "2026-03-09")
        # fall back: 1 November 2026 at 02:00 PDT -> 01:00 PST
        self.assertEqual(Q.next_reset(datetime(2026, 10, 31, 12, 0, tzinfo=utc)), datetime(2026, 11, 1, 7, 0, tzinfo=utc))
        self.assertEqual(Q.next_reset(datetime(2026, 11, 1, 12, 0, tzinfo=utc)), datetime(2026, 11, 2, 8, 0, tzinfo=utc))  # PST midnight
        self.assertEqual(Q.quota_day(datetime(2026, 11, 2, 7, 59, tzinfo=utc)), "2026-11-01")
        self.assertEqual(Q.quota_day(datetime(2026, 11, 2, 8, 0, tzinfo=utc)), "2026-11-02")
        # never a fixed UTC-8 or UTC midnight
        self.assertNotEqual(Q.next_reset(datetime(2026, 7, 1, 12, 0, tzinfo=utc)), datetime(2026, 7, 2, 8, 0, tzinfo=utc))
        self.assertEqual(Q.next_reset(datetime(2026, 7, 1, 12, 0, tzinfo=utc)), datetime(2026, 7, 2, 7, 0, tzinfo=utc))


class QuotaEnv(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.p = self.env.platform
        self.c = self.env.signup("q@example.com", workspace="Q")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, YT)

    def tearDown(self) -> None:
        self.env.close()

    def video(self, title: str = "Why is my faucet dripping slowly?") -> str:
        return self.env.ready_video(self.c, self.ch, title=title)

    def publish(self, vid: str, rid: str, **extra):
        return self.c.post(f"/api/videos/{vid}/publish", json={"title": "Faucet", "visibility": "private", "requestId": f"quota-{rid}", **extra})

    def work(self) -> None:
        Worker(self.p, "w").run_once()

    def usage(self, method: str) -> tuple[int, int, int]:
        with self.p.db.session() as s:
            r = s.scalar(select(ApiUsage).where(ApiUsage.method == method, ApiUsage.api != Q.LEGACY_API))
            return (r.calls, r.units, r.errors) if r else (0, 0, 0)

    def attempt(self, vid: str) -> PublishAttempt:
        with self.p.db.session() as s:
            a = s.scalar(select(PublishAttempt).where(PublishAttempt.video_id == vid).order_by(PublishAttempt.created_at.desc()))
            s.expunge(a)
            return a

    def quota(self) -> dict:
        if not hasattr(self, "_admin"):
            self._admin = self.env.admin()
        return self._admin.get("/api/admin/quota").json()


class BucketTests(QuotaEnv):
    def test_upload_records_each_method_in_its_own_bucket(self) -> None:
        vid = self.video()
        self.assertEqual(self.publish(vid, "b-1").status_code, 202)
        self.work()
        self.assertEqual(self.usage("videos.insert"), (1, 1, 0))
        self.assertEqual(self.usage("thumbnails.set"), (1, 50, 0))
        with self.p.db.session() as s:
            apis = {r.method: r.api for r in s.scalars(select(ApiUsage))}
            self.assertEqual(apis["videos.insert"], "yt_video_uploads")
            self.assertEqual(apis["thumbnails.set"], "yt_general")
            self.assertEqual(Q.recorded_today(s, self.p), {"video_uploads": 1, "general": 52, "search": 0})

    def test_general_usage_never_spends_the_upload_bucket_and_vice_versa(self) -> None:
        for _ in range(500):
            Q.record(self.p, "channels.list")
        Q.flush(self.p)
        with self.p.db.session() as s:
            self.assertEqual(Q.recorded_today(s, self.p)["video_uploads"], 0)
            self.assertTrue(Q.can_afford_upload(s, self.p))
        self.env.settings.youtube_quota_uploads_per_day = 3
        for _ in range(3):
            Q.record(self.p, "videos.insert")
        Q.flush(self.p)
        with self.p.db.session() as s:
            self.assertFalse(Q.can_afford_upload(s, self.p))          # the upload bucket is full ...
            self.assertTrue(Q.general_available(s, self.p, 100))       # ... general work goes on

    def test_exceeding_the_general_bucket_holds_uploads_even_with_upload_calls_left(self) -> None:
        self.env.settings.youtube_daily_quota_units = 60
        vid1, vid2 = self.video(), self.video("Why does my sink gurgle after draining?")
        self.assertEqual(self.publish(vid1, "g-1").status_code, 202)
        self.work()
        r = self.publish(vid2, "g-2")
        self.assertEqual(r.status_code, 409)                           # 52 used + 52 needed > 60 general units
        self.assertEqual(r.json()["detail"]["items"][0]["key"], "quota")
        q = self.quota()
        self.assertEqual(q["buckets"]["video_uploads"]["remaining"], 99)
        self.assertTrue(any(w.startswith("General API") for w in q["warnings"]))

    def test_search_bucket_is_tracked_separately(self) -> None:
        Q.record(self.p, "search.list")
        Q.flush(self.p)
        q = self.quota()
        self.assertEqual(q["buckets"]["search"]["used"], 1)
        self.assertEqual(q["buckets"]["search"]["limit"], 100)
        self.assertEqual(q["buckets"]["general"]["used"], 0)

    def test_limits_come_from_configuration(self) -> None:
        from saas.config import load_settings

        st = load_settings({"YTF_SAAS_MODE": "test", "YOUTUBE_QUOTA_UPLOADS_PER_DAY": "250", "YOUTUBE_QUOTA_GENERAL_UNITS_PER_DAY": "50000",
                            "YOUTUBE_QUOTA_SEARCH_PER_DAY": "7"})
        self.assertEqual((st.youtube_quota_uploads_per_day, st.youtube_daily_quota_units, st.youtube_quota_search_per_day), (250, 50000, 7))
        old = load_settings({"YTF_SAAS_MODE": "test", "YOUTUBE_DAILY_QUOTA_UNITS": "20000"})   # the pre-2026 variable still sets general
        self.assertEqual((old.youtube_daily_quota_units, old.youtube_quota_uploads_per_day), (20000, 100))


class ReservationTests(QuotaEnv):
    def test_reservation_counts_until_settled_then_recorded_calls_count(self) -> None:
        self.env.settings.youtube_quota_uploads_per_day = 1
        with self.p.db.session() as s:
            first = Q.reserve(s, self.p, "upload:a", Q.upload_plan(thumbnail=True))
            self.assertTrue(first.ok)
            second = Q.reserve(s, self.p, "upload:b", Q.upload_plan(thumbnail=True))
            self.assertFalse(second.ok)
            self.assertEqual((second.bucket, second.why), ("video_uploads", "reserved"))
            self.assertEqual(second.retry_at, self.p.now() + timedelta(minutes=10))
        Q.record(self.p, "videos.insert")
        Q.settle(self.p, first.id)
        with self.p.db.session() as s:
            self.assertEqual(Q.reserved_today(s, self.p)["video_uploads"], 0)
            third = Q.reserve(s, self.p, "upload:c", Q.upload_plan(thumbnail=True))
            self.assertEqual((third.ok, third.why), (False, "used"))
            self.assertEqual(third.retry_at, Q.next_reset(self.p.now()) + timedelta(minutes=5))

    def test_two_workers_reserving_at_once_never_overspend(self) -> None:
        self.env.settings.youtube_quota_uploads_per_day = 1
        start, results = threading.Barrier(2), []

        def worker(name: str) -> None:
            start.wait()
            with self.p.db.session() as s:
                r = Q.reserve(s, self.p, f"upload:{name}", Q.upload_plan(thumbnail=False))
                results.append(r.ok)

        threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(results), [False, True])
        with self.p.db.session() as s:
            self.assertEqual(s.scalar(select(QuotaReservation.upload_calls)), 1)

    def test_a_reservation_left_by_a_crashed_worker_lapses(self) -> None:
        self.env.settings.youtube_quota_uploads_per_day = 1
        with self.p.db.session() as s:
            self.assertTrue(Q.reserve(s, self.p, "upload:crashed", Q.upload_plan(thumbnail=False)).ok)
        self.env.clock.advance(hours=7)   # same Pacific day (15:00Z start = 07:00 PST; +7 h = 14:00 PST)
        with self.p.db.session() as s:
            self.assertEqual(Q.reserved_today(s, self.p)["video_uploads"], 0)
            self.assertTrue(Q.reserve(s, self.p, "upload:next", Q.upload_plan(thumbnail=False)).ok)


class UploadFlowTests(QuotaEnv):
    def test_upload_waits_for_the_reset_instead_of_failing_and_then_posts_once(self) -> None:
        vid1, vid2 = self.video(), self.video("Why does my sink gurgle after draining?")
        self.assertEqual(self.publish(vid1, "w-1").status_code, 202)
        self.assertEqual(self.publish(vid2, "w-2").status_code, 202)   # both queued while capacity existed
        self.env.settings.youtube_quota_uploads_per_day = 1
        self.work()
        self.work()
        self.assertEqual(len(self.env.google.uploads), 1)
        states = {v: self.attempt(v).state for v in (vid1, vid2)}
        self.assertEqual(sorted(states.values()), ["PUBLISHED", "QUEUED"])   # whichever ran second waits
        vid2 = next(v for v, st in states.items() if st == "QUEUED")
        waiting = self.attempt(vid2)
        self.assertIn("Waiting for YouTube quota", waiting.diagnostic)
        with self.p.db.session() as s:
            job = s.get(GenerationJob, waiting.job_id)
            self.assertEqual(job.state, "QUEUED")
            self.assertEqual(job.not_before.replace(tzinfo=timezone.utc) if job.not_before.tzinfo is None else job.not_before,
                             Q.next_reset(self.p.now()) + timedelta(minutes=5))
            self.assertEqual(s.get(Video, vid2).status, "publishing")
        self.work()                                                        # still the same day: nothing happens
        self.assertEqual(len(self.env.google.uploads), 1)
        self.env.clock.t = Q.next_reset(self.p.now()) + timedelta(minutes=6)
        self.work()
        self.assertEqual(len(self.env.google.uploads), 2)
        self.assertEqual(self.attempt(vid2).state, "PUBLISHED")
        self.work()
        self.assertEqual(len(self.env.google.uploads), 2)                  # never a second upload

    def test_google_reported_upload_quota_marks_the_bucket_and_waits(self) -> None:
        vid = self.video()
        self.assertEqual(self.publish(vid, "e-1").status_code, 202)
        self.env.google.upload_error = UploadQuotaExceeded("quotaExceeded")
        self.work()
        self.assertEqual(self.env.google.uploads, [])
        a = self.attempt(vid)
        self.assertEqual(a.state, "QUEUED")                                 # nothing was sent: not FAILED, not AMBIGUOUS
        self.assertEqual(self.usage("videos.insert"), (1, 1, 1))           # the refused call is still counted
        with self.p.db.session() as s:
            w = s.get(QuotaWindow, (Q.quota_day(self.p.now()), "video_uploads"))
            self.assertEqual(w.exhausted_reason, "quotaExceeded")
            self.assertFalse(Q.can_afford_upload(s, self.p))
            self.assertTrue(Q.general_available(s, self.p))
        q = self.quota()
        self.assertEqual(q["buckets"]["video_uploads"]["exhaustedByGoogle"], "quotaExceeded")
        self.assertTrue(any("reported" in w for w in q["warnings"]))
        self.env.google.upload_error = None
        self.env.clock.t = Q.next_reset(self.p.now()) + timedelta(minutes=6)
        self.work()
        self.assertEqual(self.attempt(vid).state, "PUBLISHED")

    def test_general_quota_error_on_the_thumbnail_keeps_the_upload_and_notes_it(self) -> None:
        vid = self.video()
        self.env.google.thumbnail_error = Q.QuotaExhausted("general", "quotaExceeded")
        self.assertEqual(self.publish(vid, "t-1").status_code, 202)
        self.work()
        a = self.attempt(vid)
        self.assertEqual(a.state, "PUBLISHED")
        self.assertIn("daily API quota", a.diagnostic)
        with self.p.db.session() as s:
            self.assertEqual(Q.exhausted_today(s, self.p)["general"], "quotaExceeded")
            self.assertEqual(Q.exhausted_today(s, self.p)["video_uploads"], None)

    def test_failed_ambiguous_upload_counts_one_call_settles_and_is_never_retried(self) -> None:
        vid = self.video()
        self.assertEqual(self.publish(vid, "a-1").status_code, 202)
        self.env.google.upload_error = RuntimeError("connection reset after bytes were sent")
        self.work()
        self.assertEqual(self.attempt(vid).state, "AMBIGUOUS")
        self.assertEqual(self.usage("videos.insert"), (1, 1, 1))
        with self.p.db.session() as s:
            self.assertEqual(Q.reserved_today(s, self.p), {"video_uploads": 0, "general": 0, "search": 0})
        self.env.google.upload_error = None
        from saas.scheduler import tick

        tick(self.p)
        self.work()
        self.assertEqual(self.usage("videos.insert"), (1, 1, 1))           # no automatic second attempt

    def test_reconcile_waits_when_general_quota_is_used_up(self) -> None:
        vid = self.video()
        self.assertEqual(self.publish(vid, "r-1").status_code, 202)
        self.env.google.upload_error = RuntimeError("lost")
        self.work()
        a = self.attempt(vid)
        self.env.settings.youtube_daily_quota_units = 3
        r = self.c.post(f"/api/publish-attempts/{a.id}/reconcile", json={"action": "check"})
        self.assertEqual(r.status_code, 429, r.text)
        r = self.c.post(f"/api/publish-attempts/{a.id}/reconcile", json={"action": "not_uploaded"})
        self.assertEqual(r.status_code, 200, r.text)                       # needs no Google call, so it is never blocked

    def test_retry_after_a_definitive_rejection_counts_a_new_call(self) -> None:
        from saas.youtube import UploadRejected

        vid = self.video()
        self.assertEqual(self.publish(vid, "x-1").status_code, 202)
        self.env.google.upload_error = UploadRejected("YouTube refused the upload (400 invalidTitle)")
        self.work()
        self.assertEqual(self.attempt(vid).state, "FAILED")
        self.env.google.upload_error = None
        self.env.clock.advance(minutes=1)
        self.assertEqual(self.publish(vid, "x-2").status_code, 202)
        self.work()
        self.assertEqual(self.attempt(vid).state, "PUBLISHED")
        self.assertEqual(self.usage("videos.insert"), (2, 2, 1))

    def test_scheduled_upload_keeps_its_schedule_after_waiting(self) -> None:
        vid = self.video()
        r = self.publish(vid, "s-1", publishAt="2026-11-06T09:00", timezone="America/Los_Angeles")
        self.assertEqual(r.status_code, 202, r.text)
        self.env.settings.youtube_quota_uploads_per_day = 0
        self.work()
        self.assertEqual(self.attempt(vid).state, "QUEUED")
        self.env.settings.youtube_quota_uploads_per_day = 100
        self.env.clock.t = Q.next_reset(self.p.now()) + timedelta(minutes=6)
        self.work()
        self.assertEqual(self.attempt(vid).state, "SCHEDULED")
        st = self.env.google.uploads[0]["metadata"]["status"]
        self.assertEqual((st["privacyStatus"], st["publishAt"]), ("private", "2026-11-06T17:00:00Z"))


class WarningAndDisplayTests(QuotaEnv):
    def test_80_and_100_percent_warnings_are_per_bucket(self) -> None:
        self.env.settings.youtube_quota_uploads_per_day = 5
        for _ in range(4):
            Q.record(self.p, "videos.insert")
        Q.flush(self.p)
        q = self.quota()
        self.assertEqual(q["buckets"]["video_uploads"]["percent"], 80.0)
        self.assertEqual([w.split(":")[0] for w in q["warnings"]], ["Video uploads"])
        Q.record(self.p, "videos.insert")
        Q.flush(self.p)
        self.assertIn("reached the daily limit", self.quota()["warnings"][0])
        self.assertEqual(self.quota()["uploadsRemainingEstimate"], 0)

    def test_admin_display_is_labelled_as_a_local_estimate(self) -> None:
        q = self.quota()
        self.assertEqual(q["source"], "local_estimate")
        self.assertIn("not Google Cloud metrics", q["label"])
        self.assertEqual(q["timezone"], "America/Los_Angeles")
        self.assertEqual(set(q["buckets"]), {"video_uploads", "general", "search"})
        for b in q["buckets"].values():
            self.assertEqual(set(b) >= {"used", "limit", "remaining", "percent", "reserved", "exhaustedByGoogle"}, True)
        self.assertEqual(q["uploadsRemainingEstimate"], 100)   # min(100 upload calls, 10000 // 52 general units)
        obs = self._admin.get("/api/admin/observability").json()
        self.assertIn("buckets", obs["youtubeQuota"])

    def test_old_single_pool_rows_are_kept_and_counted_by_calls_only(self) -> None:
        day = Q.quota_day(self.p.now())
        yesterday = Q.quota_day(self.p.now() - timedelta(days=1))
        with self.p.db.session() as s:
            s.add(ApiUsage(day=day, api="youtube_data", method="videos.insert", calls=2, units=3200, errors=0))
            s.add(ApiUsage(day=day, api="youtube_data", method="thumbnails.set", calls=2, units=100, errors=0))
            s.add(ApiUsage(day=yesterday, api="youtube_data", method="videos.insert", calls=9, units=14400, errors=0))
        q = self.quota()
        self.assertEqual(q["buckets"]["video_uploads"]["used"], 2)        # 2 calls, not 3,200 units
        self.assertEqual(q["buckets"]["general"]["used"], 100)
        legacy = [m for m in q["byMethod"] if m["api"] == "youtube_data"]
        self.assertTrue(legacy and all("legacy" in m["model"] for m in legacy))
        with self.p.db.session() as s:   # stored rows are never rewritten
            self.assertEqual(s.scalar(select(ApiUsage.units).where(ApiUsage.day == day, ApiUsage.method == "videos.insert",
                                                                     ApiUsage.api == "youtube_data")), 3200)

    def test_analytics_sync_pauses_when_general_quota_is_used_up(self) -> None:
        from saas.youtube import sync_due_analytics

        with self.p.db.session() as s:
            s.add(QuotaWindow(day=Q.quota_day(self.p.now()), bucket="general", lock_version=0, exhausted_at=self.p.now(), exhausted_reason="quotaExceeded"))
        calls = len(self.env.google.calls)
        self.assertEqual(sync_due_analytics(self.p), 0)
        self.assertEqual(len(self.env.google.calls), calls)


class HttpQuotaErrorTests(unittest.TestCase):
    """The real HTTP client tells quota exhaustion apart from auth/network/other errors, and a resumable upload with network
    retries is ONE videos.insert."""

    SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=S1"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "v.mp4"
        self.path.write_bytes(b"x" * 2048)
        self._chunk, Y.CHUNK_BYTES = Y.CHUNK_BYTES, 1024

    def tearDown(self) -> None:
        Y.CHUNK_BYTES = self._chunk
        self.tmp.cleanup()

    def client(self, handler) -> Y.HttpGoogleClient:
        return Y.HttpGoogleClient("id", "secret", transport=httpx.MockTransport(handler), sleep=lambda _s: None)

    @staticmethod
    def err(status: int, reason: str) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": status, "errors": [{"reason": reason}]}})

    def test_session_quota_error_is_upload_quota_not_a_generic_rejection(self) -> None:
        c = self.client(lambda req: self.err(403, "quotaExceeded"))
        with self.assertRaises(UploadQuotaExceeded) as cm:
            c.upload_video(access_token="t", path=str(self.path), metadata={"title": "x"})
        self.assertEqual(cm.exception.bucket, "video_uploads")
        self.assertIsInstance(cm.exception, Y.UploadRejected)      # nothing was sent: still safe to try again later

    def test_other_errors_are_not_quota(self) -> None:
        for status, reason in ((401, "authError"), (403, "forbidden"), (400, "uploadLimitExceeded"), (403, "rateLimitExceeded")):
            c = self.client(lambda req, s=status, r=reason: self.err(s, r))
            with self.assertRaises(Y.UploadRejected) as cm:
                c.upload_video(access_token="t", path=str(self.path), metadata={"title": "x"})
            self.assertNotIsInstance(cm.exception, UploadQuotaExceeded, reason)
        c = self.client(lambda req: self.err(403, "dailyLimitExceeded"))
        with self.assertRaises(Q.QuotaExhausted) as cm2:
            c.my_channels(access_token="t")
        self.assertEqual(cm2.exception.bucket, "general")
        c = self.client(lambda req: self.err(401, "authError"))
        with self.assertRaises(httpx.HTTPStatusError):
            c.video_status(access_token="t", video_id="abc123")

    def test_a_resumed_upload_is_metered_as_one_insert(self) -> None:
        state = {"puts": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "POST":
                return httpx.Response(200, headers={"Location": self.SESSION})
            state["puts"] += 1
            if state["puts"] == 1:
                return httpx.Response(308, headers={"Range": "bytes=0-1023"})
            if state["puts"] == 2:
                raise httpx.ConnectError("reset", request=req)
            if state["puts"] == 3:      # status probe after the network error
                return httpx.Response(308, headers={"Range": "bytes=0-1023"})
            return httpx.Response(200, json={"id": "vidABCDEF12"})

        env = SaasEnv()
        try:
            env.platform.google.inner = self.client(handler)
            vid = env.platform.google.upload_video(access_token="t", path=str(self.path), metadata={"title": "x"})
            self.assertEqual(vid, "vidABCDEF12")
            self.assertGreaterEqual(state["puts"], 4)
            Q.flush(env.platform)
            with env.platform.db.session() as s:
                self.assertEqual(s.scalar(select(ApiUsage.calls).where(ApiUsage.method == "videos.insert")), 1)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
