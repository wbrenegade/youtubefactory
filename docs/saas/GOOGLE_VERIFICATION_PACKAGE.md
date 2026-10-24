# Google OAuth verification readiness package — DRAFT, NOT SUBMITTED

Nothing here has been submitted to Google. Submission is a manual decision by the account owner.

## 1. Staging Web OAuth client (to create manually in Google Cloud Console)

* Separate Google Cloud project for staging (`youtubefactory-staging`), never the project behind the desktop app's credentials.
* APIs: YouTube Data API v3, YouTube Analytics API.
* OAuth client type **Web application**. Authorized redirect URI: `https://staging.<domain>/api/oauth/youtube/callback`
  (exact match; the app refuses to start if GOOGLE_REDIRECT_URI ≠ `<PUBLIC_BASE_URL>/api/oauth/youtube/callback` or is not HTTPS).
* Consent screen: External, **Testing** status, test users = the allow-listed test accounts only. App name, support email,
  homepage `https://staging.<domain>`, privacy `/privacy`, terms `/terms` (drafts: legal review pending).
* Run the app with `YOUTUBE_MODE=real_test` and `YOUTUBE_REAL_TEST_CHANNEL_IDS=<test channel ids>`; any other channel is refused
  at connect and at upload time. `YOUTUBE_BLOCKED_CHANNEL_IDS` always contains the operator's own production channel.

## 2. Scopes and justification

| Scope | Sensitivity | Why it is needed | Minimum-scope note |
|---|---|---|---|
| `https://www.googleapis.com/auth/youtube.upload` | Sensitive | Upload the video the customer approved, set its metadata, schedule it, set its custom thumbnail | Narrowest scope that permits videos.insert + thumbnails.set |
| `https://www.googleapis.com/auth/youtube.readonly` | Sensitive | Identify the authenticated channel (channels.list mine=true) before every upload so a video is never posted to the wrong channel; read the upload status and the uploads playlist for RECONCILE UPLOAD | Read-only; no edit/delete of existing videos |
| `https://www.googleapis.com/auth/yt-analytics.readonly` | Sensitive | Show the customer their own channel/video analytics inside the product | Optional: analytics features are skipped if not granted |

Not requested: `youtube` (full manage), `youtube.force-ssl`, any Gmail/Drive scope.

## 3. Data handling statements (to align with the Privacy Policy draft)

* Refresh tokens are encrypted at rest (Fernet/AES, key from the secrets manager), scoped to one workspace + one channel, never
  sent to the browser, revoked at Google and deleted on disconnect or workspace deletion.
* Upload content is the customer's own approved video; nothing is posted without the customer's explicit action.
* API data retention: analytics rows expire after ANALYTICS_RETENTION_DAYS (30). Derived insights are OFF (feature flag) until
  the YouTube API Services policy review is complete. See YOUTUBE_COMPLIANCE_REVIEW.md.

## 4. Demo video script (for the verification submission)

1. Show the homepage, privacy policy and terms URLs on the verified domain.
2. Sign in to YouTubeFactory; open Channels → **Connect YouTube**.
3. Show Google's consent screen with the app name and the three scopes; select the test channel; approve.
4. Back in the app: the channel appears with its real channel id (read via youtube.readonly).
5. Open an approved video → run the pre-upload checklist → choose Private + schedule → **Post** (youtube.upload).
6. Show the video in YouTube Studio as Private/Scheduled; show the custom thumbnail.
7. Open Analytics; show the channel metrics (yt-analytics.readonly).
8. Channels → **Disconnect**: show that access is revoked (Google account permissions page no longer lists the app).
9. Settings → Delete workspace: show the deletion notice (YouTube videos are not deleted).

## 5. Before submitting (checklist)

- [ ] Production domain verified in Search Console; homepage + policies public on that domain (REQUIRES DEPLOYMENT)
- [ ] Privacy Policy and Terms finalized (REQUIRES LEGAL REVIEW)
- [ ] One REAL TEST YOUTUBE upload done on an allow-listed test channel (requires explicit approval)
- [ ] Demo video recorded on staging with REAL TEST YOUTUBE
- [ ] Security assessment requirement checked for the sensitive scopes (Google decides based on scopes and user count)
