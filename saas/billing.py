"""Subscriptions, entitlements, usage credits and Stripe (TEST MODE in development).

Centralized decisions: can_generate_video / can_connect_channel / can_create_automation / can_use_ai_visuals / can_start_job.
Nothing else in the codebase checks plan conditions directly.

Subscription access policy (safe behavior; data is never deleted because billing stopped):
  trialing, active            -> full use
  past_due                    -> full use for PAST_DUE_GRACE_DAYS after the status change, then read-only
  canceled                    -> full use until current_period_end (Stripe says it stays valid), then expired
  unpaid, incomplete, expired -> no new generation/automation; existing videos stay viewable/exportable

Credits (video allowance per billing period), derived ONLY from the append-only usage_ledger:
  VIDEO_GENERATION_RESERVED  when meaningful paid production is about to start (never for saving a topic, opening the UI, or a
                             failed validation)
  VIDEO_GENERATION_COMMITTED when the video is READY, or the job ends after paid production ran (needs attention / canceled mid-way)
  VIDEO_GENERATION_RELEASED  infrastructure failure, cancellation before any paid stage completed, or platform-side refusal
A job's credit counts if its latest event is RESERVED or COMMITTED.

Bonus videos (extra-video packs and referral rewards) never expire: VIDEO_BONUS_GRANTED rows (period_key "bonus") add to the
balance, and a job that starts after the monthly allowance is used up reserves its credit in period "bonus" instead.
Annual plans keep MONTHLY allowances: the period key is the start of the current month inside the yearly Stripe period.
"""

from __future__ import annotations

import calendar
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AutomationProfile, Channel, GenerationJob, Subscription, UsageLedger, WebhookEvent, Workspace, WorkspaceAddon
from .platform import Platform, audit, notify

ACTIVE_JOB_STATES = ("STARTING", "RESEARCHING", "SCRIPTING", "NARRATION", "VISUALS", "RENDERING", "QC", "PUBLISHING")
OPEN_JOB_STATES = ("QUEUED",) + ACTIVE_JOB_STATES
FULL_STATES = ("trialing", "active")


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- plans / entitlements

@dataclass
class Entitlements:
    plan_key: str
    plan_name: str
    limits: dict[str, Any]
    features: dict[str, Any]


def subscription_for(s: Session, workspace_id: str) -> Subscription:
    sub = s.scalar(select(Subscription).where(Subscription.workspace_id == workspace_id))
    if sub is None:  # every workspace has one (created at signup); recreate defensively as a trial
        sub = Subscription(workspace_id=workspace_id, plan_key="free_trial", status="trialing")
        s.add(sub)
        s.flush()
    return sub


def entitlements(platform: Platform, sub: Subscription) -> Entitlements:
    plan = platform.plans.get(sub.plan_key) or platform.plans["free_trial"]
    return Entitlements(plan["key"], plan["name"], dict(plan["limits"]), dict(plan["features"]))


def access_state(platform: Platform, sub: Subscription) -> dict[str, Any]:
    now = platform.now()
    st = sub.status
    if st in FULL_STATES:
        return {"level": "full", "canGenerate": True, "reason": ""}
    if st == "past_due":
        grace_end = _aware(sub.status_changed_at) + timedelta(days=platform.settings.past_due_grace_days)
        if now < grace_end:
            return {"level": "grace", "canGenerate": True, "reason": f"Payment problem: limited grace until {grace_end.date().isoformat()}."}
        return {"level": "read_only", "canGenerate": False, "reason": "Payment is past due. Update billing to keep generating videos."}
    if st == "canceled":
        end = _aware(sub.current_period_end)
        if end and now < end:
            return {"level": "full", "canGenerate": True, "reason": f"Canceled: access continues until {end.date().isoformat()}."}
        return {"level": "read_only", "canGenerate": False, "reason": "Your subscription has ended. Your videos stay available to view and export."}
    return {"level": "read_only", "canGenerate": False, "reason": "No active subscription. Your videos stay available to view and export."}


def _add_months(dt: datetime, n: int) -> datetime:
    y, m = divmod(dt.month - 1 + n, 12)
    y, m = dt.year + y, m + 1
    return dt.replace(year=y, month=m, day=min(dt.day, calendar.monthrange(y, m)[1]))


def _allowance_start(sub: Subscription, now: datetime) -> datetime | None:
    """Start of the current allowance month, or None for a trial / unknown period (calendar month).
    A yearly subscription is split into months counted from its period start (Jan 31 -> Feb 28/29 -> Mar 31 ...)."""
    start = _aware(sub.current_period_start)
    if not start or sub.status in ("trialing",):
        return None
    if (sub.billing_interval or "month") != "year":
        return start
    k = max(0, (now.year - start.year) * 12 + now.month - start.month)
    while k > 0 and _add_months(start, k) > now:
        k -= 1
    return _add_months(start, k)


def period_key(sub: Subscription, now: datetime) -> str:
    start = _allowance_start(sub, now)
    if start is not None:
        return start.strftime("%Y-%m-%dT%H:%M")
    return now.strftime("%Y-%m")   # trial / unknown period: calendar month


def credits_used(s: Session, workspace_id: str, pkey: str) -> int:
    rows = s.execute(select(UsageLedger.job_id, UsageLedger.event_type, UsageLedger.id)
                     .where(UsageLedger.workspace_id == workspace_id, UsageLedger.period_key == pkey,
                            UsageLedger.event_type.in_(("VIDEO_GENERATION_RESERVED", "VIDEO_GENERATION_COMMITTED", "VIDEO_GENERATION_RELEASED")))
                     .order_by(UsageLedger.id)).all()
    latest: dict[str, str] = {}
    for job_id, etype, _ in rows:
        latest[job_id] = etype
    return sum(1 for e in latest.values() if e in ("VIDEO_GENERATION_RESERVED", "VIDEO_GENERATION_COMMITTED"))


BONUS = "bonus"   # period key of bonus-video credits (packs, referrals): they never expire


def bonus_granted(s: Session, workspace_id: str) -> int:
    return int(s.scalar(select(func.coalesce(func.sum(UsageLedger.quantity), 0)).where(UsageLedger.workspace_id == workspace_id,
                                                                                       UsageLedger.event_type == "VIDEO_BONUS_GRANTED")) or 0)


def bonus_balance(s: Session, workspace_id: str) -> int:
    return max(0, bonus_granted(s, workspace_id) - credits_used(s, workspace_id, BONUS))


def grant_bonus(s: Session, platform: Platform, workspace_id: str, videos: int, *, idempotency_key: str, reason: str) -> bool:
    """Adds bonus videos once per idempotency key (a Stripe checkout session, a referral). False = already granted."""
    if videos <= 0:
        return False
    return ledger(s, platform, workspace_id=workspace_id, event_type="VIDEO_BONUS_GRANTED", quantity=videos, unit="video",
                  idempotency_key=idempotency_key, reason=reason, pkey=BONUS)


def _bonus_jobs_since(s: Session, workspace_id: str, since: datetime) -> int:
    return int(s.scalar(select(func.count(func.distinct(UsageLedger.job_id))).where(
        UsageLedger.workspace_id == workspace_id, UsageLedger.event_type == "VIDEO_GENERATION_RESERVED", UsageLedger.period_key == BONUS,
        UsageLedger.created_at >= since)) or 0)


def usage_summary(s: Session, platform: Platform, workspace_id: str) -> dict[str, Any]:
    sub = subscription_for(s, workspace_id)
    ent = entitlements(platform, sub)
    pkey = period_key(sub, platform.now())
    used = credits_used(s, workspace_id, pkey)
    allowed = int(ent.limits["videos_per_month"])
    channels = s.scalar(select(func.count()).select_from(Channel).where(Channel.workspace_id == workspace_id, Channel.status == "connected")) or 0
    return {"plan": ent.plan_key, "planName": ent.plan_name, "status": sub.status, "access": access_state(platform, sub),
            "periodStart": sub.current_period_start, "periodEnd": sub.current_period_end, "cancelAtPeriodEnd": sub.cancel_at_period_end,
            "videoCreditsUsed": used, "videoCreditsTotal": allowed, "videoCreditsRemaining": max(0, allowed - used),
            "bonusVideos": bonus_balance(s, workspace_id), "billingInterval": sub.billing_interval or "month",
            "packs": [{"key": k, "name": p["name"], "videos": int(p["videos"]), "displayPrice": p.get("display_price"),
                       "purchasable": bool(platform.settings.stripe_pack_prices.get(k)) and _can_buy_pack(platform, sub)}
                      for k, p in platform.packs.items()],
            "channelLimit": ent.limits["connected_channels"], "channelsConnected": channels,
            "automationAvailable": bool(ent.features.get("automation_enabled")) and platform.flag(s, "automation"),
            "limits": ent.limits, "features": ent.features, "stripeMode": platform.settings.stripe_mode,
            "addons": [addon_state(s, platform, workspace_id, k) for k in platform.addons],
            "cartoonEpisodes": cartoon_allowance(s, platform, workspace_id)}


@dataclass
class Decision:
    ok: bool
    reason: str = ""
    code: str = ""

    def raise_if_denied(self, status: int = 403) -> None:
        if not self.ok:
            raise HTTPException(status_code=status, detail={"code": self.code, "message": self.reason})


