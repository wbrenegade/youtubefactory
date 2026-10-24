# Phase 17 report — SaaS completion + private staging beta (2026-10-22/23)

Scope rules honoured: STAGING ONLY. No Stripe live charges or objects (nothing created in Stripe at all), no public registration
(invite-only; no invite created automatically — only by an operator command or an admin), no local production data migrated, Before
You Replace It credentials/token/automation untouched (its channel id is blocked in every SaaS environment), nothing published to a
real YouTube channel, no Google verification or quota request submitted, no paid OpenAI / AI-image call, secrets never printed or
committed. Local production checks after the work: 340/340 accepted-project files unchanged; lifetime spend $3.4194 / $5.00;
production lock held; automation ENABLED/WAITING.

Test results: see section 32 (exact numbers).

## The 35 items

1. **Real SaaS YouTube upload** — `saas/publishing.py` + `saas/youtube.py HttpGoogleClient`: official Data API resumable upload
   (session, chunked PUT, 308 resume, status query), thumbnails.set, videos.list verification, uploads-playlist lookup. Per
   workspace/channel encrypted credential; authenticated channel id re-checked before EVERY upload. PublishAttempt states QUEUED,
   VALIDATING, UPLOADING, PROCESSING, SCHEDULED, PUBLISHED, FAILED, AMBIGUOUS, CANCELED with workspace, channel, video, job/attempt
   ids, YouTube id, timestamps, safe diagnostic. Never auto-retried when uncertain; RECONCILE UPLOAD (check channel / link verified id
   / confirm not uploaded / refresh). Publish now + schedule (date, time, timezone; private until publishAt; ≥15 min, ≤180 days).
   Metadata: title, description, tags, category, thumbnail, visibility, made-for-kids, contains_synthetic_media (Phase 8.1
   regression test still passes). Full pre-upload checklist (`POST /api/videos/{id}/publish/check`). Modes MOCK YOUTUBE (default)
   / REAL TEST YOUTUBE (allow-listed channels only). Real upload: **NOT performed** (needs your explicit approval + a test channel).
2. **Quota accounting** — `saas/quota.py`: per-method units (videos.insert 1600, thumbnails.set 50, search.list 100, list calls 1),
   Pacific-day buckets, labelled ESTIMATE, admin warnings at 80 % and 100 %, uploads refused when the estimate cannot afford one.
   Staging measured 8,218 estimated units for 5 mock uploads (YOUTUBE_QUOTA_REQUEST.md).
3. **Email abstraction** — `saas/email.py`: providers SES / Postmark / SendGrid (SMTP relays), Resend (HTTPS), generic SMTP; modes
   OUTBOX / SANDBOX (allowlist; staging default, Mailpit) / LIVE_PROVIDER (production only); outbox pattern (rolled-back requests
   send nothing), retries (3), delivery status, links scrubbed after delivery. Functions send_verification, send_password_reset,
   send_video_ready, send_automation_failure, send_billing_problem (+ needs_attention, youtube_disconnected). Tests never email anyone.
4. **Verification / reset** — single-use hashed tokens, 24 h / 30 min, resend invalidates older links, reset revokes all sessions.
5. **Hosted URLs** — PUBLIC_BASE_URL-driven; HTTPS required in staging/production; Google redirect must equal
   `<PUBLIC_BASE_URL>/api/oauth/youtube/callback`; Stripe success/cancel/portal URLs derive from it.
6. **Staging provider comparison** — AWS vs Google Cloud vs Fly.io; **chosen: AWS** (network-enforced egress, PITR, S3 versioning).
   Local staging deployed now; **cloud staging REQUIRES DEPLOYMENT** (docs/saas/DEPLOY_STAGING.md).
7. **Secrets** — DATABASE_URL, TOKEN_ENCRYPTION_KEY, SESSION_SECRET, STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, GOOGLE_CLIENT_ID/SECRET,
   EMAIL_PROVIDER_KEY, OBJECT_STORAGE creds, OPENAI_API_KEY: env/secret manager only; staging values generated into a git-ignored
   file and never printed; secret scanner clean.
