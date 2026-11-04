"""Transactional email: one outbox table, three modes, pluggable providers.

EMAIL_MODE
  OUTBOX         development/test: stored in email_outbox, never sent (default; the automated tests never email anyone)
  SANDBOX        staging: delivered ONLY to EMAIL_SANDBOX_ALLOWLIST (addresses or @domains); everything else is 'suppressed'
                 (the local staging stack points the smtp provider at Mailpit, which captures every message)
  LIVE_PROVIDER  production: delivered to any recipient (refused outside production unless EMAIL_ALLOW_LIVE_OUTSIDE_PRODUCTION)

EMAIL_PROVIDER: smtp (any SMTP relay, e.g. Mailpit) | ses | postmark | sendgrid (their SMTP relays) | resend (HTTPS API).
Delivery is an outbox pattern: the request only inserts a row (so a rolled-back request never sends a link to a token that does
not exist); dispatch_pending() delivers after commit (web: after each request; worker/scheduler: every loop) with up to 3 attempts.
After delivery the stored body is scrubbed so verification/reset links do not linger in the database.
Security emails (verification, password reset) are always sent; product emails follow the user's notification preferences.
"""

from __future__ import annotations

import logging
import re
import threading
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .models import EmailOutbox, User

log = logging.getLogger("ytf.saas.email")
MAX_ATTEMPTS = 3

TEMPLATES: dict[str, tuple[str, str]] = {
    "verify_email": ("Confirm your email", "Confirm your FaceFree account by opening this link (valid for 24 hours, works once):\n\n{link}\n\n"
                     "If you did not sign up, ignore this email."),
    "reset_password": ("Reset your password", "A password reset was requested for your account. This link is valid for 30 minutes and works once:\n\n"
                       "{link}\n\nIf you did not request it, ignore this email; your password stays the same."),
    "video_ready": ("Your video is ready", "“{title}” is ready for your review:\n\n{link}\n\nNothing is posted until you choose to."),
    "needs_attention": ("Needs your attention", "{title}\n\n{reason}\n\n{link}"),
    "automation_failed": ("Automation stopped", "Automation “{name}” stopped: {reason}\n\n{link}"),
    "youtube_disconnected": ("YouTube disconnected", "Access to “{channel}” was removed in Google. Reconnect it to keep posting:\n\n{link}"),
    "billing_failed": ("Payment problem", "We could not process your latest payment. Update your billing details:\n\n{link}"),
    "account_approved": ("You're in: your FaceFree account is ready", "Thanks for waiting. Your FaceFree account is approved and you can log in now:\n\n{link}\n\n"
                         "Pick a topic, generate your first video, then download it and upload it to your channel."),
    "operator_alert": ("FaceFree alert: {kind}", "{detail}\n\nAdmin: {link}\n\nYou get this because you are a FaceFree platform admin. "
                       "The same alert is sent at most once per {hours} hours."),
}
SECURITY_TEMPLATES = ("verify_email", "reset_password")
PREFERENCE_FOR = {"video_ready": "video_ready", "needs_attention": "needs_attention", "automation_failed": "automation_stopped",
                  "youtube_disconnected": "youtube_disconnected", "billing_failed": "billing_problem"}
DEFAULT_PREFS = {"video_ready": True, "needs_attention": True, "automation_stopped": True, "youtube_disconnected": True, "billing_problem": True}
LINK_RE = re.compile(r"(token=)[A-Za-z0-9_\-]+")


def preferences(user: User) -> dict[str, bool]:
    return {**DEFAULT_PREFS, **{k: bool(v) for k, v in (user.notification_prefs or {}).items() if k in DEFAULT_PREFS}}


# ---------------------------------------------------------------- providers

class SendError(Exception):
    pass