def can_generate_video(s: Session, platform: Platform, workspace_id: str) -> Decision:
    m = platform.maintenance(s)
    if m.get("enabled"):
        return Decision(False, m.get("message") or "FaceFree is under maintenance. New videos can be started again shortly.", "MAINTENANCE")
    if not platform.flag(s, "manual_generation"):
        return Decision(False, "Video generation is temporarily unavailable.", "FEATURE_OFF")
    ws = s.get(Workspace, workspace_id)
    if ws is None or ws.status != "active":
        return Decision(False, "This workspace is suspended. Contact support." if ws is not None and ws.status == "suspended" else
                        "This workspace is not active.", "WORKSPACE_INACTIVE")
    if ws.generation_disabled:
        return Decision(False, "Video generation is disabled for this workspace. Contact support.", "ENFORCEMENT")
    sub = subscription_for(s, workspace_id)
    acc = access_state(platform, sub)
    if not acc["canGenerate"]:
        return Decision(False, acc["reason"], "SUBSCRIPTION")
    ent = entitlements(platform, sub)
    if credits_used(s, workspace_id, period_key(sub, platform.now())) >= int(ent.limits["videos_per_month"]) and bonus_balance(s, workspace_id) <= 0:
        return Decision(False, "You have used all video credits for this billing period.", "CREDITS")
    if workspace_spend_capped(s, platform, workspace_id):
        return Decision(False, "This workspace has reached its spending limit for this billing period. Contact support if you need more.", "SPEND_CAP")
    cap = platform.settings.beta_max_daily_generations
    if cap and generations_started_today(s, platform) >= cap:
        return Decision(False, "FaceFree has reached today's video limit. Please try again tomorrow.", "BETA_DAILY_CAP")
    return Decision(True)


def _day_start(platform: Platform) -> datetime:
    return platform.now().replace(hour=0, minute=0, second=0, microsecond=0)


def generations_started_today(s: Session, platform: Platform) -> int:
    return int(s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.kind == "generate",
                                                                             GenerationJob.queued_at >= _day_start(platform))) or 0)


def paid_generations_today(s: Session, platform: Platform) -> int:
    return int(s.scalar(select(func.count(func.distinct(UsageLedger.job_id))).where(UsageLedger.event_type == "VIDEO_GENERATION_RESERVED",
                                                                                   UsageLedger.created_at >= _day_start(platform))) or 0)


def _cost_rows(s: Session, since: datetime | None, workspace_id: str | None = None) -> list[UsageLedger]:
    q = select(UsageLedger).where(UsageLedger.event_type == "PLATFORM_COST")
    if since is not None:
        q = q.where(UsageLedger.created_at >= since)
    if workspace_id is not None:
        q = q.where(UsageLedger.workspace_id == workspace_id)
    return list(s.scalars(q))


def conservative_spend(s: Session, platform: Platform, since: datetime | None, workspace_id: str | None = None, *, plan_only: bool = False) -> float:
    """For GUARDS only: an unknown cost counts as the per-video maximum (fail closed). Reports never use this number.
    plan_only leaves out Cartoon Studio add-on costs (the add-on has its own monthly cap, cartoon_spend)."""
    cap = float(platform.settings.platform_max_cost_per_video_usd)
    return round(sum((r.cost_usd if r.cost_usd is not None else cap) for r in _cost_rows(s, since, workspace_id)
                     if not (plan_only and _is_cartoon_cost(r))), 6)


def _period_start(sub: Subscription, now: datetime) -> datetime:
    start = _allowance_start(sub, now)
    if start is not None:
        return start
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)   # same calendar month as period_key()


def workspace_spend_capped(s: Session, platform: Platform, workspace_id: str) -> bool:
    """Per-customer provider-cost cap for the billing period (plan limit max_spend_usd_per_month; absent or 0 = no extra cap).
    Fail closed like the platform guards: an unknown cost counts as the per-video maximum."""
    sub = subscription_for(s, workspace_id)
    limit = float(entitlements(platform, sub).limits.get("max_spend_usd_per_month") or 0)
    if not limit:
        return False
    start = _period_start(sub, platform.now())
    limit += _bonus_jobs_since(s, workspace_id, start) * float(platform.settings.platform_max_cost_per_video_usd)   # bonus videos are paid for
    return conservative_spend(s, platform, start, workspace_id, plan_only=True) >= limit


def ai_image_spend(s: Session, platform: Platform, since: datetime | None) -> float:
    """For GUARDS only: a job whose cost is unknown counts as a full day's AI-image allowance (fail closed)."""
    total = 0.0
    for r in _cost_rows(s, since):
        part = (r.cost_breakdown or {}).get("ai_image")
        if part is None and r.cost_usd is None:
            total += float(platform.settings.platform_max_ai_image_spend_per_day_usd)
        else:
            total += float(part or 0.0)
    return round(total, 6)


def paid_work_blocked(s: Session, platform: Platform, job: GenerationJob | None = None) -> str | None:
    """Platform cost guards, checked before EVERY paid stage. Fail closed: any guard reached -> no new paid work starts.
    The paid-generation COUNT only limits starting new videos (a job that already reserved its credit was counted)."""
    st = platform.settings
    today = _day_start(platform)
    if conservative_spend(s, platform, today) >= st.platform_max_daily_spend_usd:
        return "daily platform spend cap reached"
    if st.platform_max_total_spend_usd and conservative_spend(s, platform, None) >= st.platform_max_total_spend_usd:
        return "total platform spend cap reached"
    already_counted = job is not None and job.credit_state in ("reserved", "committed")
    if st.platform_max_paid_generations_per_day and not already_counted and paid_generations_today(s, platform) >= st.platform_max_paid_generations_per_day:
        return "daily paid generation cap reached"
    if ai_image_spend(s, platform, today) >= st.platform_max_ai_image_spend_per_day_usd:
        return "daily AI image spend cap reached"
    if job is not None and job.kind == "cartoon":
        if not already_counted and cartoon_episodes_today(s, platform) >= st.platform_max_cartoon_episodes_per_day:
            return "daily cartoon episode cap reached"
        if cartoon_spend_capped(s, platform, job.workspace_id):
            return "Cartoon Studio spend cap for this billing period reached"
    elif job is not None and workspace_spend_capped(s, platform, job.workspace_id):
        return "workspace spend cap for this billing period reached"
    return None


def can_start_job(s: Session, platform: Platform, workspace_id: str) -> Decision:
    sub = subscription_for(s, workspace_id)
    limit = int(entitlements(platform, sub).limits["concurrent_jobs"])
    active = s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.workspace_id == workspace_id,
                                                                            GenerationJob.state.in_(ACTIVE_JOB_STATES))) or 0
    return Decision(active < limit, f"Your plan runs {limit} video job(s) at a time; this one will start when one finishes.", "CONCURRENCY")


def queued_limit(platform: Platform, sub: Subscription) -> int:
    return int(entitlements(platform, sub).limits["concurrent_jobs"]) + 2


def can_connect_channel(s: Session, platform: Platform, workspace_id: str) -> Decision:
    sub = subscription_for(s, workspace_id)
    limit = int(entitlements(platform, sub).limits["connected_channels"])
    n = s.scalar(select(func.count()).select_from(Channel).where(Channel.workspace_id == workspace_id, Channel.status == "connected")) or 0
    if n >= limit:
        return Decision(False, f"Your plan allows {limit} connected channel(s). Upgrade to connect more.", "CHANNEL_LIMIT")
    if access_state(platform, sub)["level"] == "read_only":
        return Decision(False, access_state(platform, sub)["reason"], "SUBSCRIPTION")
    return Decision(True)


def can_create_automation(s: Session, platform: Platform, workspace_id: str) -> Decision:
    sub = subscription_for(s, workspace_id)
    ent = entitlements(platform, sub)
    if not platform.flag(s, "automation"):
        return Decision(False, "Automation isn't available yet.", "FEATURE_OFF")
    if not ent.features.get("automation_enabled"):
        return Decision(False, "Automation is not included in your plan.", "PLAN")
    n = s.scalar(select(func.count()).select_from(AutomationProfile).where(AutomationProfile.workspace_id == workspace_id)) or 0
    if n >= int(ent.limits["automation_profiles"]):
        return Decision(False, f"Your plan allows {ent.limits['automation_profiles']} automation profile(s).", "AUTOMATION_LIMIT")
    if access_state(platform, sub)["level"] == "read_only":
        return Decision(False, access_state(platform, sub)["reason"], "SUBSCRIPTION")
    return Decision(True)


def can_run_automation(s: Session, platform: Platform, workspace_id: str) -> Decision:
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "automation") or not entitlements(platform, sub).features.get("automation_enabled"):
        return Decision(False, "Automation is not available on this plan.", "PLAN")
    return can_generate_video(s, platform, workspace_id)


