# Phase 16 focused security review

Scope: `saas/` (web, auth, tenancy, jobs, billing, storage, youtube, scheduler, account), the SSRF guard added to
`scripts/youtube_factory/phase3/net.py`, and the SaaS frontend. Reviewed against the threat model "untrusted internet customers,
one shared backend, shared workers running FFmpeg and paid AI providers".

## Issues found during the review and FIXED (each has a regression test)

| # | Finding | Fix |
|---|---|---|
| 1 | Failed-login counter and lockout were rolled back with the failing request (lockout never triggered) | failure recorded in its own committed transaction |
| 2 | YouTube token revocation (channel status + notification) was rolled back with the failing request | revocation committed in its own transaction |
| 3 | `ADMIN_EMAILS` granted platform admin at signup, before email verification (invite holder could claim the admin address) | admin granted only after email verification; admin context requires a verified email |
| 4 | A long stage (render) could outlive the 5-minute lease → another worker's recovery could restart a live job (double work / double paid call) | background lease keeper, conditional on attempt id |
| 5 | Chunked upload without Content-Length bypassed the size limit (memory DoS) | streamed upload with a hard cap |
| 6 | No Origin check on mutations (login CSRF via cross-site form post) | mutations with a foreign Origin are refused |
| 7 | `net.http_request` could be pointed (directly or by redirect) at localhost / metadata / private networks | SaaS-mode guard on the first request and every redirect (off in local mode) |

## Area review

* **Authentication**: scrypt (hashlib, N=2^15) password hashing, constant-time compare, dummy verify for unknown accounts, lockout,
  server-side sessions (only SHA-256 of the token stored), HttpOnly + Secure + SameSite=Lax cookies, absolute + idle expiry,
  logout revocation, reset revokes all sessions, single-use expiring verification/reset tokens, recent re-auth for deletion.
* **Authorization / tenant scoping**: all customer queries via `tenancy.get_owned/list_owned` (404 for foreign ids); worker,
  scheduler and publisher re-check workspace equality; admin is a separate namespace (404 for non-admins), audited.
  Cross-tenant tests cover topics, videos, channels, jobs, automation, analytics, assets/signed links, billing, publishing,
  notifications and background job execution.
* **OAuth**: server-side web flow, PKCE S256, state hashed + single use + 10 min + bound to user/workspace/session, code never
  exchanged for a mismatched session, channel ids only from the API, channel already in another workspace is not taken over,
  reconnect must return the same channel, refresh tokens Fernet-encrypted (MultiFernet rotation), never sent to the browser.
* **Billing webhooks**: Stripe HMAC signature + 5-minute tolerance, idempotent by event id (+ unique constraint for races),
  out-of-order protection by event `created`, live events refused unless live billing is explicitly allowed, browser can never set
  plan/status, live keys refused at startup and in the gateway.
* **File access / storage**: keys generated server-side, strict key regex, path containment for the local backend, tenant prefix
  checks, private S3 with SSE and short-lived presigned URLs, local signed URLs bound to asset + workspace + expiry, uploads typed by
  file signature (never by name/Content-Type), internal names, never executed.
* **Subprocess / FFmpeg**: no `shell=True`, `os.system` or `os.popen` anywhere (test-enforced). Customer text reaches TTS via a
  file and visuals via PIL; FFmpeg receives only internally generated paths and fixed options. No customer-controlled flags.
* **Admin endpoints**: platform admin + verified email + CSRF; every view/action audited; job internals passed through `redact()`;
  no password hashes, tokens or encrypted blobs in responses (tested).
* **Secrets**: environment only; `.env.saas.example` has placeholders; SaaS mode fails closed without an encryption key, URL signing
  secret, PostgreSQL URL and CORS origins; structured logs exclude query strings and are redacted.
* **Rate limiting**: DB-backed fixed windows (multi-process safe) for login, signup, password reset, OAuth start, generation,
  uploads, analytics sync, publishing and webhooks; failures still count.

## Unresolved risks (accepted for now; must be addressed before/at launch)

1. **DNS rebinding / TOCTOU** in the SSRF guard (validated before connect). Mitigate with an egress proxy or network policy that
   blocks private ranges from worker containers. REQUIRES DEPLOYMENT.
