"""Build a Platform from configuration, and the three process entry points: web, worker, scheduler.

    python -m saas.bootstrap web        (youtube-factory-web)
    python -m saas.bootstrap worker     (youtube-factory-worker: claims jobs, runs FFmpeg/pipeline work; never in the web process)
    python -m saas.bootstrap scheduler  (youtube-factory-scheduler: automation slots, retention, deletion purges)
    python -m saas.bootstrap migrate    (alembic upgrade head)

Providers: real Stripe/Google clients only when configured; otherwise clearly-labelled MOCK fakes (development) or an error (saas).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

from .config import SaasSettings, load_settings
from .crypto import CredentialCipher
from .db import Database, upgrade
from .platform import Platform
from .storage import build_storage


def build_platform(settings: SaasSettings | None = None, *, engine: str | None = None) -> Platform:
    settings = settings or load_settings()
    if settings.mode == "local":
        raise RuntimeError("APP_MODE=local runs the desktop Control Center (start_ui.ps1); the SaaS processes need APP_MODE=saas or test.")
    problems = settings.validate()
    if problems and settings.mode == "saas":
        raise RuntimeError("Refusing to start: " + "; ".join(problems))
    keys = settings.token_encryption_keys or ([CredentialCipher.generate_key()] if settings.mode == "test" else [])
    if not keys:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is required")
    if settings.stripe_secret_key:
        from .billing import HttpStripeGateway

        stripe = HttpStripeGateway(settings.stripe_secret_key, allow_live=settings.stripe_allow_live)
    else:
        from .fakes import FakeStripe

        stripe = FakeStripe(unique_ids=True)
    db = Database(settings.database_url)
    if settings.youtube_mode in ("real_test", "live") or settings.is_production:
        from .youtube import HttpGoogleClient

        google = HttpGoogleClient(settings.google_client_id, settings.google_client_secret)
    elif settings.mode == "saas":
        from .fakes import MockYouTube

        google = MockYouTube(db)          # MOCK YOUTUBE: stateless tokens + uploads in the database (works across processes)
    else:
        from .fakes import FakeGoogle

        google = FakeGoogle()
    platform = Platform(settings=settings, db=db, cipher=CredentialCipher(keys), storage=build_storage(settings), stripe=stripe, google=google,
                        engine_factory=lambda: None)
    kind = engine or os.environ.get("FACTORY_ENGINE", "fake" if settings.mode != "saas" else "factory")
    if kind == "factory":
        from .jobs import FactoryPipelineEngine

        platform.engine_factory = lambda: FactoryPipelineEngine(platform)
    else:
        from .jobs import FakeEngine

        work = Path(settings.work_root or "saas-work") / "fake-engine"
        # the fake engine calls no paid provider: its true measured cost is $0.00 (tests inject their own costs)
        platform.engine_factory = lambda: FakeEngine(work, cost_per_paid_stage=0.0)
        platform.cartoon_engine_factory = lambda: FakeEngine(work, cost_per_paid_stage=0.0)   # no CPU render outside SaaS mode
    if settings.mode == "saas":
        os.environ["YTF_OUTBOUND_GUARD"] = "1"   # SSRF guard for every factory HTTP fetch (scripts/youtube_factory/phase3/net.py)
        if hasattr(platform.storage, "assert_private") and os.environ.get("STORAGE_PRIVACY_CHECK", "1") != "0":
            platform.storage.assert_private()
    from .observability import setup_error_tracking

    setup_error_tracking(settings)
    return platform


def _json_logging() -> None:
    class Fmt(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            from .security import redact

            return json.dumps({"level": record.levelname, "logger": record.name, "msg": redact(record.getMessage())})

    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(Fmt())
    logging.basicConfig(level=logging.INFO, handlers=[h], force=True)


def main(argv: list[str]) -> int:
    _json_logging()
    cmd = argv[0] if argv else "web"
    settings = load_settings()
    if cmd == "migrate":
        upgrade(settings.database_url)
        return 0
    platform = build_platform(settings)
    if cmd == "web":
        import uvicorn

        from .web import create_app

        tls = {"ssl_certfile": os.environ["TLS_CERT_FILE"], "ssl_keyfile": os.environ["TLS_KEY_FILE"]} if os.environ.get("TLS_CERT_FILE") else {}
        uvicorn.run(create_app(platform), host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "18080")), proxy_headers=False,
                    server_header=False, **tls)   # forwarded headers are evaluated by the app against TRUSTED_PROXY_CIDRS only
        return 0
    if cmd == "check":   # configuration + storage privacy check (startup refusals) without serving anything
        print(json.dumps({"ok": True, "environment": settings.environment, "banner": settings.banner()}))
        return 0
    from . import email as EM
    from . import quota as Q
    from .observability import capture_exception

    drain = Path(os.environ.get("WORKER_DRAIN_FILE", "/tmp/ytf-drain"))
    if cmd == "worker":
        from .jobs import Worker

        w = Worker(platform)
        last_sweep = 0.0
        while True:
            if drain.exists():   # graceful drain for deploys: finish the current job, claim nothing new
                time.sleep(5)
                continue
            try:
                ran = w.run_once()
                EM.dispatch_pending(platform)
                if ran is None and time.time() - last_sweep > settings.housekeeping_seconds:   # idle: local files of deleted workspaces, old episodes
                    from .cartoons import sweep_work

                    sweep_work(platform)
                    last_sweep = time.time()
            except Exception as exc:  # noqa: BLE001 - one bad loop must not kill the worker
                capture_exception(exc, role="worker")
                ran = None
            if ran is None:
                time.sleep(float(os.environ.get("WORKER_IDLE_SECONDS", "3")))
    if cmd == "scheduler":
        from . import account, scheduler, youtube

        last_housekeeping = 0.0
        while True:
            try:
                if not scheduler.paused(platform):
                    scheduler.tick(platform)
                EM.dispatch_pending(platform)
                Q.flush(platform)
                if time.time() - last_housekeeping > settings.housekeeping_seconds:
                    account.purge_due_workspaces(platform)
                    with platform.db.session() as s:
                        youtube.apply_retention(s, platform)
                    last_housekeeping = time.time()
            except Exception as exc:  # noqa: BLE001
                capture_exception(exc, role="scheduler")
            time.sleep(float(os.environ.get("SCHEDULER_INTERVAL_SECONDS", "60")))
    print(f"unknown command {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
