# FaceFree production: one server, download-only beta

Customers sign up at https://facefree.studio and join a waitlist. You approve them in **/app/admin**, and they get a "you're in" email. Each person gets one free video. They pick a topic, generate the video, watch it, approve it, then download the MP4, thumbnail, title and description and upload them in YouTube Studio themselves.

There is no Google sign-in, no YouTube API quota and no Google review. Turn `FEATURE_YOUTUBE_CONNECT` on later, once the Google app is verified.

## Accounts to create (you, not Claude)

| What | Where | Notes |
|---|---|---|
| Server | Hostinger VPS KVM 2 (2 vCPU, 8 GB, the current server) or larger | Ubuntu 24.04 (the "Ubuntu 24.04 with Docker" template is fine). Add your SSH key, and turn on weekly backups or snapshots in hPanel. On KVM 2 one video renders at a time. |
| Email sending | resend.com (free tier) | Add the domain `mail.facefree.studio`, then put the DNS records it shows into your registrar. Create an API key with "sending" access only. |
| Payments | stripe.com | **Test mode first.** Keys stay in the server's `.env.production`. Never paste them in chat. |
| AI + stock media | OpenAI (API key with a monthly budget limit set in the OpenAI dashboard), Pexels, Pixabay | The same kinds of keys the desktop uses. Create separate keys for the server. |

## DNS at your registrar (facefree.studio)

| Type | Name | Value |
|---|---|---|
| A | `@` | server IPv4 |
| A | `www` | server IPv4 |
| A | `files` | server IPv4 (download links) |
| (from Resend) | `mail` … | SPF/DKIM records Resend shows |

## Server setup (SSH in as root, once)

```bash
docker --version || (apt-get update && apt-get install -y docker.io docker-compose-v2)   # the Docker template already has it
apt-get install -y git ufw
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp && ufw --force enable
# if the hPanel firewall (VPS > Security > Firewall) is on, allow TCP 80 and 443 there too
git clone <your private repo URL> /opt/facefree && cd /opt/facefree
python3 deploy/production/setup_production.py --domain facefree.studio --admin-email YOUR_LOGIN_EMAIL
nano deploy/production/.env.production     # replace every FILL_IN
docker compose -f deploy/production/docker-compose.prod.yml --env-file deploy/production/.env.production up -d --build
docker compose -f deploy/production/docker-compose.prod.yml --env-file deploy/production/.env.production ps
```

`FILL_IN` values: `OPERATOR_NAME` (the name shown on Privacy and Terms), `SUPPORT_EMAIL`, `EMAIL_PROVIDER_KEY`, `STRIPE_SECRET_KEY` (`sk_test_…`), `STRIPE_WEBHOOK_SECRET`, `OPENAI_API_KEY`, `PEXELS_API_KEY`, `PIXABAY_API_KEY`.

Stripe webhook: in the Stripe dashboard (test mode), add the endpoint `https://facefree.studio/api/stripe/webhook`. Copy its signing secret into `STRIPE_WEBHOOK_SECRET`.

## Before you announce it

1. Open https://facefree.studio and sign up with your admin email. With `SIGNUP_MODE=approval`, approve yourself once from the server:
   ```bash
   docker compose -f deploy/production/docker-compose.prod.yml --env-file deploy/production/.env.production exec web python -m saas.tools.admin approve-user --email YOUR_LOGIN_EMAIL
   ```
   Then confirm your email from the verification message: admin access is granted only after the email is verified.
2. Generate **one** real test video. This is the first paid run on the server (about $1–2). Check the MP4, thumbnail and description download, and upload it to a test channel by hand.
3. Read the Privacy and Terms pages. They are plain-language templates, not reviewed by a lawyer.
4. Sign up with a second email and approve it in /app/admin. Check the "you're in" email arrives.

## Spending guards

| Guard | Setting | Default |
|---|---|---|
| Per video | `PLATFORM_MAX_COST_PER_VIDEO_USD` | 2.50 |
| Per day, all customers | `PLATFORM_MAX_DAILY_SPEND_USD` | 20 |
| Total, ever | `PLATFORM_MAX_TOTAL_SPEND_USD` | 100. Raise it deliberately. |
| Paid videos per day | `PLATFORM_MAX_PAID_GENERATIONS_PER_DAY` | 10 |

**Per customer:**
- Monthly video credits come from the plan (free trial: 1).
- `max_spend_usd_per_month` in `saas/plans.json` caps each customer's provider costs per billing period (trial: $3).

Every guard fails closed: an unknown cost counts as the per-video maximum.

## Updating

```bash
cd /opt/facefree && git pull
docker compose -f deploy/production/docker-compose.prod.yml --env-file deploy/production/.env.production up -d --build
```

Database dumps go to the `prod-backups` volume every 6 hours. Copy them off the server regularly, or rely on the provider's server backups.

## Posting to YouTube

`YOUTUBE_MODE` decides which channels can connect:

- `mock`: fake YouTube, nothing is uploaded (download-only setups).
- `real_test`: only the channels in `YOUTUBE_REAL_TEST_CHANNEL_IDS`.
- `live`: any customer's channel. Channels in `YOUTUBE_BLOCKED_CHANNEL_IDS` are still refused.

Until Google passes FaceFree's YouTube API audit, YouTube locks every upload as Private. FaceFree therefore sends uploads as Private with no schedule, and tells the customer to make them public in YouTube Studio. When the audit passes, set `YOUTUBE_AUDIT_APPROVED=true` and recreate web, worker and scheduler. Customers' Public, Unlisted and scheduled choices then take effect.
