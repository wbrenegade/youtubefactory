"""Shared fixtures for Phase 16 SaaS tests: temporary database + storage, fake Stripe/Google/engine, controllable clock.
No network, no OpenAI, no real Google or Stripe, never the production/local databases."""

from __future__ import annotations

import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("YTF_SCRYPT_LOG_N", "10")   # cheaper KDF for tests only (production default 2^15)

from fastapi.testclient import TestClient  # noqa: E402

from saas import security  # noqa: E402

security.SCRYPT_LOG_N = int(os.environ["YTF_SCRYPT_LOG_N"])

from saas.config import SaasSettings  # noqa: E402
from saas.crypto import CredentialCipher  # noqa: E402
from saas.db import Database, upgrade  # noqa: E402
from saas.fakes import FakeGoogle, FakeStripe  # noqa: E402
from saas.jobs import FakeEngine  # noqa: E402
from saas.platform import Platform  # noqa: E402
from saas.storage import LocalStorageBackend  # noqa: E402
from saas.web import create_app  # noqa: E402

WEBHOOK_SECRET = "whsec_test_" + "x" * 24
PRICES = {"starter": "price_test_starter", "creator": "price_test_creator", "pro": "price_test_pro"}


class Clock:
    def __init__(self, start: datetime | None = None):
        self.t = start or datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw: Any) -> None:
        self.t = self.t + timedelta(**kw)


def _pg_url() -> str | None:
    return os.environ.get("YTF_TEST_POSTGRES_URL") or None


class SaasEnv:
    """One isolated SaaS environment (database, storage, platform, app)."""

    def __init__(self, *, signup_mode: str = "open", flags: dict[str, bool] | None = None, engine: Any = None, use_postgres: bool | None = None):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.pg_schema = None
        pg = _pg_url() if use_postgres is None else (_pg_url() if use_postgres else None)
        if pg:
            import psycopg

            self.pg_schema = "t_" + uuid.uuid4().hex[:12]
            with psycopg.connect(pg.replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as c:
                c.execute(f"CREATE SCHEMA {self.pg_schema}")
            sep = "&" if "?" in pg else "?"
            self.url = f"{pg}{sep}options=-csearch_path%3D{self.pg_schema}"
        else:
            self.url = f"sqlite:///{(root / 'saas.db').as_posix()}"
        upgrade(self.url)
        self.clock = Clock()
        self.settings = SaasSettings(mode="test", environment="development", database_url=self.url, public_base_url="https://app.test",
                                     cors_origins=["https://app.test"], secure_cookies=True, signup_mode=signup_mode,
                                     flags={"manual_generation": True, "publishing": True, "analytics": True, "automation": True, "ai_visuals": True, **(flags or {})},
                                     token_encryption_keys=[CredentialCipher.generate_key()], url_signing_secret="u" * 40,
                                     stripe_webhook_secret=WEBHOOK_SECRET, stripe_prices=dict(PRICES), google_client_id="test-client",
                                     google_client_secret="test-secret", google_redirect_uri="https://app.test/api/oauth/youtube/callback",
                                     work_root=str(root / "work"), storage_local_root=str(root / "objects"))
        self.stripe, self.google = FakeStripe(), FakeGoogle()
        self.google.clock = self.clock   # fake upload timestamps follow the test clock (reconciliation windows)
        self.engine = engine or FakeEngine(root / "engine")
        self.platform = Platform(settings=self.settings, db=Database(self.url), cipher=CredentialCipher(self.settings.token_encryption_keys),
                                 storage=LocalStorageBackend(root / "objects"), stripe=self.stripe, google=self.google,
                                 engine_factory=lambda: self.engine, clock=self.clock)
        self.app = create_app(self.platform)

    def client(self) -> TestClient:
        return TestClient(self.app, base_url="https://app.test")

    def close(self) -> None:
        self.platform.db.engine.dispose()
        if self.pg_schema:
            import psycopg

            with psycopg.connect(_pg_url().replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as c:
                c.execute(f"DROP SCHEMA {self.pg_schema} CASCADE")
        self.tmp.cleanup()

    # ---- helpers
    def signup(self, email: str, password: str = "correct-horse-battery", workspace: str = "WS", invite: str = "", referral: str = "") -> TestClient:
        c = self.client()
        r = c.post("/api/auth/signup", json={"email": email, "password": password, "workspaceName": workspace, "inviteCode": invite, "referralCode": referral})
        assert r.status_code == 201, r.text
        c.headers["X-CSRF-Token"] = c.cookies.get("ytf_csrf") or ""
        return c

    def verify_email(self, email: str) -> None:
        """Follow the verification link from the (never sent) development outbox."""
        import re

        from sqlalchemy import select

        from saas.models import EmailOutbox

        with self.platform.db.session() as s:
            body = s.scalar(select(EmailOutbox.body).where(EmailOutbox.to_address == email, EmailOutbox.template == "verify_email").order_by(EmailOutbox.id.desc()))
        token = re.search(r"token=([A-Za-z0-9_-]+)", body).group(1)
        assert self.client().post("/api/auth/verify-email", json={"token": token}).status_code == 200

    def admin(self, email: str = "root@example.com") -> TestClient:
        if email not in self.settings.admin_emails:
            self.settings.admin_emails = [*self.settings.admin_emails, email]
        c = self.signup(email, workspace="Admin WS")
        self.verify_email(email)
        return c

    def set_plan(self, workspace_id: str, plan: str, status: str = "active", **kw: Any) -> None:
        from sqlalchemy import select

        from saas.models import Subscription

        with self.platform.db.session() as s:
            sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id))
            sub.plan_key, sub.status = plan, status
            sub.status_changed_at = kw.pop("status_changed_at", self.clock())
            for k, v in kw.items():
                setattr(sub, k, v)

    def workspace_id(self, c: TestClient) -> str:
        return c.get("/api/auth/me").json()["workspace"]["id"]

    def add_channel(self, workspace_id: str, yt_id: str = "UCfakeAAAAAAAAAAAAAAAAAA", domain: str = "general_education", connected: bool = True) -> str:
        from saas.models import Channel, YouTubeCredential

        with self.platform.db.session() as s:
            ch = Channel(workspace_id=workspace_id, youtube_channel_id=yt_id, title="Example Channel", domain_profile=domain,
                         status="connected" if connected else "disconnected")
            s.add(ch)
            s.flush()
            refresh = f"refresh-{yt_id}"
            self.google.refresh_tokens[refresh] = {"channels": [{"id": yt_id, "title": "Example Channel"}]}
            s.add(YouTubeCredential(workspace_id=workspace_id, channel_id=ch.id, encrypted_refresh_token=self.platform.cipher.encrypt(refresh), scopes="x"))
            return ch.id

    def ready_video(self, c: TestClient, channel_id: str | None, *, title: str = "Why is my faucet dripping slowly?", rid: str | None = None,
                    approve: bool = True) -> str:
        """Topic -> generation (fake engine) -> finished video, optionally approved by the customer. Returns the video id."""
        from saas.jobs import Worker

        topic = c.post("/api/topics", json={"title": title}).json()["id"]
        r = c.post("/api/generate", json={"topicId": topic, "channelId": channel_id, "requestId": rid or ("gen-" + uuid.uuid4().hex[:12])})
        assert r.status_code == 202, r.text
        Worker(self.platform, "w-ready").run_once()
        vid = r.json()["videoId"]
        if approve:
            assert c.post(f"/api/videos/{vid}/approve").status_code == 200
        return vid