8. **S3 validation** — boto3 against SeaweedFS: upload, download, private (anonymous read + list 403), presigned URL works then
   expires, tenant prefixes enforced, delete + delete_prefix, 20 MB multipart (multipart ETag). Startup refuses a public bucket.
   Lifecycle rules documented for the cloud bucket. SeaweedFS lacks versioning and SSE-S3 (cloud requirement).
9. **Backups** — scheduled `pg_dump` every 6 h (keep 8); **restore proven** into a temporary DB: 31 tables, identical counts +
   checksums (live heartbeat/rate-limit tables by count), revision, app-level join, credentials still encrypted; temp DB dropped.
10. **Egress restrictions** — internal Docker network (no route out); allowlisting CONNECT proxy is the only path; refuses loopback,
    RFC 1918, link-local, metadata, CGNAT, ULA, IP literals, non-443. Proven from inside the worker (8 checks).
11. **Container hardening** — uid 10001, read-only root FS, tmpfs `/tmp`, single writable `/work` volume (worker), `cap_drop: ALL`,
    no-new-privileges, CPU/memory/PID limits, no docker socket, allowlist build context. **FFmpeg re-audit**: inputs are internal paths;
    FFmpeg/FFprobe wrappers enforce `-protocol_whitelist file,pipe,fd` (network input refused, local render OK — verified in-container).
12. **Google readiness** — staging Web OAuth client steps, per-scope justification, data-handling statements, demo script
    (GOOGLE_VERIFICATION_PACKAGE.md). **Not submitted.**
13. **YouTube compliance review** — YOUTUBE_COMPLIANCE_REVIEW.md; `YOUTUBE_DERIVED_ANALYTICS_ENABLED=false` by default (insights
    endpoint 404; computed on request, never stored when enabled).
14. **Quota request package** — YOUTUBE_QUOTA_REQUEST.md (per-upload cost 1,652 units, projections). **Not submitted.**
15. **Stripe TEST flow** — proven on staging with the fake TEST gateway + signed webhooks: checkout, activation, credits, billing
    page, portal, upgrade, downgrade, failed payment → grace + email, recovery, cancellation → read-only, duplicate event, stale event.
    Duplicate subscriptions blocked (checkout → 409 MANAGE_BILLING → portal). `deploy/stripe/setup_test_mode.py` scripts products,
    prices, portal and webhook for TEST keys only — **NOT RUN** (as you chose). Real Stripe TEST API flow: NOT READY.
16. **Paid generation** — NOT RUN (needs explicit approval). MOCK end-to-end done first: **45/45** (invite → verify → subscribe →
    mock channel → topic → generate → review → publish now / schedule / ambiguous + reconcile → analytics → scheduler → export →
    support → cancellation → deletion). Proposal in COSTS.md.
17. **Analytics parity** — views, watch time, average view duration, average view %, subscriber change, 7-day trends, per-video
    totals (dimension=video); derived labels + topic feedback behind the flag.
18. **Automation parity** — strategies MANUAL_QUEUE / MIXED / AUTO_DISCOVERY (curated discovery, duplicate-checked, no cost);
    ready buffer default 0, 0–3, enabling with buffer > 0 requires an explicit acknowledgement of the warning; every run re-checks
    workspace, subscription, credits, channel and enabled state; admin scheduler pause.
19. **Emails wired** — verify, reset, video ready, needs attention, automation stopped, YouTube disconnected, billing failed;
    notification preferences (security emails always sent).
20. **Observability** — `/api/admin/observability`: active users, jobs by state, queue depth, failed 24 h, workers, scheduler, upload
    attempts, quota estimate, email failures, webhook failures, OAuth failures, storage, measured costs.
21. **Cost guards** — max paid generations/day, AI-image spend/day, single-video spend, daily spend, total staging spend; fail closed
    (unknown cost = maximum for guards); actual costs recorded, never invented; P50/P90 only after ≥5 measured videos (none yet).
    Observed trip on staging (cap 3/day) — job waited as designed.
22. **Legal drafts** — docs/saas/legal (Privacy, Terms, Data Deletion, AUP, AI Disclosure), all **REQUIRES LEGAL REVIEW**.
    Enforcement: suspend workspace, disable generation, disable publishing — data kept, still viewable/exportable.
23. **Data rights** — Export My Data (owner, recent password, no tokens/hashes/storage keys); end-to-end deletion test + staging purge
    (tenant tables empty, objects gone, account + its emails deleted; YouTube videos untouched).