class SmtpProvider:
    PRESETS = {"ses": ("email-smtp.us-east-1.amazonaws.com", 587), "postmark": ("smtp.postmarkapp.com", 587), "sendgrid": ("smtp.sendgrid.net", 587)}

    def __init__(self, settings: Any):
        self.name = settings.email_provider
        host, port = self.PRESETS.get(self.name, (settings.email_smtp_host, settings.email_smtp_port))
        self.host = settings.email_smtp_host or host
        self.port = int(settings.email_smtp_port or port)
        user = settings.email_smtp_user
        if self.name == "sendgrid":
            user = user or "apikey"
        elif self.name == "postmark":
            user = user or settings.email_provider_key
        self.user, self._password = user, settings.email_provider_key
        self.starttls = bool(settings.email_smtp_starttls)

    def send(self, *, sender: str, to: str, subject: str, body: str) -> str:
        import smtplib

        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, to, subject
        msg["Message-ID"] = make_msgid(domain=(parseaddr(sender)[1].split("@")[-1] or "localhost"))
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=20) as smtp:
                if self.starttls:
                    smtp.starttls()
                if self.user and self._password:
                    smtp.login(self.user, self._password)
                smtp.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(f"smtp {type(exc).__name__}") from None
        return msg["Message-ID"]


class ResendProvider:
    name = "resend"

    def __init__(self, settings: Any, *, transport: Any = None):
        self._key, self._transport = settings.email_provider_key, transport

    def send(self, *, sender: str, to: str, subject: str, body: str) -> str:
        import httpx

        try:
            with httpx.Client(timeout=20, transport=self._transport) as c:
                r = c.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {self._key}"},
                           json={"from": sender, "to": [to], "subject": subject, "text": body})
        except httpx.HTTPError as exc:
            raise SendError(f"resend {type(exc).__name__}") from None
        if r.status_code >= 400:
            raise SendError(f"resend HTTP {r.status_code}")
        return str((r.json() or {}).get("id") or "")


def build_provider(settings: Any) -> Any:
    return ResendProvider(settings) if settings.email_provider == "resend" else SmtpProvider(settings)


def sandbox_allows(settings: Any, address: str) -> bool:
    a = address.strip().lower()
    for entry in settings.email_sandbox_allowlist:
        if entry.startswith("@") and a.endswith(entry):
            return True
        if a == entry:
            return True
    return False


# ---------------------------------------------------------------- queue + dispatch

_dirty = threading.Event()


def queue(s: Session, platform: Any, to: str, template: str, *, user: User | None = None, **params: Any) -> EmailOutbox | None:
    if template not in TEMPLATES:
        raise ValueError(f"unknown email template {template}")
    if user is None:
        user = s.scalar(select(User).where(User.email == to))
    if template in PREFERENCE_FOR and user is not None and not preferences(user).get(PREFERENCE_FOR[template], True):
        return None
    subject, body = TEMPLATES[template]
    mode = platform.settings.email_mode
    row = EmailOutbox(to_address=to, template=template, subject=subject.format(**params)[:200], body=body.format(**params),
                      status="stored" if mode == "outbox" else "pending", provider=None if mode == "outbox" else platform.settings.email_provider)
    s.add(row)
    if mode != "outbox":
        _dirty.set()
    return row


def dispatch_pending(platform: Any, *, limit: int = 50, only_if_queued_here: bool = False) -> dict[str, int]:
    """Deliver pending messages (SANDBOX / LIVE_PROVIDER). Each row is claimed with a conditional UPDATE so two processes never send
    the same message twice. only_if_queued_here: skip the database unless this process queued something (web hot path)."""
    counts = {"sent": 0, "suppressed": 0, "failed": 0, "retry": 0}
    settings = platform.settings
    if settings.email_mode == "outbox" or (only_if_queued_here and not _dirty.is_set()):
        return counts
    _dirty.clear()
    provider = getattr(platform, "email_provider", None) or build_provider(settings)
    with platform.db.session() as s:
        ids = list(s.scalars(select(EmailOutbox.id).where(EmailOutbox.status == "pending").order_by(EmailOutbox.id).limit(limit)))
    for mid in ids:
        with platform.db.session() as s:
            claimed = s.execute(update(EmailOutbox).where(EmailOutbox.id == mid, EmailOutbox.status == "pending").values(status="sending"))
            if claimed.rowcount != 1:
                continue
        with platform.db.session() as s:
            row = s.get(EmailOutbox, mid)
            row.attempts += 1
            if settings.email_mode == "sandbox" and not sandbox_allows(settings, row.to_address):
                row.status, row.error = "suppressed", "recipient not in EMAIL_SANDBOX_ALLOWLIST"
                row.body = _scrub(row.body)
                counts["suppressed"] += 1
                continue
            try:
                row.message_id = (provider.send(sender=settings.email_from, to=row.to_address, subject=row.subject, body=row.body) or "")[:200]
                row.status, row.sent_at, row.error = "sent", platform.now(), None
                row.body = _scrub(row.body)
                counts["sent"] += 1
            except Exception as exc:  # noqa: BLE001 - provider failures are recorded (never the message body or credentials)
                row.error = str(exc)[:300]
                row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "pending"
                counts["failed" if row.status == "failed" else "retry"] += 1
                log.warning("email delivery failed (%s, attempt %d)", row.template, row.attempts)
    return counts


