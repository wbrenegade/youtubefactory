"""Phase 26: profitability. Margin-safe plan caps, yearly plans with monthly allowances, one-off extra-video packs (bonus videos that
never expire), referral rewards on the friend's first paid invoice, studio upsell data and the operator business metrics."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from saas import billing as BL
from saas.billing import sign_test_payload
from saas.models import Subscription, Workspace
from tests.saas_helpers import PRICES, WEBHOOK_SECRET, SaasEnv

ANNUAL = {"starter": "price_test_starter_year", "creator": "price_test_creator_year", "pro": "price_test_pro_year"}
PACK = "price_test_pack_video5"


class GrowthEnv(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.env.settings.session_ttl_hours = self.env.settings.session_idle_hours = 24 * 400
        self.env.settings.stripe_annual_prices = dict(ANNUAL)
        self.env.settings.stripe_pack_prices = {"video5": PACK}
        self.c = self.env.signup("grow@example.com", workspace="Grow")
        self.ws = self.env.workspace_id(self.c)
        self.n = 0

    def tearDown(self) -> None:
        self.env.close()

    def hook(self, etype: str, obj: dict, client=None) -> dict:
        self.n += 1
        event = {"id": f"evt_grow_{self.n:05d}", "type": etype, "created": int(self.env.clock().timestamp()) + self.n, "livemode": False, "data": {"object": obj}}
        payload = json.dumps(event).encode()
        r = (client or self.c).post("/api/stripe/webhook", content=payload, headers={"Stripe-Signature": sign_test_payload(payload, WEBHOOK_SECRET),
                                                                                    "Content-Type": "application/json"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def sub(self, ws: str | None = None) -> Subscription:
        with self.env.platform.db.session() as s:
            return s.scalar(select(Subscription).where(Subscription.workspace_id == (ws or self.ws)))

    def use_monthly(self, n: int, ws: str | None = None) -> None:
        with self.env.platform.db.session() as s:
            for i in range(n):
                BL.ledger(s, self.env.platform, workspace_id=ws or self.ws, job_id=f"job-used-{i}", event_type="VIDEO_GENERATION_COMMITTED",
                          idempotency_key=f"used:{ws or self.ws}:{i}")

    def billing(self) -> dict:
        return self.c.get("/api/billing").json()


class PlanMarginTests(unittest.TestCase):
    def test_worst_case_allowance_fits_the_cap_and_the_cap_leaves_margin(self) -> None:
        plans = {p["key"]: p for p in json.loads(Path("saas/plans.json").read_text(encoding="utf-8"))["plans"]}
        for key in ("starter", "creator", "pro"):
            p = plans[key]
            lim = p["limits"]
            worst = lim["videos_per_month"] * 2.0 + lim["ai_clip_units_per_month"] * 0.56   # ~$2 per video, $0.56 per Kling clip
            self.assertLessEqual(worst, lim["max_spend_usd_per_month"], key)
            self.assertLessEqual(lim["max_spend_usd_per_month"], 0.72 * p["price_usd_month"], key)
            self.assertEqual(p["price_usd_year"], p["price_usd_month"] * 10, key)   # 2 months free
        self.assertEqual((plans["creator"]["limits"]["ai_clip_units_per_month"], plans["pro"]["limits"]["ai_clip_units_per_month"]), (12, 30))


class AnnualTests(GrowthEnv):
    def test_public_config_offers_yearly_prices_and_packs(self) -> None:
        cfg = self.c.get("/api/public/config").json()
        creator = next(p for p in cfg["plans"] if p["key"] == "creator")
        self.assertEqual((creator["annualDisplayPrice"], creator["annualCheckoutAvailable"]), ("$490/yr", True))
        self.assertEqual(cfg["packs"], [{"key": "video5", "name": "5 extra videos", "videos": 5, "displayPrice": "$15", "checkoutAvailable": True}])
        self.assertEqual(cfg["referralBonusVideos"], 3)

    def test_yearly_checkout_uses_the_annual_price(self) -> None:
        self.assertEqual(self.c.post("/api/billing/checkout", json={"plan": "creator", "interval": "year"}).status_code, 200)
        self.assertEqual(self.env.stripe.checkouts[-1]["price"], ANNUAL["creator"])
        self.assertEqual(self.c.post("/api/billing/checkout", json={"plan": "creator", "interval": "week"}).status_code, 422)
        self.env.settings.stripe_annual_prices = {}
        self.assertEqual(self.c.post("/api/billing/checkout", json={"plan": "creator", "interval": "year"}).status_code, 503)

    def test_yearly_subscription_keeps_monthly_allowances(self) -> None:
        start = self.env.clock()
        obj = {"id": "sub_year_1", "customer": "cus_test_0001", "status": "active", "metadata": {"workspace_id": self.ws},
               "items": {"data": [{"price": {"id": ANNUAL["starter"]}, "current_period_start": int(start.timestamp()),
                                   "current_period_end": int((start + timedelta(days=365)).timestamp())}]}}
        self.c.post("/api/billing/checkout", json={"plan": "starter", "interval": "year"})
        self.hook("customer.subscription.created", obj)
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.billing_interval), ("starter", "year"))
        self.use_monthly(4)
        self.assertEqual(self.billing()["videoCreditsRemaining"], 0)
        self.assertEqual(self.billing()["billingInterval"], "year")
        self.env.clock.advance(days=32)                       # next month of the same yearly period: a fresh allowance
        self.assertEqual(self.billing()["videoCreditsRemaining"], 4)

    def test_month_windows_inside_a_year(self) -> None:
        start = datetime(2026, 1, 31, 12, 0, tzinfo=timezone.utc)
        sub = Subscription(plan_key="starter", status="active", current_period_start=start, billing_interval="year")
        self.assertEqual(BL.period_key(sub, start + timedelta(days=5)), "2026-01-31T12:00")
        self.assertEqual(BL.period_key(sub, datetime(2026, 2, 28, 12, 0, tzinfo=timezone.utc)), "2026-02-28T12:00")
        self.assertEqual(BL.period_key(sub, datetime(2026, 2, 28, 11, 0, tzinfo=timezone.utc)), "2026-01-31T12:00")
        self.assertEqual(BL.period_key(sub, datetime(2026, 3, 31, 13, 0, tzinfo=timezone.utc)), "2026-03-31T12:00")
        self.assertEqual(BL.period_key(sub, datetime(2026, 12, 1, tzinfo=timezone.utc)), "2026-11-30T12:00")
        sub.billing_interval = None
        self.assertEqual(BL.period_key(sub, datetime(2026, 3, 5, tzinfo=timezone.utc)), "2026-01-31T12:00")   # monthly: Stripe's own period

    def test_switching_the_same_plan_to_yearly_is_a_plan_change(self) -> None:
        self.env.set_plan(self.ws, "creator", stripe_subscription_id="sub_test_m", stripe_customer_id="cus_x", billing_interval="month")
        self.env.stripe.subscription_prices["sub_test_m"] = PRICES["creator"]
        r = self.c.post("/api/billing/checkout", json={"plan": "creator", "interval": "year"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["url"].endswith("/confirm"))
        self.assertIn(ANNUAL["creator"], self.env.stripe.configurations[-1])
        self.assertEqual(self.c.post("/api/billing/checkout", json={"plan": "creator", "interval": "month"}).status_code, 409)


class PackTests(GrowthEnv):
    def paid_plan(self) -> None:
        self.env.set_plan(self.ws, "starter", current_period_start=self.env.clock())

    def pack_session(self, sid: str = "cs_pack_1", paid: str = "paid") -> dict:
        return {"id": sid, "object": "checkout.session", "mode": "payment", "payment_status": paid, "customer": "cus_test_0001",
                "client_reference_id": self.ws, "metadata": {"workspace_id": self.ws, "pack": "video5"}}

    def test_free_trial_cannot_buy_a_pack(self) -> None:
        r = self.c.post("/api/billing/packs/video5/checkout")
        self.assertEqual(r.status_code, 403)
        self.assertFalse(self.billing()["packs"][0]["purchasable"])

    def test_pack_checkout_is_a_one_time_payment(self) -> None:
        self.paid_plan()
        self.assertTrue(self.billing()["packs"][0]["purchasable"])
        r = self.c.post("/api/billing/packs/video5/checkout")
        self.assertEqual(r.status_code, 200, r.text)
        co = self.env.stripe.checkouts[-1]
        self.assertEqual((co["mode"], co["price"], co["metadata"]["pack"]), ("payment", PACK, "video5"))
        self.assertEqual(self.c.post("/api/billing/packs/nope/checkout").status_code, 404)

    def test_paid_webhook_adds_five_videos_once_and_never_touches_the_plan(self) -> None:
        self.paid_plan()
        self.c.post("/api/billing/packs/video5/checkout")
        self.assertEqual(self.hook("checkout.session.completed", self.pack_session())["status"], "processed")
        self.hook("checkout.session.completed", self.pack_session())            # Stripe retry with a new event id
        self.assertEqual(self.billing()["bonusVideos"], 5)
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.stripe_subscription_id), ("starter", None))

    def test_delayed_payment_adds_videos_when_it_succeeds(self) -> None:
        self.paid_plan()
        self.c.post("/api/billing/packs/video5/checkout")
        self.hook("checkout.session.completed", self.pack_session(paid="unpaid"))
        self.assertEqual(self.billing()["bonusVideos"], 0)
        self.hook("checkout.session.async_payment_succeeded", self.pack_session())
        self.assertEqual(self.billing()["bonusVideos"], 5)

    def test_bonus_videos_are_used_only_after_the_monthly_allowance(self) -> None:
        self.paid_plan()
        self.use_monthly(4)
        topic = self.c.post("/api/topics", json={"title": "Why do onions make you cry?"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": topic, "requestId": "gen-nobonus-1"})
        self.assertEqual(r.json()["detail"]["code"], "CREDITS")
        self.c.post("/api/billing/packs/video5/checkout")
        self.hook("checkout.session.completed", self.pack_session())
        self.env.ready_video(self.c, None, title="Why do onions make you cry?", approve=False)
        b = self.billing()
        self.assertEqual((b["videoCreditsUsed"], b["videoCreditsRemaining"], b["bonusVideos"]), (4, 0, 4))

    def test_bonus_videos_survive_the_monthly_reset(self) -> None:
        self.paid_plan()
        with self.env.platform.db.session() as s:
            BL.grant_bonus(s, self.env.platform, self.ws, 3, idempotency_key="test:bonus", reason="test")
        self.env.set_plan(self.ws, "starter", current_period_start=self.env.clock() + timedelta(days=31))
        self.assertEqual(self.billing()["bonusVideos"], 3)

    def test_bonus_videos_raise_the_spend_cap(self) -> None:
        self.paid_plan()
        with self.env.platform.db.session() as s:
            BL.ledger(s, self.env.platform, workspace_id=self.ws, event_type="PLATFORM_COST", unit="usd", cost_usd=10.0, idempotency_key="cost:1")
            self.assertTrue(BL.workspace_spend_capped(s, self.env.platform, self.ws))
            BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id="job-bonus", event_type="VIDEO_GENERATION_RESERVED",
                      idempotency_key="reserve:job-bonus:a", pkey=BL.BONUS)
            self.assertFalse(BL.workspace_spend_capped(s, self.env.platform, self.ws))


class ReferralTests(GrowthEnv):
    def friend(self, code: str, email: str = "friend@example.com"):
        c = self.env.signup(email, workspace="Friend", referral=code)
        return c, self.env.workspace_id(c)

    def subscribe(self, client, ws: str, n: int, *, amount: int = 1900) -> None:
        client.post("/api/billing/checkout", json={"plan": "starter"})
        cus = self.env.stripe.customers[-1]["id"]
        self.hook("checkout.session.completed", {"customer": cus, "subscription": f"sub_f{n}", "client_reference_id": ws, "metadata": {"workspace_id": ws}}, client)
        self.hook("invoice.paid", {"customer": cus, "subscription": f"sub_f{n}", "amount_paid": amount}, client)

    def test_link_and_reward_for_both_on_the_first_paid_invoice_only(self) -> None:
        ref = self.c.get("/api/referral").json()
        self.assertEqual(ref["link"], f"https://app.test/signup?ref={ref['code']}")
        self.assertEqual(self.c.get("/api/referral").json()["code"], ref["code"])   # stable
        fc, fws = self.friend(ref["code"].lower())
        with self.env.platform.db.session() as s:
            self.assertEqual(s.get(Workspace, fws).referred_by, self.ws)
        self.assertEqual(self.c.get("/api/referral").json()["friendsSignedUp"], 1)
        self.subscribe(fc, fws, 1)
        self.hook("invoice.paid", {"customer": self.env.stripe.customers[-1]["id"], "subscription": "sub_f1", "amount_paid": 1900}, fc)   # renewal
        self.assertEqual(fc.get("/api/billing").json()["bonusVideos"], 3)
        self.assertEqual(self.billing()["bonusVideos"], 3)
        self.assertEqual(self.c.get("/api/referral").json()["friendsRewarded"], 1)

    def test_free_invoice_and_unknown_code_give_nothing(self) -> None:
        _c, fws = self.friend("NOTACODE")
        with self.env.platform.db.session() as s:
            self.assertIsNone(s.get(Workspace, fws).referred_by)
        code = self.c.get("/api/referral").json()["code"]
        fc, fws2 = self.friend(code, "zero@example.com")
        self.subscribe(fc, fws2, 2, amount=0)
        self.assertEqual(self.billing()["bonusVideos"], 0)

    def test_referrer_rewards_are_capped(self) -> None:
        self.env.platform.referral = {"bonus_videos": 3, "max_rewards_per_referrer": 1}
        code = self.c.get("/api/referral").json()["code"]
        for i in range(2):
            fc, fws = self.friend(code, f"f{i}@example.com")
            self.subscribe(fc, fws, 10 + i)
            self.assertEqual(fc.get("/api/billing").json()["bonusVideos"], 3)   # the friend always gets theirs
        self.assertEqual(self.billing()["bonusVideos"], 3)


class StudioPromptTests(GrowthEnv):
    def test_billing_reports_what_the_prompts_need(self) -> None:
        b = self.billing()
        self.assertEqual((b["plan"], b["bonusVideos"], b["billingInterval"]), ("free_trial", 0, "month"))
        self.assertEqual(b["packs"][0]["videos"], 5)
        self.assertEqual(self.c.get("/api/workspace").json()["usage"]["bonusVideos"], 0)


class BusinessMetricsTests(GrowthEnv):
    def test_mrr_counts_yearly_as_a_twelfth_and_skips_grants(self) -> None:
        admin = self.env.admin()
        self.env.set_plan(self.ws, "creator", stripe_subscription_id="sub_m1", billing_interval="month")
        b2 = self.env.signup("yearly@example.com", workspace="Yearly")
        self.env.set_plan(self.env.workspace_id(b2), "pro", stripe_subscription_id="sub_y1", billing_interval="year")
        b3 = self.env.signup("granted@example.com", workspace="Granted")
        with self.env.platform.db.session() as s:
            BL.grant_plan(s, self.env.platform, self.env.workspace_id(b3), "pro")
            BL.grant_bonus(s, self.env.platform, self.ws, 5, idempotency_key="pack:cs_metric", reason="video pack video5")
            BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id="j1", event_type="PLATFORM_COST", unit="usd", cost_usd=4.0, idempotency_key="cost:m1")
        r = admin.get("/api/admin/business")
        self.assertEqual(r.status_code, 200, r.text)
        m = r.json()
        self.assertEqual(m["mrrUsd"], round(49 + 1290 / 12, 2))
        self.assertEqual((m["payingWorkspaces"], m["byPlan"]), (2, {"creator_monthly": 1, "pro_annual": 1}))
        self.assertEqual((m["packsSold30d"], m["packRevenue30dUsd"], m["providerCost30dUsd"], m["costPerVideo30dUsd"]), (1, 15.0, 4.0, 4.0))
        self.assertEqual(m["grossMargin30dUsd"], round(49 + 1290 / 12 + 15 - 4, 2))
        self.assertEqual(self.c.get("/api/admin/business").status_code, 404)   # admin routes are hidden from customers


if __name__ == "__main__":
    unittest.main()
