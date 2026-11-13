# YouTube API quota: moving to Google's 2026 granular model

Written 2026-11-08, before the code change. The results are recorded at the end.

## What Google documents now (read 2026-11-08)

Sources:
- https://developers.google.com/youtube/v3/determine_quota_cost
- https://developers.google.com/youtube/v3/docs/videos/insert
- https://developers.google.com/youtube/v3/getting-started
- https://developers.google.com/youtube/v3/revision_history

**Revision history, 1 June 2026:** the Data API is "transitioning to a granular quota system". Under it, `videos.insert` and `search.list` "will be charged to their own respective quota buckets". All other methods stay in the existing bucket.

**Buckets now:**
- **Video uploads:** `videos.insert` costs 1 unit per call, with a default of 100 calls a day. The `videos.insert` page names this bucket "Video Uploads quota bucket".
- **Search:** `search.list` costs 1 unit per call, with a default of 100 calls a day.
- **General:** every other method shares 10,000 units a day. Costs: `thumbnails.set` 50, `channels.list` 1, `videos.list` 1, `playlistItems.list` 1.
- **Reset:** daily quotas reset at midnight Pacific Time.

**Inconsistencies in Google's own pages:**
- The getting-started page's "Calculating quota usage" section still describes a single pool.
- An earlier entry (4 December 2025) moved an upload from about 1,600 units to about 100.
- This change uses the determine_quota_cost table together with the `videos.insert` page, which agree with each other.

**Error reasons:**
- `videos.insert` documents `uploadLimitExceeded` (400). This is the channel's own upload limit, not project quota.
- Running out of project quota still returns 403 with reason `quotaExceeded`, or the older `dailyLimitExceeded` / `rateLimitExceeded`.
- None of the pages names a new reason for the separate buckets.

**Project 1090836536462 (youtubefactory-510805):** its actual limits were **not verified**. Claude has no Google Cloud Console access in this session. The code therefore uses Google's defaults, and each limit can be overridden by an environment variable (below).

## Findings in the code before the change

1. **`saas/quota.py`, `UNIT_COSTS`:** one pool called `youtube_data`, with `videos.insert` = 1600 and `search.list` = 100.
2. **`UPLOAD_UNITS`** = 1600 + 50 + 2 × 1 + 1 = **1,653**, as if every upload cost that much from the single 10,000-unit pool. That works out to about 6 uploads a day.
3. **`summary()`:** reports one limit (`YOUTUBE_DAILY_QUOTA_UNITS`), one "used" number, and `uploadsRemainingEstimate = remaining // 1653`. The 80% and 100% warnings apply to that single number.
4. **`can_afford_upload()`:** a read-only check against the single pool.
   - It is called by the publish checklist when the customer clicks Post, and again by the worker before uploading.
   - It is check-then-act: two workers can both pass and overspend. Nothing is reserved.
5. **`saas/config.py`:** only `YOUTUBE_DAILY_QUOTA_UNITS` (10000) and `youtube_quota_warn_ratio` (0.8) exist.
6. **Google's quota errors are not recognised:**
   - A 403 `quotaExceeded` when the upload session is created becomes a generic `UploadRejected`, and the customer's upload is marked FAILED.
   - A quota error on `thumbnails.set` or a list call is reported like any other failure.
   - Nothing stops further calls after Google has said the quota is gone.
7. **Upload counting is correct:** `MeteredGoogle` records exactly one `videos.insert` per `upload_video` call. Resumable chunk PUTs and status probes are not counted as extra inserts, which is right because they are part of one call. A failed call is recorded with an error flag.
8. **The quota day is correct:** it already uses `ZoneInfo("America/Los_Angeles")`, so daylight-saving changes are handled.
9. **Admin page (`ui/frontend/src/saas/app.tsx`, Operations):** shows one "YouTube quota (estimate) used / limit" line.
10. **Docs still using the old model:**
    - `YOUTUBE_API_AUDIT_ANSWERS.md`: 1,600, 1,653, "about 6 uploads a day", and a quota request built on 1,653.
    - `YOUTUBE_QUOTA_REQUEST.md`: the same.
    - `PHASE17_REPORT.md`: historical, left as it is.
    - The `recent_uploads` docstring: "search.list would cost 100".
