# YouTube API Services compliance review (internal; NOT legal advice; REQUIRES POLICY/LEGAL REVIEW before production)

| Area | What the product does | Risk / open question | Control in code |
|---|---|---|---|
| Analytics storage | Daily channel metrics and per-video period totals from the Analytics API stored per workspace + channel (`analytics_daily`) | How long API data may be stored and refreshed | `ANALYTICS_RETENTION_DAYS` (30) purge in the scheduler; rows are tenant + channel scoped; deleted on disconnect (default) and on workspace deletion |
| Derived labels | "Above / below your typical video" computed from API data | Derived metrics from API data may be restricted or require disclosure | **Off by default** (`YOUTUBE_DERIVED_ANALYTICS_ENABLED=false`); when on, computed per request and **never stored** |
| Topic feedback | Median views per topic profile, which could steer future topics | Using API data to drive generation is derived use | Same flag; nothing is fed back into automation automatically |
| Scheduled uploads | `publishAt` with privacy Private until then | Product must not change visibility outside the user's choice | Visibility forced Private when scheduled; the checklist requires a future time (≥15 min, ≤180 days); the worker re-checks |
| Upload integrity | One approved video → one upload | Duplicate uploads, wrong channel | Authenticated channel id re-checked before every upload; duplicate protection; AMBIGUOUS + RECONCILE UPLOAD; never auto-retried |
| Disclosure | Synthetic media + made-for-kids | Misdeclaration | Both always sent explicitly; synthetic media defaults to TRUE (AI narration) and is shown on the publish form |
| Disconnection | Disconnect revokes the token at Google and deletes it; queued uploads canceled | Scheduled videos already on YouTube stay scheduled there | UI states that videos on YouTube are not changed; analytics purged on disconnect |
| Deletion | Workspace deletion purges tokens, analytics, media, accounts (after grace) | Usage ledger / redacted audit retained (ids only) | `purge_workspace`; ledger and audit retention needs legal confirmation |
| Quota | Platform-side estimate per method and bucket (Video Uploads / General / Search) | Exceeding a bucket; estimate drift | `api_usage` per bucket, atomic upload reservations, admin warnings at 80% / 100% per bucket, uploads wait for the Pacific-midnight reset (never fail or retry blindly), Google `quotaExceeded` marks the bucket used up |
| Branding | "Post to YouTube" button, YouTube links | Branding guidelines | REVIEW against the YouTube Branding Guidelines before launch |
| Multiple accounts | One workspace may connect several channels; a channel cannot belong to two workspaces | — | Enforced at OAuth callback |

Open items (all NOT READY): policy review of storing analytics for 30 days; whether derived insights may ever be enabled;
retention of the usage ledger after deletion; the YouTube API Services audit if Google requests one.