24. **Support** — Contact Support creates a ticket with workspace id + request id only (message redacted); admin list.
25. **Error tracking** — `saas/observability.py`: Sentry when SENTRY_DSN + sentry-sdk present (no PII), else structured JSON logs;
    unhandled errors return a request id.
26. **Security testing vs staging** — 28/28 probe checks (cross-tenant, ID guessing, CSRF, CORS, session fixation, OAuth state misuse,
    malicious filename, oversized upload, executable disguise, SSRF/egress, redirects, injection-shaped input, webhook forgery +
    duplicate, TLS, cookie flags, non-root/read-only, FFmpeg). Worker lease takeover + duplicate upload: unit/integration tests.
    **Not a penetration test** (PEN_TEST_CHECKLIST.md). Bugs found + fixed: see SECURITY_REVIEW.md #14–#20.
27. **Dependency audit + lock** — pip-audit: Pillow 12.3.0 (35 advisories, fix 13.0.0) — **open**; npm: react-router 2 moderate
    (mitigated; v7 pending). Lock: constraints file `deploy/requirements-saas.lock.txt` (DEPENDENCIES.md).
28. **Beta controls** — invite-only; admin issue/list/revoke invites (codes shown once, never listed); operator CLI; caps: max users,
    max total channels, max concurrent jobs, max daily generations.
29. **.env.production.example** — names/placeholders only (+ deploy/staging/.env.staging.example).
30. **Health** — public `/health` = `{"ok": true}`; admin `/api/admin/health`: migration current, storage, worker/scheduler, email
    mode/provider configured, Stripe mode, Google client/redirect validity + HTTPS, quota, beta caps — no secrets (tested).
31. **Startup refusal** — weak/placeholder encryption key, weak session secret, SQLite, public bucket, Stripe live without allow (and
    never outside production), invalid redirect, HTTP callback, missing required secrets, production with mock YouTube / outbox email
    / local storage (16 cases tested; messages never contain values).
32. **Tests (exact numbers)** —
    * Full Python suite (SQLite, fakes; `python -m unittest discover -s tests`): **809 tests, OK, 7 skipped** (3 = real-S3 tests,
      run separately below; 4 = PostgreSQL-only tests that skip on SQLite).
    * PostgreSQL 16 suite (all Phase 16 + Phase 17 SaaS modules incl. migrations, `YTF_TEST_POSTGRES_URL`): **168 tests, OK, 3 skipped**
      (the real-S3 tests).
    * Real S3 (SeaweedFS via boto3): **3/3 OK**. Migrations fresh / 0001→head / 0002→0003 with data / schema == models: OK on SQLite + PostgreSQL.
    * Frontend: `npm run build` (tsc -b + vite, local + SaaS entries): **OK**; local app bundle hash unchanged.
    * Docker: staging image builds; staging compose, placeholder-env (CI) compose and dev compose all validate.
    * Staging drills: MOCK journey **45/45**, security probe **28/28**, backup→restore **8/8**.
    * Secret scan: **445 files, 0 findings**. pip-audit: **1 package (Pillow, 35 advisories)**. npm audit (prod): **2 moderate** (react-router).
    * Phase 17 test files: test_phase17_publishing (21), _http_youtube (10), _email (15), _platform (30 + 1 inherited contract test), _security (13) = 89 new test functions.
33. **Deploy + rollback** — DEPLOY_STAGING.md: DNS, TLS, env/secrets, migrations, storage, worker, scheduler, web, health; rollback
    by previous image digest, forward-only migrations (no destructive downgrade), worker drain file, scheduler pause, PITR restore.
34. **CI** — `.github/workflows/saas-ci.yml`: Python suite, PostgreSQL tenant/security/migration suites, frontend typecheck/build,
    npm/pip audits, secret scan, compose validation, release gates; read-only token; image build only on `main` pushes by the owner;
    no deploy from untrusted branches. Release gates: `deploy/release_gates.json` + `deploy/ci/release_gates.py`.
35. **NOT READY gates** — Google verification, YouTube quota, YouTube compliance review, real upload, Stripe TEST (real API) + live,
    legal, live email provider, cloud staging + managed backups, pen test, monitoring/alerting, paid generation measurement,
    Pillow upgrade.
