"""Phase 16: entitlements, credits and Stripe TEST-mode billing via signed webhook fixtures (no live Stripe calls)."""

from __future__ import annotations

import json
import time
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from tests.saas_helpers import PRICES, WEBHOOK_SECRET, SaasEnv
from saas.billing import HttpStripeGateway, StripeError, sign_test_payload
from saas.jobs import Worker
from saas.models import Subscription, WebhookEvent


class BillingBase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        # these tests move the clock by weeks; session expiry itself is covered in test_phase16_auth_security
        self.env.settings.session_ttl_hours = self.env.settings.session_idle_hours = 24 * 120
        self.c = self.env.signup("pay@example.com", workspace="Pay")
        self.ws = self.env.workspace_id(self.c)
        self.n = 0

    def tearDown(self) -> None:
        self.env.close()

    def sub(self) -> Subscription:
        with self.env.platform.db.session() as s:
            return s.scalar(select(Subscription).where(Subscription.workspace_id == self.ws))

    def hook(self, etype: str, obj: dict, *, created: int | None = None, eid: str | None = None, sig_secret: str = WEBHOOK_SECRET, raw: bytes | None = None):
        self.n += 1
        event = {"id": eid or f"evt_test_{self.n:05d}", "type": etype, "created": created or int(self.env.clock().timestamp()) + self.n, "livemode": False,
                 "data": {"object": obj}}
        payload = raw or json.dumps(event).encode()
        return self.c.post("/api/stripe/webhook", content=payload, headers={"Stripe-Signature": sign_test_payload(payload, sig_secret), "Content-Type": "application/json"})

    def subscription_obj(self, plan: str, status: str = "active", *, start: datetime | None = None, cancel_at_period_end: bool = False,
                         period_on_item: bool = False) -> dict:
        start = start or self.env.clock()
        period = {"current_period_start": int(start.timestamp()), "current_period_end": int((start + timedelta(days=30)).timestamp())}
        item = {"price": {"id": PRICES[plan]}, **(period if period_on_item else {})}  # period_on_item: Stripe API 2025-03-31.basil+ shape
        return {"id": "sub_test_1", "customer": "cus_test_0001", "status": status, "cancel_at_period_end": cancel_at_period_end,
                **({} if period_on_item else period), "items": {"data": [item]}, "metadata": {"workspace_id": self.ws}}

    def checkout(self, plan: str = "starter") -> None:
        self.assertTrue(self.c.post("/api/billing/checkout", json={"plan": plan}).json()["url"].startswith("https://checkout.stripe.test/"))
        self.assertEqual(self.hook("checkout.session.completed", {"customer": "cus_test_0001", "subscription": "sub_test_1",
                                                                  "client_reference_id": self.ws, "metadata": {"workspace_id": self.ws}}).json()["status"], "processed")