def can_use_ai_visuals(s: Session, platform: Platform, workspace_id: str) -> Decision:
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "ai_visuals"):
        return Decision(False, "AI visuals aren't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("ai_visuals_allowed"):
        return Decision(False, "AI visuals are not included in your plan.", "PLAN")
    return Decision(True)


def can_use_characters(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """Recurring AI characters (Pro). They are drawn by the AI image model, so AI visuals must be available too."""
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "ai_characters"):
        return Decision(False, "AI characters aren't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("ai_characters"):
        return Decision(False, "AI characters are included in the Pro plan.", "PLAN")
    return can_use_ai_visuals(s, platform, workspace_id)


def can_use_ai_clips(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """AI video clips (Creator/Pro): animated from approved AI stills, so AI visuals must be available too."""
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "ai_clips"):
        return Decision(False, "AI video clips aren't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("ai_clips"):
        return Decision(False, "AI video clips are included in the Creator and Pro plans.", "PLAN")
    return can_use_ai_visuals(s, platform, workspace_id)


def can_clone_voice(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """Narrating with the customer's own cloned voice (Creator/Pro): fal.ai Chatterbox, about $0.025 per 1000 characters."""
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "voice_clone"):
        return Decision(False, "Your own voice isn't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("voice_clone"):
        return Decision(False, "Using your own voice is included in the Creator and Pro plans.", "PLAN")
    return Decision(True)


def can_use_premium_voice(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """ElevenLabs narrators on fal.ai (paid plans, 2026-12-07): about $0.80 for a 10-minute video, counted toward the spend caps."""
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "premium_voices"):
        return Decision(False, "Premium voices aren't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("premium_voices"):
        return Decision(False, "Premium voices are included in every paid plan.", "PLAN")
    return Decision(True)


def can_upload_footage(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """Commentary videos over the customer's own uploaded footage, e.g. gameplay (Creator/Pro, 2026-11-28)."""
    sub = subscription_for(s, workspace_id)
    if not platform.flag(s, "footage"):
        return Decision(False, "Uploading your own footage isn't available yet.", "FEATURE_OFF")
    if not entitlements(platform, sub).features.get("footage"):
        return Decision(False, "Commentary videos over your own footage are included in the Creator and Pro plans.", "PLAN")
    return Decision(True)


def clip_units_used(s: Session, platform: Platform, workspace_id: str) -> int:
    """AI clip allowance units used in the current billing period (AI_CLIP_UNITS rows; a clip counts once it was submitted)."""
    since = _period_start(subscription_for(s, workspace_id), platform.now())
    return int(s.scalar(select(func.coalesce(func.sum(UsageLedger.quantity), 0)).where(
        UsageLedger.workspace_id == workspace_id, UsageLedger.event_type == "AI_CLIP_UNITS", UsageLedger.created_at >= since)) or 0)


def clip_allowance(s: Session, platform: Platform, workspace_id: str) -> dict[str, int]:
    limit = int(entitlements(platform, subscription_for(s, workspace_id)).limits.get("ai_clip_units_per_month") or 0)
    used = clip_units_used(s, platform, workspace_id)
    return {"limit": limit, "used": used, "remaining": max(0, limit - used)}


def ai_clip_spend(s: Session, platform: Platform, since: datetime | None) -> float:
    """For GUARDS only: a job whose cost is unknown counts as a full day's AI-clip allowance (fail closed)."""
    total = 0.0
    for r in _cost_rows(s, since):
        part = (r.cost_breakdown or {}).get("ai_clip")
        if part is None and r.cost_usd is None:
            total += float(platform.settings.platform_max_ai_clip_spend_per_day_usd)
        else:
            total += float(part or 0.0)
    return round(total, 6)


def ai_clip_budget_today(s: Session, platform: Platform) -> float:
    """USD the platform may still spend on AI clips today (0 when the daily clip cap is unset or reached)."""
    cap = float(platform.settings.platform_max_ai_clip_spend_per_day_usd)
    return max(0.0, round(cap - ai_clip_spend(s, platform, _day_start(platform)), 4)) if cap > 0 else 0.0


# ---------------------------------------------------------------- add-ons (Cartoon Studio)
#
# An add-on is bought on its OWN Stripe subscription (one price, quantity 1), never as a second item on the plan's subscription:
# plan changes (plan_change_url) and plan webhooks rely on the plan subscription having exactly one item. Add-on webhook events are
# recognized by the checkout's metadata.addon, by an add-on price id, or by the add-on's stored subscription id, and only ever change
# the WorkspaceAddon row. Access follows the plan rules: active/trialing = on, past_due = on during the grace days, canceled = on
# until the paid period ends. The add-on also needs an eligible plan with generation access, and its site-wide flag.

ADDON_STATUSES = ("active", "trialing", "past_due", "canceled", "unpaid", "incomplete", "expired")
CARTOON_EVENTS = ("CARTOON_EPISODE_RESERVED", "CARTOON_EPISODE_COMMITTED", "CARTOON_EPISODE_RELEASED")


def addon_row(s: Session, workspace_id: str, key: str) -> WorkspaceAddon | None:
    return s.scalar(select(WorkspaceAddon).where(WorkspaceAddon.workspace_id == workspace_id, WorkspaceAddon.addon_key == key))


def _addon_row_for_update(s: Session, platform: Platform, workspace_id: str, key: str) -> WorkspaceAddon:
    row = addon_row(s, workspace_id, key)
    if row is None:
        row = WorkspaceAddon(workspace_id=workspace_id, addon_key=key, status="none", status_changed_at=platform.now(), updated_at=platform.now())
        s.add(row)
        s.flush()
    return row


def addon_active(platform: Platform, row: WorkspaceAddon | None) -> bool:
    if row is None:
        return False
    if row.granted:
        return True
    now = platform.now()
    if row.status in FULL_STATES:
        return True
    if row.status == "past_due":
        return now < _aware(row.status_changed_at) + timedelta(days=platform.settings.past_due_grace_days)
    if row.status == "canceled":
        end = _aware(row.current_period_end)
        return bool(end and now < end)
    return False


def addon_state(s: Session, platform: Platform, workspace_id: str, key: str) -> dict[str, Any]:
    spec = platform.addons[key]
    row = addon_row(s, workspace_id, key)
    sub = subscription_for(s, workspace_id)
    return {"key": key, "name": spec["name"], "tagline": spec.get("tagline", ""), "displayPrice": spec.get("display_price"),
            "available": platform.flag(s, spec.get("flag") or key), "eligiblePlans": list(spec.get("eligible_plans") or []),
            "planEligible": sub.plan_key in (spec.get("eligible_plans") or []), "purchasable": bool(platform.settings.stripe_addon_prices.get(key)),
            "status": row.status if row else "none", "active": addon_active(platform, row), "granted": bool(row and row.granted),
            "periodEnd": row.current_period_end if row else None, "cancelAtPeriodEnd": bool(row and row.cancel_at_period_end),
            "limits": dict(spec.get("limits") or {})}


def can_use_cartoons(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """Cartoon Studio add-on: site flag + an eligible paid plan with generation access + an active add-on."""
    spec = platform.addons.get("cartoons")
    if spec is None or not platform.flag(s, "cartoons"):
        return Decision(False, "Cartoon Studio isn't available yet.", "FEATURE_OFF")
    sub = subscription_for(s, workspace_id)
    if sub.plan_key not in (spec.get("eligible_plans") or []):
        return Decision(False, "Cartoon Studio is an add-on for the Starter, Creator and Pro plans.", "PLAN")
    acc = access_state(platform, sub)
    if not acc["canGenerate"]:
        return Decision(False, acc["reason"], "SUBSCRIPTION")
    if not addon_active(platform, addon_row(s, workspace_id, "cartoons")):
        return Decision(False, "Add Cartoon Studio to your plan to make cartoon episodes.", "ADDON")
    return Decision(True)


def cartoon_period_start(s: Session, platform: Platform, workspace_id: str) -> datetime:
    """The add-on's own billing period (a granted or not-yet-billed add-on counts per calendar month)."""
    row = addon_row(s, workspace_id, "cartoons")
    start = _aware(row.current_period_start) if row is not None and not row.granted else None
    now = platform.now()
    return start if start and start <= now else now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def cartoon_episodes_used(s: Session, platform: Platform, workspace_id: str) -> int:
    """Episodes used this add-on period: jobs RESERVED in this period whose latest CARTOON_EPISODE event (at any time) is RESERVED or
    COMMITTED. An episode reserved just before the add-on renewed and finished after it counts in the period it started in only."""
    since = cartoon_period_start(s, platform, workspace_id)
    started = select(UsageLedger.job_id).where(UsageLedger.workspace_id == workspace_id, UsageLedger.event_type == "CARTOON_EPISODE_RESERVED",
                                               UsageLedger.created_at >= since)
    latest: dict[str, str] = {}
    for job_id, etype in s.execute(select(UsageLedger.job_id, UsageLedger.event_type).where(
            UsageLedger.workspace_id == workspace_id, UsageLedger.event_type.in_(CARTOON_EVENTS), UsageLedger.job_id.in_(started)).order_by(UsageLedger.id)).all():
        latest[job_id] = etype
    return sum(1 for e in latest.values() if e != "CARTOON_EPISODE_RELEASED")


def cartoon_allowance(s: Session, platform: Platform, workspace_id: str) -> dict[str, int]:
    limit = int((platform.addons.get("cartoons") or {}).get("limits", {}).get("cartoon_episodes_per_month") or 0)
    used = cartoon_episodes_used(s, platform, workspace_id)
    return {"limit": limit, "used": used, "remaining": max(0, limit - used)}


def _is_cartoon_cost(r: UsageLedger) -> bool:
    return "cartoon_script" in (r.cost_breakdown or {})


def cartoon_spend(s: Session, platform: Platform, workspace_id: str, since: datetime | None) -> float:
    """For GUARDS only: a cartoon job whose cost is unknown counts as the whole add-on spend cap (fail closed)."""
    cap = float((platform.addons.get("cartoons") or {}).get("limits", {}).get("max_spend_usd_per_month") or 0)
    return round(sum((r.cost_usd if r.cost_usd is not None else cap) for r in _cost_rows(s, since, workspace_id) if _is_cartoon_cost(r)), 6)


def cartoon_spend_capped(s: Session, platform: Platform, workspace_id: str) -> bool:
    cap = float((platform.addons.get("cartoons") or {}).get("limits", {}).get("max_spend_usd_per_month") or 0)
    return bool(cap) and cartoon_spend(s, platform, workspace_id, cartoon_period_start(s, platform, workspace_id)) >= cap


def cartoon_episodes_today(s: Session, platform: Platform) -> int:
    return int(s.scalar(select(func.count(func.distinct(UsageLedger.job_id))).where(UsageLedger.event_type == "CARTOON_EPISODE_RESERVED",
                                                                                   UsageLedger.created_at >= _day_start(platform))) or 0)


def can_make_cartoon(s: Session, platform: Platform, workspace_id: str) -> Decision:
    """Starting a new cartoon episode: platform/workspace checks, the add-on, its allowance, its spend cap and the daily platform cap."""
    m = platform.maintenance(s)
    if m.get("enabled"):
        return Decision(False, m.get("message") or "FaceFree is under maintenance. New videos can be started again shortly.", "MAINTENANCE")
    if not platform.flag(s, "manual_generation"):
        return Decision(False, "Video generation is temporarily unavailable.", "FEATURE_OFF")
    ws = s.get(Workspace, workspace_id)
    if ws is None or ws.status != "active":
        return Decision(False, "This workspace is not active.", "WORKSPACE_INACTIVE")
    if ws.generation_disabled:
        return Decision(False, "Video generation is disabled for this workspace. Contact support.", "ENFORCEMENT")
    d = can_use_cartoons(s, platform, workspace_id)
    if not d.ok:
        return d
    if cartoon_allowance(s, platform, workspace_id)["remaining"] <= 0:
        return Decision(False, "You have used all Cartoon Studio episodes for this billing period.", "CREDITS")
    if cartoon_spend_capped(s, platform, workspace_id):
        return Decision(False, "Cartoon Studio has reached its spending limit for this billing period. Contact support if you need more.", "SPEND_CAP")
    if cartoon_episodes_today(s, platform) >= platform.settings.platform_max_cartoon_episodes_per_day:
        return Decision(False, "Cartoon Studio has reached today's episode limit. Please try again tomorrow.", "PLATFORM_CAP")
    return Decision(True)


def stripe_change(s: Session, platform: Platform, workspace_id: str, what: str, fn: Any, *args: Any) -> bool:
    """One Stripe call that stops or resumes billing. A failure never breaks the caller (a webhook, a deletion): it is audited and the
    operator is emailed to finish it in the Stripe Dashboard, so no customer keeps being charged unnoticed."""
    try:
        fn(*args)
        return True
    except Exception as exc:  # noqa: BLE001
        from . import email as EM

        audit(s, "billing.stripe_change_failed", workspace_id=workspace_id, details={"what": what, "error": type(exc).__name__})
        EM.operator_alert(s, platform, "Stripe subscription change failed",
                          f"Workspace {workspace_id}: could not {what} in Stripe ({type(exc).__name__}). Do it in the Stripe Dashboard so the "
                          "customer is not charged for something they can no longer use.", key=f"stripe_change:{workspace_id}:{what}")
        return False


def end_addons_with_plan(s: Session, platform: Platform, workspace_id: str, *, immediately: bool) -> list[WorkspaceAddon]:
    """Add-ons need an active paid plan. When the plan stops renewing, their own Stripe subscriptions stop renewing too; when the plan
    has ended (or the workspace is deleted) they end now. Operator grants are never touched. Returns the add-ons changed."""
    changed = []
    rows = s.scalars(select(WorkspaceAddon).where(WorkspaceAddon.workspace_id == workspace_id, WorkspaceAddon.granted.is_(False),
                                                  WorkspaceAddon.stripe_subscription_id.is_not(None), WorkspaceAddon.status.in_(MANAGED_STATUSES)))
    for row in list(rows):
        sid = row.stripe_subscription_id
        if immediately:
            if stripe_change(s, platform, workspace_id, f"cancel add-on subscription {sid}", platform.stripe.cancel_subscription_now, sid):
                row.status, row.status_changed_at, row.current_period_end, row.updated_at = "canceled", platform.now(), platform.now(), platform.now()
                changed.append(row)
        elif not row.cancel_at_period_end:
            if stripe_change(s, platform, workspace_id, f"stop renewal of add-on subscription {sid}", platform.stripe.set_cancel_at_period_end, sid, True):
                row.cancel_at_period_end, row.updated_at = True, platform.now()
                changed.append(row)
    return changed


def grant_addon(s: Session, platform: Platform, workspace_id: str, key: str, *, actor: str | None = None) -> WorkspaceAddon:
    """Operator-only: switch an add-on on without Stripe. Webhooks then never change it (like grant_plan)."""
    if key not in platform.addons:
        raise ValueError(f"unknown add-on {key!r}")
    row = _addon_row_for_update(s, platform, workspace_id, key)
    if row.status != "active":
        row.status_changed_at = platform.now()
    row.granted, row.status, row.updated_at = True, "active", platform.now()
    audit(s, "admin.addon_granted", workspace_id=workspace_id, details={"addon": key})
    return row


def remove_addon_grant(s: Session, platform: Platform, workspace_id: str, key: str, *, actor: str | None = None) -> bool:
    row = addon_row(s, workspace_id, key)
    if row is None or not row.granted:
        return False
    row.granted, row.updated_at = False, platform.now()
    if not row.stripe_subscription_id:
        row.status, row.status_changed_at = "none", platform.now()
    audit(s, "admin.addon_grant_removed", workspace_id=workspace_id, details={"addon": key})
    return True


# ---------------------------------------------------------------- usage ledger (append-only)

def ledger(s: Session, platform: Platform, *, workspace_id: str, event_type: str, idempotency_key: str, job_id: str | None = None,
           quantity: float = 1, unit: str = "video", reason: str = "", cost_usd: float | None = None, pkey: str | None = None) -> bool:
    if pkey is None:
        pkey = period_key(subscription_for(s, workspace_id), platform.now())
    if s.scalar(select(UsageLedger.id).where(UsageLedger.idempotency_key == idempotency_key)):
        return False
    s.add(UsageLedger(workspace_id=workspace_id, job_id=job_id, event_type=event_type, quantity=quantity, unit=unit, period_key=pkey,
                      reason=reason[:300], cost_usd=cost_usd, idempotency_key=idempotency_key, created_at=platform.now()))
    s.flush()
    return True


def _credit_prefix(job: GenerationJob) -> str:
    """A cartoon job uses a Cartoon Studio episode from the add-on allowance, never a video credit."""
    return "CARTOON_EPISODE" if job.kind == "cartoon" else "VIDEO_GENERATION"


def job_period(s: Session, job_id: str, prefix: str = "VIDEO_GENERATION") -> str | None:
    """The period of a job's LATEST reservation. A stopped job gives its credit back, so a retry reserves again in the period it runs in."""
    return s.scalar(select(UsageLedger.period_key).where(UsageLedger.job_id == job_id, UsageLedger.event_type == f"{prefix}_RESERVED")
                    .order_by(UsageLedger.id.desc()).limit(1))


def reserve_credit(s: Session, platform: Platform, job: GenerationJob) -> None:
    if job.credit_state in ("reserved", "committed"):
        return
    pre = _credit_prefix(job)
    pkey = None if job.credit_state == "released" else job_period(s, job.id, pre)
    if pkey is None and pre == "VIDEO_GENERATION":   # monthly allowance used up -> a bonus video, when there is one
        sub = subscription_for(s, job.workspace_id)
        pkey = period_key(sub, platform.now())
        if credits_used(s, job.workspace_id, pkey) >= int(entitlements(platform, sub).limits["videos_per_month"]) and bonus_balance(s, job.workspace_id) > 0:
            pkey = BONUS
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type=f"{pre}_RESERVED", unit="episode" if pre == "CARTOON_EPISODE" else "video",
           idempotency_key=f"reserve:{job.id}:{job.attempt_id}", reason="paid production starting", pkey=pkey)
    job.credit_state = "reserved"


def commit_credit(s: Session, platform: Platform, job: GenerationJob, reason: str) -> None:
    if job.credit_state != "reserved":
        return
    pre = _credit_prefix(job)
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type=f"{pre}_COMMITTED", unit="episode" if pre == "CARTOON_EPISODE" else "video",
           idempotency_key=f"commit:{job.id}:{job.attempt_id}", reason=reason, pkey=job_period(s, job.id, pre))
    job.credit_state = "committed"


def release_credit(s: Session, platform: Platform, job: GenerationJob, reason: str) -> None:
    if job.credit_state != "reserved":
        return
    pre = _credit_prefix(job)
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type=f"{pre}_RELEASED", unit="episode" if pre == "CARTOON_EPISODE" else "video",
           idempotency_key=f"release:{job.id}:{job.attempt_id}", reason=reason, pkey=job_period(s, job.id, pre))
    job.credit_state = "released"


def return_credit(s: Session, platform: Platform, job: GenerationJob, reason: str) -> None:
    """A video that stopped or failed never uses a credit, whatever stage it reached: a reserved OR committed credit comes back.
    Provider cost already spent still counts toward the monthly spend cap. Try again reserves a credit again, and keeps it only
    when the video is finished."""
    if job.credit_state == "reserved":
        release_credit(s, platform, job, reason)
    elif job.credit_state == "committed":
        pre = _credit_prefix(job)
        ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type=f"{pre}_RELEASED", unit="episode" if pre == "CARTOON_EPISODE" else "video",
               idempotency_key=f"return:{job.id}:{job.attempt_id}", reason=reason, pkey=job_period(s, job.id, pre))
        job.credit_state = "released"


def platform_spend_today(s: Session, platform: Platform) -> float:
    start = platform.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return float(s.scalar(select(func.coalesce(func.sum(UsageLedger.cost_usd), 0.0)).where(UsageLedger.event_type == "PLATFORM_COST",
                                                                                         UsageLedger.created_at >= start)) or 0.0)


# ---------------------------------------------------------------- Stripe

class StripeError(RuntimeError):
    pass


class HttpStripeGateway:
    """Minimal Stripe REST client (form-encoded, https://api.stripe.com/v1). Refuses LIVE keys unless STRIPE_ALLOW_LIVE is set."""

    def __init__(self, secret_key: str, *, allow_live: bool = False, http: Any = None):
        if not secret_key:
            raise StripeError("Stripe is not configured.")
        if secret_key.startswith(("sk_live_", "rk_live_")) and not allow_live:
            raise StripeError("Refusing to use a LIVE Stripe key (STRIPE_ALLOW_LIVE is not set).")
        self._key = secret_key
        self._http = http

    def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        import httpx

        client = self._http or httpx.Client(timeout=20)
        resp = client.post(f"https://api.stripe.com/v1/{path}", data=_flatten(data), auth=(self._key, ""))
        if resp.status_code >= 400:
            raise StripeError(f"Stripe error {resp.status_code}")
        return resp.json()

    def create_customer(self, *, email: str, workspace_id: str) -> str:
        return self._post("customers", {"email": email, "metadata": {"workspace_id": workspace_id}})["id"]

    def create_checkout_session(self, *, customer_id: str, price_id: str, workspace_id: str, success_url: str, cancel_url: str,
                                metadata: dict[str, str] | None = None) -> str:
        meta = {"workspace_id": workspace_id, **(metadata or {})}   # add-ons: {"addon": key} on the session AND its subscription
        return self._post("checkout/sessions", {"mode": "subscription", "customer": customer_id, "client_reference_id": workspace_id,
                                                "line_items": [{"price": price_id, "quantity": 1}], "success_url": success_url, "cancel_url": cancel_url,
                                                "metadata": meta, "subscription_data": {"metadata": meta}})["url"]

    def create_payment_checkout_session(self, *, customer_id: str, price_id: str, workspace_id: str, success_url: str, cancel_url: str,
                                        metadata: dict[str, str]) -> str:
        """One-time payment (extra-video packs): metadata {"pack": key} on the session and its payment intent."""
        meta = {"workspace_id": workspace_id, **metadata}
        return self._post("checkout/sessions", {"mode": "payment", "customer": customer_id, "client_reference_id": workspace_id,
                                                "line_items": [{"price": price_id, "quantity": 1}], "success_url": success_url, "cancel_url": cancel_url,
                                                "metadata": meta, "payment_intent_data": {"metadata": meta}})["url"]

    def _get(self, path: str) -> dict[str, Any]:
        import httpx

        client = self._http or httpx.Client(timeout=20)
        resp = client.get(f"https://api.stripe.com/v1/{path}", auth=(self._key, ""))
        if resp.status_code >= 400:
            raise StripeError(f"Stripe error {resp.status_code}")
        return resp.json()

    def create_portal_session(self, *, customer_id: str, return_url: str, configuration: str | None = None,
                              flow_data: dict[str, Any] | None = None) -> str:
        data: dict[str, Any] = {"customer": customer_id, "return_url": return_url}
        if configuration:
            data["configuration"] = configuration
        if flow_data:
            data["flow_data"] = flow_data
        return self._post("billing_portal/sessions", data)["url"]

    def set_cancel_at_period_end(self, subscription_id: str, cancel: bool) -> None:
        """Stop (True) or resume (False) renewal; the customer keeps what they paid for until the period ends."""
        self._post(f"subscriptions/{subscription_id}", {"cancel_at_period_end": "true" if cancel else "false"})

    def cancel_subscription_now(self, subscription_id: str) -> None:
        """End a subscription immediately (no further invoices). Used when the workspace is deleted."""
        import httpx

        client = self._http or httpx.Client(timeout=20)
        resp = client.delete(f"https://api.stripe.com/v1/subscriptions/{subscription_id}", auth=(self._key, ""))
        if resp.status_code == 404:
            return   # already gone
        if resp.status_code >= 400:
            raise StripeError(f"Stripe error {resp.status_code}")

    def subscription_item(self, subscription_id: str) -> tuple[str, str]:
        """(item id, current price id) of a single-item subscription."""
        items = self._get(f"subscriptions/{subscription_id}")["items"]["data"]
        if len(items) != 1:
            raise StripeError("subscription has more than one item")
        return items[0]["id"], items[0]["price"]["id"]

    def create_plan_change_configuration(self, price_ids: list[str]) -> str:
        """A FaceFree-owned portal configuration with plan switching on (the account's default portal is left as it is)."""
        by_product: dict[str, list[str]] = {}
        for p in price_ids:   # a plan's monthly and annual prices usually share one product
            by_product.setdefault(self._get(f"prices/{p}")["product"], []).append(p)
        products = [{"product": prod, "prices": ps} for prod, ps in by_product.items()]
        return self._post("billing_portal/configurations", {
            "features": {"subscription_update": {"enabled": "true", "default_allowed_updates": ["price"], "proration_behavior": "always_invoice",
                                                 "products": products},
                         "payment_method_update": {"enabled": "true"}, "invoice_history": {"enabled": "true"}},
            "metadata": {"facefree": "plan_change"}})["id"]


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        key = f"{prefix}[{k}]" if prefix else k
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        elif isinstance(v, list):
            for i, item in enumerate(v):
                if isinstance(item, dict):
                    out.update(_flatten(item, f"{key}[{i}]"))
                else:
                    out[f"{key}[{i}]"] = item
        else:
            out[key] = v
    return out


def price_for_plan(platform: Platform, plan_key: str, interval: str = "month") -> str:
    if interval not in ("month", "year"):
        raise HTTPException(status_code=422, detail="Choose monthly or yearly billing.")
    price = (platform.settings.stripe_annual_prices if interval == "year" else platform.settings.stripe_prices).get(plan_key)
    plan = platform.plans.get(plan_key)
    if not plan or not plan.get("purchasable"):
        raise HTTPException(status_code=422, detail="Choose a plan that can be purchased.")
    if not price:
        raise HTTPException(status_code=503, detail="Billing for this plan is not configured yet.")
    return price


def plan_for_price(platform: Platform, price_id: str | None) -> str | None:
    return (next((k for k, v in platform.settings.stripe_prices.items() if v == price_id), None)
            or next((k for k, v in platform.settings.stripe_annual_prices.items() if v == price_id), None))


def interval_for_price(platform: Platform, price_id: str | None) -> str | None:
    if price_id and price_id in platform.settings.stripe_annual_prices.values():
        return "year"
    if price_id and price_id in platform.settings.stripe_prices.values():
        return "month"
    return None


MANAGED_STATUSES = ("active", "trialing", "past_due", "unpaid", "incomplete")


def start_checkout(s: Session, platform: Platform, *, workspace_id: str, email: str, plan_key: str, interval: str = "month") -> str:
    price = price_for_plan(platform, plan_key, interval)
    sub = subscription_for(s, workspace_id)
    if sub.stripe_subscription_id and sub.status in MANAGED_STATUSES:
        # never a second Stripe subscription for one workspace: a plan change goes to Stripe's confirm-and-pay page for the existing one
        return plan_change_url(s, platform, sub, plan_key, price, interval)
    if not sub.stripe_customer_id:
        sub.stripe_customer_id = platform.stripe.create_customer(email=email, workspace_id=workspace_id)
    base = platform.settings.public_base_url
    url = platform.stripe.create_checkout_session(customer_id=sub.stripe_customer_id, price_id=price, workspace_id=workspace_id,
                                                   success_url=f"{base}/app/settings/billing?checkout=success", cancel_url=f"{base}/app/settings/billing?checkout=cancel")
    audit(s, "billing.checkout_started", workspace_id=workspace_id, details={"plan": plan_key, "interval": interval})
    return url


def plan_change_url(s: Session, platform: Platform, sub: Subscription, plan_key: str, price: str, interval: str = "month") -> str:
    """Stripe portal deep link (subscription_update_confirm): shows the new plan, the prorated amount due now and the card, and charges
    on confirm. The webhook then moves the workspace to the new plan as for any subscription update."""
    if sub.plan_key == plan_key and (sub.billing_interval or "month") == interval:
        raise HTTPException(status_code=409, detail="You are already on this plan.")
    try:
        item_id, current = platform.stripe.subscription_item(sub.stripe_subscription_id)
        if current == price:
            raise HTTPException(status_code=409, detail="You are already on this plan.")
        prices = sorted(set(platform.settings.stripe_prices.values()) | set(platform.settings.stripe_annual_prices.values()))
        key = "stripe_plan_change_configuration"
        saved = platform.setting(s, key) or {}
        if platform.settings.stripe_plan_change_configuration:
            saved = {"id": platform.settings.stripe_plan_change_configuration}
        elif saved.get("prices") != prices or not saved.get("id"):
            saved = {"id": platform.stripe.create_plan_change_configuration(prices), "prices": prices}
            platform.set_setting(s, key, saved, actor=None)
        base = platform.settings.public_base_url
        url = platform.stripe.create_portal_session(
            customer_id=sub.stripe_customer_id, return_url=f"{base}/app/settings/billing", configuration=saved["id"],
            flow_data={"type": "subscription_update_confirm",
                       "subscription_update_confirm": {"subscription": sub.stripe_subscription_id, "items": [{"id": item_id, "price": price, "quantity": 1}]},
                       "after_completion": {"type": "redirect", "redirect": {"return_url": f"{base}/app/settings/billing?checkout=success"}}})
    except StripeError as exc:
        raise HTTPException(status_code=502, detail="Stripe could not open the plan change page. Try again, or use Manage billing.") from exc
    audit(s, "billing.plan_change_started", workspace_id=sub.workspace_id, details={"from": sub.plan_key, "to": plan_key, "interval": interval})
    return url


def start_addon_checkout(s: Session, platform: Platform, *, workspace_id: str, email: str, addon_key: str) -> str:
    """Stripe Checkout for an add-on: its OWN subscription (the plan's subscription is never touched)."""
    spec = platform.addons.get(addon_key)
    if spec is None:
        raise HTTPException(status_code=404, detail="Unknown add-on.")
    name = spec["name"]
    if not platform.flag(s, spec.get("flag") or addon_key):
        raise HTTPException(status_code=403, detail={"code": "FEATURE_OFF", "message": f"{name} isn't available yet."})
    sub = subscription_for(s, workspace_id)
    if sub.plan_key not in (spec.get("eligible_plans") or []) or not access_state(platform, sub)["canGenerate"]:
        raise HTTPException(status_code=403, detail={"code": "PLAN", "message": f"{name} is an add-on for the Starter, Creator and Pro plans. Choose a plan first."})
    row = addon_row(s, workspace_id, addon_key)
    if row is not None and (row.granted or (row.stripe_subscription_id and row.status in MANAGED_STATUSES)):
        raise HTTPException(status_code=409, detail=f"{name} is already on your account. Use Manage billing to change or cancel it.")
    price = platform.settings.stripe_addon_prices.get(addon_key)
    if not price:
        raise HTTPException(status_code=503, detail="Billing for this add-on is not configured yet.")
    if not sub.stripe_customer_id:
        sub.stripe_customer_id = platform.stripe.create_customer(email=email, workspace_id=workspace_id)
    base = platform.settings.public_base_url
    url = platform.stripe.create_checkout_session(customer_id=sub.stripe_customer_id, price_id=price, workspace_id=workspace_id,
                                                   success_url=f"{base}/app/settings/billing?addon={addon_key}&checkout=success",
                                                   cancel_url=f"{base}/app/settings/billing?addon={addon_key}&checkout=cancel", metadata={"addon": addon_key})
    audit(s, "billing.addon_checkout_started", workspace_id=workspace_id, details={"addon": addon_key})
    return url


def _can_buy_pack(platform: Platform, sub: Subscription) -> bool:
    plan = platform.plans.get(sub.plan_key) or {}
    return bool(plan.get("purchasable")) and access_state(platform, sub)["canGenerate"]


def start_pack_checkout(s: Session, platform: Platform, *, workspace_id: str, email: str, pack_key: str) -> str:
    """Stripe Checkout (one-time payment) for an extra-video pack. The videos are added by the webhook once Stripe says it is paid."""
    spec = platform.packs.get(pack_key)
    if spec is None:
        raise HTTPException(status_code=404, detail="Unknown video pack.")
    sub = subscription_for(s, workspace_id)
    if not _can_buy_pack(platform, sub):
        raise HTTPException(status_code=403, detail={"code": "PLAN", "message": "Extra videos are for the Starter, Creator and Pro plans. Choose a plan first."})
    price = platform.settings.stripe_pack_prices.get(pack_key)
    if not price:
        raise HTTPException(status_code=503, detail="Video packs are not available yet.")
    if not sub.stripe_customer_id:
        sub.stripe_customer_id = platform.stripe.create_customer(email=email, workspace_id=workspace_id)
    base = platform.settings.public_base_url
    url = platform.stripe.create_payment_checkout_session(customer_id=sub.stripe_customer_id, price_id=price, workspace_id=workspace_id,
                                                          success_url=f"{base}/app/settings/billing?pack={pack_key}&checkout=success",
                                                          cancel_url=f"{base}/app/settings/billing?pack={pack_key}&checkout=cancel", metadata={"pack": pack_key})
    audit(s, "billing.pack_checkout_started", workspace_id=workspace_id, details={"pack": pack_key})
    return url


def _apply_pack_event(s: Session, platform: Platform, sub: Subscription | None, obj: dict[str, Any]) -> str:
    key = (obj.get("metadata") or {}).get("pack")
    spec = platform.packs.get(key) if key else None
    if sub is None or spec is None or not obj.get("id"):
        return "ignored"
    if obj.get("payment_status") != "paid":   # e.g. a bank debit: checkout.session.async_payment_succeeded follows
        return "processed"
    n = int(spec["videos"])
    if grant_bonus(s, platform, sub.workspace_id, n, idempotency_key=f"pack:{obj['id']}", reason=f"video pack {key}"):
        notify(s, sub.workspace_id, "bonus_videos", "Extra videos added", f"{n} extra videos are on your account. They never expire.",
               link="/app", dedupe_key=f"pack:{obj['id']}")
    return "processed"


# ---------------------------------------------------------------- referrals

REFERRAL_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def referral_code(s: Session, workspace_id: str) -> str:
    ws = s.get(Workspace, workspace_id)
    if ws.referral_code:
        return ws.referral_code
    while True:
        code = "".join(secrets.choice(REFERRAL_ALPHABET) for _ in range(8))
        if not s.scalar(select(Workspace.id).where(Workspace.referral_code == code)):
            ws.referral_code = code
            s.flush()
            return code


def referrer_for_code(s: Session, code: str) -> Workspace | None:
    code = (code or "").strip().upper()[:16]
    if not code:
        return None
    ws = s.scalar(select(Workspace).where(Workspace.referral_code == code))
    return ws if ws is not None and ws.status == "active" else None


def referral_rewards(s: Session, workspace_id: str) -> int:
    return int(s.scalar(select(func.count()).select_from(UsageLedger).where(
        UsageLedger.workspace_id == workspace_id, UsageLedger.event_type == "VIDEO_BONUS_GRANTED",
        UsageLedger.idempotency_key.like("referral:%:referrer"))) or 0)


def referral_summary(s: Session, platform: Platform, workspace_id: str) -> dict[str, Any]:
    code = referral_code(s, workspace_id)
    signed_up = int(s.scalar(select(func.count()).select_from(Workspace).where(Workspace.referred_by == workspace_id)) or 0)
    return {"code": code, "link": f"{platform.settings.public_base_url}/signup?ref={code}", "bonusVideos": int(platform.referral.get("bonus_videos") or 0),
            "friendsSignedUp": signed_up, "friendsRewarded": referral_rewards(s, workspace_id),
            "maxRewards": int(platform.referral.get("max_rewards_per_referrer") or 0)}


def _maybe_reward_referral(s: Session, platform: Platform, sub: Subscription, obj: dict[str, Any]) -> None:
    """On the referred workspace's first PAID plan invoice: bonus videos for the friend and (up to a cap) for the referrer, once."""
    n = int(platform.referral.get("bonus_videos") or 0)
    ws = s.get(Workspace, sub.workspace_id)
    if n <= 0 or ws is None or not ws.referred_by or int(obj.get("amount_paid") or 0) <= 0:
        return
    sid = _invoice_subscription(obj)
    if not sid or (sub.stripe_subscription_id and sid != sub.stripe_subscription_id):
        return
    if not grant_bonus(s, platform, ws.id, n, idempotency_key=f"referral:{ws.id}:friend", reason="referral: friend reward"):
        return
    notify(s, ws.id, "bonus_videos", "Referral bonus", f"Thanks for joining through a friend: {n} extra videos are on your account.", link="/app",
           dedupe_key=f"referral:{ws.id}:friend")
    ref = s.get(Workspace, ws.referred_by)
    cap = int(platform.referral.get("max_rewards_per_referrer") or 0)
    if ref is None or ref.status != "active" or ref.id == ws.id or (cap and referral_rewards(s, ref.id) >= cap):
        return
    if grant_bonus(s, platform, ref.id, n, idempotency_key=f"referral:{ws.id}:referrer", reason="referral: referrer reward"):
        notify(s, ref.id, "bonus_videos", "Referral bonus", f"A friend you invited subscribed: {n} extra videos are on your account.", link="/app",
               dedupe_key=f"referral:{ws.id}:referrer")
        audit(s, "billing.referral_rewarded", workspace_id=ref.id, details={"friend": ws.id, "videos": n})


def portal_url(s: Session, platform: Platform, workspace_id: str) -> str:
    sub = subscription_for(s, workspace_id)
    if not sub.stripe_customer_id:
        raise HTTPException(status_code=409, detail="There is no billing account yet. Choose a plan first.")
    return platform.stripe.create_portal_session(customer_id=sub.stripe_customer_id, return_url=f"{platform.settings.public_base_url}/app/settings/billing")


# ---------------------------------------------------------------- webhooks (verified, idempotent, replay-safe, order-safe)

class WebhookSignatureError(ValueError):
    pass


def verify_stripe_signature(payload: bytes, header: str, secret: str, *, tolerance: int = 300, now: float | None = None) -> dict[str, Any]:
    """Stripe's documented scheme: header 't=<ts>,v1=<hex hmac_sha256(secret, f'{t}.{payload}')>'; reject stale timestamps."""
    if not secret:
        raise WebhookSignatureError("webhook secret not configured")
    try:
        parts = dict(p.split("=", 1) for p in (header or "").split(",") if "=" in p)
        ts = int(parts["t"])
    except (KeyError, ValueError) as exc:
        raise WebhookSignatureError("malformed signature header") from exc
    sigs = [v for k, v in (p.split("=", 1) for p in header.split(",") if "=" in p) if k == "v1"]
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, s) for s in sigs):
        raise WebhookSignatureError("signature mismatch")
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        raise WebhookSignatureError("timestamp outside tolerance")
    return json.loads(payload.decode("utf-8"))


def sign_test_payload(payload: bytes, secret: str, ts: int | None = None) -> str:
    """Helper for tests/fixtures only."""
    ts = int(ts if ts is not None else time.time())
    return f"t={ts},v1=" + hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()


def _dt(epoch: Any) -> datetime | None:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc) if epoch else None


