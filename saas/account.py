"""Workspace deletion (staged) and rate limiting.

Deletion: request (recent password confirmation required) -> deletion_pending + grace period (DELETION_GRACE_DAYS; recoverable) ->
purge_due_workspaces() removes customer-owned data: topics, videos, jobs, assets + stored objects, channels + encrypted credentials,
analytics, automation, notifications, sessions, memberships. Kept (pending legal review of retention duties): the append-only usage
ledger and redacted audit events, both keyed only by ids. YouTube channels and videos on YouTube are NEVER deleted.
"""

from __future__ import annotations

from datetime import timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from typing import Any

from .models import (AnalyticsConnection, AnalyticsDaily, Asset, AuditEvent, AuthSession, AutomationProfile, AutomationSlot, Channel, EmailOutbox,
                     GenerationJob, JobEvent, Notification, PlatformSetting, PublishAttempt, RateLimitBucket, Subscription, SupportRequest, Topic,
                     UsageLedger, User, Video, Workspace, WorkspaceMembership, YouTubeCredential)
from .platform import Platform, audit
from .tenancy import TenantContext


def request_deletion(s: Session, platform: Platform, ctx: TenantContext) -> Workspace:
    ctx.require_role("owner")
    ws = s.get(Workspace, ctx.workspace_id)
    if ws.status != "active":
        raise HTTPException(status_code=409, detail="Deletion is already scheduled.")
    ws.status, ws.deletion_requested_at = "deletion_pending", platform.now()
    ws.deletion_scheduled_for = platform.now() + timedelta(days=platform.settings.deletion_grace_days)
    # stop new work immediately; queued jobs are canceled by the worker pre-check
    s.execute(update(AutomationProfile).where(AutomationProfile.workspace_id == ws.id).values(enabled=False, status_reason="Workspace deletion requested"))
    stopped = _stop_renewals(s, platform, ws.id)
    audit(s, "workspace.deletion_requested", actor=ctx.user_id, workspace_id=ws.id, details={"scheduled_for": ws.deletion_scheduled_for.isoformat(),
                                                                                             "renewals_stopped": stopped})
    return ws


def _renewals_key(workspace_id: str) -> str:
    return f"deletion_renewals:{workspace_id}"


def _stop_renewals(s: Session, platform: Platform, workspace_id: str) -> list[str]:
    """Deletion requested: the plan and add-on subscriptions stop renewing (nothing more is charged during the grace period). The ids
    this switched are remembered so canceling the deletion turns renewal back on for exactly those, never for one the customer stopped."""
    from . import billing as BL

    stopped = []
    sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id))
    if (sub is not None and sub.stripe_subscription_id and sub.status in BL.MANAGED_STATUSES and not sub.cancel_at_period_end
            and not BL.granted_plan(s, platform, workspace_id)):
        if BL.stripe_change(s, platform, workspace_id, f"stop renewal of plan subscription {sub.stripe_subscription_id}",
                            platform.stripe.set_cancel_at_period_end, sub.stripe_subscription_id, True):
            sub.cancel_at_period_end = True
            stopped.append(sub.stripe_subscription_id)
    stopped += [row.stripe_subscription_id for row in BL.end_addons_with_plan(s, platform, workspace_id, immediately=False)]
    platform.set_setting(s, _renewals_key(workspace_id), stopped, None)
    return stopped


def _end_subscriptions(s: Session, platform: Platform, workspace_id: str) -> list[str]:
    """Purge: every paid subscription of the workspace ends now, so a deleted workspace is never charged again."""
    from . import billing as BL

    ended = []
    sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id))
    if sub is not None and sub.stripe_subscription_id and sub.status in BL.MANAGED_STATUSES and not BL.granted_plan(s, platform, workspace_id):
        if BL.stripe_change(s, platform, workspace_id, f"cancel plan subscription {sub.stripe_subscription_id}",
                            platform.stripe.cancel_subscription_now, sub.stripe_subscription_id):
            ended.append(sub.stripe_subscription_id)
    ended += [row.stripe_subscription_id for row in BL.end_addons_with_plan(s, platform, workspace_id, immediately=True)]
    return ended


def cancel_deletion(s: Session, platform: Platform, ctx: TenantContext) -> Workspace:
    ctx.require_role("owner")
    ws = s.get(Workspace, ctx.workspace_id)
    if ws.status != "deletion_pending":
        raise HTTPException(status_code=409, detail="No deletion is pending.")
    ws.status, ws.deletion_requested_at, ws.deletion_scheduled_for = "active", None, None
    resumed = _resume_renewals(s, platform, ws.id)
    audit(s, "workspace.deletion_canceled", actor=ctx.user_id, workspace_id=ws.id, details={"renewals_resumed": resumed})
    return ws


