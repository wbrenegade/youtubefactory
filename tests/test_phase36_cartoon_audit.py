"""Cartoon Studio audit (2026-11-19): the add-on's own Stripe subscription ends with the plan and with the workspace, and an episode
that straddles the add-on's renewal counts in one billing period only."""

from __future__ import annotations

import unittest
import uuid
from datetime import timedelta

from sqlalchemy import select

import tests.test_phase25_cartoons as T25


class AddonEndsWithPlanTests(T25.CartoonEnv):
    sub_obj = T25.AddonStripeTests.sub_obj
    buy_plan = T25.AddonStripeTests.buy_plan
    buy_addon = T25.AddonStripeTests.buy_addon

    def setUp(self) -> None:
        super().setUp()
        self.buy_plan()
        self.buy_addon()
        self.hook("customer.subscription.created", self.sub_obj())
        self.assertTrue(self.c.get("/api/cartoons").json()["allowed"])

    def plan_obj(self, **kw) -> dict:
        start = self.env.clock()
        return {"id": "sub_plan_1", "customer": "cus_test_0001", "status": "active", "cancel_at_period_end": False,
                "items": {"data": [{"price": {"id": T25.PRICES["starter"]}, "current_period_start": int(start.timestamp()),
                                    "current_period_end": int((start + timedelta(days=30)).timestamp())}]},
                "metadata": {"workspace_id": self.ws}, **kw}

    def notes(self) -> list[str]:
        return [n["title"] for n in self.c.get("/api/notifications").json()]

    def test_canceling_the_plan_stops_the_addon_renewing_too(self) -> None:
        self.assertEqual(self.hook("customer.subscription.updated", self.plan_obj(cancel_at_period_end=True)).json()["status"], "processed")
        self.assertEqual(self.env.stripe.cancel_at_period_end, {"sub_addon_1": True})
        self.assertTrue(self.addon().cancel_at_period_end)
        self.assertIn("Cartoon Studio ends with your plan", self.notes())
        # still usable until the paid periods end
        self.assertTrue(self.c.get("/api/cartoons").json()["allowed"])
        # a repeat of the same state sends nothing more
        self.hook("customer.subscription.updated", self.plan_obj(cancel_at_period_end=True))
        self.assertEqual(self.env.stripe.canceled_now, [])

    def test_when_the_plan_ends_the_addon_ends_now(self) -> None:
        self.hook("customer.subscription.deleted", self.plan_obj(status="canceled", ended_at=int(self.env.clock().timestamp())))
        self.assertEqual(self.env.stripe.canceled_now, ["sub_addon_1"])
        self.assertEqual(self.addon().status, "canceled")
        self.assertFalse(self.c.get("/api/cartoons").json()["allowed"])

    def test_a_stripe_outage_never_breaks_the_webhook_and_alerts_the_operator(self) -> None:
        from saas.models import AuditEvent

        self.env.stripe.fail_cancel = True
        self.assertEqual(self.hook("customer.subscription.deleted", self.plan_obj(status="canceled")).json()["status"], "processed")
        self.assertEqual(self.plan_sub().status, "canceled")
        self.assertEqual(self.addon().status, "active")   # unchanged: the operator finishes it in the Dashboard
        with self.env.platform.db.session() as s:
            self.assertTrue(s.scalar(select(AuditEvent.id).where(AuditEvent.action == "billing.stripe_change_failed")))

    def test_plan_changes_between_paid_plans_leave_the_addon_alone(self) -> None:
        self.hook("customer.subscription.updated", self.plan_obj(items={"data": [{"price": {"id": T25.PRICES["creator"]}}]}))
        self.assertEqual((self.env.stripe.cancel_at_period_end, self.env.stripe.canceled_now), ({}, []))
        self.assertFalse(self.addon().cancel_at_period_end)

    def test_workspace_deletion_stops_renewals_and_cancel_restores_only_ours(self) -> None:
        r = self.c.post("/api/workspace/delete")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.env.stripe.cancel_at_period_end, {"sub_plan_1": True, "sub_addon_1": True})
        self.assertTrue(self.plan_sub().cancel_at_period_end and self.addon().cancel_at_period_end)
        self.assertEqual(self.c.post("/api/workspace/delete/cancel").status_code, 200)
        self.assertEqual(self.env.stripe.cancel_at_period_end, {"sub_plan_1": False, "sub_addon_1": False})
        self.assertFalse(self.plan_sub().cancel_at_period_end or self.addon().cancel_at_period_end)

    def test_deletion_cancel_keeps_a_renewal_the_customer_had_stopped(self) -> None:
        self.hook("customer.subscription.updated", {**self.sub_obj(), "cancel_at_period_end": True})   # customer stopped the add-on
        self.c.post("/api/workspace/delete")
        self.assertEqual(self.env.stripe.cancel_at_period_end, {"sub_plan_1": True})
        self.c.post("/api/workspace/delete/cancel")
        self.assertEqual(self.env.stripe.cancel_at_period_end, {"sub_plan_1": False})
        self.assertTrue(self.addon().cancel_at_period_end)

    def test_purge_ends_every_subscription_now(self) -> None:
        from saas import account as AC

        self.c.post("/api/workspace/delete")
        with self.env.platform.db.session() as s:
            counts = AC.purge_workspace(s, self.env.platform, self.ws)
        self.assertEqual(sorted(self.env.stripe.canceled_now), ["sub_addon_1", "sub_plan_1"])
        self.assertEqual(counts["stripe_subscriptions_ended"], 2)


