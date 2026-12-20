"""The Platform object bundles every dependency (database, cipher, storage, Stripe, Google, factory engine, clock) so web, worker and
scheduler processes are built the same way and tests can inject fakes. Also: feature flags, maintenance mode, audit, notifications,
and the development email outbox."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import DEFAULT_FLAGS, SaasSettings, load_addons, load_packs, load_plans, load_referral
from .crypto import CredentialCipher
from .db import Database
from .models import AuditEvent, Notification, PlatformSetting, utcnow
from .security import redact

log = logging.getLogger("ytf.saas")


@dataclass
class Platform:
    settings: SaasSettings
    db: Database
    cipher: CredentialCipher
    storage: Any
    stripe: Any
    google: Any
    engine_factory: Callable[[], Any]
    plans: dict[str, dict[str, Any]] = field(default_factory=load_plans)
    addons: dict[str, dict[str, Any]] = field(default_factory=load_addons)   # plans.json "addons" (Cartoon Studio)
    packs: dict[str, dict[str, Any]] = field(default_factory=load_packs)     # plans.json "packs" (extra-video packs)
    referral: dict[str, Any] = field(default_factory=load_referral)          # plans.json "referral"
    clock: Callable[[], datetime] = utcnow
    email_provider: Any = None          # None: built from settings (saas/email.py); tests inject a fake transport
    image_transport: Any = None         # None: real OpenAI image requests (characters); tests inject a fake transport
    cartoon_engine_factory: Callable[[], Any] | None = None   # None: the real Cartoon Studio engine (saas/cartoons.py); tests inject a fake
    edit_engine_factory: Callable[[], Any] | None = None      # None: the real Edit Scene engine (saas/scene_edit.py); tests inject a fake
    episode_planner: Any = None         # None: the metered model plans series episodes (saas/series.py); tests inject a fake

    def __post_init__(self) -> None:
        from .quota import MeteredGoogle

        if not isinstance(self.google, MeteredGoogle):   # every Google call is counted toward the (estimated) daily quota
            self.google = MeteredGoogle(self.google, self)

    def now(self) -> datetime:
        return self.clock()

    # ---- platform settings (admin-controlled; DB overrides config)
    def setting(self, s: Session, key: str, default: Any = None) -> Any:
        row = s.get(PlatformSetting, key)
        return default if row is None else row.value

    def set_setting(self, s: Session, key: str, value: Any, actor: str | None) -> None:
        row = s.get(PlatformSetting, key)
        if row is None:
            s.add(PlatformSetting(key=key, value=value, updated_by=actor, updated_at=self.now()))
        else:
            row.value, row.updated_by, row.updated_at = value, actor, self.now()

    def flags(self, s: Session) -> dict[str, bool]:
        return {**DEFAULT_FLAGS, **self.settings.flags, **(self.setting(s, "flags", {}) or {})}

    def flag(self, s: Session, name: str) -> bool:
        return bool(self.flags(s).get(name))

    def maintenance(self, s: Session) -> dict[str, Any]:
        return self.setting(s, "maintenance", {"enabled": False, "message": ""}) or {"enabled": False, "message": ""}

    def signup_mode(self, s: Session) -> str:
        return self.setting(s, "signup_mode", self.settings.signup_mode) or self.settings.signup_mode


def audit(s: Session, action: str, *, actor: str | None = None, workspace_id: str | None = None, target_type: str | None = None,
          target_id: str | None = None, details: dict[str, Any] | None = None, request_id: str | None = None) -> None:
    s.add(AuditEvent(action=action, actor_user_id=actor, workspace_id=workspace_id, target_type=target_type, target_id=target_id,
                     details=redact(details or {}), request_id=request_id))


NOTIFICATION_KINDS = {"video_ready": "Video ready", "needs_review": "Needs your review", "upload_complete": "Upload complete",
                      "scheduled_publish": "Scheduled publish", "automation_stopped": "Automation stopped", "billing_problem": "Billing problem",
                      "youtube_disconnected": "YouTube disconnected", "bonus_videos": "Extra videos",
                      "series_finished": "Series finished"}


def notify(s: Session, workspace_id: str, kind: str, title: str, body: str = "", link: str | None = None, dedupe_key: str | None = None) -> bool:
    if kind not in NOTIFICATION_KINDS:
        raise ValueError(f"unknown notification kind {kind}")
    if dedupe_key and s.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key)):
        return False
    s.add(Notification(workspace_id=workspace_id, kind=kind, title=title[:200], body=body[:1000], link=link, dedupe_key=dedupe_key))
    return True


def send_email(s: Session, platform: Platform, to: str, template: str, **params: Any) -> None:
    """Phase 16 entry point, kept for callers: queues through saas/email.py (OUTBOX | SANDBOX | LIVE_PROVIDER)."""
    from . import email as EM

    EM.queue(s, platform, to, template, **params)