def _resume_renewals(s: Session, platform: Platform, workspace_id: str) -> list[str]:
    from . import billing as BL
    from .models import WorkspaceAddon

    resumed = []
    for sid in platform.setting(s, _renewals_key(workspace_id)) or []:
        sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id, Subscription.stripe_subscription_id == sid))
        row = s.scalar(select(WorkspaceAddon).where(WorkspaceAddon.workspace_id == workspace_id, WorkspaceAddon.stripe_subscription_id == sid))
        target = sub or row
        if target is None or target.status not in BL.MANAGED_STATUSES:
            continue   # it ended meanwhile; nothing to resume
        if BL.stripe_change(s, platform, workspace_id, f"resume renewal of subscription {sid}", platform.stripe.set_cancel_at_period_end, sid, False):
            target.cancel_at_period_end = False
            resumed.append(sid)
    s.execute(delete(PlatformSetting).where(PlatformSetting.key == _renewals_key(workspace_id)))
    return resumed


def purge_workspace(s: Session, platform: Platform, workspace_id: str) -> dict[str, int]:
    ws = s.get(Workspace, workspace_id)
    if ws is None or ws.status != "deletion_pending":
        raise ValueError("only a deletion_pending workspace can be purged")
    counts: dict[str, int] = {}
    counts["stripe_subscriptions_ended"] = len(_end_subscriptions(s, platform, workspace_id))
    counts["objects"] = platform.storage.delete_prefix(workspace_id)
    member_ids = list(s.scalars(select(WorkspaceMembership.user_id).where(WorkspaceMembership.workspace_id == workspace_id)))
    job_ids = list(s.scalars(select(GenerationJob.id).where(GenerationJob.workspace_id == workspace_id)))
    if job_ids:
        s.execute(delete(JobEvent).where(JobEvent.job_id.in_(job_ids)))
    for model in (AnalyticsDaily, AnalyticsConnection, AutomationSlot, AutomationProfile, YouTubeCredential, PublishAttempt, Asset, GenerationJob,
                  Video, Topic, Channel, Notification, SupportRequest, AuthSession, WorkspaceMembership):
        res = s.execute(delete(model).where(model.workspace_id == workspace_id))
        counts[model.__tablename__] = int(res.rowcount or 0)
    s.execute(delete(PlatformSetting).where(PlatformSetting.key.in_((f"onboarded:{workspace_id}", _renewals_key(workspace_id)))))
    # accounts that belonged ONLY to this workspace are deleted too (with their tokens, sessions and stored emails)
    users_deleted = 0
    for uid in member_ids:
        if s.scalar(select(WorkspaceMembership.id).where(WorkspaceMembership.user_id == uid)) is None:
            u = s.get(User, uid)
            if u is not None:
                s.execute(delete(EmailOutbox).where(EmailOutbox.to_address == u.email))
                s.delete(u)
                users_deleted += 1
    counts["users"] = users_deleted
    sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id))
    if sub is not None:
        sub.status = "expired"
    ws.status, ws.name = "deleted", "Deleted workspace"
    audit(s, "workspace.purged", workspace_id=workspace_id, details=counts)
    return counts


def purge_due_workspaces(platform: Platform) -> list[str]:
    done = []
    with platform.db.session() as s:
        due = s.scalars(select(Workspace).where(Workspace.status == "deletion_pending")).all()
        for ws in due:
            when = ws.deletion_scheduled_for if ws.deletion_scheduled_for is None or ws.deletion_scheduled_for.tzinfo else ws.deletion_scheduled_for.replace(tzinfo=timezone.utc)
            if when and when <= platform.now():
                purge_workspace(s, platform, ws.id)
                done.append(ws.id)
    return done


# ---------------------------------------------------------------- rate limiting (fixed window, stored in the DB so it holds across processes)

LIMITS = {"login": (10, 60), "signup": (5, 3600), "password_reset": (5, 3600), "oauth_start": (10, 600), "generate": (30, 3600), "character": (10, 3600), "cartoon_show": (60, 3600),
          "upload": (30, 3600), "webhook": (600, 60), "analytics_sync": (10, 3600), "publish": (20, 3600), "support": (10, 3600),
          "export": (5, 3600), "reconcile": (30, 3600), "verify_resend": (5, 3600)}


