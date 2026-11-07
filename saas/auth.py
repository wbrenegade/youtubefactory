"""Accounts and sessions.

* Passwords: scrypt (saas/security.py). Lockout after repeated failures. Timing equalized for unknown emails.
* Sessions: random 256-bit token in an HttpOnly, Secure, SameSite=Lax cookie; only its SHA-256 is stored server-side. Absolute and
  idle expiry. Logout revokes server-side. Nothing sensitive in browser localStorage.
* CSRF: per-session random token (readable cookie + X-CSRF-Token header, compared to the server-side hash) on every mutation.
* Email verification and password reset: single-use, expiring tokens (hash only). Reset revokes every session.
* Signup policy: invite_only (default) | approval | open.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .models import AuthSession, AuthToken, Invite, Subscription, User, Workspace, WorkspaceMembership
from . import email as EM
from .platform import Platform, audit
from .security import dummy_verify, hash_password, new_token, password_problems, token_hash, verify_password
from .tenancy import TenantContext

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
LOCK_AFTER = 5
LOCK_MINUTES = 15
VERIFY_HOURS = 24
RESET_MINUTES = 30
REAUTH_MINUTES = 10


def normalize_email(email: str) -> str:
    e = (email or "").strip().lower()
    if not EMAIL_RE.match(e) or len(e) > 320:
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    return e


def create_invite(s: Session, platform: Platform, *, created_by: str | None, note: str = "", max_uses: int = 1, days: int = 14) -> str:
    code = new_token(12)
    s.add(Invite(code_hash=token_hash(code), note=note[:200], max_uses=max_uses, created_by=created_by,
                 expires_at=platform.now() + timedelta(days=days)))
    return code


@dataclass
class SignupResult:
    user: User
    workspace: Workspace
    status: str
    verify_token: str


def signup(s: Session, platform: Platform, *, email: str, password: str, workspace_name: str, invite_code: str = "", referral_code: str = "") -> SignupResult:
    mode = platform.signup_mode(s)
    email = normalize_email(email)
    problems = password_problems(password, email)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    invite = None
    if mode == "invite_only":
        invite = s.scalar(select(Invite).where(Invite.code_hash == token_hash(invite_code or "")))
        if not invite or invite.revoked_at is not None or invite.uses >= invite.max_uses or (invite.expires_at and _aware(invite.expires_at) < platform.now()):
            raise HTTPException(status_code=403, detail="Sign-up is invite-only right now. Check your invite code.")
    cap = platform.settings.beta_max_users
    if cap and (s.scalar(select(func.count()).select_from(User).where(User.status != "deleted")) or 0) >= cap:
        raise HTTPException(status_code=403, detail="New sign-ups are full right now. Please try again soon.")
    if s.scalar(select(User.id).where(User.email == email)):
        # same message as success path would leak existence; respond generically
        raise HTTPException(status_code=409, detail="An account with this email may already exist. Try logging in or resetting your password.")
    status = "pending_approval" if mode == "approval" else "active"
    # platform admin is granted only AFTER the email address is verified (verify_email), never at signup
    user = User(email=email, password_hash=hash_password(password), status=status, is_platform_admin=False)
    from . import billing as BL

    referrer = BL.referrer_for_code(s, referral_code) if referral_code else None
    ws = Workspace(name=(workspace_name or "My workspace").strip()[:120] or "My workspace", referred_by=referrer.id if referrer else None)
    s.add_all([user, ws])
    s.flush()
    s.add(WorkspaceMembership(workspace_id=ws.id, user_id=user.id, role="owner"))
    s.add(Subscription(workspace_id=ws.id, plan_key="free_trial", status="trialing", status_changed_at=platform.now()))
    if invite:
        invite.uses += 1
    verify = new_token()
    s.add(AuthToken(user_id=user.id, purpose="verify_email", token_hash=token_hash(verify), expires_at=platform.now() + timedelta(hours=VERIFY_HOURS)))
    EM.send_verification(s, platform, user, f"{platform.settings.public_base_url}/verify-email?token={verify}")
    audit(s, "user.signup", actor=user.id, workspace_id=ws.id, target_type="user", target_id=user.id, details={"mode": mode, "status": status, "referred": bool(referrer)})
    return SignupResult(user, ws, status, verify)


@dataclass
class NewSession:
    token: str
    csrf: str
    session: AuthSession


def _aware(dt):
    from datetime import timezone

    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def login(s: Session, platform: Platform, *, email: str, password: str, ip: str = "", user_agent: str = "") -> NewSession:
    generic = HTTPException(status_code=401, detail="Email or password is incorrect.")
    try:
        email = normalize_email(email)
    except HTTPException:
        dummy_verify()
        raise generic
    user = s.scalar(select(User).where(User.email == email))
    if user is None:
        dummy_verify()
        raise generic
    now = platform.now()
    if user.locked_until and _aware(user.locked_until) > now:
        raise HTTPException(status_code=429, detail="Too many attempts. Try again in a few minutes or reset your password.")
    if not verify_password(password, user.password_hash):
        # committed in its OWN transaction: the request fails (401) and its session rolls back, but the failure must count
        with platform.db.session() as s2:
            u2 = s2.get(User, user.id)
            u2.failed_logins += 1
            if u2.failed_logins >= LOCK_AFTER:
                u2.locked_until, u2.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
            audit(s2, "user.login_failed", actor=user.id, target_type="user", target_id=user.id)
        raise generic
    if user.status == "pending_approval":
        raise HTTPException(status_code=403, detail="Your account is waiting for approval.")
    if user.status != "active":
        raise generic
    membership = s.scalar(select(WorkspaceMembership).join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
                          .where(WorkspaceMembership.user_id == user.id, Workspace.status != "deleted").order_by(WorkspaceMembership.created_at))
    if membership is None:
        raise HTTPException(status_code=403, detail="This account has no active workspace.")
    user.failed_logins, user.locked_until, user.last_login_at = 0, None, now
    return create_session(s, platform, user, membership.workspace_id, ip=ip, user_agent=user_agent)


def create_session(s: Session, platform: Platform, user: User, workspace_id: str, *, ip: str = "", user_agent: str = "") -> NewSession:
    token, csrf = new_token(), new_token()
    sess = AuthSession(user_id=user.id, workspace_id=workspace_id, token_hash=token_hash(token), csrf_hash=token_hash(csrf),
                       expires_at=platform.now() + timedelta(hours=platform.settings.session_ttl_hours), last_seen_at=platform.now(),
                       reauthenticated_at=platform.now(), ip=(ip or "")[:64], user_agent=(user_agent or "")[:200])
    s.add(sess)
    s.flush()
    audit(s, "session.created", actor=user.id, workspace_id=workspace_id, target_type="session", target_id=sess.id)
    return NewSession(token, csrf, sess)


def resolve_session(s: Session, platform: Platform, token: str | None) -> tuple[AuthSession, User, WorkspaceMembership] | None:
    if not token or len(token) > 200:
        return None
    sess = s.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(token)))
    now = platform.now()
    if sess is None or sess.revoked_at is not None or _aware(sess.expires_at) <= now:
        return None
    if _aware(sess.last_seen_at) + timedelta(hours=platform.settings.session_idle_hours) <= now:
        sess.revoked_at = now
        return None
    user = s.get(User, sess.user_id)
    if user is None or user.status != "active":
        return None
    member = s.scalar(select(WorkspaceMembership).where(WorkspaceMembership.user_id == user.id, WorkspaceMembership.workspace_id == sess.workspace_id))
    ws = s.get(Workspace, sess.workspace_id)
    if member is None or ws is None or ws.status == "deleted":
        return None
    if (now - _aware(sess.last_seen_at)).total_seconds() > 60:
        sess.last_seen_at = now
    return sess, user, member


def context_for(sess: AuthSession, user: User, member: WorkspaceMembership) -> TenantContext:
    return TenantContext(user_id=user.id, workspace_id=member.workspace_id, role=member.role, session_id=sess.id, email=user.email,
                         is_platform_admin=bool(user.is_platform_admin and user.email_verified_at is not None))


def check_csrf(sess: AuthSession, header_value: str | None) -> None:
    from .security import constant_eq

    if not header_value or not constant_eq(token_hash(header_value), sess.csrf_hash):
        raise HTTPException(status_code=403, detail="Security check failed. Reload the page and try again.")


def logout(s: Session, platform: Platform, sess: AuthSession) -> None:
    sess.revoked_at = platform.now()
    audit(s, "session.logout", actor=sess.user_id, workspace_id=sess.workspace_id, target_type="session", target_id=sess.id)


def reauthenticate(s: Session, platform: Platform, sess: AuthSession, user: User, password: str) -> None:
    if not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="Password is incorrect.")
    sess.reauthenticated_at = platform.now()


def require_recent_auth(platform: Platform, sess: AuthSession) -> None:
    if _aware(sess.reauthenticated_at) + timedelta(minutes=REAUTH_MINUTES) < platform.now():
        raise HTTPException(status_code=401, detail="Confirm your password to continue.")


def resend_verification(s: Session, platform: Platform, user: User) -> None:
    """Invalidates earlier unused verification links, then sends a new single-use one."""
    if user.email_verified_at is not None:
        return
    s.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == "verify_email", AuthToken.used_at.is_(None))
              .values(used_at=platform.now()))
    tok = new_token()
    s.add(AuthToken(user_id=user.id, purpose="verify_email", token_hash=token_hash(tok), expires_at=platform.now() + timedelta(hours=VERIFY_HOURS)))
    EM.send_verification(s, platform, user, f"{platform.settings.public_base_url}/verify-email?token={tok}")
    audit(s, "user.verification_resent", actor=user.id, target_type="user", target_id=user.id)


def revoke_invite(s: Session, platform: Platform, invite_id: str, actor: str | None) -> Invite:
    inv = s.get(Invite, invite_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Not found.")
    if inv.revoked_at is None:
        inv.revoked_at = platform.now()
        audit(s, "admin.invite_revoked", actor=actor, target_type="invite", target_id=inv.id)
    return inv


def verify_email(s: Session, platform: Platform, token: str) -> User:
    row = s.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash(token or ""), AuthToken.purpose == "verify_email"))
    if row is None or row.used_at or _aware(row.expires_at) < platform.now():
        raise HTTPException(status_code=400, detail="This verification link is invalid or has expired.")
    row.used_at = platform.now()
    user = s.get(User, row.user_id)
    user.email_verified_at = platform.now()
    if user.email in platform.settings.admin_emails and not user.is_platform_admin:
        user.is_platform_admin = True
        audit(s, "user.platform_admin_granted", actor=user.id, target_type="user", target_id=user.id, details={"via": "ADMIN_EMAILS + verified email"})
    audit(s, "user.email_verified", actor=user.id, target_type="user", target_id=user.id)
    return user


def request_password_reset(s: Session, platform: Platform, email: str) -> dict[str, Any]:
    """Always returns the same response (no account enumeration)."""
    try:
        e = normalize_email(email)
    except HTTPException:
        return {"ok": True}
    user = s.scalar(select(User).where(User.email == e))
    if user and user.status in ("active", "pending_approval"):
        tok = new_token()
        s.add(AuthToken(user_id=user.id, purpose="reset_password", token_hash=token_hash(tok), expires_at=platform.now() + timedelta(minutes=RESET_MINUTES)))
        EM.send_password_reset(s, platform, user, f"{platform.settings.public_base_url}/reset-password?token={tok}")
        audit(s, "user.password_reset_requested", actor=user.id, target_type="user", target_id=user.id)
    return {"ok": True}


def reset_password(s: Session, platform: Platform, token: str, new_password: str) -> None:
    row = s.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash(token or ""), AuthToken.purpose == "reset_password"))
    if row is None or row.used_at or _aware(row.expires_at) < platform.now():
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired.")
    user = s.get(User, row.user_id)
    problems = password_problems(new_password, user.email)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    row.used_at = platform.now()
    user.password_hash = hash_password(new_password)
    user.failed_logins, user.locked_until = 0, None
    s.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)).values(revoked_at=platform.now()))
    audit(s, "user.password_reset", actor=user.id, target_type="user", target_id=user.id)