def _workspace_for(s: Session, obj: dict[str, Any]) -> Subscription | None:
    meta_ws = ((obj.get("metadata") or {}).get("workspace_id")) or obj.get("client_reference_id")
    sub = None
    if obj.get("customer"):
        sub = s.scalar(select(Subscription).where(Subscription.stripe_customer_id == obj["customer"]))
    if sub is None and meta_ws:
        sub = s.scalar(select(Subscription).where(Subscription.workspace_id == meta_ws))
        if sub is not None and sub.stripe_customer_id and obj.get("customer") and sub.stripe_customer_id != obj["customer"]:
            return None  # metadata cannot re-bind a workspace to another Stripe customer
    return sub


GRANTS_SETTING = "granted_plans"   # {workspace_id: plan_key}: plans the operator granted by hand (no Stripe billing)


def granted_plan(s: Session, platform: Platform, workspace_id: str) -> str | None:
    return (platform.setting(s, GRANTS_SETTING, {}) or {}).get(workspace_id)


def grant_plan(s: Session, platform: Platform, workspace_id: str, plan_key: str, *, actor: str | None = None) -> Subscription:
    """Operator-only: give a workspace a plan without Stripe (e.g. the operator's own workspace).
    While granted, Stripe webhooks for this workspace are recorded but never change its plan or status."""
    if plan_key not in platform.plans:
        raise ValueError(f"unknown plan {plan_key!r}")
    sub = subscription_for(s, workspace_id)
    if sub.status != "active":
        sub.status_changed_at = platform.now()
    sub.plan_key, sub.status, sub.cancel_at_period_end, sub.updated_at = plan_key, "active", False, platform.now()
    grants = dict(platform.setting(s, GRANTS_SETTING, {}) or {})
    grants[workspace_id] = plan_key
    platform.set_setting(s, GRANTS_SETTING, grants, actor)
    audit(s, "admin.plan_granted", workspace_id=workspace_id, details={"plan": plan_key})
    return sub


