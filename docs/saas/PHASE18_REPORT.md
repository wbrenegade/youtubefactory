# Phase 18 report — live automation diagnosis, hardening, private cloud beta preparation (2026-10-23)

Rules kept: nothing published to Before You Replace It; local OAuth tokens untouched; no local projects migrated; signup invite-only;
no Stripe live; no real card; derived YouTube analytics OFF; no cloud resources, accounts, Stripe objects, Google submissions, quota
requests, real uploads, paid generations, external emails or external repos created. Accepted local projects: unchanged (read-only).

1. **Live automation root cause** — two latent bugs in `AutomationEngine._advance_slot` plus a visibility gap
   (docs/AUTOMATION_INCIDENT_2026-10-22.md): (a) `q.get(q_id)` on the factory `Queue`, which has no `get()` → `AttributeError` before
   the slot was marked IN_PRODUCTION, swallowed by the tick loop on every tick (1,482 times, 16:00:09Z → 04:30Z) while the dashboard
   said WAITING; (b) behind it, `make()` refused I3 as a duplicate of its own queue entry (similarity 1.0). All other gates verified
   from live state: scheduler running, 1 thread, last_tick advancing, runtime lock held/self, no heavy-job lock, no UI job, profile
   enabled/unpaused/ASSISTED, buffer 0, budget OK (lifetime $3.4194/$5.00 → $1.5806 left ≥ $0.25 reserve; daily $0.00/$1.00; weekly
   $0.6504/$1.50; project $0.00/$0.75), missed-slot policy not yet applicable.
2. **Fix** — `queue_item()` lookup; project created with `exclude={"queue/<id>"}` and bound to slot + queue item BEFORE the paid
   pipeline (factory-autopilot order); claimed item released if production fails before a project exists; startup reconciliation
   for orphaned items; tick errors recorded with location and shown as `SCHEDULER ERROR`; missing queue item → slot blocked (no
   invented topic). 7 regression tests drive a slot through the real Queue + real duplicate detection.
3. **Stuck slot final state** — outcome C: blocked for a documented reason. Fri 23 Oct slot FAILED (attempt 1), no project created,
   spend delta $0.00; profile PAUSED by your STOP_ON_FAILURE policy; I3 back to `queued`. Three approved restarts of 8765.
4. **Next live slot** — publish Mon 2026-10-26 09:00 PT (production Sun 25 Oct 09:00 PT = 16:00Z). It will pick I3 **only after you
   click Resume** (STOP_ON_FAILURE requires a human). ASSISTED gates still stop for script review; nothing auto-publishes.
5. **Pillow** — 12.3.0 → **13.0.0**. Golden images 33/36 identical, 3 differ ≤ 1/255 (not visible); live venv 36/36 identical to the
   validated set; pip-audit: no known vulnerabilities.
6. **react-router** — 6.28 → **7.18.4** after a scratch build + browser smoke test of both UIs; npm audit 0 vulnerabilities.
7. **Rate-limit proxy fix** — `client_ip()` honours X-Forwarded-For only from `TRUSTED_PROXY_CIDRS`, walking right-to-left; uvicorn
   proxy headers off; "trust everything" refused at startup. Local staging edge is now Caddy (TLS + overwritten XFF) at the only
   trusted address 172.30.0.10. Tests: trusted, untrusted, spoofed, multi-hop, malformed, end-to-end per-client limits. Probe verified a
   forged header is ignored on the running stack.
8. **Cloud provider** — AWS (unchanged rationale: network-enforced worker egress). 9. **Architecture** — docs/saas/CLOUD_BETA_PLAN.md
   (ALB → web; worker, scheduler, egress proxy on Fargate; RDS PostgreSQL 16; private S3; Secrets Manager; CloudWatch).
