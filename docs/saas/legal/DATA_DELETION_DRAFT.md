# Data Deletion — INTERNAL DRAFT — REQUIRES LEGAL REVIEW

**How to delete.** Settings → Account → Delete workspace (password confirmation required). You can cancel during the grace period
([7] days). Or email [privacy email] from the account address.

**What is deleted** (implemented in `saas/account.py purge_workspace`, verified by an end-to-end test and the staging drill):
topics, videos and all stored media files, generation jobs and their events, publish attempts, connected-channel records and their
encrypted OAuth tokens (revoked at Google on disconnect), YouTube analytics copies, automation profiles and slots, notifications,
support requests, sessions, memberships, the stored emails for the account, and the user account itself when it belongs to no other
workspace.

**What is kept** (pending counsel's confirmation of retention duties): an append-only usage/billing ledger keyed only by ids, and
redacted audit events (ids, actions, timestamps). Stripe keeps its own billing records. Backups age out after [backup retention].

**What is NOT deleted.** Your YouTube channel and any videos already on YouTube — manage those in YouTube Studio. Revoke our access
any time at https://security.google.com/settings/security/permissions.