def check_rate(s: Session, platform: Platform, bucket: str, subject: str) -> None:
    limit, window = LIMITS[bucket]
    now = int(platform.now().timestamp())
    start = now - now % window
    key = f"{bucket}:{subject}"[:200]
    row = s.get(RateLimitBucket, key)
    if row is None or row.window_start != start:
        if row is None:
            s.add(RateLimitBucket(key=key, window_start=start, count=1))
        else:
            row.window_start, row.count = start, 1
        s.flush()
        return
    if row.count >= limit:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a moment and try again.", headers={"Retry-After": str(start + window - now)})
    row.count += 1


# ---------------------------------------------------------------- data rights: export

EXPORT_FIELDS: dict[type, tuple[str, ...]] = {
    Topic: ("id", "title", "domain", "notes", "source", "status", "created_at"),
    Video: ("id", "topic_id", "channel_id", "title", "status", "duration_seconds", "accepted_at", "youtube_video_id", "published_at", "created_at"),
    GenerationJob: ("id", "kind", "topic_id", "channel_id", "video_id", "source", "state", "public_message", "queued_at", "started_at", "finished_at"),
    Channel: ("id", "youtube_channel_id", "title", "handle", "domain_profile", "status", "default_visibility", "category_id", "made_for_kids",
              "created_at", "disconnected_at"),
    AutomationProfile: ("id", "channel_id", "name", "enabled", "schedule", "topic_strategy", "ready_buffer", "publishing", "status_reason", "created_at"),
    AutomationSlot: ("id", "profile_id", "publish_at", "production_at", "status", "job_id", "reason", "created_at"),
    PublishAttempt: ("id", "channel_id", "video_id", "state", "youtube_video_id", "visibility", "publish_at", "request", "diagnostic",
                     "reconciliation", "created_at", "started_at", "finished_at"),
    AnalyticsDaily: ("channel_id", "video_key", "day", "metrics", "provisional", "fetched_at"),
    Notification: ("kind", "title", "body", "link", "created_at", "read_at"),
    UsageLedger: ("job_id", "event_type", "quantity", "unit", "period_key", "reason", "created_at"),
    SupportRequest: ("id", "subject", "message", "request_id", "status", "created_at"),
    Asset: ("id", "video_id", "kind", "content_type", "size_bytes", "sha256", "original_name", "created_at", "deleted_at"),
}
NEVER_EXPORTED = ("password_hash", "token_hash", "csrf_hash", "encrypted_refresh_token", "encrypted_code_verifier", "state_hash", "code_hash",
                  "storage_key", "internal_error", "cost_usd", "cost_breakdown", "idempotency_key", "lease_owner", "attempt_id")


def _plain(v: Any) -> Any:
    from datetime import datetime

    return v.isoformat() if isinstance(v, datetime) else v


def export_workspace(s: Session, platform: Platform, ctx: TenantContext) -> dict[str, Any]:
    """'Export my data': everything the customer created or that we derived for them, as JSON. Never includes credentials, password or
    token hashes, storage keys, internal errors or internal cost data. Media files are listed (not embedded); they are downloadable
    from the app with short-lived signed links."""
    ctx.require_role("owner")
    user, ws = s.get(User, ctx.user_id), s.get(Workspace, ctx.workspace_id)
    sub = s.scalar(select(Subscription).where(Subscription.workspace_id == ws.id))
    out: dict[str, Any] = {
        "format": "youtubefactory-export-v1", "exportedAt": platform.now().isoformat(),
        "account": {"email": user.email, "displayName": user.display_name, "createdAt": _plain(user.created_at), "emailVerifiedAt": _plain(user.email_verified_at),
                    "notificationPreferences": user.notification_prefs or {}},
        "workspace": {"id": ws.id, "name": ws.name, "status": ws.status, "createdAt": _plain(ws.created_at)},
        "subscription": {"plan": sub.plan_key, "status": sub.status, "currentPeriodEnd": _plain(sub.current_period_end)} if sub else None,
        "members": [{"email": e, "role": r} for e, r in s.execute(select(User.email, WorkspaceMembership.role).join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
                                                                  .where(WorkspaceMembership.workspace_id == ws.id))],
    }
    for model, fields in EXPORT_FIELDS.items():
        rows = s.scalars(select(model).where(model.workspace_id == ws.id)).all()
        out[model.__tablename__] = [{f: _plain(getattr(r, f)) for f in fields} for r in rows]
    out["auditTrail"] = [{"at": _plain(a.at), "action": a.action, "targetType": a.target_type, "targetId": a.target_id}
                         for a in s.scalars(select(AuditEvent).where(AuditEvent.workspace_id == ws.id).order_by(AuditEvent.id).limit(5000))]
    audit(s, "account.exported", actor=ctx.user_id, workspace_id=ws.id)
    return out


