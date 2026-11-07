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
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AutomationProfile, Channel, GenerationJob, Subscription, UsageLedger, WebhookEvent, Workspace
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


def period_key(sub: Subscription, now: datetime) -> str:
    start = _aware(sub.current_period_start)
    if start and sub.status not in ("trialing",):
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
            "channelLimit": ent.limits["connected_channels"], "channelsConnected": channels,
            "automationAvailable": bool(ent.features.get("automation_enabled")) and platform.flag(s, "automation"),
            "limits": ent.limits, "features": ent.features, "stripeMode": platform.settings.stripe_mode}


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
    if credits_used(s, workspace_id, period_key(sub, platform.now())) >= int(ent.limits["videos_per_month"]):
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


def conservative_spend(s: Session, platform: Platform, since: datetime | None, workspace_id: str | None = None) -> float:
    """For GUARDS only: an unknown cost counts as the per-video maximum (fail closed). Reports never use this number."""
    cap = float(platform.settings.platform_max_cost_per_video_usd)
    return round(sum((r.cost_usd if r.cost_usd is not None else cap) for r in _cost_rows(s, since, workspace_id)), 6)


def _period_start(sub: Subscription, now: datetime) -> datetime:
    start = _aware(sub.current_period_start)
    if start and sub.status not in ("trialing",):
        return start
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)   # same calendar month as period_key()


def workspace_spend_capped(s: Session, platform: Platform, workspace_id: str) -> bool:
    """Per-customer provider-cost cap for the billing period (plan limit max_spend_usd_per_month; absent or 0 = no extra cap).
    Fail closed like the platform guards: an unknown cost counts as the per-video maximum."""
    sub = subscription_for(s, workspace_id)
    limit = float(entitlements(platform, sub).limits.get("max_spend_usd_per_month") or 0)
    return bool(limit) and conservative_spend(s, platform, _period_start(sub, platform.now()), workspace_id) >= limit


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
    if job is not None and workspace_spend_capped(s, platform, job.workspace_id):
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


def job_period(s: Session, job_id: str) -> str | None:
    """A job's credit always belongs to the period of its FIRST reservation (retries never move it)."""
    return s.scalar(select(UsageLedger.period_key).where(UsageLedger.job_id == job_id, UsageLedger.event_type == "VIDEO_GENERATION_RESERVED")
                    .order_by(UsageLedger.id).limit(1))


def reserve_credit(s: Session, platform: Platform, job: GenerationJob) -> None:
    if job.credit_state in ("reserved", "committed"):
        return
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type="VIDEO_GENERATION_RESERVED",
           idempotency_key=f"reserve:{job.id}:{job.attempt_id}", reason="paid production starting", pkey=job_period(s, job.id))
    job.credit_state = "reserved"


def commit_credit(s: Session, platform: Platform, job: GenerationJob, reason: str) -> None:
    if job.credit_state != "reserved":
        return
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type="VIDEO_GENERATION_COMMITTED",
           idempotency_key=f"commit:{job.id}:{job.attempt_id}", reason=reason, pkey=job_period(s, job.id))
    job.credit_state = "committed"


def release_credit(s: Session, platform: Platform, job: GenerationJob, reason: str) -> None:
    if job.credit_state != "reserved":
        return
    ledger(s, platform, workspace_id=job.workspace_id, job_id=job.id, event_type="VIDEO_GENERATION_RELEASED",
           idempotency_key=f"release:{job.id}:{job.attempt_id}", reason=reason, pkey=job_period(s, job.id))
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

    def create_checkout_session(self, *, customer_id: str, price_id: str, workspace_id: str, success_url: str, cancel_url: str) -> str:
        return self._post("checkout/sessions", {"mode": "subscription", "customer": customer_id, "client_reference_id": workspace_id,
                                                "line_items": [{"price": price_id, "quantity": 1}], "success_url": success_url, "cancel_url": cancel_url,
                                                "metadata": {"workspace_id": workspace_id}, "subscription_data": {"metadata": {"workspace_id": workspace_id}}})["url"]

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

    def subscription_item(self, subscription_id: str) -> tuple[str, str]:
        """(item id, current price id) of a single-item subscription."""
        items = self._get(f"subscriptions/{subscription_id}")["items"]["data"]
        if len(items) != 1:
            raise StripeError("subscription has more than one item")
        return items[0]["id"], items[0]["price"]["id"]

    def create_plan_change_configuration(self, price_ids: list[str]) -> str:
        """A FaceFree-owned portal configuration with plan switching on (the account's default portal is left as it is)."""
        products = [{"product": self._get(f"prices/{p}")["product"], "prices": [p]} for p in price_ids]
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


