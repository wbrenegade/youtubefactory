# Private cloud beta on AWS — what you do, then what I do (each billable step only after your explicit OK)

Infrastructure code: `deploy/aws/*.tf` (validated with `terraform validate`; NOT applied). Resource list + sizes:
`docs/saas/CLOUD_BETA_PLAN.md`. Nothing here has been created.

## Part 1 — your steps (I cannot create accounts or enter payment details)

1. **AWS account** — sign up at aws.amazon.com with a dedicated email; enable **MFA on the root user**; then stop using root.
2. **Budget alarm first** — Billing → Budgets → create a monthly cost budget (an amount you are comfortable with) with email alerts
   at 50 % / 80 % / 100 %.
3. **Deploy access for this PC** — IAM Identity Center (recommended) → create a user for yourself with the `AdministratorAccess`
   permission set for the setup phase (we narrow it after the first deploy). Install the AWS CLI v2 on this PC and run
   `aws configure sso` (profile name `ytf-staging`). I will only ever use `--profile ytf-staging`; never paste keys into chat.
4. **Domain** — choose the beta host, e.g. `staging.yourdomain.com`. Either move the domain's DNS to Route 53, or keep your DNS
   provider and add the two records Terraform outputs (ACM validation CNAME + the ALB CNAME).
5. **Email sender** — pick Resend or Postmark (simplest), create an account, verify a sending domain/subdomain (SPF + DKIM
   records), and keep the API key ready. During the beta the app runs in SANDBOX mode: only allow-listed recipients get mail.
6. **Stripe (TEST mode only)** — create a NEW Stripe account for YouTubeFactory (do not reuse Renegade Made Graphix). Stay in Test
   mode. Then log the CLI in to it: `D:\stripecli\stripe.exe login` and choose the new account. Tell me when done; I check the
   account name before running `deploy/stripe/setup_test_mode.py` (dry run first, then TEST objects only after your OK).
7. **YouTube test channel** — create a disposable channel on a separate Google account for real-upload testing (never Before You
   Replace It). Note its channel id.

## Part 2 — my steps (each ⛔ = I stop and ask for your explicit approval first)

1. `terraform plan` with your values → I show you the exact plan (every resource, billable ones marked). ⛔ **apply** (creates
   billable resources; services start with 0 tasks so compute does not run yet).
2. Put secret values into Secrets Manager from this PC (generated locally, never printed): TOKEN_ENCRYPTION_KEY, SESSION_SECRET,
   EMAIL_PROVIDER_KEY, STRIPE TEST keys, GOOGLE client (after step 4). The DB password is already managed by RDS.
3. Build the image (`deploy/Dockerfile.saas`) tagged with the commit SHA, push to ECR.
4. Google Cloud: create a separate project + **Web application** OAuth client with origin `https://<domain>` and redirect
   `https://<domain>/api/oauth/youtube/callback` (consent screen in Testing, test users only). ⛔ no verification submission.
5. One-off tasks: `migrate`, `storage-init` (refuses a public bucket), then `start_services=true` ⛔ (compute starts billing).
6. Drills on the cloud: real S3 contract tests against the bucket (versioning + SSE verified), **PITR restore into a temporary
   RDS instance** with tenant/job/video row checks (temporary instance deleted afterwards ⛔ billable for its lifetime), cloud MOCK
   journey, security probes, retention job run. Backup is marked ready only after the restore succeeds.
7. First admin: `python -m saas.tools.admin create-invite` as a one-off task; sign up with your ADMIN_EMAILS address; verify email.
8. ⛔ One real upload to your test channel (Private) — only with your go-ahead at that moment.
9. ⛔ One paid generation (FACTORY_ENGINE=factory, hard caps $0.75/video, $2/day, $10 total) — only with your go-ahead.

## Tear down
`terraform destroy` removes everything except the RDS final snapshot and the bucket (deletion protection / non-empty bucket are
deliberate); I would list those for you before deleting them.
