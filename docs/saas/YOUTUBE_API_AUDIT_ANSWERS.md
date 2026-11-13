# YouTube API Services audit: ready-to-paste answers

This document is for the **YouTube API Services Audit and Quota Extension Form**. It was prepared on 2026-11-07 from the FaceFree code as deployed.
- The form's wording changes over time. Match each answer below to the closest question.
- Anything in `[brackets]` is for you to fill in.
- The account owner submits the form. Claude has not submitted anything.

## Why this audit matters

Google locks every upload from an unaudited API project to **Private**. FaceFree's auto-posting therefore only becomes useful after the audit passes.

The same form is how you ask for more quota. Since Google's granular quota change (YouTube Data API revision history, 1 June 2026), a project has separate daily buckets:
- **Video Uploads:** `videos.insert`, 1 unit per call, default **100 uploads a day**.
- **Search:** `search.list`, 1 unit per call, default 100 calls a day. FaceFree does not call `search.list`.
- **General:** every other method, default **10,000 units a day**.

One FaceFree upload uses 1 call from Video Uploads and about 52 general units. On the defaults, the platform can post about **100 videos a day**, limited by the Video Uploads bucket. The project's actual limits have not been checked in Google Cloud Console yet (IAM & Admin → Quotas, filtered to YouTube Data API v3).

---

## 1. Contact and organization

| Field | Answer |
|---|---|
| Name | Tyler Nielsen |
| Email | Nielsentyler1@gmail.com (use the address on the Google Cloud project) |
| Organization | FaceFree, operated by Tyler Nielsen (sole operator) `[add a business name/registration if you have one]` |
| Organization website | https://facefree.studio |
| Organization address | `[your business or mailing address]` |
| Google Cloud project number | 1090836536462 |
| OAuth client | Web application; redirect URI `https://facefree.studio/api/oauth/youtube/callback` |
| Privacy policy | https://facefree.studio/privacy |
| Terms of service | https://facefree.studio/terms |

## 2. API client description (paste this)

