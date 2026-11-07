"""Operator-granted plans: grant-plan gives a workspace a plan without Stripe, and Stripe webhooks leave it alone."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests.test_phase16_billing import BillingBase
from saas.billing import grant_plan, remove_grant


class PlanGrantTests(BillingBase):
    def grant(self, plan: str = "pro") -> None:
        with self.env.platform.db.session() as s:
            grant_plan(s, self.env.platform, self.ws, plan)

    def test_grant_unlocks_the_plan(self) -> None:
        self.grant()
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.status), ("pro", "active"))
        usage = self.c.get("/api/billing").json()
        self.assertEqual(usage["plan"], "pro")
        self.assertTrue(all(usage["features"].values()))
        self.assertTrue(usage["access"]["canGenerate"])

    def test_stripe_events_do_not_undo_a_grant(self) -> None:
        self.checkout("starter")
        self.hook("customer.subscription.updated", self.subscription_obj("starter"))
        self.grant()
        r = self.hook("customer.subscription.updated", self.subscription_obj("starter"))
        self.assertEqual(r.json()["status"], "ignored")
        self.hook("customer.subscription.deleted", self.subscription_obj("starter", "canceled"))
        self.hook("invoice.payment_failed", {"customer": "cus_test_0001", "metadata": {"workspace_id": self.ws}})
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.status), ("pro", "active"))

    def test_removing_the_grant_hands_control_back(self) -> None:
        self.grant()
        with self.env.platform.db.session() as s:
            self.assertTrue(remove_grant(s, self.env.platform, self.ws))
            self.assertFalse(remove_grant(s, self.env.platform, self.ws))
        sub = self.sub()
        self.assertEqual((sub.plan_key, sub.status), ("free_trial", "trialing"))  # no Stripe subscription: back to the trial

    def test_unknown_plan_refused(self) -> None:
        with self.env.platform.db.session() as s, self.assertRaises(ValueError):
            grant_plan(s, self.env.platform, self.ws, "unlimited")

    def test_cli_grant_plan(self) -> None:
        from saas.tools import admin

        out = io.StringIO()
        with mock.patch("saas.tools.admin.build_platform", return_value=self.env.platform), redirect_stdout(out):
            self.assertEqual(admin.main(["grant-plan", "--email", "pay@example.com", "--plan", "pro"]), 0)
            self.assertEqual(admin.main(["grant-plan", "--email", "nobody@example.com", "--plan", "pro"]), 2)
        self.assertIn('"plan": "pro"', out.getvalue())
        self.assertEqual(self.sub().plan_key, "pro")


if __name__ == "__main__":
    unittest.main()