class AllowancePeriodTests(T25.CartoonEnv):
    def test_an_episode_straddling_the_renewal_counts_once(self) -> None:
        from saas import billing as BL

        self.grant()
        with self.env.platform.db.session() as s:
            row = BL.addon_row(s, self.ws, "cartoons")
            row.granted, row.status = False, "active"
            row.current_period_start = self.env.clock()
        job = str(uuid.uuid4())
        with self.env.platform.db.session() as s:
            BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id=job, event_type="CARTOON_EPISODE_RESERVED", unit="episode", idempotency_key=f"r:{job}")
            self.assertEqual(BL.cartoon_allowance(s, self.env.platform, self.ws)["used"], 1)
        self.env.clock.advance(days=30, minutes=5)
        with self.env.platform.db.session() as s:   # the add-on renewed while the episode rendered
            BL.addon_row(s, self.ws, "cartoons").current_period_start = self.env.clock() - timedelta(minutes=4)
            BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id=job, event_type="CARTOON_EPISODE_COMMITTED", unit="episode", idempotency_key=f"c:{job}")
            self.assertEqual(BL.cartoon_allowance(s, self.env.platform, self.ws)["used"], 0)
            job2 = str(uuid.uuid4())
            BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id=job2, event_type="CARTOON_EPISODE_RESERVED", unit="episode", idempotency_key=f"r:{job2}")
            self.assertEqual(BL.cartoon_allowance(s, self.env.platform, self.ws)["used"], 1)


class SweepWorkTests(T25.CartoonEnv):
    def test_removes_finished_and_old_failed_episodes_and_deleted_workspaces_only(self) -> None:
        from pathlib import Path

        from saas.cartoons import STALE_WORK_DAYS, sweep_work
        from saas.models import GenerationJob, Workspace

        self.env.settings.work_root = str(Path(self.env.tmp.name) / "work")
        base = Path(self.env.settings.work_root).resolve() / "tenants"
        states = {"READY": None, "CANCELED": None, "FAILED": None, "RENDERING": None}
        with self.env.platform.db.session() as s:
            for st in list(states):
                j = GenerationJob(workspace_id=self.ws, kind="cartoon", state=st, idempotency_key=f"k-{st}", queued_at=self.env.clock(),
                                  updated_at=self.env.clock(), completed_stages=[])
                s.add(j)
                s.flush()
                states[st] = j.id
        for jid in [*states.values(), str(uuid.uuid4())]:
            (base / self.ws / "cartoons" / jid).mkdir(parents=True)
        (base / self.ws / "factory").mkdir(parents=True)
        gone = str(uuid.uuid4())
        (base / gone / "factory").mkdir(parents=True)
        self.assertEqual(sweep_work(self.env.platform), {"workspaces": 1, "episodes": 3})   # READY, CANCELED, and the job that no longer exists
        left = {p.name for p in (base / self.ws / "cartoons").iterdir()}
        self.assertEqual(left, {states["FAILED"], states["RENDERING"]})
        self.assertTrue((base / self.ws / "factory").is_dir())
        self.assertFalse((base / gone).exists())
        self.env.clock.advance(days=STALE_WORK_DAYS + 1)   # a failed episode is kept for Retry, then cleared
        self.assertEqual(sweep_work(self.env.platform)["episodes"], 1)
        self.assertEqual({p.name for p in (base / self.ws / "cartoons").iterdir()}, {states["RENDERING"]})
        with self.env.platform.db.session() as s:
            s.get(Workspace, self.ws).status = "deleted"
        sweep_work(self.env.platform)
        self.assertFalse((base / self.ws).exists())


