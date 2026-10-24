# Staging + production deployment (Phase 17)

Status: **local production-like staging is RUNNING on this PC** (Docker). **Cloud staging: REQUIRES DEPLOYMENT** (no cloud account
or CLI is configured on this machine; nothing was deployed and no cloud cost was incurred).

## 1. Local staging (done)

```
python deploy/staging/setup_staging.py      # random secrets -> deploy/staging/.env.staging (git-ignored), S3 identity, TLS cert
docker compose -f deploy/staging/docker-compose.staging.yml --env-file deploy/staging/.env.staging build migrate
docker compose -f deploy/staging/docker-compose.staging.yml --env-file deploy/staging/.env.staging run --rm migrate
docker compose -f deploy/staging/docker-compose.staging.yml --env-file deploy/staging/.env.staging run --rm storage-init
docker compose -f deploy/staging/docker-compose.staging.yml --env-file deploy/staging/.env.staging up -d
python deploy/staging/e2e_mock_journey.py    # MOCK journey (results/e2e_mock_journey.json)
python deploy/staging/security_probe.py      # black-box + in-container probes (results/security_probe.json)
python deploy/staging/backup_restore_drill.py
```

| Service | Image | Notes |
|---|---|---|
| web / worker / scheduler / migrate / storage-init | `youtubefactory-saas:staging` (deploy/Dockerfile.saas) | uid 10001, read-only root FS, `cap_drop: ALL`, no-new-privileges, CPU/memory/PID limits, only `/tmp` (tmpfs) + worker `/work` writable, no docker socket |
| db | postgres:16-alpine | internal network only; healthcheck |
| backup | postgres:16-alpine | `pg_dump -Fc` every 6 h, keeps 8; restore drilled |
| s3 | chrislusf/seaweedfs:3.80 | private bucket; app identity only; anonymous read/list = 403. **No object versioning / no SSE-S3 in SeaweedFS** (use a provider that has both in the cloud) |
| mailpit | axllent/mailpit:v1.21 | SANDBOX: captures all email (allowlist `@staging.test`) |
| egress-proxy | python:3.13-slim + deploy/egress_proxy/proxy.py | the ONLY route to the internet: CONNECT :443 to allowlisted names; private/loopback/link-local/metadata/CGNAT/ULA refused after resolution |
| edge | python:3.13-slim + deploy/edge/forward.py | publishes 127.0.0.1:18443 (HTTPS app), :18025 (Mailpit), :18333 (S3 presigned URLs) |

Networks: `internal` is a Docker **internal** network (no route out). Only `egress-proxy` joins `egress`; only `edge` joins `edge`.
Ports are bound to 127.0.0.1 only and do not collide with the desktop app (8765).

## 2. Cloud provider comparison (for cloud staging, then production)