# ---------------------------------------------------------------- enforcement (no data is deleted)

def set_enforcement(s: Session, platform: Platform, *, actor: str, workspace_id: str, suspend: bool | None = None, generation_disabled: bool | None = None,
                    publishing_disabled: bool | None = None, reason: str = "") -> Workspace:
    from .jobs import _finish
    from . import billing as BL

    ws = s.get(Workspace, workspace_id)
    if ws is None or ws.status in ("deleted",):
        raise HTTPException(status_code=404, detail="Not found.")
    if suspend is not None:
        if suspend and ws.status == "active":
            ws.status = "suspended"
        elif not suspend and ws.status == "suspended":
            ws.status = "active"
    if generation_disabled is not None:
        ws.generation_disabled = bool(generation_disabled)
    if publishing_disabled is not None:
        ws.publishing_disabled = bool(publishing_disabled)
    ws.enforcement_reason = (reason or "").strip()[:300] or None
    stop_generation = ws.status == "suspended" or ws.generation_disabled
    stop_publishing = ws.status == "suspended" or ws.publishing_disabled
    if stop_generation:
        s.execute(update(AutomationProfile).where(AutomationProfile.workspace_id == ws.id, AutomationProfile.enabled.is_(True))
                  .values(enabled=False, status_reason="Stopped by the platform: " + (ws.enforcement_reason or "account review")))
    for job in s.scalars(select(GenerationJob).where(GenerationJob.workspace_id == ws.id, GenerationJob.state == "QUEUED")):
        if (job.kind == "generate" and stop_generation) or (job.kind == "publish" and stop_publishing):
            _finish(s, platform, job, "CANCELED", "Stopped by the platform. Contact support.")
            BL.release_credit(s, platform, job, "enforcement")
            if job.kind == "publish":
                for att in s.scalars(select(PublishAttempt).where(PublishAttempt.job_id == job.id, PublishAttempt.state == "QUEUED")):
                    att.state, att.finished_at, att.diagnostic = "CANCELED", platform.now(), "Stopped by the platform."
                v = s.get(Video, job.video_id) if job.video_id else None
                if v is not None and v.status == "publishing":
                    v.status = "ready"
    audit(s, "admin.enforcement", actor=actor, workspace_id=ws.id, details={"status": ws.status, "generation_disabled": ws.generation_disabled,
                                                                            "publishing_disabled": ws.publishing_disabled, "reason": ws.enforcement_reason})
    return ws


# ---------------------------------------------------------------- support

def create_support_request(s: Session, platform: Platform, ctx: TenantContext, *, subject: str, message: str, request_id: str | None) -> SupportRequest:
    """A ticket carries only safe identifiers (workspace id, request id, plan, environment): never tokens, cookies or credentials."""
    from . import billing as BL
    from .security import redact

    sub = BL.subscription_for(s, ctx.workspace_id)
    r = SupportRequest(workspace_id=ctx.workspace_id, user_id=ctx.user_id, subject=" ".join(subject.split())[:200], message=str(redact(message))[:5000],
                       request_id=(request_id or "")[:40] or None, created_at=platform.now(),
                       context={"workspaceId": ctx.workspace_id, "requestId": request_id, "plan": sub.plan_key, "environment": platform.settings.environment})
    s.add(r)
    s.flush()
    audit(s, "support.request_created", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="support_request", target_id=r.id)
    return r


def operator_delete_account(s: Session, platform: Platform, email: str, *, confirm: bool) -> dict[str, Any]:
    """Operator removal of a beta/test account (e.g. drill leftovers, a tester leaving the private beta). Uses the same purge as a
    customer-requested deletion: DB rows, stored objects, encrypted tokens and the account itself. Refused in production, where
    customers delete their own workspace (with the grace period). Without confirm it only reports what would be removed."""
    if platform.settings.is_production:
        raise PermissionError("delete-account is not available in production")
    user = s.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        return {"deleted": False, "reason": "no such account"}
    owned = list(s.scalars(select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == user.id, WorkspaceMembership.role == "owner")))
    if not confirm:
        return {"dryRun": True, "ownedWorkspaces": owned}
    purged = []
    for wid in owned:
        ws = s.get(Workspace, wid)
        if ws is not None and ws.status != "deleted":
            ws.status = "deletion_pending"
            purge_workspace(s, platform, wid)
            purged.append(wid)
    gone = s.get(User, user.id) is None
    audit(s, "admin.account_deleted", details={"via": "operator", "workspaces": purged, "account_removed": gone})
    return {"deleted": gone, "purgedWorkspaces": purged}
