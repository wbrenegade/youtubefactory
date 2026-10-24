# YouTube Data API quota extension — data package (DRAFT, NOT SUBMITTED)

Unit costs used by the platform (`saas/quota.py UNIT_COSTS`; **verify against Google's current quota table before submitting**):
videos.insert 1600 · thumbnails.set 50 · search.list 100 · channels.list 1 · videos.list 1 · playlistItems.list 1.
Default project quota: 10,000 units/day (resets at midnight Pacific Time).

## Per-upload cost (as implemented)

| Call | Units | Why |
|---|---|---|
| channels.list (identity check before upload) | 1 | never post to the wrong channel |
| videos.insert (resumable) | 1600 | the upload |
| thumbnails.set | 50 | custom thumbnail |
| videos.list (status verification) | 1 | confirm privacy / schedule |
| **Total** | **1652** | → **6 uploads/day** on the default quota |

Reconcile (only after an uncertain upload): channels.list ×2 + playlistItems.list + videos.list ≈ 4 units.
Analytics uses the separate YouTube Analytics API. Topic discovery via search.list is NOT used in the hosted beta (curated lists only).

## Projection formula

`daily units ≈ uploads_per_day × 1652 + reconciles × 4 + connects × 1`

| Scenario (illustrative, not a forecast) | Uploads/day | Units/day |
|---|---|---|
| Private beta: 10 creators × 3 videos/week | ≈ 4.3 | ≈ 7,100 |
| 50 creators × 3 videos/week | ≈ 21.4 | ≈ 35,400 |
| 200 creators × 3 videos/week | ≈ 85.7 | ≈ 141,600 |

Measured on local staging (MOCK YOUTUBE; no real quota consumed), 2026-10-22 `api_usage` after the staging drills:
videos.insert 5 calls = 8,000 units (1 of them the deliberate lost-confirmation drill, still counted because Google would charge it) ·
thumbnails.set 4 = 200 · channels.list 12 = 12 · videos.list 5 = 5 · playlistItems.list 1 = 1 → **8,218 units**, i.e. the model
(1,652 per upload; no thumbnail call after the failed one) holds. This crossed the 80% warning, which the admin dashboard showed.

## What to include in the request (when ready)

Product description, the verified OAuth app, the per-upload breakdown above, the anti-duplication controls (identity check, AMBIGUOUS
+ reconcile, idempotency keys), the estimate dashboard + 80% warnings, and the projected requirement for the target customer count.
Blocked on: Google verification, a production domain, and the compliance review.