Requirements that drive the choice: separate long-running FFmpeg workers; **infrastructure-level egress control**; managed
PostgreSQL with point-in-time recovery; private S3-compatible storage with versioning + lifecycle; a secrets manager; HTTPS with
managed certificates; no docker socket; per-service resource limits. Prices are NOT estimated here (use each provider's calculator).

| | AWS (ECS Fargate + RDS + S3) | Google Cloud (Cloud Run + Cloud SQL + GCS) | Fly.io (Machines + managed Postgres + Tigris/R2) |
|---|---|---|---|
| Long workers with FFmpeg | Fargate tasks, no time limit | Cloud Run services/jobs (job timeouts apply) | Machines, no time limit |
| Egress control at infra level | **Private subnets without NAT** + VPC endpoints (S3, Secrets, RDS) + the egress proxy as the only internet path; security groups | VPC egress + firewall rules (IP-based); FQDN allowlist still needs the proxy | No egress firewall; app-level proxy only |
| Managed Postgres + PITR | RDS (PITR, automated backups) | Cloud SQL (PITR) | Managed Postgres (backups; check PITR tier) |
| Private bucket, versioning, lifecycle | S3 Block Public Access, versioning, lifecycle, SSE | GCS uniform access, versioning, lifecycle (S3 interop via HMAC keys) | External (R2/Tigris) |
| Secrets | Secrets Manager / SSM | Secret Manager | `fly secrets` |
| Read-only root FS, no root | Yes (`readonlyRootFilesystem`, user) | Yes (non-root; FS writes go to memory) | Partial |
| Ops effort | Highest | Medium | Lowest |

**Choice: AWS (ECS Fargate + RDS PostgreSQL 16 + S3 + Secrets Manager + ALB/ACM)**, because it is the only option of the three
where "the worker cannot reach the internet except through the allowlisting proxy" is enforced by the network itself (no NAT
route), and it gives PITR + S3 versioning/lifecycle/SSE natively. Trade-off accepted: more setup. Fly.io is the fallback for a
cheaper closed beta if egress enforcement can stay application-level (documented risk).

## 3. Cloud staging deploy (REQUIRES DEPLOYMENT, step by step)

1. **DNS**: `staging.<domain>` CNAME/alias to the ALB. **TLS**: ACM certificate (DNS validation); ALB listener 443 only, 80 → 301.
2. **Network**: VPC with public subnets (ALB, egress-proxy) and private subnets **without NAT** (web, worker, scheduler, RDS).
   VPC endpoints: S3 (gateway), Secrets Manager, ECR, CloudWatch Logs. Security groups: web ← ALB:8443; RDS ← app SGs:5432;
   egress-proxy ← app SGs:3128; nothing else inbound.
3. **Secrets** (Secrets Manager, one secret per value; never in task definitions as plain text): DATABASE_URL, TOKEN_ENCRYPTION_KEY,
   SESSION_SECRET, STRIPE_SECRET_KEY (TEST), STRIPE_WEBHOOK_SECRET, GOOGLE_CLIENT_ID/SECRET, EMAIL_PROVIDER_KEY, OBJECT_STORAGE_*,
   OPENAI_API_KEY (only after explicit approval). Non-secret settings: `.env.production.example` with APP_ENV=staging.
4. **Database**: RDS PostgreSQL 16, private, encryption at rest, automated backups + PITR (7–35 days), deletion protection.
5. **Storage**: S3 bucket, Block Public Access ON (account + bucket), versioning ON, SSE-S3/KMS, lifecycle: abort incomplete multipart
   after 7 d; `ws/*/working/` expire after 7 d; noncurrent versions expire after 30 d. Bucket policy: deny non-TLS, deny all
   principals except the task role. The app refuses to start if anonymous read/list works (`assert_private`).
6. **Image**: build `deploy/Dockerfile.saas` in CI on `main` only, push to ECR, deploy by digest.
7. **Migrations**: one-off task `python -m saas.bootstrap migrate` **before** rolling web/worker (forward-only, additive).
8. **Storage init**: one-off task `python -m saas.tools.storage_init` (creates nothing public; verifies privacy).
9. **Worker**: Fargate service (2 vCPU / 4 GB start), `readonlyRootFilesystem`, ephemeral `/tmp` + `/work`, HTTPS_PROXY to the egress proxy.
10. **Scheduler**: 1 task (2 is safe: slot keys are unique).
11. **Web**: ≥2 tasks behind the ALB; TLS terminates at the ALB (`FORWARDED_ALLOW_IPS` = ALB subnets); health check `/health`.
12. **Health**: `/health` (public, minimal) and `/api/admin/health` (admin; migration current, storage, email, Stripe mode,
    OAuth redirect validity, quota estimate — no secrets).
13. **First admin**: run `python -m saas.tools.admin create-invite --note "first admin"` as a one-off task; sign up with an
    `ADMIN_EMAILS` address and verify the email. No invite is ever created automatically.

## 4. Rollback (no destructive downgrade)

* Migrations are **additive only**; the previous image keeps working on the new schema. Rollback = redeploy the previous image
  digest. **Never run `alembic downgrade` in staging/production.** A bad migration is fixed forward with a new revision.
* **Worker drain** before a deploy: create the drain file (`touch /tmp/ytf-drain` via ECS Exec) or scale to 0 after the current job;
  a worker with the drain file finishes its job and claims nothing new. Jobs interrupted anyway are recovered by lease expiry;
  an interrupted upload becomes AMBIGUOUS (never re-uploaded automatically).
* **Scheduler pause** during risky deploys: Admin → Pause scheduler (or `python -m saas.tools.admin pause-scheduler`). Slots whose
  publish time passes while paused are recorded as missed, never produced late.
* **Data restore**: RDS PITR into a NEW instance, verify with `backup_restore_drill.py`-style checks, then switch DATABASE_URL.
* **Secrets rotation**: TOKEN_ENCRYPTION_KEY → new key first, old key in TOKEN_ENCRYPTION_KEYS_OLD (MultiFernet), re-encrypt, remove old.

## 5. Production differences

APP_ENV=production enforces: S3 storage, LIVE email provider, real Google client, Stripe secrets present, HTTPS everywhere,
secure cookies, and refuses live Stripe without STRIPE_ALLOW_LIVE. Release gates: `python deploy/ci/release_gates.py --target production`.
