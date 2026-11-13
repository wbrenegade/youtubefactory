# YouTube Data API quota extension: data package (DRAFT, NOT SUBMITTED)

Updated 2026-11-08 for Google's granular quota model (YouTube Data API revision history, 1 June 2026). The table this uses is https://developers.google.com/youtube/v3/determine_quota_cost. The code's version is `saas/quota.py` `METHOD_COSTS`.

| Bucket | Methods | Cost | Google's default per day | FaceFree setting |
|---|---|---|---|---|
| Video Uploads | `videos.insert` | 1 per call | 100 calls | `YOUTUBE_QUOTA_UPLOADS_PER_DAY` |
| Search | `search.list` | 1 per call | 100 calls | `YOUTUBE_QUOTA_SEARCH_PER_DAY` (not used by FaceFree) |
| General | everything else (`thumbnails.set` 50, `channels.list` / `videos.list` / `playlistItems.list` 1) | per method | 10,000 units | `YOUTUBE_QUOTA_GENERAL_UNITS_PER_DAY` |

- All buckets reset at midnight Pacific Time.
- The project's real limits may differ from these defaults. Check Google Cloud Console → IAM & Admin → Quotas for project 1090836536462 and set the variables to match.

## Per-upload use (as implemented)

| Call | Bucket | Units | Why |
|---|---|---|---|
| channels.list (identity check before the upload) | General | 1 | never post to the wrong channel |
| videos.insert (resumable) | Video Uploads | 1 | the upload; a resumed session is still one call |
| thumbnails.set | General | 50 | custom thumbnail |
| videos.list (status check) | General | 1 | confirm privacy and schedule |
| **Total** | | **1 upload call + 52 general units** | about **100 uploads a day** on the defaults, limited by Video Uploads |

**Other operations:**
- **Reconcile**, only after an uncertain upload: `channels.list` ×2 + `playlistItems.list` + `videos.list`, about 4 general units.
- **Analytics** uses the separate YouTube Analytics API, plus 2 general units per channel for each daily sync.
- **Topic discovery** with `search.list` is not used by the hosted product.

## Projection

- **Video Uploads per day** ≈ uploads per day
- **General units per day** ≈ uploads × 52 + reconciles × 4 + connects × 1 + analytics channels × 2

| Scenario (illustrative, not a forecast) | Uploads/day | General units/day |
|---|---|---|
| 10 creators × 3 videos/week | ≈ 4.3 | ≈ 230 |
| 50 creators × 3 videos/week | ≈ 21.4 | ≈ 1,120 |
| 200 creators × 3 videos/week | ≈ 85.7 | ≈ 4,460 |
| 500 creators × 3 videos/week | ≈ 214 | ≈ 11,150 |

## History

Measured on local staging on 2026-10-22, under the OLD single-pool model (`videos.insert` counted as 1,600 units). Those `api_usage` rows are kept exactly as they were recorded. Today's code counts their *calls*, not their units, if they fall on the current quota day.
- `videos.insert`: 5 calls
- `thumbnails.set`: 4
- `channels.list`: 12
- `videos.list`: 5
- `playlistItems.list`: 1

Under the new model, that is 5 upload calls and 217 general units.

## What to include in the request

- the product description and the verified OAuth app
- the per-upload breakdown above
- the anti-duplication controls: identity check, AMBIGUOUS + reconcile, and idempotency keys
- the per-bucket estimate dashboard with its 80% warnings and atomic reservations
- the projected need for the target customer count

The ready-to-paste answers are in `YOUTUBE_API_AUDIT_ANSWERS.md`.