def remove_grant(s: Session, platform: Platform, workspace_id: str, *, actor: str | None = None) -> bool:
    """Ends a hand grant. Stripe's next event for the workspace (if it has a subscription) sets the plan again."""
    grants = dict(platform.setting(s, GRANTS_SETTING, {}) or {})
    if grants.pop(workspace_id, None) is None:
        return False
    platform.set_setting(s, GRANTS_SETTING, grants, actor)
    sub = subscription_for(s, workspace_id)
    if not sub.stripe_subscription_id:
        sub.plan_key, sub.status, sub.status_changed_at, sub.updated_at = "free_trial", "trialing", platform.now(), platform.now()
    audit(s, "admin.plan_grant_removed", workspace_id=workspace_id)
    return True


def process_webhook(s: Session, platform: Platform, event: dict[str, Any]) -> str:
    """Returns processed | duplicate | stale | ignored. Subscription state ONLY changes here (never from the browser)."""
    eid, etype, created = str(event.get("id") or ""), str(event.get("type") or ""), int(event.get("created") or 0)
    if not eid:
        raise ValueError("event without id")
    if s.get(WebhookEvent, eid) is not None:
        return "duplicate"
    if event.get("livemode") and not platform.settings.stripe_allow_live:
        s.add(WebhookEvent(id=eid, type=etype, created=created, status="ignored", detail="live event refused in test configuration"))
        return "ignored"
    obj = ((event.get("data") or {}).get("object")) or {}
    status = "ignored"
    sub = _workspace_for(s, obj)
    if etype in ("checkout.session.completed", "checkout.session.async_payment_succeeded") and obj.get("mode") == "payment":
        status = _apply_pack_event(s, platform, sub, obj)   # a one-time extra-video pack: never touches the plan
        s.add(WebhookEvent(id=eid, type=etype, created=created, status=status, detail="video pack"))
        if sub is not None:
            audit(s, f"billing.webhook.{etype}", workspace_id=sub.workspace_id, target_type="stripe_event", target_id=eid, details={"status": status, "pack": True})
        return status
    addon = _addon_for_event(s, platform, etype, obj, sub)
    if addon is not None:   # an add-on's own subscription: only its WorkspaceAddon row changes, never the plan
        status = _apply_addon_event(s, platform, addon[0], addon[1], etype, obj, created, eid)
        s.add(WebhookEvent(id=eid, type=etype, created=created, status=status, detail=f"add-on {addon[1]}"))
        audit(s, f"billing.webhook.{etype}", workspace_id=addon[0], target_type="stripe_event", target_id=eid, details={"status": status, "addon": addon[1]})
        return status
    if sub is not None and granted_plan(s, platform, sub.workspace_id):
        s.add(WebhookEvent(id=eid, type=etype, created=created, status="ignored", detail="workspace has an operator-granted plan"))
        return "ignored"
    if etype == "checkout.session.completed" and sub is not None:
        if obj.get("customer") and not sub.stripe_customer_id:
            sub.stripe_customer_id = obj["customer"]
        if obj.get("subscription"):
            sub.stripe_subscription_id = obj["subscription"]
        status = "processed"
    elif etype in ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted") and sub is not None:
        if created < (sub.last_event_created or 0):
            s.add(WebhookEvent(id=eid, type=etype, created=created, status="stale", detail="older than the last applied subscription event"))
            return "stale"
        items = ((obj.get("items") or {}).get("data")) or []
        price_id = ((items[0] if items else {}).get("price") or {}).get("id") if items else None
        plan = plan_for_price(platform, price_id) if items else None
        new_status = "canceled" if etype == "customer.subscription.deleted" else str(obj.get("status") or sub.status)
        if new_status == "incomplete_expired":
            new_status = "expired"
        if new_status != sub.status:
            sub.status_changed_at = platform.now()
        sub.status = new_status
        if plan:
            sub.plan_key = plan
            sub.billing_interval = interval_for_price(platform, price_id) or sub.billing_interval
        sub.stripe_subscription_id = obj.get("id") or sub.stripe_subscription_id
        was_canceling = bool(sub.cancel_at_period_end)
        item0 = items[0] if items else {}  # API 2025-03-31.basil+ moved the billing period from the subscription onto its items
        sub.current_period_start = _dt(obj.get("current_period_start") or item0.get("current_period_start")) or sub.current_period_start
        sub.current_period_end = _dt(obj.get("current_period_end") or item0.get("current_period_end")) or sub.current_period_end
        sub.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
        if etype == "customer.subscription.deleted":
            sub.current_period_end = _dt(obj.get("ended_at")) or _dt(obj.get("canceled_at")) or platform.now()
        sub.last_event_created = created
        sub.updated_at = platform.now()
        ended = etype == "customer.subscription.deleted" or new_status in ("canceled", "expired")
        if ended or (sub.cancel_at_period_end and not was_canceling):   # add-ons can't be used without the plan: stop billing them too
            for row in end_addons_with_plan(s, platform, sub.workspace_id, immediately=ended):
                name = (platform.addons.get(row.addon_key) or {}).get("name", "Your add-on")
                when = "too" if ended else "at the end of its billing period too"
                notify(s, sub.workspace_id, "billing_problem", f"{name} ends with your plan",
                       f"{name} needs a paid plan, so it has been canceled {when}. You won't be charged for it again. Choose a plan to add it back.",
                       link="/app/settings/billing", dedupe_key=f"addon_end:{row.id}:{eid}")
        status = "processed"
    elif etype == "invoice.payment_failed" and sub is not None:
        if sub.status in FULL_STATES and created >= (sub.last_event_created or 0):
            sub.status, sub.status_changed_at = "past_due", platform.now()
        notify(s, sub.workspace_id, "billing_problem", "Payment problem", "We could not process your latest payment. Update your billing details to avoid interruption.",
               link="/app/settings/billing", dedupe_key=f"billing_failed:{eid}")
        from . import email as EM

        EM.send_billing_problem(s, platform, sub.workspace_id, link=f"{platform.settings.public_base_url}/app/settings/billing")
        status = "processed"
    elif etype == "invoice.paid" and sub is not None:
        if sub.status in ("past_due", "unpaid") and created >= (sub.last_event_created or 0):
            sub.status, sub.status_changed_at = "active", platform.now()
        _maybe_reward_referral(s, platform, sub, obj)
        status = "processed"
    s.add(WebhookEvent(id=eid, type=etype, created=created, status=status, detail=None if sub is not None else "no matching workspace"))
    if sub is not None:
        audit(s, f"billing.webhook.{etype}", workspace_id=sub.workspace_id, target_type="stripe_event", target_id=eid, details={"status": status})
    return status


