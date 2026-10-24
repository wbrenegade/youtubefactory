# Penetration test checklist (for an INDEPENDENT tester). YouTubeFactory has NOT been penetration-tested.

What exists today: automated regression tests (tests/test_phase16_*, tests/test_phase17_security.py) and a black-box probe against
local staging (deploy/staging/security_probe.py, 28/28). These are not a pen test.

Scope: https://staging.<domain> (cloud staging with MOCK or REAL TEST YouTube), test accounts in two workspaces, one admin account.

- [ ] AuthN: credential stuffing / lockout behaviour, timing (user enumeration), password reset token entropy/expiry/reuse, session
      fixation, session expiry (idle + absolute), logout revocation, cookie flags, re-auth for export/deletion
- [ ] AuthZ / tenancy: IDOR on every `/api/*` id (topics, videos, jobs, channels, automation, publish-attempts, notifications,
      analytics, support, files), admin namespace from non-admins, role checks (owner/admin/member)
- [ ] CSRF (missing/forged header, login CSRF via cross-site POST), CORS misconfiguration, clickjacking (frame-ancestors)
- [ ] OAuth: state replay/fixation/cross-session use, code injection, redirect_uri manipulation, channel takeover across workspaces,
      reconnect to a different channel, token leakage in logs/URLs/responses
- [ ] Open redirect (login `next`, OAuth error paths), host-header attacks, X-Forwarded-For spoofing vs rate limits
- [ ] Uploads: polyglot files, oversized/chunked bodies, filename traversal, content-type confusion, image parser (Pillow) DoS
- [ ] SSRF: any URL the server fetches (visual providers, research sources) incl. redirects, DNS rebinding, IPv6, metadata endpoints;
      verify the egress proxy is the only route
- [ ] Command / argument injection into FFmpeg and TTS; FFmpeg protocol whitelist bypasses (concat, subfile, data)
- [ ] Stripe webhooks: signature bypass, replay, out-of-order, live-mode events in test config, duplicate subscriptions
- [ ] YouTube publishing: duplicate uploads (races on the same video), forced publish without approval, visibility/schedule tampering
- [ ] Jobs: lease takeover between workers, retry of paid stages, cost-cap bypass, queue flooding / per-tenant fairness
- [ ] Storage: signed URL reuse across assets/workspaces, expiry, bucket listing/public read, tenant prefix escapes
- [ ] Secrets: image layers, env exposure via errors/admin endpoints, logs, frontend bundles
- [ ] Infrastructure: container escape surface (non-root, read-only FS, no docker socket), network segmentation, TLS config
- [ ] Data rights: export completeness without secrets; deletion completeness (DB, storage, backups policy)
- [ ] Dependency review (pip-audit, npm audit) at test time

Known open findings to give the tester: see SECURITY_REVIEW.md "Unresolved risks" and PHASE17_REPORT.md "Open findings".
