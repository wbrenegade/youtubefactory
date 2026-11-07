# Growth checklist (Phase 26)

The code for yearly plans, extra-video packs, referrals, studio upsells and the admin Business panel is in place.
The steps below need the account owner. Claude cannot do them.

## 1. Stripe prices to create (live Dashboard)

Create each price on the **same product** as the plan's monthly price, so the plan-change page can switch between monthly and yearly.

| What | Stripe price | Env variable |
|---|---|---|
| Starter yearly | $190 / year, recurring | `YTF_STRIPE_PRICE_STARTER_ANNUAL` |
| Creator yearly | $490 / year, recurring | `YTF_STRIPE_PRICE_CREATOR_ANNUAL` |
| Pro yearly | $1,290 / year, recurring | `YTF_STRIPE_PRICE_PRO_ANNUAL` |
| 5 extra videos | $15, **one-time** (new product "5 extra videos") | `YTF_STRIPE_PRICE_PACK_VIDEO5` |

Then:
- Add the ids to `deploy/production/.env.production`.
- Recreate web, worker and scheduler.
- In the Stripe webhook endpoint, also turn on `checkout.session.async_payment_succeeded`, so packs paid by bank debit arrive.

Rules for each offer:
- **Empty price id:** the offer stays hidden.
- **Yearly plans:** the video and clip allowances stay monthly.
- **Packs:** paid plans only. Extra videos never expire, and they are used only after the month's videos run out.
- **Refunds:** refunding a pack in Stripe does not take the videos back.

## 2. Referrals

These need no setup.
- Every workspace has its link in Settings, Billing.
- When a friend's first paid plan invoice arrives, both workspaces get 3 bonus videos.
- A referrer is rewarded for at most 20 friends.
- Change these numbers in `saas/plans.json` under `"referral"`.

## 3. Unblock growth (Google)

1. **YouTube API audit.** Until it passes, every auto-post is forced to Private.
   - Use `docs/saas/YOUTUBE_COMPLIANCE_REVIEW.md` and `docs/saas/YOUTUBE_QUOTA_REQUEST.md` for the audit form.
   - When approved, set `YOUTUBE_AUDIT_APPROVED=true`.
2. **OAuth app verification.** This removes the unverified-app warning and the 100-user cap.
   - Follow `docs/saas/GOOGLE_VERIFICATION_PACKAGE.md`, sections 2–5: scopes, data handling, demo video script and the checklist.
   - The privacy and terms pages need a final read first.
3. **Open sign-up.** When the beta looks good, change `SIGNUP_MODE=approval` to `open` and recreate web.
   - `BETA_MAX_USERS` still caps the total number of accounts.

## 4. Capacity

- **Current limit:** one 2-vCPU VPS renders about 35–40 videos a day, and Cartoon Studio shares that CPU.
- **When queues grow:** in Admin, watch "Queue depth" and "Videos made". When waits get long, add a second worker server.
  - That needs the database and object storage reachable over a private network, plus another deploy. It is a separate task.

## 5. Measure

- Admin, Business shows plan MRR, add-on MRR, pack sales, provider cost, gross margin, paid share, new→paid, cancellations, cost per video and referrals.
- These are estimates from list prices: no coupons, tax or refunds.
- Compare them with Stripe's own reports monthly.
