# Private cloud beta — exact resource plan (AWS) — NOTHING CREATED YET (requires your approval)

Provider: **AWS** (Phase 17 comparison stands: it is the only option where worker egress is enforced by the network — private subnets
with no NAT route, outbound only via the allowlisting proxy). Region proposal: us-west-2 (close to America/Los_Angeles); any region works.
Prices are not estimated here (use the AWS Pricing Calculator with these exact sizes); every resource marked **Billable** costs money
while it exists, most of them hourly.

## Prerequisites from you (cannot be done by me)
1. An AWS account (I cannot create accounts) and an IAM user/role for deployment with MFA; give me credentials via `aws configure sso`
   or environment variables in the session — never pasted into chat or committed.
2. A domain you control for `staging.<domain>` (DNS in Route 53 or delegated subdomain), for HTTPS, Google OAuth and email.
3. Choice of email provider for verified-sender mail (Resend, Postmark or SES); SES needs a production-access request.

## Resources (smallest practical sizes; no autoscaling at first)

| # | Resource | Size / setting | Public? | Billable |
|---|---|---|---|---|
| 1 | VPC, 2 public + 2 private subnets (2 AZs), route tables, internet gateway | — | IGW only for public subnets | No (VPC itself free) |
| 2 | **No NAT gateway** (deliberate: private tasks have no internet route) | — | — | — |
| 3 | VPC endpoints: S3 (gateway), Secrets Manager, ECR api + dkr, CloudWatch Logs (interface) | 4 interface endpoints × 2 AZ | No | **Yes** (interface endpoints hourly + data) |
| 4 | Application Load Balancer, HTTPS :443 (HTTP :80 → 301) | 1 ALB | Yes (only public entry) | **Yes** |
| 5 | ACM certificate for staging.<domain> | DNS-validated | — | No |
| 6 | Route 53 record staging.<domain> → ALB (+ hosted zone if you move DNS) | — | — | **Yes** (hosted zone monthly + queries) |
| 7 | ECR repository `youtubefactory-saas` (image scanning on push) | ~1–2 GB images | No | **Yes** (storage) |
| 8 | ECS cluster (Fargate) | — | — | No |
| 9 | ECS service **web** | 1 task, 0.5 vCPU / 1 GB, private subnet, read-only root FS | No (via ALB) | **Yes** |
| 10 | ECS service **worker** | 1 task, 2 vCPU / 4 GB, ephemeral storage 30 GB, private, read-only root FS, no internet route | No | **Yes** |
| 11 | ECS service **scheduler** | 1 task, 0.25 vCPU / 0.5 GB | No | **Yes** |
| 12 | ECS service **egress-proxy** | 1 task, 0.25 vCPU / 0.5 GB, public subnet with public IP (its only egress), SG: inbound 3128 from app SGs only | outbound only | **Yes** (+ public IPv4 address charge) |
| 13 | One-off ECS tasks: migrate, storage-init, admin invite | run on demand | No | **Yes** (per run, small) |
| 14 | **RDS PostgreSQL 16** | db.t4g.micro, 20 GB gp3, single-AZ, private, encrypted, automated backups 7 days (PITR), deletion protection ON | No | **Yes** |
| 15 | **S3 bucket** `youtubefactory-staging-private-<random>` | Block Public Access ON (account + bucket), versioning ON, SSE-S3 (or SSE-KMS), lifecycle rules (below), bucket policy: TLS-only, task role only | No | **Yes** (storage/requests, small) |
| 16 | Secrets Manager secrets (DATABASE_URL, TOKEN_ENCRYPTION_KEY, SESSION_SECRET, STRIPE_*, GOOGLE_*, EMAIL_PROVIDER_KEY, OPENAI_API_KEY) | ~9 secrets | No | **Yes** (per secret monthly) |
| 17 | CloudWatch log groups (7–14 day retention) + alarms (web 5xx, worker down, queue depth, RDS CPU/storage, spend) + SNS email topic for alerts | — | — | **Yes** (small) |
| 18 | IAM roles: task execution role, task role (S3 bucket + its own secrets only), deploy role | — | — | No |
| 19 | Security groups: ALB(443 from internet) → web(8080); app SGs → RDS(5432), → proxy(3128); nothing else | — | — | No |
| 20 | Optional: AWS Budgets alert at a monthly amount you choose | — | — | First budgets free |

Not created: NAT gateway, Redis, multi-AZ RDS, autoscaling (all off for the private beta), any public bucket, any public DB endpoint.
Metadata protection: Fargate task metadata is reachable only on the task-local link-local address; the egress proxy refuses
169.254.0.0/16 and the app's SSRF guard blocks it; no EC2 instances (no IMDS) are used.

## S3 lifecycle (hard cloud requirement — SeaweedFS staging could not prove versioning/SSE)
Abort incomplete multipart uploads after 7 days · `ws/*/working/` expire after 7 days · noncurrent versions expire after 30 days ·
current objects kept until the workspace is deleted (the app's purge deletes them; versions then age out).

## Deploy steps after approval (each one reported back)
1. Create the resources above (Terraform/CloudFormation written for review first; nothing applied without your OK).
2. Build + push the image from this machine (no CI deploy until the private repo exists and you approve it).
3. Secrets → Secrets Manager (generated on the machine, never printed). 4. migrate → storage-init (proves privacy) → web/worker/scheduler.
5. Run: real S3 contract tests against the bucket, backup → PITR restore into a temporary RDS instance + row verification, cloud MOCK
   journey, security probes. 6. First admin via the operator invite command. Signup stays INVITE ONLY, BETA_MAX_USERS=5.

## Beta caps planned (fail closed)
BETA_MAX_USERS=5 · BETA_MAX_TOTAL_CHANNELS=5 · BETA_MAX_CONCURRENT_JOBS=1 · BETA_MAX_DAILY_GENERATIONS=5 ·
PLATFORM_MAX_PAID_GENERATIONS_PER_DAY=3 · PLATFORM_MAX_COST_PER_VIDEO_USD=0.75 · PLATFORM_MAX_DAILY_SPEND_USD=2.00 ·
PLATFORM_MAX_TOTAL_STAGING_SPEND_USD=10.00 · PLATFORM_MAX_AI_IMAGE_SPEND_PER_DAY_USD=0.50 · FEATURE_AI_VISUALS=false ·
YOUTUBE_DERIVED_ANALYTICS_ENABLED=false · STRIPE live keys refused.