> FaceFree (https://facefree.studio) is a web app that helps creators make short educational explainer videos. A signed-in customer types a topic. FaceFree researches it, writes a script, makes narration and visuals, and renders an MP4 with a thumbnail and description. The customer then watches the finished video and approves it.
>
> If the customer chooses to connect their own YouTube channel, FaceFree uses the YouTube Data API only to:
> (1) confirm which channel the customer signed in with;
> (2) upload the video that the customer approved to that channel, with the title, description, tags, audience (made-for-kids) setting, altered/synthetic content declaration, visibility or scheduled time that the customer chose;
> (3) set the custom thumbnail; and
> (4) confirm the upload's status.
>
> Customers can also schedule recurring posts. Each scheduled video is still produced for, and posted only to, the customer's own connected channel.
>
> FaceFree never uploads to a channel the customer has not connected. It never edits or deletes existing videos and never reads other people's channels. It does not display YouTube data to anyone except the channel owner who connected it.

## 3. Which API services and methods are used

| API | Method | When | Units |
|---|---|---|---|
| YouTube Data API v3 | `channels.list` (mine=true) | At connect, and before every upload (wrong-channel protection) | 1 general |
| YouTube Data API v3 | `videos.insert` (resumable) | Once per approved video | 1 in the **Video Uploads** bucket |
| YouTube Data API v3 | `thumbnails.set` | Once per upload | 50 general |
| YouTube Data API v3 | `videos.list` | Status check after upload | 1 general |
| YouTube Data API v3 | `playlistItems.list` | Only to reconcile an upload whose result was lost (network error) | 1 general (plus 1 `channels.list`) |
| YouTube Analytics API | reports | **Currently switched off.** The analytics scope is not requested while it is off | separate quota |

- `search.list` is not used. Its separate bucket is still tracked, at zero.
- **Per upload:** 1 Video Uploads call, plus 52 general units (`channels.list` 1, `thumbnails.set` 50, `videos.list` 1). From `saas/quota.py` `upload_plan()`; without a custom thumbnail it is 2 general units.
- The two buckets are counted and enforced separately. They are never added into one combined figure.
- A resumable upload that resumes after a network error is still one `videos.insert`.
- A reconcile check uses about 4 general units.

**OAuth scopes requested:**
- `youtube.upload`
- `youtube.readonly`
- `yt-analytics.readonly`, only while the analytics feature is on.

**Not requested:** `youtube`, `youtube.force-ssl`, or any non-YouTube Google scope.

## 4. How users interact with the API features (paste this, then attach the screencast)

> 1. The customer opens Channels and clicks "Connect YouTube". Google's consent screen opens. The customer picks their channel and approves.
> 2. FaceFree calls `channels.list` (mine=true) and shows the connected channel's title.
> 3. On a finished video, the customer opens the publish checklist. It requires an explicit audience (made for kids / not made for kids) choice, an altered-or-synthetic-content declaration (on by default because the narration is AI-made), the visibility, and an optional schedule time 15 minutes to 180 days ahead. The customer then clicks "Post to YouTube".
> 4. A background worker re-checks the authenticated channel id. If it matches, the worker uploads with `videos.insert`, sets the thumbnail and confirms the status. The customer sees the result and a link to the video in YouTube Studio.
> 5. Channels then "Disconnect" revokes the token at Google and deletes it from FaceFree. Videos already on YouTube are never changed.

## 5. Data handling (Developer Policies, section III)

| Question | Answer |
|---|---|
| What API data do you store? | The connected channel's id, title, handle and profile-picture URL, an encrypted OAuth refresh token, and the YouTube video id and status of each upload FaceFree made for that customer. Analytics rows only if analytics is turned on (currently off). |
| Where and how? | In FaceFree's database on its own server. Refresh tokens are encrypted at rest (Fernet / AES-128, key held outside the database) and are never sent to the browser. |
| How long? | While the channel stays connected. Analytics rows are deleted after 30 days (`ANALYTICS_RETENTION_DAYS`). |
| Refreshing | Every stored token is refreshed at least weekly. A token the user removed in their Google account is detected then, and it is deleted along with that channel's analytics. |
| On disconnect | The token is revoked at Google and deleted, analytics for the channel are deleted, and uploads that have not started are canceled. |
| On account deletion | After a 7-day grace period FaceFree deletes the workspace's tokens, analytics, media and account records. Only an append-only usage ledger with ids and no YouTube content is kept for billing. |
| Shared with third parties? | No. YouTube API data is not sold, not used for advertising, not combined with other users' data and not sent to AI providers. |
| Shown to whom? | Only to the members of the workspace that connected the channel. |
| Derived metrics | Off by default (`YOUTUBE_DERIVED_ANALYTICS_ENABLED=false`). When on, they are computed per request and never stored. |
| Cookies | Two first-party cookies (session, CSRF) and two small browser-storage items (referral code, dismissed hints). There are no advertising or third-party tracking cookies. |

The privacy policy states all of this. It also:
- links to the YouTube Terms of Service and the Google Privacy Policy,
- says that by connecting a channel users agree to the YouTube Terms,
- explains how to revoke access at https://myaccount.google.com/permissions (Developer Policies III.A.2).

## 6. Safeguards worth mentioning

- **One approval, one upload:** idempotency keys and duplicate protection. An upload with an uncertain result is marked AMBIGUOUS and reconciled, never blindly retried.
- **Right channel:** the authenticated channel id is re-checked before every upload. A channel can belong to only one FaceFree workspace.
- **Honest declarations:** the made-for-kids setting and the synthetic-media declaration are always sent explicitly. The customer cannot post without choosing an audience.
- **Quota:**
  - Each call is logged per bucket (`api_usage`).
  - Before an upload, the worker reserves the upload call and the general units it will need, in one transaction that locks the day's quota row. Two workers can never take the last capacity together.
  - The admin sees each bucket's usage, with warnings at 80% and 100%, labelled as FaceFree's own estimate.
  - When a bucket is used up, uploads wait in the queue and continue automatically after the reset (midnight Pacific Time). They are not failed or retried blindly.
  - If Google itself answers `quotaExceeded`, that bucket is marked used up until the reset.
- **Abuse limits:** sign-up rate limits, per-plan monthly video limits, operator suspension and "disable publishing" switches, and an acceptable-use policy in the Terms.

## 7. Quota request

`[Fill in when submitting. Use the formulas below.]`

**Formulas:**
- **Video Uploads per day** ≈ uploads per day
- **General units per day** ≈ uploads × 52 + reconciles × 4 + connects × 1 + analytics channels × 2 (only if analytics is on)

| Customers posting ~3 videos a week | Uploads / day | General units / day | Within the defaults? |
|---|---|---|---|
| 50 | ~21 | ~1,100 | Yes |
| 200 | ~86 | ~4,500 | Yes, but 86% of the 100 uploads a day |
| 500 | ~214 | ~11,200 | No: needs about 250 uploads and 15,000 general units a day |

**Suggested request** while the customer count is small: **Video Uploads 300 a day, General 20,000 units a day, Search unchanged.** That covers about 700 customers at three videos a week, with headroom for scheduled bursts. Ask for less if the form wants current need only.

Justification text:

> Each upload is a customer-approved video posted to the customer's own channel. One upload uses 1 Video Uploads call and about 52 general units (channel check, custom thumbnail, status check). FaceFree never calls search.list. Scheduled posting for several customers can cluster on the same day, and the default 100 uploads a day would hold back customers' scheduled videos as the platform grows. `[N]` customers have connected channels today.

## 8. Screencast to attach

Record the steps in `GOOGLE_VERIFICATION_PACKAGE.md`, section 4. The same video works for both submissions.
- Upload it to YouTube as **Unlisted** and paste the link.
- Use a real channel you own, not a customer's.

## 9. Before you submit

- [ ] Privacy and Terms pages deployed with the wording added on 2026-11-07, and read by you (ideally a lawyer)
- [ ] Your business address filled in above
- [ ] Screencast recorded and uploaded as Unlisted
- [ ] At least one real upload done from production (it will be Private; that is expected before the audit)
- [ ] YouTube branding: the "Post to YouTube" button and links follow the YouTube Branding Guidelines (text only; no altered YouTube logo)