class EntitlementTests(BillingBase):
    def test_starter_channel_limit(self) -> None:
        self.env.set_plan(self.ws, "starter")
        self.env.add_channel(self.ws, "UCaaaaaaaaaaaaaaaaaaaaaa")
        r = self.c.post("/api/channels/connect")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "CHANNEL_LIMIT")

    def test_starter_monthly_videos(self) -> None:
        self.env.set_plan(self.ws, "starter")
        w = Worker(self.env.platform, "w")
        for i in range(4):
            t = self.c.post("/api/topics", json={"title": f"Starter topic number {i} about clouds"}).json()["id"]
            self.assertEqual(self.c.post("/api/generate", json={"topicId": t, "requestId": f"starter-{i:04d}"}).status_code, 202)
            w.run_once()
        t = self.c.post("/api/topics", json={"title": "Fifth starter topic about rain"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": t, "requestId": "starter-0005"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "CREDITS")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsRemaining"], 0)

    def test_automation_unavailable_when_plan_forbids_it(self) -> None:
        self.env.set_plan(self.ws, "starter")
        ch = self.env.add_channel(self.ws)
        r = self.c.post("/api/automation", json={"channelId": ch, "name": "Nope"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "PLAN")
        self.assertFalse(self.c.get("/api/billing").json()["automationAvailable"])

    def test_automation_defaults_off(self) -> None:
        self.env.set_plan(self.ws, "creator")
        ch = self.env.add_channel(self.ws)
        p = self.c.post("/api/automation", json={"channelId": ch, "name": "Weekly"}).json()
        self.assertFalse(p["enabled"])

    def test_expired_cannot_generate_but_videos_stay_viewable(self) -> None:
        self.env.set_plan(self.ws, "creator")
        t = self.c.post("/api/topics", json={"title": "A video made before expiry about stars"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": t, "requestId": "pre-expiry-1"})
        Worker(self.env.platform, "w").run_once()
        self.env.set_plan(self.ws, "creator", status="canceled", current_period_end=self.env.clock() - timedelta(days=1))
        t2 = self.c.post("/api/topics", json={"title": "A video after expiry about planets"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": t2, "requestId": "post-expiry-1"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "SUBSCRIPTION")
        v = self.c.get("/api/videos").json()[0]
        self.assertEqual(v["status"], "ready")
        self.assertEqual(self.c.get(v["videoUrl"]).status_code, 200)   # existing work remains accessible/exportable

    def test_browser_cannot_set_plan_or_status(self) -> None:
        self.assertEqual(self.c.post("/api/billing", json={"plan": "pro", "status": "active"}).status_code, 405)
        r = self.c.post("/api/billing/checkout", json={"plan": "free_trial"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.sub().plan_key, "free_trial")


class WebhookTests(BillingBase):
    def test_checkout_completion_and_activation(self) -> None:
        self.checkout("starter")
        self.assertEqual(self.sub().stripe_customer_id, "cus_test_0001")
        self.assertEqual(self.sub().plan_key, "free_trial")    # not activated by checkout alone or by the browser
        self.hook("customer.subscription.created", self.subscription_obj("starter"))
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.status), ("starter", "active"))
        bill = self.c.get("/api/billing").json()
        self.assertEqual(bill["videoCreditsTotal"], 4)
        self.assertEqual(bill["stripeMode"], "NOT CONFIGURED")

    def test_renewal_resets_period_credits(self) -> None:
        self.checkout("starter")
        self.hook("customer.subscription.created", self.subscription_obj("starter"))
        t = self.c.post("/api/topics", json={"title": "Renewal topic about wind turbines"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": t, "requestId": "renew-0001"})
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 1)
        self.env.clock.advance(days=31)
        self.hook("customer.subscription.updated", self.subscription_obj("starter", start=self.env.clock()))
        self.hook("invoice.paid", {"customer": "cus_test_0001", "subscription": "sub_test_1"})
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)

    def test_renewal_with_period_on_subscription_item(self) -> None:
        self.checkout("starter")
        self.hook("customer.subscription.created", self.subscription_obj("starter", period_on_item=True))
        self.assertIsNotNone(self.sub().current_period_end)
        t = self.c.post("/api/topics", json={"title": "Renewal topic about tidal power"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": t, "requestId": "renew-item-0001"})
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 1)
        self.env.clock.advance(days=31)
        self.hook("customer.subscription.updated", self.subscription_obj("starter", start=self.env.clock(), period_on_item=True))
        self.hook("invoice.paid", {"customer": "cus_test_0001", "subscription": "sub_test_1"})
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)

    def test_upgrade_and_downgrade(self) -> None:
        self.checkout("starter")
        self.hook("customer.subscription.created", self.subscription_obj("starter"))
        self.hook("customer.subscription.updated", self.subscription_obj("pro"))
        self.assertEqual(self.sub().plan_key, "pro")
        self.assertEqual(self.c.get("/api/billing").json()["channelLimit"], 5)
        self.hook("customer.subscription.updated", self.subscription_obj("starter"))
        self.assertEqual(self.sub().plan_key, "starter")

    def test_scheduled_and_immediate_cancellation(self) -> None:
        self.checkout("creator")
        self.hook("customer.subscription.created", self.subscription_obj("creator"))
        self.hook("customer.subscription.updated", self.subscription_obj("creator", cancel_at_period_end=True))
        bill = self.c.get("/api/billing").json()
        self.assertTrue(bill["cancelAtPeriodEnd"])
        self.assertTrue(bill["access"]["canGenerate"])          # still active until period end
        self.hook("customer.subscription.deleted", {**self.subscription_obj("creator", status="canceled"), "ended_at": int(self.env.clock().timestamp())})
        self.assertEqual(self.sub().status, "canceled")
        self.assertFalse(self.c.get("/api/billing").json()["access"]["canGenerate"])

    def test_payment_failure_grace_and_recovery(self) -> None:
        self.checkout("creator")
        self.hook("customer.subscription.created", self.subscription_obj("creator"))
        self.hook("invoice.payment_failed", {"customer": "cus_test_0001", "subscription": "sub_test_1"})
        self.assertEqual(self.sub().status, "past_due")
        self.assertEqual(self.c.get("/api/billing").json()["access"]["level"], "grace")
        self.assertTrue(any(n["kind"] == "billing_problem" for n in self.c.get("/api/notifications").json()))
        self.env.clock.advance(days=self.env.settings.past_due_grace_days + 1)
        self.assertEqual(self.c.get("/api/billing").json()["access"]["level"], "read_only")
        self.hook("invoice.paid", {"customer": "cus_test_0001", "subscription": "sub_test_1"})
        self.assertEqual(self.sub().status, "active")

    def test_duplicate_and_out_of_order_webhooks(self) -> None:
        self.checkout("starter")
        later = int(self.env.clock().timestamp()) + 1000
        self.assertEqual(self.hook("customer.subscription.updated", self.subscription_obj("pro"), created=later, eid="evt_new").json()["status"], "processed")
        self.assertEqual(self.hook("customer.subscription.updated", self.subscription_obj("pro"), created=later, eid="evt_new").json()["status"], "duplicate")
        stale = self.hook("customer.subscription.created", self.subscription_obj("starter"), created=later - 500, eid="evt_old")
        self.assertEqual(stale.json()["status"], "stale")
        self.assertEqual(self.sub().plan_key, "pro")        # an older event never overwrites newer state
        with self.env.platform.db.session() as s:
            self.assertEqual(s.get(WebhookEvent, "evt_old").status, "stale")

    def test_invalid_signature_and_live_refusal(self) -> None:
        self.assertEqual(self.hook("customer.subscription.created", self.subscription_obj("pro"), sig_secret="whsec_wrong_" + "y" * 20).status_code, 400)
        payload = b'{"id":"evt_x","type":"invoice.paid","created":1}'
        r = self.c.post("/api/stripe/webhook", content=payload, headers={"Stripe-Signature": f"t={int(time.time()) - 3600},v1=" + "0" * 64})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.sub().plan_key, "free_trial")
        n = self.n + 1
        live = {"id": "evt_live", "type": "customer.subscription.created", "created": int(time.time()), "livemode": True,
                "data": {"object": self.subscription_obj("pro")}}
        body = json.dumps(live).encode()
        r = self.c.post("/api/stripe/webhook", content=body, headers={"Stripe-Signature": sign_test_payload(body, WEBHOOK_SECRET)})
        self.assertEqual(r.json()["status"], "ignored")
        self.assertEqual(self.sub().plan_key, "free_trial")
        with self.assertRaises(StripeError):
            HttpStripeGateway("sk_live_" + "z" * 24)

    def test_portal_session(self) -> None:
        self.assertEqual(self.c.post("/api/billing/portal").status_code, 409)   # no billing account yet
        self.checkout("starter")
        self.assertEqual(self.c.post("/api/billing/portal").json()["url"], "https://billing.stripe.test/p/cus_test_0001")


if __name__ == "__main__":
    unittest.main()