10. **Cloud URL** — NONE: not deployed (no AWS account/credentials or domain on this machine; requires your approval).
11–16. **PostgreSQL / object storage / versioning+encryption / workers / scheduler / backups** — cloud: NOT CREATED. Hard
   requirements recorded (versioning, SSE, Block Public Access, lifecycle, PITR). Local staging re-verified: S3 contract 3/3;
   backup→restore 8/8 (31 tables, identical counts + checksums).
17. **Email** — staging SANDBOX via Mailpit works (verification, reset, video ready, billing problem, needs attention delivered in the
   journey). Real provider + verified domain: NOT CONFIGURED (needs your domain + provider choice; no external email sent).
18. **Google OAuth** — staging Web client NOT created (needs the cloud domain). Scopes: youtube.upload, youtube.readonly,
   yt-analytics.readonly — all sensitive, none restricted. 19. **Verification** — NOT SUBMITTED. 20. **Quota** — NOT REQUESTED;
   default 10,000 units/day applies to the cloud; local MOCK staging uses a 100,000 mock allowance (no Google quota consumed).
21. **Test channel** — not created (your action). 22. **Real test upload** — NOT DONE (needs approval + test channel).
23. **Stripe TEST** — STOPPED: the Stripe CLI is logged into "Renegade Made Graphix" (acct_1TQHMZ…), not a YouTubeFactory account,
   and its CLI keys expired 2026-08-07. 24. **Billing journey** — proven with the fake TEST gateway + signed webhooks (journey).
25. **Measured generation cost** — NONE (no paid generation; needs approval). 26. **Beta caps** — max 5 users (enforced in the
   journey), 5 channels, cloud plan: 1 concurrent job, 5 generations/day, $0.75/job, $2/day, $10 total. Operator `delete-account`
   added (staging only) so test accounts never exhaust the cap.
27. **Monitoring** — admin observability + health verified locally; CloudWatch alarms planned, not created.
28. **Legal** — drafts unchanged, REQUIRES LEGAL REVIEW. 29. **YouTube compliance** — review drafted; derived analytics flag OFF.
30. **Internal security test** — **PASS** (local staging probe 29/29; regression suites green). 31. **Independent pen test** — NOT YET COMPLETED.
32. **Exact totals** — full suite **828 OK (7 skipped)** (after the DATABASE_URL-from-secrets change; 826 before); PostgreSQL suite **178 OK (3 skipped)**; real S3 **3/3**; frontend
   typecheck + build OK; migrations OK (inside both suites); secret scan **465 files, 0 findings**; pip-audit **0 known vulns**; npm
   audit **0**; security probe **29/29**; backup/restore **8/8**; MOCK journey **46/46**; Pillow-13 isolated suite 816 OK; golden
   36/36 deterministic; cloud S3 contract / cloud journey / cloud backup: **NOT RUN (no cloud)**.
33. **Blockers to private (cloud) beta** — AWS account + deploy credentials; a domain for staging.<domain>; your approval of the
   billable resource list; email provider + verified sender; Google staging OAuth client; then the cloud drills (S3, PITR restore,
   journey, probes).
34. **Blockers to accepting money** — all of 33, plus: a dedicated Stripe account (or confirmation of which account), Stripe TEST flow
   on the real API, live mode approval, legal review of Terms/Privacy/refunds, Google verification for the sensitive scopes.
35. **Blockers to public launch** — all of 34, plus: YouTube quota extension, YouTube compliance review, independent pen test,
   monitoring/on-call, measured generation costs, open (non-invite) signup decision.

## Final readiness
* **LOCAL DESKTOP: READY** — after you click **Resume** on Before You Replace It (paused by STOP_ON_FAILURE after the bug).
* **LOCAL SAAS STAGING: READY** — 9 services healthy; journey 46/46; probe 29/29; backup/restore 8/8.
* **PRIVATE CLOUD BETA: NOT READY** — items in 33.
* **PAID PRIVATE BETA: NOT READY** — items in 34.
* **PUBLIC PAID LAUNCH: NOT READY** — items in 35.