def _invoice_subscription(obj: dict[str, Any]) -> str | None:
    """An invoice's subscription id (API 2025-03-31.basil+ moved it under parent.subscription_details)."""
    parent = obj.get("parent") if isinstance(obj.get("parent"), dict) else {}
    sid = obj.get("subscription") or ((parent.get("subscription_details") or {}).get("subscription"))
    return sid if isinstance(sid, str) else None


def _addon_for_event(s: Session, platform: Platform, etype: str, obj: dict[str, Any], sub: Subscription | None) -> tuple[str, str] | None:
    """(workspace_id, add-on key) when the event belongs to an add-on subscription, else None (a plan event)."""
    by_price = {v: k for k, v in platform.settings.stripe_addon_prices.items()}
    meta_key = (obj.get("metadata") or {}).get("addon")
    if etype == "checkout.session.completed":
        return (sub.workspace_id, meta_key) if meta_key in platform.addons and sub is not None else None
    if etype.startswith("customer.subscription."):
        sid = obj.get("id")
        row = s.scalar(select(WorkspaceAddon).where(WorkspaceAddon.stripe_subscription_id == sid)) if sid else None
        if row is not None:
            return row.workspace_id, row.addon_key
        prices = [((it.get("price") or {}).get("id")) for it in ((obj.get("items") or {}).get("data") or [])]
        key = meta_key if meta_key in platform.addons else next((by_price[p] for p in prices if p in by_price), None)
        return (sub.workspace_id, key) if key and sub is not None else None
    if etype in ("invoice.paid", "invoice.payment_failed"):
        sid = _invoice_subscription(obj)
        row = s.scalar(select(WorkspaceAddon).where(WorkspaceAddon.stripe_subscription_id == sid)) if sid else None
        return (row.workspace_id, row.addon_key) if row is not None else None
    return None