def _scrub(body: str) -> str:
    return LINK_RE.sub(r"\1[removed-after-delivery]", body)


# ---------------------------------------------------------------- the product's emails

def _owner(s: Session, workspace_id: str) -> User | None:
    from .models import WorkspaceMembership

    return s.scalar(select(User).join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
                    .where(WorkspaceMembership.workspace_id == workspace_id, WorkspaceMembership.role == "owner", User.status == "active"))


def send_verification(s: Session, platform: Any, user: User, link: str) -> EmailOutbox | None:
    return queue(s, platform, user.email, "verify_email", user=user, link=link)


def send_account_approved(s: Session, platform: Any, user: User, link: str) -> EmailOutbox | None:
    return queue(s, platform, user.email, "account_approved", user=user, link=link)


def send_password_reset(s: Session, platform: Any, user: User, link: str) -> EmailOutbox | None:
    return queue(s, platform, user.email, "reset_password", user=user, link=link)


def send_video_ready(s: Session, platform: Any, workspace_id: str, *, title: str, link: str) -> EmailOutbox | None:
    u = _owner(s, workspace_id)
    return queue(s, platform, u.email, "video_ready", user=u, title=title, link=link) if u else None


def send_needs_attention(s: Session, platform: Any, workspace_id: str, *, title: str, reason: str, link: str) -> EmailOutbox | None:
    u = _owner(s, workspace_id)
    return queue(s, platform, u.email, "needs_attention", user=u, title=title, reason=reason, link=link) if u else None


def send_automation_failure(s: Session, platform: Any, workspace_id: str, *, name: str, reason: str, link: str) -> EmailOutbox | None:
    u = _owner(s, workspace_id)
    return queue(s, platform, u.email, "automation_failed", user=u, name=name, reason=reason, link=link) if u else None


def send_youtube_disconnected(s: Session, platform: Any, workspace_id: str, *, channel: str, link: str) -> EmailOutbox | None:
    u = _owner(s, workspace_id)
    return queue(s, platform, u.email, "youtube_disconnected", user=u, channel=channel, link=link) if u else None


ALERT_QUIET_HOURS = 6


def operator_alert(s: Session, platform: Any, kind: str, detail: str, *, key: str | None = None) -> int:
    """Email every active platform admin about something only the operator can fix (a provider out of money, a spend cap, a stopped
    video). `key` dedupes: the same key sends again only after ALERT_QUIET_HOURS. Returns the number of emails queued."""
    import hashlib
    from datetime import datetime, timedelta

    dedupe = "alert:" + hashlib.sha256((key or kind).encode("utf-8")).hexdigest()[:40]   # platform_settings.key is 80 characters
    last = platform.setting(s, dedupe)
    now = platform.now()
    if last:
        try:
            if now - datetime.fromisoformat(last) < timedelta(hours=ALERT_QUIET_HOURS):
                return 0
        except (TypeError, ValueError):
            pass
    admins = list(s.scalars(select(User).where(User.is_platform_admin.is_(True), User.status == "active")))
    for u in admins:
        queue(s, platform, u.email, "operator_alert", user=u, kind=kind[:80], detail=_scrub(detail)[:1500],
              link=f"{platform.settings.public_base_url}/app/admin", hours=ALERT_QUIET_HOURS)
    platform.set_setting(s, dedupe, now.isoformat(), None)
    if admins:
        log.warning("operator alert: %s", kind)
    return len(admins)


def send_billing_problem(s: Session, platform: Any, workspace_id: str, *, link: str) -> EmailOutbox | None:
    u = _owner(s, workspace_id)
    return queue(s, platform, u.email, "billing_failed", user=u, link=link) if u else None
