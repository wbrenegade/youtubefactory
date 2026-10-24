# Production launch checklist (nothing below is done unless marked)

Legend: [ ] not done · [x] done in Phase 16 (code/test only) · REQUIRES DEPLOYMENT / GOOGLE VERIFICATION / LEGAL REVIEW / STRIPE LIVE SETUP

## Recommended architecture (no provider chosen; no costs estimated)
* Frontend + API (`saas.bootstrap web`): container hosting behind a managed HTTPS load balancer (2+ instances).
* Workers (`saas.bootstrap worker`): separate containers/VMs with FFmpeg, CPU-sized for rendering, ephemeral disk, egress policy.
* Scheduler (`saas.bootstrap scheduler`): one small container (safe to run 2 — slot keys are unique).
* Database: managed PostgreSQL with PITR backups.
* Queue: the database (current). Managed Redis only if/when a Redis adapter is added.
* Assets: S3-compatible private bucket (S3 / R2 / B2) with versioning + lifecycle.
* Secrets: provider secrets manager. Monitoring: error tracking (Sentry-compatible) + metrics/logs (OpenTelemetry-compatible).

## Checklist
- [ ] Domain + DNS — REQUIRES DEPLOYMENT
- [ ] HTTPS certificates, HSTS — REQUIRES DEPLOYMENT (app sends HSTS when PUBLIC_BASE_URL is https)
- [ ] Production PostgreSQL (`python -m saas.bootstrap migrate`) — REQUIRES DEPLOYMENT  ([x] migrations tested on PostgreSQL 16)
- [ ] Production object storage (private bucket, versioning, lifecycle) — REQUIRES DEPLOYMENT ([x] S3 adapter tested with a fake client; boto3 not yet installed)
- [ ] Queue: DB-backed (no Redis needed) — REQUIRES DEPLOYMENT of worker
- [ ] Worker containers with FFmpeg, egress restrictions, ephemeral disks — REQUIRES DEPLOYMENT
- [ ] Scheduler container — REQUIRES DEPLOYMENT
- [ ] Stripe live products/prices — STRIPE LIVE SETUP (not created; TEST mode only)
- [ ] Stripe webhook endpoint `https://<domain>/api/stripe/webhook` + secret — STRIPE LIVE SETUP
- [ ] Stripe Customer Portal configuration — STRIPE LIVE SETUP
- [ ] Google Cloud Web OAuth client + redirect URI + authorized domain — REQUIRES GOOGLE VERIFICATION
- [ ] OAuth consent screen verification (sensitive/restricted YouTube scopes) — REQUIRES GOOGLE VERIFICATION
- [ ] YouTube Data API quota extension — REQUIRES GOOGLE VERIFICATION
- [ ] Implement SaaS resumable YouTube upload (`HttpGoogleClient.upload_video`) — NOT IMPLEMENTED
- [ ] Privacy Policy (`/privacy` is a DRAFT) — LEGAL REVIEW
- [ ] Terms of Service (`/terms` is a DRAFT) — LEGAL REVIEW
- [ ] Data deletion page (`/data-deletion` is a DRAFT) — LEGAL REVIEW ([x] staged deletion implemented + tested on temp tenants)
- [ ] Support email + security contact — not provided
- [ ] Email delivery provider (verification, reset, billing, video ready) — NOT IMPLEMENTED (outbox only)
- [ ] Monitoring/alerting (errors, queue depth, worker heartbeat `/ready`, spend) — REQUIRES DEPLOYMENT
- [ ] Backups + restore drill (Postgres PITR, bucket versioning, secret versioning) — REQUIRES DEPLOYMENT
- [ ] Beta accounts via invite codes ([x] invite-only is the default)
- [ ] Platform cost limits set for production (`PLATFORM_MAX_*`) ([x] enforced in code + tested)
- [ ] Incident response runbook (maintenance mode [x] implemented; on-call, comms, key rotation steps not written)
- [ ] Penetration test + dependency audit
- [ ] Migration of local data: dry-run tool only ([x] `python -m saas.tools.migrate_local --target-workspace <id>`; apply NOT IMPLEMENTED)

## Phase 17 status (2026-10-22) — machine-readable gates: deploy/release_gates.json
- [x] SaaS resumable YouTube upload implemented (MOCK + REAL TEST modes); real upload NOT yet performed (needs explicit approval)
- [x] Email delivery implemented (OUTBOX / SANDBOX / LIVE_PROVIDER); live provider + domain (SPF/DKIM/DMARC) — REQUIRES DEPLOYMENT
- [x] Local production-like staging: running; MOCK journey 45/45, security probe 28/28, backup→restore drill 8/8
- [ ] Cloud staging — REQUIRES DEPLOYMENT (docs/saas/DEPLOY_STAGING.md)
- [ ] Pillow ≥ 13 in the SaaS image (security advisories)
- [ ] Google verification / quota extension — packages drafted, NOT submitted
- [ ] Legal drafts in docs/saas/legal — REQUIRES LEGAL REVIEW