11. **Not changed: the local Factory's topic discovery** (`scripts/youtube_factory/phase4/youtube_api.py`). It still budgets `search.list` at 100 units from a 10,000 pool. That over-estimates, which only makes its per-run cap stricter. It is a separate local tool with its own API key, so it is noted here and left alone.

## Design of the change

**Buckets:** `video_uploads`, `general` and `search` are counted independently. `youtube_analytics` and `oauth` are still tracked for visibility only.

**One table for all costs:** `quota.METHOD_COSTS` maps each method to its bucket and unit cost.

**Limits from the environment:**
- `YOUTUBE_QUOTA_UPLOADS_PER_DAY` (default 100)
- `YOUTUBE_QUOTA_GENERAL_UNITS_PER_DAY` (default 10000)
- `YOUTUBE_QUOTA_SEARCH_PER_DAY` (default 100)
- The old `YOUTUBE_DAILY_QUOTA_UNITS` is still read as the general limit when the new variable is not set.

**Usage records:**
- New calls are written to `api_usage` with the bucket name in `api` (`yt_video_uploads`, `yt_general`, `yt_search`).
- Rows written before the change (`api = youtube_data`, insert = 1600 units) are never rewritten.
- On the day of the switch, enforcement counts the CALLS those old rows recorded, at the new costs. A call count is a fact; the stored units belong to the old model. The admin page lists those rows separately as "recorded under the old model".

**Reservations (migration 0008):**
- **Table:** a new `quota_reservations` table, plus `quota_windows`, which has one lock row per quota day and bucket.
- **Taking a reservation:** before an upload, the worker reserves 1 upload call plus the general units it expects to use (`channels.list` + `videos.list`, + `thumbnails.set` if there is a thumbnail). It does this in one transaction that first locks the window row.
  - In Postgres, `SELECT … FOR UPDATE` serialises concurrent workers.
  - In SQLite, the write to the window row does the same.
- **Counting:** an open reservation counts as used until it is settled, when the upload flow ends whatever the outcome. After that, the calls actually recorded count instead. A reservation left behind by a crashed worker lapses after 6 hours.

**Google says the quota is gone:** a 403 `quotaExceeded`, `dailyLimitExceeded` or `rateLimitExceeded` on a call marks that bucket exhausted until the next Pacific midnight.
- If it happens when the upload session is created, nothing was sent. The upload waits and is queued again after the reset, instead of failing.
- The mark is a fact, not an estimate, and the admin page labels it "reported by Google".

**No limit or slot is ever pre-filled** from estimates alone.

**Unchanged:** ambiguous uploads are never retried automatically, and idempotency keys are untouched.

## Results (2026-11-08)

**Files changed:**
- `saas/quota.py` (rewritten)
- `saas/models.py` (`QuotaWindow`, `QuotaReservation`)
- `saas/migrations/versions/0009_quota_buckets.py` (adds tables only; can be reversed)
- `saas/config.py`
- `saas/youtube.py` (recognises quota errors; analytics sync waits while general quota is used up)
- `saas/publishing.py` (reservation, waiting for quota, settle, reconcile gate)
- `ui/frontend/src/saas/app.tsx` (admin `QuotaPanel`)
- `.env.production.example`, `deploy/staging/setup_staging.py`
- Docs: `YOUTUBE_API_AUDIT_ANSWERS.md`, `YOUTUBE_QUOTA_REQUEST.md`, `ARCHITECTURE.md`, `YOUTUBE_COMPLIANCE_REVIEW.md`
- Tests: `tests/test_phase28_quota_buckets.py` (new, 24 tests), plus updated `test_phase17_publishing.py` and `test_phase16_migrations.py`

**Tests:**
- Full suite: 1,029 tests, OK, 8 skipped (SQLite).
- The PostgreSQL suite was **not** run: Docker Desktop was not running on this machine. Production runs Postgres, so the `SELECT … FOR UPDATE` path has been exercised only by the SQLite version of the concurrency test.

**Not deployed.** See the session report.
