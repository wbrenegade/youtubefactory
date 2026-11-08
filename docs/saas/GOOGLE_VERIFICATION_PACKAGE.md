# Google OAuth app verification: submission package

This was updated on 2026-11-07 for the production app at https://facefree.studio, Google Cloud project **1090836536462**.
- The account owner submits it from Google Cloud Console, under Google Auth Platform (formerly the OAuth consent screen). Nothing has been submitted yet.
- **What verification fixes:** the "Google hasn't verified this app" warning, and the 100-user cap on unverified apps.
- **What it does not fix:** the YouTube API audit (Private-only uploads, quota) is a separate form. See `YOUTUBE_API_AUDIT_ANSWERS.md`.

## 1. Before you start (takes a day or two to settle)

1. **Verify the domain** in Google Search Console: add `facefree.studio` as a **Domain** property and add the TXT record at your registrar. Use the same Google account that owns the Cloud project.
2. **Authorized domains:** in Google Auth Platform, go to Branding and add `facefree.studio` under Authorized domains.
3. **Deploy the updated Privacy, Terms and homepage text** (commit with this file), so the pages Google reviews already contain the Google and YouTube wording.
4. **Check the support email**, Nielsentyler1@gmail.com. Google writes to it during the review, so watch it and the Cloud console for questions. Reviews often take 3–6 weeks.

## 2. Branding page: what to enter

| Field | Value |
|---|---|
| App name | FaceFree (must match the name on the homepage exactly) |
| User support email | Nielsentyler1@gmail.com |
| App logo | 120×120 PNG of the FaceFree icon (`ui/frontend/public/assets/brand/icon-128.png` resized). A logo triggers brand review; it is optional |
| Application home page | https://facefree.studio |
| Privacy policy link | https://facefree.studio/privacy |
| Terms of service link | https://facefree.studio/terms |
| Authorized domains | facefree.studio |
| Developer contact email | Nielsentyler1@gmail.com |

The homepage must say what the app does and how it uses Google data, and link to the privacy policy. The new "Your YouTube channel" section on the homepage does this.

## 3. Data access: scopes and the text to paste

Request exactly these scopes, and remove any others:

| Scope | Type |
|---|---|
| `https://www.googleapis.com/auth/youtube.upload` | Sensitive |
| `https://www.googleapis.com/auth/youtube.readonly` | Sensitive |
| `https://www.googleapis.com/auth/yt-analytics.readonly` | Sensitive. **Include it** if analytics is switched on (FEATURE_ANALYTICS=true) when you submit, so one review covers all three scopes. FaceFree asks for it only while analytics is on. |

All of these are *sensitive*, not *restricted*, scopes, so no third-party security assessment (CASA) is required.

**`yt-analytics.readonly`, justification (paste, only if analytics is on):**
> FaceFree shows each customer how the videos on their own connected channel perform: views, watch time, average view duration, average percentage viewed and subscriber change for the last 28 days, per channel and per video (YouTube Analytics API reports, ids=channel==MINE). The numbers are refreshed about once a day and shown only to that customer's workspace. Raw report rows are deleted after 30 days; nothing is shared with third parties, used for advertising, or sent to AI providers. Disconnecting the channel, or removing access in the Google account, deletes them. It is read-only and the narrowest scope that allows these reports.

**`youtube.upload`, justification (paste):**
> FaceFree makes explainer videos for creators. After a customer watches and approves a finished video, FaceFree uploads it to the customer's own YouTube channel with the title, description, tags, audience (made-for-kids) setting, altered-content declaration and visibility or schedule the customer chose, and sets the custom thumbnail (videos.insert, thumbnails.set). Nothing is uploaded without the customer's explicit action, and existing videos are never edited or deleted. This is the narrowest scope that allows videos.insert and thumbnails.set.

**`youtube.readonly`, justification (paste):**
> Used to read the authenticated user's own channel (channels.list mine=true). FaceFree uses it to show which channel was connected, and to check before every upload that the token still belongs to that channel, so a video is never posted to the wrong channel. After an upload it reads the video's processing status (videos.list), and after a lost network response it checks the channel's uploads list (playlistItems.list) to avoid posting the same video twice. It is read-only and only touches the user's own channel.

**How the data is used (paste in "Describe how your app will use the data"):**
> FaceFree stores only the connected channel's id, title, handle and profile-picture URL, an encrypted refresh token, and the ids and status of videos FaceFree uploaded for that user. It does not share this data with third parties, does not use it for advertising and does not send it to AI providers. It shows it only to the user's own workspace. Users can disconnect in the app at any time; FaceFree then revokes the token at Google and deletes it. Tokens are refreshed at least weekly, and access removed in the Google account is cleaned up then. FaceFree's use of information received from Google APIs adheres to the Google API Services User Data Policy, including the Limited Use requirements.

## 4. Demo video (one recording works for this and the YouTube audit)

Google wants to see the consent screen and every place each scope is used.
- Record the screen at 1080p. Show the browser address bar the whole time, and keep the language English.
- Upload it to YouTube as **Unlisted** and paste the link.
- Aim for 3–5 minutes. Narration isn't required, but short captions or a voice-over help.

1. Open **https://facefree.studio**. Scroll to "Your YouTube channel" and click the **Privacy** link in the footer. Show the Google and YouTube section, then **Terms**.
2. **Log in** to FaceFree with your own account.
3. Go to **Channels** and click **Connect YouTube**.
4. On Google's screen, show the account chooser, then the **consent screen**: the app name **FaceFree** and the scopes listed. Slowly scroll so both scope lines are readable. Click **Continue / Allow**.
5. Back in FaceFree, the channel appears under Channels with its title. Say or caption: *"youtube.readonly: FaceFree reads the channel I signed in with."*
6. Open a **finished video** and click **Approve**.
7. In **Post to YouTube**, show the checklist:
   - audience (made for kids / not),
   - the **altered or synthetic content** declaration,
   - the visibility choice and the optional schedule.
8. Click **Post to YouTube**. Wait for "Posted to YouTube". Caption: *"youtube.upload: videos.insert and thumbnails.set."*
9. Click the link to **YouTube Studio**. Show the video on your channel with its title, description and custom thumbnail. It will be **Private** until the YouTube audit passes; say so in a caption.
10. Back in FaceFree, go to **Channels** and click **Disconnect**. Then open **https://myaccount.google.com/permissions** and show that FaceFree is no longer listed.
11. Optional: go to **Settings**, then **Account**, then **Delete workspace**. Show the confirmation screen, which says videos on YouTube are not deleted. Cancel it.

Before recording:
- Use your own channel, not a customer's.
- Have one finished video ready so you don't wait for production on camera.
- If the post fails because of quota, record again the next day (quota resets at midnight Pacific).

## 5. Submit

In Google Auth Platform, go to **Verification center** and click **Prepare for verification** (or "Submit for verification"). Fill the fields from sections 2–4 and submit. Then:
- Reply quickly to Google's emails. Most rejections come from a homepage or policy mismatch, a missing domain verification, or a demo video that doesn't show the consent screen.
- After approval, the unverified-app warning and the 100-user cap disappear. Nothing changes in FaceFree.

## 6. Checklist

- [ ] Domain verified in Search Console (same Google account)
- [ ] `facefree.studio` in Authorized domains
- [ ] Updated Privacy, Terms and homepage deployed and read by you
- [ ] Only `youtube.upload` and `youtube.readonly` listed under Data access, plus `yt-analytics.readonly` if analytics is on
- [ ] Demo video recorded and uploaded as Unlisted
- [ ] Support inbox watched during the review