def price_for_plan(platform: Platform, plan_key: str) -> str:
    price = platform.settings.stripe_prices.get(plan_key)
    plan = platform.plans.get(plan_key)
    if not plan or not plan.get("purchasable"):
        raise HTTPException(status_code=422, detail="Choose a plan that can be purchased.")
    if not price:
        raise HTTPException(status_code=503, detail="Billing for this plan is not configured yet.")
    return price


def plan_for_price(platform: Platform, price_id: str | None) -> str | None:
    return next((k for k, v in platform.settings.stripe_prices.items() if v == price_id), None)


MANAGED_STATUSES = ("active", "trialing", "past_due", "unpaid", "incomplete")


def start_checkout(s: Session, platform: Platform, *, workspace_id: str, email: str, plan_key: str) -> str:
    price = price_for_plan(platform, plan_key)
    sub = subscription_for(s, workspace_id)
    if sub.stripe_subscription_id and sub.status in MANAGED_STATUSES:
        # never a second Stripe subscription for one workspace: a plan change goes to Stripe's confirm-and-pay page for the existing one
        return plan_change_url(s, platform, sub, plan_key, price)
    if not sub.stripe_customer_id:
        sub.stripe_customer_id = platform.stripe.create_customer(email=email, workspace_id=workspace_id)
    base = platform.settings.public_base_url
    url = platform.stripe.create_checkout_session(customer_id=sub.stripe_customer_id, price_id=price, workspace_id=workspace_id,
                                                   success_url=f"{base}/app/settings/billing?checkout=success", cancel_url=f"{base}/app/settings/billing?checkout=cancel")
    audit(s, "billing.checkout_started", workspace_id=workspace_id, details={"plan": plan_key})
    return url


def plan_change_url(s: Session, platform: Platform, sub: Subscription, plan_key: str, price: str) -> str:
    """Stripe portal deep link (subscription_update_confirm): shows the new plan, the prorated amount due now and the card, and charges
    on confirm. The webhook then moves the workspace to the new plan as for any subscription update."""
    if sub.plan_key == plan_key:
        raise HTTPException(status_code=409, detail="You are already on this plan.")
    try:
        item_id, current = platform.stripe.subscription_item(sub.stripe_subscription_id)
        if current == price:
            raise HTTPException(status_code=409, detail="You are already on this plan.")
        prices = sorted(platform.settings.stripe_prices.values())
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
    audit(s, "billing.plan_change_started", workspace_id=sub.workspace_id, details={"from": sub.plan_key, "to": plan_key})
    return url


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
        plan = plan_for_price(platform, ((items[0] if items else {}).get("price") or {}).get("id")) if items else None
        new_status = "canceled" if etype == "customer.subscription.deleted" else str(obj.get("status") or sub.status)
        if new_status == "incomplete_expired":
            new_status = "expired"
        if new_status != sub.status:
            sub.status_changed_at = platform.now()
        sub.status = new_status
        if plan:
            sub.plan_key = plan
        sub.stripe_subscription_id = obj.get("id") or sub.stripe_subscription_id
        item0 = items[0] if items else {}  # API 2025-03-31.basil+ moved the billing period from the subscription onto its items
        sub.current_period_start = _dt(obj.get("current_period_start") or item0.get("current_period_start")) or sub.current_period_start
        sub.current_period_end = _dt(obj.get("current_period_end") or item0.get("current_period_end")) or sub.current_period_end
        sub.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
        if etype == "customer.subscription.deleted":
            sub.current_period_end = _dt(obj.get("ended_at")) or _dt(obj.get("canceled_at")) or platform.now()
        sub.last_event_created = created
        sub.updated_at = platform.now()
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
        status = "processed"
    s.add(WebhookEvent(id=eid, type=etype, created=created, status=status, detail=None if sub is not None else "no matching workspace"))
    if sub is not None:
        audit(s, f"billing.webhook.{etype}", workspace_id=sub.workspace_id, target_type="stripe_event", target_id=eid, details={"status": status})
    return status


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
