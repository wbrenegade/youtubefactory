"""Runtime modes and environment-based configuration.

APP_MODE:
  local - the existing single-user desktop Control Center (ui/backend). Never routed through SaaS auth. Default.
  saas  - the hosted multi-tenant service (this package). Requires PostgreSQL, secrets from the environment, HTTPS cookies.
  test  - isolated automated tests: temporary SQLite/PostgreSQL databases, fake providers, no network.

Nothing here contains a secret. Every secret comes from the environment (or a secrets manager that populates it).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MODES = ("local", "saas", "test")
SIGNUP_MODES = ("invite_only", "approval", "open")
DEFAULT_FLAGS = {
    "manual_generation": True,
    "publishing": True,
    "analytics": True,
    "youtube_connect": True,   # off = download-only mode: customers upload to YouTube themselves (no Google OAuth needed)
    "automation": False,       # BETA: off until explicitly enabled
    "ai_visuals": False,       # BETA: off until explicitly enabled
    "ai_characters": False,    # BETA (Pro): recurring AI characters; off until explicitly enabled
    "ai_clips": False,         # BETA (Creator/Pro): AI video clips animated from approved AI stills (fal.ai); off until explicitly enabled
    "footage": True,           # Creator/Pro: commentary videos over the customer's own uploaded footage (2026-11-28)
    "premium_voices": True,    # paid plans: ElevenLabs narrators on fal.ai (2026-12-07)
    "voice_clone": True,       # Creator/Pro: narrate with the customer's own cloned voice (fal.ai Chatterbox, 2026-11-28)
    "cartoons": False,         # Cartoon Studio add-on (paid separately): 2D cartoon episodes rendered on the worker's CPU; off until explicitly enabled
}
REPO_ROOT = Path(__file__).resolve().parents[1]


def _bool(v: str | None, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class SaasSettings:
    mode: str = "local"
    environment: str = "development"          # development | staging | production (display + safety only)
    database_url: str = ""
    redis_url: str = ""
    public_base_url: str = "http://127.0.0.1:18080"
    cors_origins: list[str] = field(default_factory=list)
    session_ttl_hours: int = 24 * 7
    session_idle_hours: int = 48
    secure_cookies: bool = True
    signup_mode: str = "invite_only"
    flags: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_FLAGS))
    # secrets (environment only)
    token_encryption_keys: list[str] = field(default_factory=list)   # first = current; others = old keys still accepted for decryption
    url_signing_secret: str = ""
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_plan_change_configuration: str = ""   # portal configuration with plan switching on; empty = FaceFree creates one
    stripe_allow_live: bool = False
    stripe_prices: dict[str, str] = field(default_factory=dict)       # plan key -> Stripe price id (from env, never hardcoded)
    stripe_addon_prices: dict[str, str] = field(default_factory=dict)  # add-on key -> Stripe price id (YTF_STRIPE_PRICE_ADDON_<KEY>)
    stripe_annual_prices: dict[str, str] = field(default_factory=dict)  # plan key -> yearly Stripe price id (YTF_STRIPE_PRICE_<PLAN>_ANNUAL)
    stripe_pack_prices: dict[str, str] = field(default_factory=dict)    # pack key -> one-time Stripe price id (YTF_STRIPE_PRICE_PACK_<KEY>)
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    # storage
    storage_backend: str = "local"           # local | s3
    storage_local_root: str = ""
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_region: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    signed_url_ttl_seconds: int = 300
    # work + platform cost controls (internal; never shown to customers)
    work_root: str = ""
    platform_max_cost_per_video_usd: float = 1.0
    platform_max_daily_spend_usd: float = 25.0
    max_upload_bytes: int = 25 * 1024 * 1024
    max_request_bytes: int = 2 * 1024 * 1024
    analytics_retention_days: int = 30
    deletion_grace_days: int = 7
    past_due_grace_days: int = 3
    job_lease_seconds: int = 300
    job_max_attempts: int = 3
    email_backend: str = "outbox"            # legacy alias of email_mode (Phase 16)
    admin_emails: list[str] = field(default_factory=list)
    # ---- Phase 17
    session_secret: str = ""                 # SESSION_SECRET: signs file links (URL_SIGNING_SECRET is the legacy alias)
    youtube_mode: str = "mock"               # mock (never touches YouTube) | real_test (real API, allowlisted test channels) | live (any customer channel)
    youtube_audit_approved: bool = False     # Google passed FaceFree's YouTube API audit: until then every upload is sent as Private
    youtube_daily_quota_units: int = 10000   # GENERAL bucket (all methods except videos.insert/search.list); usage is an ESTIMATE
    youtube_quota_uploads_per_day: int = 100  # VIDEO UPLOADS bucket: videos.insert calls per day (Google default since June 2026)
    youtube_quota_search_per_day: int = 100   # SEARCH bucket: search.list calls per day
    youtube_quota_warn_ratio: float = 0.8
    youtube_real_test_channel_ids: list[str] = field(default_factory=list)
    youtube_blocked_channel_ids: list[str] = field(default_factory=list)
    youtube_derived_analytics_enabled: bool = False
    email_mode: str = "outbox"               # outbox | sandbox | live_provider
    email_provider: str = "smtp"             # smtp | ses | postmark | sendgrid | resend
    email_provider_key: str = ""
    email_smtp_host: str = ""
    email_smtp_port: int = 587
    email_smtp_user: str = ""
    email_smtp_starttls: bool = True
    email_from: str = "FaceFree <no-reply@example.invalid>"
    operator_name: str = ""                  # shown on the public Privacy/Terms/Contact pages; empty = pages stay marked DRAFT
    support_email: str = ""
    email_sandbox_allowlist: list[str] = field(default_factory=list)   # addresses or @domains
    email_allow_live_outside_production: bool = False
    platform_max_paid_generations_per_day: int = 20
    platform_max_ai_image_spend_per_day_usd: float = 2.0
    platform_max_ai_clip_spend_per_day_usd: float = 0.0               # 0 = AI clips never run (fail closed until set)
    platform_max_cartoon_episodes_per_day: int = 0                     # Cartoon Studio, all workspaces together; 0 = none start (fail closed until set)
    platform_max_concurrent_cartoons: int = 1                          # cartoon renders running at once (CPU-heavy on the shared worker)
    platform_max_total_spend_usd: float = 0.0                         # 0 = no lifetime cap (staging must set one)
    beta_max_users: int = 0                                            # 0 = no cap
    beta_max_total_channels: int = 0
    beta_max_concurrent_jobs: int = 0
    beta_max_daily_generations: int = 0
    s3_public_endpoint: str = ""                                       # host browsers use for presigned URLs (default: s3_endpoint)
    s3_sse: str = "AES256"                                             # AES256 | none (providers without SSE-S3)
    sentry_dsn: str = ""
    housekeeping_seconds: int = 3600
    trusted_proxy_cidrs: list[str] = field(default_factory=list)       # only these peers may set X-Forwarded-For (Phase 18)
    worker_host: str = "main"                                          # which render server this worker runs on (its /work files stay there)
    worker_job_kinds: list[str] = field(default_factory=list)          # job kinds this worker takes; empty = all (render servers: generate,cartoon)
    work_host_takeover_minutes: int = 30                               # a video pinned to a silent server this long may restart on another one

    @property
    def signing_secret(self) -> str:
        return self.session_secret or self.url_signing_secret

    @property
    def is_hosted(self) -> bool:
        return self.environment in ("staging", "production")

    @property
    def youtube_label(self) -> str:
        return {"real_test": "REAL TEST YOUTUBE", "live": "LIVE YOUTUBE"}.get(self.youtube_mode, "MOCK YOUTUBE")

    @property
    def youtube_private_lock(self) -> bool:
        """Google keeps uploads from an unaudited API project Private, so FaceFree sends them as Private (no schedule) and says so."""
        return self.youtube_mode in ("real_test", "live") and not self.youtube_audit_approved

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def stripe_mode(self) -> str:
        key = self.stripe_secret_key or ""
        if key.startswith("sk_live_") or key.startswith("rk_live_"):
            return "LIVE"
        if key.startswith("sk_test_") or key.startswith("rk_test_"):
            return "TEST"
        return "NOT CONFIGURED"

    def banner(self) -> dict[str, Any]:
        """What every SaaS page shows so a test environment is never mistaken for production."""
        return {"environment": self.environment.upper(), "mode": self.mode.upper(), "stripe": f"{self.stripe_mode}" + (" MODE" if self.stripe_mode in ("TEST", "LIVE") else ""),
                "youtube": self.youtube_label, "email": self.email_mode.upper(), "signup": self.signup_mode.replace("_", " ").upper(), "isProduction": self.is_production}

    def validate(self) -> list[str]:
        """Configuration problems. In SAAS mode these block startup (fail closed)."""
        problems: list[str] = []
        if self.mode not in MODES:
            problems.append(f"APP_MODE must be one of {MODES}")
        if self.signup_mode not in SIGNUP_MODES:
            problems.append(f"SIGNUP_MODE must be one of {SIGNUP_MODES}")
        if self.mode == "saas":
            if not self.database_url.startswith(("postgresql", "postgres")):
                problems.append("SAAS mode requires a PostgreSQL DATABASE_URL")
            if not self.token_encryption_keys:
                problems.append("TOKEN_ENCRYPTION_KEY is required in SAAS mode")
            if self.stripe_mode == "LIVE" and not self.stripe_allow_live:
                problems.append("A LIVE Stripe key is configured but STRIPE_ALLOW_LIVE is not set; refusing to start")
            if self.is_production and not self.secure_cookies:
                problems.append("Production requires secure cookies")
            if not self.cors_origins:
                problems.append("CORS_ORIGINS must list the frontend origin(s)")
            problems += self._hosted_problems()
        return problems

    def _hosted_problems(self) -> list[str]:
        """Phase 17 startup refusals (SAAS mode). Messages name the setting, never its value."""
        out: list[str] = []
        if any(weak_fernet_key(k) for k in self.token_encryption_keys):
            out.append("TOKEN_ENCRYPTION_KEY is weak or not a valid Fernet key")
        if weak_secret(self.signing_secret):
            out.append("SESSION_SECRET (legacy name URL_SIGNING_SECRET) is missing or weak (>= 32 random characters required)")
        if self.youtube_mode not in ("mock", "real_test", "live"):
            out.append("YOUTUBE_MODE must be mock, real_test or live")
        if self.email_mode not in ("outbox", "sandbox", "live_provider"):
            out.append("EMAIL_MODE must be OUTBOX, SANDBOX or LIVE_PROVIDER")
        if self.email_provider not in ("smtp", "ses", "postmark", "sendgrid", "resend"):
            out.append("EMAIL_PROVIDER must be smtp, ses, postmark, sendgrid or resend")
        if self.email_mode in ("sandbox", "live_provider"):
            if self.email_provider == "smtp" and not self.email_smtp_host:
                out.append("EMAIL_SMTP_HOST is required for the smtp email provider")
            if self.email_provider != "smtp" and not self.email_provider_key:
                out.append("EMAIL_PROVIDER_KEY is required for the configured email provider")
        if self.email_mode == "sandbox" and not self.email_sandbox_allowlist:
            out.append("EMAIL_SANDBOX_ALLOWLIST is required in SANDBOX email mode")
        if self.email_mode == "live_provider" and not self.is_production and not self.email_allow_live_outside_production:
            out.append("EMAIL_MODE=LIVE_PROVIDER outside production requires EMAIL_ALLOW_LIVE_OUTSIDE_PRODUCTION")
        if self.storage_backend == "s3" and not (self.s3_bucket and self.s3_access_key and self.s3_secret_key):
            out.append("OBJECT_STORAGE_BUCKET / OBJECT_STORAGE_ACCESS_KEY / OBJECT_STORAGE_SECRET_KEY are required for S3 storage")
        if self.youtube_mode in ("real_test", "live"):
            if not (self.google_client_id and self.google_client_secret and self.google_redirect_uri):
                out.append(f"GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / GOOGLE_REDIRECT_URI are required for {self.youtube_label}")
        if self.youtube_mode == "real_test":
            if not self.youtube_real_test_channel_ids:
                out.append("YOUTUBE_REAL_TEST_CHANNEL_IDS must list the allowed test channel(s) for REAL TEST YOUTUBE")
        try:
            from .security import parse_trusted_proxies

            parse_trusted_proxies(self.trusted_proxy_cidrs)
        except ValueError:
            out.append("TRUSTED_PROXY_CIDRS contains an invalid address/network")
        if any(c.strip() in ("0.0.0.0/0", "::/0", "*") for c in self.trusted_proxy_cidrs):
            out.append("TRUSTED_PROXY_CIDRS must not trust every address (X-Forwarded-For would be spoofable)")
        if self.google_redirect_uri and not valid_callback(self.google_redirect_uri, self.public_base_url):
            out.append("GOOGLE_REDIRECT_URI must be exactly <PUBLIC_BASE_URL>/api/oauth/youtube/callback")
        if self.is_hosted:
            if not self.public_base_url.startswith("https://"):
                out.append("PUBLIC_BASE_URL must use HTTPS in staging/production (OAuth and Stripe callbacks)")
            if not self.secure_cookies:
                out.append("SECURE_COOKIES must be true in staging/production")
            if self.stripe_mode == "LIVE" and not self.is_production:
                out.append("LIVE Stripe keys are never allowed outside production")
        import re as _re

        if not _re.fullmatch(r"[a-z0-9]{1,20}", self.worker_host):
            out.append("WORKER_HOST must be 1-20 lowercase letters or digits (for example main or render2)")
        bad_kinds = [k for k in self.worker_job_kinds if k not in ("generate", "cartoon", "publish", "character")]
        if bad_kinds:
            out.append("WORKER_JOB_KINDS may list only generate, cartoon, publish, character")
        if self.environment == "staging" and self.platform_max_total_spend_usd <= 0:
            out.append("PLATFORM_MAX_TOTAL_STAGING_SPEND_USD must be set (> 0) in staging")
        if self.is_production:
            if self.storage_backend != "s3":
                out.append("Production requires private S3-compatible object storage")
            download_only = not self.flags.get("youtube_connect", True)   # customers upload by hand: no Google app needed
            if self.youtube_mode == "mock" and not download_only:
                out.append("Production cannot run with MOCK YOUTUBE (unless FEATURE_YOUTUBE_CONNECT=false: download-only mode)")
            if self.email_mode != "live_provider":
                out.append("Production requires EMAIL_MODE=LIVE_PROVIDER")
            if not (self.stripe_secret_key and self.stripe_webhook_secret):
                out.append("STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET are required in production")
            if not download_only and not (self.google_client_id and self.google_client_secret):
                out.append("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are required in production")
        return out


PLACEHOLDER_MARKERS = ("replace", "change", "example", "placeholder", "xxxx", "your-", "todo")


def weak_secret(value: str) -> bool:
    v = value or ""
    return len(v) < 32 or len(set(v)) < 12 or any(m in v.lower() for m in PLACEHOLDER_MARKERS)


def weak_fernet_key(key: str) -> bool:
    import base64

    try:
        raw = base64.urlsafe_b64decode(key.encode())
    except Exception:  # noqa: BLE001
        return True
    return len(raw) != 32 or len(set(raw)) < 16 or any(m in key.lower() for m in PLACEHOLDER_MARKERS)


def valid_callback(uri: str, base: str) -> bool:
    import urllib.parse

    u, b = urllib.parse.urlsplit(uri), urllib.parse.urlsplit(base)
    return (u.scheme, u.netloc) == (b.scheme, b.netloc) and u.path == "/api/oauth/youtube/callback" and not u.query and not u.fragment


def load_settings(env: dict[str, str] | None = None) -> SaasSettings:
    e = dict(os.environ if env is None else env)
    mode = (e.get("APP_MODE") or "local").lower()
    flags = dict(DEFAULT_FLAGS)
    for k in DEFAULT_FLAGS:
        if f"FEATURE_{k.upper()}" in e:
            flags[k] = _bool(e[f"FEATURE_{k.upper()}"], flags[k])
    keys = [k.strip() for k in (e.get("TOKEN_ENCRYPTION_KEY") or "").split(",") if k.strip()]
    keys += [k.strip() for k in (e.get("TOKEN_ENCRYPTION_KEYS_OLD") or "").split(",") if k.strip()]
    prices = {plan: e[f"YTF_STRIPE_PRICE_{plan.upper()}"] for plan in ("starter", "creator", "pro") if e.get(f"YTF_STRIPE_PRICE_{plan.upper()}")}
    return SaasSettings(
        mode=mode, environment=(e.get("APP_ENV") or "development").lower(), database_url=database_url_from_env(e), redis_url=e.get("REDIS_URL", ""),
        public_base_url=e.get("PUBLIC_BASE_URL", "http://127.0.0.1:18080"),
        cors_origins=[o.strip() for o in (e.get("CORS_ORIGINS") or "").split(",") if o.strip()],
        session_ttl_hours=int(e.get("SESSION_TTL_HOURS") or 168), session_idle_hours=int(e.get("SESSION_IDLE_HOURS") or 48),
        secure_cookies=_bool(e.get("SECURE_COOKIES"), True), signup_mode=(e.get("SIGNUP_MODE") or "invite_only").lower(), flags=flags,
        token_encryption_keys=keys, url_signing_secret=e.get("URL_SIGNING_SECRET", ""),
        stripe_secret_key=e.get("STRIPE_SECRET_KEY", ""), stripe_webhook_secret=e.get("STRIPE_WEBHOOK_SECRET", ""),
        stripe_plan_change_configuration=e.get("STRIPE_PLAN_CHANGE_CONFIGURATION", ""),
        stripe_allow_live=_bool(e.get("STRIPE_ALLOW_LIVE"), False), stripe_prices=prices,
        stripe_addon_prices={k: e[f"YTF_STRIPE_PRICE_ADDON_{k.upper()}"] for k in load_addons() if e.get(f"YTF_STRIPE_PRICE_ADDON_{k.upper()}")},
        stripe_annual_prices={p: e[f"YTF_STRIPE_PRICE_{p.upper()}_ANNUAL"] for p in ("starter", "creator", "pro") if e.get(f"YTF_STRIPE_PRICE_{p.upper()}_ANNUAL")},
        stripe_pack_prices={k: e[f"YTF_STRIPE_PRICE_PACK_{k.upper()}"] for k in load_packs() if e.get(f"YTF_STRIPE_PRICE_PACK_{k.upper()}")},
        google_client_id=e.get("GOOGLE_CLIENT_ID", ""), google_client_secret=e.get("GOOGLE_CLIENT_SECRET", ""), google_redirect_uri=e.get("GOOGLE_REDIRECT_URI", ""),
        storage_backend=(e.get("STORAGE_BACKEND") or "local").lower(), storage_local_root=e.get("STORAGE_LOCAL_ROOT", ""),
        s3_endpoint=e.get("OBJECT_STORAGE_ENDPOINT", ""), s3_bucket=e.get("OBJECT_STORAGE_BUCKET", ""), s3_region=e.get("OBJECT_STORAGE_REGION", ""),
        s3_access_key=e.get("OBJECT_STORAGE_ACCESS_KEY", ""), s3_secret_key=e.get("OBJECT_STORAGE_SECRET_KEY", ""),
        signed_url_ttl_seconds=int(e.get("SIGNED_URL_TTL_SECONDS") or 300), work_root=e.get("WORK_ROOT", ""),
        platform_max_cost_per_video_usd=float(e.get("PLATFORM_MAX_COST_PER_VIDEO_USD") or 1.0),
        platform_max_daily_spend_usd=float(e.get("PLATFORM_MAX_DAILY_SPEND_USD") or 25.0),
        analytics_retention_days=int(e.get("ANALYTICS_RETENTION_DAYS") or 30), deletion_grace_days=int(e.get("DELETION_GRACE_DAYS") or 7),
        past_due_grace_days=int(e.get("PAST_DUE_GRACE_DAYS") or 3), email_backend=(e.get("EMAIL_BACKEND") or "outbox").lower(),
        admin_emails=_csv(e.get("ADMIN_EMAILS"), lower=True),
        session_secret=e.get("SESSION_SECRET", ""),
        youtube_mode=_youtube_mode(e), youtube_daily_quota_units=int(e.get("YOUTUBE_QUOTA_GENERAL_UNITS_PER_DAY") or e.get("YOUTUBE_DAILY_QUOTA_UNITS") or 10000),
        youtube_quota_uploads_per_day=int(e.get("YOUTUBE_QUOTA_UPLOADS_PER_DAY") or 100),
        youtube_quota_search_per_day=int(e.get("YOUTUBE_QUOTA_SEARCH_PER_DAY") or 100),
        youtube_audit_approved=_bool(e.get("YOUTUBE_AUDIT_APPROVED"), False),
        youtube_real_test_channel_ids=_csv(e.get("YOUTUBE_REAL_TEST_CHANNEL_IDS")), youtube_blocked_channel_ids=_csv(e.get("YOUTUBE_BLOCKED_CHANNEL_IDS")),
        youtube_derived_analytics_enabled=_bool(e.get("YOUTUBE_DERIVED_ANALYTICS_ENABLED"), False),
        email_mode=(e.get("EMAIL_MODE") or e.get("EMAIL_BACKEND") or "outbox").lower(), email_provider=(e.get("EMAIL_PROVIDER") or "smtp").lower(),
        email_provider_key=e.get("EMAIL_PROVIDER_KEY", ""), email_smtp_host=e.get("EMAIL_SMTP_HOST", ""), email_smtp_port=int(e.get("EMAIL_SMTP_PORT") or 587),
        email_smtp_user=e.get("EMAIL_SMTP_USER", ""), email_smtp_starttls=_bool(e.get("EMAIL_SMTP_STARTTLS"), True),
        email_from=e.get("EMAIL_FROM") or "FaceFree <no-reply@example.invalid>", operator_name=e.get("OPERATOR_NAME", "").strip(),
        support_email=e.get("SUPPORT_EMAIL", "").strip(), email_sandbox_allowlist=_csv(e.get("EMAIL_SANDBOX_ALLOWLIST"), lower=True),
        email_allow_live_outside_production=_bool(e.get("EMAIL_ALLOW_LIVE_OUTSIDE_PRODUCTION"), False),
        platform_max_paid_generations_per_day=int(e.get("PLATFORM_MAX_PAID_GENERATIONS_PER_DAY") or 20),
        platform_max_ai_image_spend_per_day_usd=float(e.get("PLATFORM_MAX_AI_IMAGE_SPEND_PER_DAY_USD") or 2.0),
        platform_max_ai_clip_spend_per_day_usd=float(e.get("PLATFORM_MAX_AI_CLIP_SPEND_PER_DAY_USD") or 0.0),
        platform_max_cartoon_episodes_per_day=int(e.get("PLATFORM_MAX_CARTOON_EPISODES_PER_DAY") or 0),
        platform_max_concurrent_cartoons=max(1, int(e.get("PLATFORM_MAX_CONCURRENT_CARTOONS") or 1)),
        platform_max_total_spend_usd=float(e.get("PLATFORM_MAX_TOTAL_STAGING_SPEND_USD") or e.get("PLATFORM_MAX_TOTAL_SPEND_USD") or 0),
        beta_max_users=int(e.get("BETA_MAX_USERS") or 0), beta_max_total_channels=int(e.get("BETA_MAX_TOTAL_CHANNELS") or 0),
        beta_max_concurrent_jobs=int(e.get("BETA_MAX_CONCURRENT_JOBS") or 0), beta_max_daily_generations=int(e.get("BETA_MAX_DAILY_GENERATIONS") or 0),
        s3_public_endpoint=e.get("OBJECT_STORAGE_PUBLIC_ENDPOINT", ""), s3_sse=(e.get("OBJECT_STORAGE_SSE") or "AES256"),
        sentry_dsn=e.get("SENTRY_DSN", ""), housekeeping_seconds=int(e.get("HOUSEKEEPING_SECONDS") or 3600),
        trusted_proxy_cidrs=_csv(e.get("TRUSTED_PROXY_CIDRS")),
        worker_host=(e.get("WORKER_HOST") or "main").strip().lower(), worker_job_kinds=[k.lower() for k in _csv(e.get("WORKER_JOB_KINDS"))],
        work_host_takeover_minutes=max(5, int(e.get("WORK_HOST_TAKEOVER_MINUTES") or 30)),
    )


def database_url_from_env(e: dict[str, str]) -> str:
    """DATABASE_URL, or (cloud) one assembled from parts injected by the secret manager (DB_HOST, DB_PORT, DB_NAME, DB_USER,
    DB_PASSWORD) so the database password never appears in infrastructure state or task definitions. sslmode=require for RDS."""
    if e.get("DATABASE_URL"):
        return e["DATABASE_URL"]
    if e.get("DB_HOST") and e.get("DB_USER") and e.get("DB_PASSWORD"):
        from urllib.parse import quote

        return (f"postgresql://{quote(e['DB_USER'], safe='')}:{quote(e['DB_PASSWORD'], safe='')}@{e['DB_HOST']}:{e.get('DB_PORT') or '5432'}"
                f"/{e.get('DB_NAME') or 'youtubefactory'}?sslmode={e.get('DB_SSLMODE') or 'require'}")
    return ""


def _csv(v: str | None, *, lower: bool = False) -> list[str]:
    return [(x.strip().lower() if lower else x.strip()) for x in (v or "").split(",") if x.strip()]


def _youtube_mode(e: dict[str, str]) -> str:
    mode = (e.get("YOUTUBE_MODE") or "").strip().lower().replace(" ", "_")
    return "mock" if e.get("YOUTUBE_MOCK") == "1" or not mode else mode


def load_plans(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Plan definitions (limits/features). Prices are NOT here: they come from Stripe price ids in the environment."""
    data = json.loads((path or (Path(__file__).parent / "plans.json")).read_text(encoding="utf-8"))
    return {p["key"]: p for p in data["plans"]}


def load_addons(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Add-ons bought on top of a plan (plans.json "addons"). Prices come from YTF_STRIPE_PRICE_ADDON_<KEY>, never from the file."""
    data = json.loads((path or (Path(__file__).parent / "plans.json")).read_text(encoding="utf-8"))
    return {a["key"]: a for a in data.get("addons") or []}


def load_packs(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """One-off extra-video packs (plans.json "packs"). Prices come from YTF_STRIPE_PRICE_PACK_<KEY>, never from the file."""
    data = json.loads((path or (Path(__file__).parent / "plans.json")).read_text(encoding="utf-8"))
    return {p["key"]: p for p in data.get("packs") or []}


def load_referral(path: Path | None = None) -> dict[str, Any]:
    """Referral reward (plans.json "referral"): bonus videos for the referrer and the friend on the friend's first paid invoice."""
    data = json.loads((path or (Path(__file__).parent / "plans.json")).read_text(encoding="utf-8"))
    return dict(data.get("referral") or {"bonus_videos": 0, "max_rewards_per_referrer": 0})