2. **Request body limits for chunked JSON** rely on the reverse proxy; configure a body-size limit at the load balancer.
3. **Rate limiting by client IP** depends on correct proxy headers (`FORWARDED_ALLOW_IPS`); misconfiguration collapses all users into
   one bucket or allows spoofing.
4. **Signup reveals existing emails** (409). Low risk in invite-only beta; switch to an email-based flow before open signup.
5. **Targeted lockout** (an attacker can lock a known account for 15 minutes). Consider CAPTCHA-free step-up (email link) later.
6. **Signed file URLs are bearer links** for 5 minutes. Do not log full URLs; keep TTL short.
7. **Analytics retention period** (30 days default) and API-derived data handling need YouTube API Services policy/legal review.
8. **Real SaaS upload to YouTube is NOT IMPLEMENTED** (`HttpGoogleClient.upload_video`); publishing is tested only with fakes.
9. **Email delivery is NOT IMPLEMENTED** (outbox only), so verification/reset emails are not actually delivered yet.
10. **No malware scanning** of uploads (images only, signature-checked). Add before allowing other types.
11. **Per-tenant work directories share one worker filesystem**; use ephemeral worker disks and clean work dirs after upload.
12. **Postgres row-level security is not used**; isolation is enforced in the application layer only (tested). RLS could be added
    as defense in depth.
13. **Penetration test / dependency audit not performed.**

## Phase 17 additions (2026-10-22)

Fixed in Phase 17 (each with a regression test or staging probe):

| # | Finding | Fix |
|---|---|---|
| 14 | A forged/unknown OAuth `state` raised AttributeError → HTTP 500 | explicit 400 |
| 15 | An OAuth state presented by the WRONG session was rejected but stayed usable afterwards | the state is burned on any mismatched use |
| 16 | The request session committed AFTER the response was sent: a failing commit (constraint violation, lost DB connection) returned **200 for data that was rolled back** | session dependency `scope="function"` commits before the response; post-response work moved to a separate dependency |
| 17 | Post-login `next` parameter followed any URL (open redirect: `//evil`, `/\evil`) | `safeNext()` allows same-site `/app/...` paths only |
| 18 | Docker build context included the desktop app's runtime data (`ui/backend/data`: automation state, a browser test profile) | allowlist `.dockerignore`; image verified free of local data/tokens/.env; `ui/backend/data/` added to `.gitignore` |
| 19 | Migration 0003 boolean defaults rendered as integer (fails on PostgreSQL) | `sa.false()`; migration tests on PostgreSQL 16 |
| 20 | Fake Stripe customer ids collided across process restarts (staging) | unique ids in long-running fake mode |

New controls: authenticated-channel re-check before every upload, AMBIGUOUS + RECONCILE UPLOAD (never auto-retried), environment
channel allow/block lists (operator's production channel blocked), quota estimate + 80 % warnings, outbox email with sandbox
allowlist and post-delivery link scrubbing, startup refusals (weak keys/secrets, SQLite, public bucket, live Stripe outside
production, non-HTTPS/invalid callbacks, missing secrets), infrastructure egress isolation (internal network + allowlisting proxy),
non-root read-only containers, FFmpeg/FFprobe local-protocol whitelist, fail-closed cost guards, enforcement without data deletion,
data export without secrets, complete deletion incl. accounts, secret scanner in CI.

Still open (Phase 17):
* **Pillow 12.3.0 has 35 advisories (fixed in 13.0.0)** — the SaaS parses customer images with it. Upgrade before production (needs the desktop render regression suite because `requirements.txt` is shared).
* react-router 6.x advisories (mitigated in code; v7 upgrade pending).
* Rate limiting keys on the client IP: behind a TCP forwarder or a misconfigured proxy all clients share one IP (seen on local
  staging; the drills clear the counters). In the cloud, terminate at the ALB and set FORWARDED_ALLOW_IPS to the ALB subnets.
* SeaweedFS (local staging) has no object versioning and no SSE-S3; the cloud bucket must provide both.
* Not penetration-tested. See PEN_TEST_CHECKLIST.md.