def _apply_addon_event(s: Session, platform: Platform, workspace_id: str, key: str, etype: str, obj: dict[str, Any], created: int, eid: str) -> str:
    row = _addon_row_for_update(s, platform, workspace_id, key)
    if row.granted:
        return "ignored"
    if etype == "checkout.session.completed":
        if obj.get("subscription"):
            row.stripe_subscription_id = obj["subscription"]
        row.updated_at = platform.now()
        return "processed"
    if etype.startswith("customer.subscription."):
        if created < (row.last_event_created or 0):
            return "stale"
        new_status = "canceled" if etype == "customer.subscription.deleted" else str(obj.get("status") or row.status)
        if new_status == "incomplete_expired":
            new_status = "expired"
        if new_status not in ADDON_STATUSES:
            new_status = "incomplete"
        if new_status != row.status:
            row.status_changed_at = platform.now()
        row.status = new_status
        row.stripe_subscription_id = obj.get("id") or row.stripe_subscription_id
        items = ((obj.get("items") or {}).get("data")) or []
        item0 = items[0] if items else {}
        row.current_period_start = _dt(obj.get("current_period_start") or item0.get("current_period_start")) or row.current_period_start
        row.current_period_end = _dt(obj.get("current_period_end") or item0.get("current_period_end")) or row.current_period_end
        row.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
        if etype == "customer.subscription.deleted":
            row.current_period_end = _dt(obj.get("ended_at")) or _dt(obj.get("canceled_at")) or platform.now()
        row.last_event_created, row.updated_at = created, platform.now()
        return "processed"
    if etype == "invoice.payment_failed":
        if row.status in FULL_STATES and created >= (row.last_event_created or 0):
            row.status, row.status_changed_at = "past_due", platform.now()
        notify(s, workspace_id, "billing_problem", "Payment problem", f"We could not process the latest payment for {platform.addons[key]['name']}. "
               "Update your billing details to keep using it.", link="/app/settings/billing", dedupe_key=f"billing_failed:{eid}")
        return "processed"
    if etype == "invoice.paid":
        if row.status in ("past_due", "unpaid") and created >= (row.last_event_created or 0):
            row.status, row.status_changed_at = "active", platform.now()
        return "processed"
    return "ignored"


