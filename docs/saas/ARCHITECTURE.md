# FaceFree SaaS — Architecture (Phase 16)

Status: **implemented and tested locally/in isolation. NOT deployed. No live billing. No customer data migrated.**

## Runtime modes

| `APP_MODE` | What runs | Auth | Database | Notes |
|---|---|---|---|---|
| `local` (default) | Desktop Control Center (`ui/backend/app.py`, port 8765) | trusted single user | SQLite / JSON files | Unchanged. Never imports `saas.web` or SQLAlchemy (tested). |
| `saas` | `saas.bootstrap web` / `worker` / `scheduler` | email + password sessions | PostgreSQL (required) | Startup fails closed on unsafe config (live Stripe key without opt-in, no encryption key, non-Postgres DB, no CORS origins). |
| `test` | Automated tests, dev preview | same as SaaS | temporary SQLite or a throwaway PostgreSQL schema | Fake Stripe / Google / engine. |

## Layers

```
React SaaS app (ui/frontend/saas.html, src/saas/*)         React local app (index.html) — unchanged
        │ HTTPS, HttpOnly session cookie + CSRF header
FastAPI web (saas/web.py) — auth, tenant context, rate limits, enqueue only
        │
Tenant context (saas/tenancy.py) → entitlements (saas/billing.py) → job queue (DB, saas/jobs.py)
        │                                                         │
Stripe webhooks (verified)                                  worker process(es) (saas/jobs.py Worker)
                                                                  │ FactoryPipelineEngine → existing scripts/youtube_factory pipeline
                                                                  │ per-workspace work dir; outputs → object storage (saas/storage.py)
scheduler process (saas/scheduler.py): automation slots, retention, deletion purges
YouTube (saas/youtube.py): web OAuth, encrypted per-channel tokens, analytics, publishing
```

The generation pipeline is **not duplicated**: `FactoryPipelineEngine` runs the existing `new_idea` + `run_pipeline` and the
Phase 13/14 deterministic script/visual evaluators inside `WORK_ROOT/tenants/<workspace_id>/factory/` (configuration only is copied in;
no other tenant's data, no local desktop data, no tokens).

## Data model (saas/models.py, migrations in saas/migrations)

Identity (rev 0001): users, workspaces, workspace_memberships (owner/admin/member), auth_sessions, auth_tokens, invites, audit_events.
Product (rev 0002): channels, youtube_credentials (encrypted), oauth_states, topics, videos, generation_jobs, job_events, assets,
automation_profiles, automation_slots, analytics_connections, analytics_daily, subscriptions, usage_ledger (append-only),
webhook_events, notifications, email_outbox, platform_settings, worker_heartbeats, rate_limit_buckets.
Every customer-owned table has `workspace_id` (asserted by tests). Entitlements are derived from `saas/plans.json` + subscription state
(no mutable entitlement counters).

## Jobs

`POST /api/generate` validates (ownership, channel/topic profile match, maintenance, feature flags, subscription access, credits incl.
queued jobs, queue limit), creates `Video` + `GenerationJob(QUEUED)`, returns 202. Idempotent per `requestId`.

States: `QUEUED → STARTING → RESEARCHING → SCRIPTING → NARRATION → VISUALS → RENDERING → QC → READY` plus `NEEDS_ATTENTION`, `FAILED`,
`CANCELED` (and `PUBLISHING` for upload jobs).

Worker: atomic conditional claim (one owner), per-plan concurrency enforced at claim, lease + attempt_id on every write (a recovered
worker can never write), `paid_stage_in_flight` committed before every paid stage. Crash during a paid stage → `NEEDS_ATTENTION`, never
auto-retried. Infrastructure failures outside paid calls → automatic retry up to `JOB_MAX_ATTEMPTS`, then `FAILED` + credit released.
Platform daily cost cap → job waits (`not_before`), credit untouched. Maintenance → no new claims; running jobs finish.

Credit policy (usage_ledger): RESERVED when paid production starts; COMMITTED at READY, or when the job ends after paid work (needs
attention / canceled mid-way / uncertain paid stage); RELEASED on infrastructure failure, cancel before paid work, or pre-run refusal.
A retry of the same job never consumes a second credit.

## Data categories

| Category | Examples | Storage | Retention |
|---|---|---|---|
| Customer-created | topics, notes, approvals, automation settings | Postgres | until deletion |
| Factory-derived | scripts, narration, renders, thumbnails, job logs | object storage + Postgres | until deletion |
| API-derived (YouTube) | channel titles/handles, analytics_daily | Postgres | `ANALYTICS_RETENTION_DAYS` (default 30; **needs YouTube API policy/legal review**) and purged on disconnect |
| Billing | subscription state, webhook events, usage ledger | Postgres | kept after deletion (legal retention TBD) |
| Security | audit events (redacted), sessions | Postgres | audit kept; sessions deleted with workspace |

## Backups (documentation only — nothing is configured yet)

* PostgreSQL: managed PITR (≥7 days) + daily logical dump to a separate account/region; quarterly restore drill. **REQUIRES DEPLOYMENT.**
* Object storage: bucket versioning + lifecycle (noncurrent versions 30 days); separate backup bucket for renders optional. **REQUIRES DEPLOYMENT.**
* Secrets: `TOKEN_ENCRYPTION_KEY` and Stripe/Google secrets in a secrets manager with versioning; losing the encryption key makes stored
  YouTube credentials unrecoverable (customers would reconnect). **REQUIRES DEPLOYMENT.**

## Google OAuth readiness (nothing submitted)

* Client type: **Web application** (separate from the desktop client used by local mode).
* Redirect URI: `https://<domain>/api/oauth/youtube/callback`; authorized domain: `<domain>`.
* Scopes: `youtube.upload`, `youtube.readonly`, `yt-analytics.readonly` (sensitive/restricted → **REQUIRES GOOGLE VERIFICATION**, likely a
  security assessment for restricted scopes; confirm current requirements before submission).
* Consent screen: app name, logo, support email, privacy policy URL (`/privacy`), terms URL (`/terms`), data deletion (`/data-deletion`).
  All three pages are **DRAFTS** and need legal review.
* YouTube API quota (granular model since June 2026): videos.insert has its own bucket (default 100 uploads/day), search.list its own (100/day), everything else shares 10,000 units/day. One upload = 1 upload call + ~52 general units. A quota extension is needed only past ~100 uploads/day.
* Verification status: **NOT STARTED**.