class KidsCartoonMadeForKidsTests(unittest.TestCase):
    """A cartoon from a preschool or kids show is always declared made for kids, whatever the channel's default."""

    def setUp(self) -> None:
        from tests.saas_helpers import SaasEnv

        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.signup("kids@example.com", workspace="Kids")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.ch = self.env.add_channel(self.ws, "UCkidsXXXXXXXXXXXXXXXXXX")   # the channel default stays "not made for kids"
        self.video = self.env.ready_video(self.c, self.ch, title="Pip bakes a floating cake")

    def make_cartoon(self, audience: str) -> None:
        from saas.models import CartoonEpisode, CartoonShow

        with self.env.platform.db.session() as s:
            show = CartoonShow(workspace_id=self.ws, title="Pip", bible={"audience": audience, "characters": []})
            s.add(show)
            s.flush()
            s.add(CartoonEpisode(workspace_id=self.ws, show_id=show.id, video_id=self.video, description="A cake floats away."))

    def upload_status(self) -> dict:
        from saas.jobs import Worker

        r = self.c.post(f"/api/videos/{self.video}/publish", json={"title": "Pip bakes a floating cake", "visibility": "private", "requestId": "kids-pub-0001"})
        self.assertEqual(r.status_code, 202, r.text)
        Worker(self.env.platform, "w").run_once()
        return self.env.google.uploads[0]["metadata"]["status"]

    def test_kids_cartoon_is_uploaded_as_made_for_kids(self) -> None:
        self.make_cartoon("kids")
        self.assertIs(self.upload_status()["selfDeclaredMadeForKids"], True)

    def test_preschool_too_and_the_package_says_so(self) -> None:
        self.make_cartoon("preschool")
        p = self.c.get(f"/api/videos/{self.video}/package").json()
        self.assertTrue(p["madeForKids"])
        self.assertTrue(any("made for kids" in st for st in p["steps"]))
        self.assertFalse(any(st.startswith("Set the audience") for st in p["steps"]))

    def test_family_cartoons_and_other_videos_follow_the_channel(self) -> None:
        self.make_cartoon("family")
        self.assertFalse(self.c.get(f"/api/videos/{self.video}/package").json()["madeForKids"])
        self.assertIs(self.upload_status()["selfDeclaredMadeForKids"], False)

    def test_an_attempt_queued_before_the_rule_is_corrected_at_upload(self) -> None:
        from saas.jobs import Worker
        from saas.models import PublishAttempt

        r = self.c.post(f"/api/videos/{self.video}/publish", json={"title": "Pip bakes a floating cake", "visibility": "private", "requestId": "kids-pub-0002"})
        self.assertEqual(r.status_code, 202, r.text)
        with self.env.platform.db.session() as s:
            self.assertFalse(s.scalar(select(PublishAttempt)).request["madeForKids"])
        self.make_cartoon("kids")   # the show is now known to be for kids before the worker uploads
        Worker(self.env.platform, "w").run_once()
        self.assertIs(self.env.google.uploads[0]["metadata"]["status"]["selfDeclaredMadeForKids"], True)


if __name__ == "__main__":
    unittest.main()