def _owner_email(s: Session, workspace_id: str) -> str | None:
    from .models import User, WorkspaceMembership

    return s.scalar(select(User.email).join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
                    .where(WorkspaceMembership.workspace_id == workspace_id, WorkspaceMembership.role == "owner"))


def handle_webhook_request(platform: Platform, payload: bytes, signature: str) -> str:
    event = verify_stripe_signature(payload, signature, platform.settings.stripe_webhook_secret)
    try:
        with platform.db.session() as s:
            return process_webhook(s, platform, event)
    except IntegrityError:  # a concurrent delivery of the same event won the insert
        return "duplicate"


# ---------------------------------------------------------------- business metrics (operator only)

def business_metrics(s: Session, platform: Platform) -> dict[str, Any]:
    """Revenue ESTIMATE from plans.json list prices (not Stripe's books: no coupons, tax or refunds), conversion, churn and cost.
    Operator-granted plans and add-ons are left out of revenue."""
    from .models import User

    now = platform.now()
    d30 = now - timedelta(days=30)
    grants = set((platform.setting(s, GRANTS_SETTING, {}) or {}).keys())
    paying, by_plan, mrr = 0, {}, 0.0
    for sub in s.scalars(select(Subscription).where(Subscription.status.in_(("active", "trialing", "past_due")))):
        plan = platform.plans.get(sub.plan_key) or {}
        if not plan.get("purchasable") or sub.workspace_id in grants or not sub.stripe_subscription_id:
            continue
        yearly = (sub.billing_interval or "month") == "year"
        mrr += (float(plan.get("price_usd_year") or 0) / 12) if yearly else float(plan.get("price_usd_month") or 0)
        paying += 1
        k = f"{sub.plan_key}_{'annual' if yearly else 'monthly'}"
        by_plan[k] = by_plan.get(k, 0) + 1
    addon_mrr, addon_subs = 0.0, 0
    for row in s.scalars(select(WorkspaceAddon).where(WorkspaceAddon.granted.is_(False), WorkspaceAddon.status.in_(("active", "trialing", "past_due")))):
        addon_subs += 1
        addon_mrr += float((platform.addons.get(row.addon_key) or {}).get("price_usd_month") or 0)
    packs_30d = list(s.scalars(select(UsageLedger).where(UsageLedger.event_type == "VIDEO_BONUS_GRANTED", UsageLedger.created_at >= d30,
                                                         UsageLedger.idempotency_key.like("pack:%"))))
    pack_rev = sum(float((platform.packs.get((r.reason or "").removeprefix("video pack ")) or {}).get("price_usd") or 0) for r in packs_30d)
    workspaces = int(s.scalar(select(func.count()).select_from(Workspace)) or 0)
    new_ws = list(s.scalars(select(Workspace.id).where(Workspace.created_at >= d30)))
    new_paid = int(s.scalar(select(func.count()).select_from(Subscription).where(Subscription.workspace_id.in_(new_ws), Subscription.plan_key != "free_trial",
                                                                                Subscription.stripe_subscription_id.is_not(None))) or 0) if new_ws else 0
    canceled_30d = int(s.scalar(select(func.count()).select_from(Subscription).where(Subscription.status == "canceled", Subscription.status_changed_at >= d30)) or 0)
    canceling = int(s.scalar(select(func.count()).select_from(Subscription).where(Subscription.cancel_at_period_end.is_(True),
                                                                                 Subscription.status.in_(("active", "trialing")))) or 0)
    costs = _cost_rows(s, d30)
    known = [r for r in costs if r.cost_usd is not None]
    cost_30d = round(sum(r.cost_usd for r in known), 2)
    jobs_known = len({r.job_id for r in known if r.job_id})
    videos_30d = int(s.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.state == "READY", GenerationJob.kind == "generate",
                                                                                   GenerationJob.finished_at >= d30)) or 0)
    referred = int(s.scalar(select(func.count()).select_from(Workspace).where(Workspace.referred_by.is_not(None))) or 0)
    rewarded = int(s.scalar(select(func.count()).select_from(UsageLedger).where(UsageLedger.idempotency_key.like("referral:%:friend"))) or 0)
    revenue_30d = round(mrr + addon_mrr + pack_rev, 2)
    return {"estimate": True, "mrrUsd": round(mrr, 2), "addonMrrUsd": round(addon_mrr, 2), "packRevenue30dUsd": round(pack_rev, 2), "packsSold30d": len(packs_30d),
            "revenue30dUsd": revenue_30d, "payingWorkspaces": paying, "byPlan": by_plan, "addonSubscriptions": addon_subs,
            "workspaces": workspaces, "signups30d": int(s.scalar(select(func.count()).select_from(User).where(User.created_at >= d30)) or 0),
            "newWorkspaces30d": len(new_ws), "newPaid30d": new_paid, "trialToPaid30dPct": round(100 * new_paid / len(new_ws), 1) if new_ws else None,
            "paidSharePct": round(100 * paying / workspaces, 1) if workspaces else None,
            "canceled30d": canceled_30d, "cancelingAtPeriodEnd": canceling,
            "providerCost30dUsd": cost_30d, "costRowsUnknown30d": len(costs) - len(known),
            "costPerVideo30dUsd": round(cost_30d / jobs_known, 2) if jobs_known else None, "videosMade30d": videos_30d,
            "grossMargin30dUsd": round(revenue_30d - cost_30d, 2), "grossMargin30dPct": round(100 * (revenue_30d - cost_30d) / revenue_30d, 1) if revenue_30d else None,
            "referredWorkspaces": referred, "referralsRewarded": rewarded}
