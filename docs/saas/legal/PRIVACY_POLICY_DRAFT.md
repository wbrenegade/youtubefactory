# Privacy Policy — INTERNAL DRAFT — REQUIRES LEGAL REVIEW

> **Superseded on 2026-11-07.** The published text is in `ui/frontend/src/saas/root.tsx` (`legalDocs`) and served at /privacy and /terms. Edit it there; this file is kept only as history.

> Not legal advice. Not published. Placeholders in [brackets]. Must be reviewed by qualified counsel for every jurisdiction served.

**Who we are.** [Legal entity], operator of FaceFree ("we"). Contact: [privacy email]. [EU/UK representative if required.]

**What we collect.**
* Account: email address, password (stored only as a salted scrypt hash), display name, notification preferences.
* Workspace content: topics, scripts, generated videos, thumbnails, images you upload, publishing settings.
* YouTube connection: your channel id, title and handle; an OAuth refresh token (encrypted at rest; never shown to anyone).
* YouTube data: analytics for your connected channel(s) via the YouTube Analytics API, kept for [30] days.
* Billing: handled by Stripe; we store your plan, subscription status and Stripe customer id — never card numbers.
* Operational: request ids, security/audit events, IP address of logins (rate limiting, fraud prevention), support messages.

**How we use it.** To provide the service (generate, store and — only when you choose — publish videos), billing, security, support,
legally required records. We do not sell personal data. [Analytics/marketing cookies: none at launch.]

**YouTube.** FaceFree uses YouTube API Services. By connecting a channel you agree to the YouTube Terms of Service
(https://www.youtube.com/t/terms) and Google's Privacy Policy (https://policies.google.com/privacy). You can revoke access at any time
in FaceFree (Disconnect) or via your Google account security settings (https://security.google.com/settings/security/permissions).

**Processors.** Hosting [cloud provider], database/storage [provider], email [provider], payments Stripe, AI providers [OpenAI] for
script/narration/visual generation (content you submit as topics may be sent to them), error tracking [optional].

**Retention.** Account data while your account exists; after deletion a [7]-day grace period, then purge. YouTube analytics: [30] days.
We keep an id-only usage ledger and redacted security logs for [period] for billing and security obligations.

**Your rights.** Access and export (Settings → Export my data), correction, deletion (Settings → Delete workspace), objection,
complaint to a supervisory authority. Contact [privacy email].

**Security.** Encryption in transit (HTTPS) and of OAuth tokens at rest, tenant isolation, least-privilege access, audit logs.

**Children.** Not directed to children under [13/16]. **Changes.** We will notify you of material changes. **Effective date:** [date].
