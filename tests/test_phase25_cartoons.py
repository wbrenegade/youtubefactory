"""Phase 25: Cartoon Studio add-on (vendored 2D cartoon renderer) sold on its own Stripe subscription, with a monthly episode
allowance, a per-workspace spend cap, a daily platform episode cap, one render at a time, and Kokoro voices only."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from sqlalchemy import select

from saas.billing import sign_test_payload
from tests.saas_helpers import PRICES, WEBHOOK_SECRET, SaasEnv

ADDON_PRICE = "price_test_addon_cartoons"
SHOW = {"title": "Pip and Bolt", "concept": "A nervous robot and a confident fox run a tiny bakery that gets very strange orders.",
        "audience": "family", "tone": ["comedic"],
        "characters": [{"name": "Pip", "description": "a nervous robot, he worries"}, {"name": "Bolt", "description": "a confident fox, she runs the shop"}]}


class CartoonEnv(unittest.TestCase):
    """A workspace on Starter with the cartoons flag on, the add-on price configured and a daily platform cap of 50 episodes."""

    flags = {"cartoons": True}

    def setUp(self) -> None:
        self.env = SaasEnv(flags=self.flags)
        self.env.settings.session_ttl_hours = self.env.settings.session_idle_hours = 24 * 120
        self.env.settings.stripe_addon_prices = {"cartoons": ADDON_PRICE}
        self.env.settings.platform_max_cartoon_episodes_per_day = 50
        self.c = self.env.signup("toons@example.com", workspace="Toons")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "starter")
        self.n = 0

    def tearDown(self) -> None:
        self.env.close()

    def grant(self) -> None:
        from saas import billing as BL

        with self.env.platform.db.session() as s:
            BL.grant_addon(s, self.env.platform, self.ws, "cartoons")

    def hook(self, etype: str, obj: dict, *, created: int | None = None) -> Any:
        self.n += 1
        event = {"id": f"evt_toon_{self.n:05d}", "type": etype, "created": created or int(self.env.clock().timestamp()) + self.n, "livemode": False,
                 "data": {"object": obj}}
        payload = json.dumps(event).encode()
        return self.c.post("/api/stripe/webhook", content=payload, headers={"Stripe-Signature": sign_test_payload(payload, WEBHOOK_SECRET),
                                                                             "Content-Type": "application/json"})

    def addon(self) -> Any:
        from saas import billing as BL

        with self.env.platform.db.session() as s:
            return BL.addon_row(s, self.ws, "cartoons")

    def plan_sub(self) -> Any:
        from saas.models import Subscription

        with self.env.platform.db.session() as s:
            return s.scalar(select(Subscription).where(Subscription.workspace_id == self.ws))

    def show(self) -> str:
        r = self.c.post("/api/cartoons/shows", json=SHOW)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def episode(self, show_id: str, rid: str, **kw: Any) -> Any:
        return self.c.post(f"/api/cartoons/shows/{show_id}/episodes", json={"description": "A customer orders a cake that floats.", "requestId": rid, **kw})


class PlanAndConfigTests(unittest.TestCase):
    def test_addon_definition(self) -> None:
        data = json.loads(Path("saas/plans.json").read_text(encoding="utf-8"))
        addon = {a["key"]: a for a in data["addons"]}["cartoons"]
        self.assertEqual(addon["display_price"], "$15/mo")
        self.assertEqual(addon["limits"], {"cartoon_episodes_per_month": 10, "max_spend_usd_per_month": 5})
        self.assertEqual(addon["eligible_plans"], ["starter", "creator", "pro"])
        self.assertEqual(addon["flag"], "cartoons")
        self.assertNotIn("cartoons", {k for p in data["plans"] for k in p["features"]})   # never part of a plan

    def test_off_by_default_and_fail_closed(self) -> None:
        from saas.config import DEFAULT_FLAGS, load_settings

        self.assertIs(DEFAULT_FLAGS["cartoons"], False)
        st = load_settings({})
        self.assertFalse(st.flags["cartoons"])
        self.assertEqual((st.platform_max_cartoon_episodes_per_day, st.platform_max_concurrent_cartoons, st.stripe_addon_prices), (0, 1, {}))
        st = load_settings({"FEATURE_CARTOONS": "true", "YTF_STRIPE_PRICE_ADDON_CARTOONS": "price_x", "PLATFORM_MAX_CARTOON_EPISODES_PER_DAY": "12",
                            "PLATFORM_MAX_CONCURRENT_CARTOONS": "0"})
        self.assertTrue(st.flags["cartoons"])
        self.assertEqual((st.platform_max_cartoon_episodes_per_day, st.platform_max_concurrent_cartoons, st.stripe_addon_prices), (12, 1, {"cartoons": "price_x"}))


class EntitlementTests(CartoonEnv):
    def decide(self) -> Any:
        from saas import billing as BL

        with self.env.platform.db.session() as s:
            return BL.can_use_cartoons(s, self.env.platform, self.ws)

    def test_flag_off(self) -> None:
        self.grant()
        self.env.platform.settings.flags["cartoons"] = False
        self.assertEqual(self.decide().code, "FEATURE_OFF")
        self.assertEqual(self.c.post("/api/billing/addons/cartoons/checkout").status_code, 403)
        self.assertEqual(self.c.get("/api/public/config").json()["addons"], [])   # not advertised while off
        self.env.platform.settings.flags["cartoons"] = True
        self.assertEqual([a["displayPrice"] for a in self.c.get("/api/public/config").json()["addons"]], ["$15/mo"])

    def test_free_trial_cannot_have_it(self) -> None:
        self.env.set_plan(self.ws, "free_trial", status="trialing")
        self.grant()
        self.assertEqual(self.decide().code, "PLAN")
        self.assertEqual(self.c.post("/api/billing/addons/cartoons/checkout").json()["detail"]["code"], "PLAN")

    def test_plan_alone_is_not_enough(self) -> None:
        self.env.set_plan(self.ws, "pro")
        d = self.decide()
        self.assertEqual(d.code, "ADDON")
        body = self.c.get("/api/cartoons").json()
        self.assertFalse(body["allowed"])
        self.assertEqual((body["addon"]["displayPrice"], body["addon"]["active"], body["addon"]["purchasable"]), ("$15/mo", False, True))
        self.assertIn("af_heart", body["options"]["voices"]["female"])
        self.assertEqual(body["options"]["lengths"], ["short", "standard"])
        self.assertEqual(self.c.post("/api/cartoons/shows", json=SHOW).status_code, 403)

    def test_granted_addon_on_a_paid_plan(self) -> None:
        self.grant()
        self.assertTrue(self.decide().ok)
        self.assertEqual(self.c.get("/api/cartoons").json()["allowance"], {"limit": 10, "used": 0, "remaining": 10})
        self.env.set_plan(self.ws, "starter", status="unpaid")
        self.assertEqual(self.decide().code, "SUBSCRIPTION")

    def test_canceled_addon_lasts_until_the_period_ends(self) -> None:
        from saas import billing as BL

        with self.env.platform.db.session() as s:
            row = BL._addon_row_for_update(s, self.env.platform, self.ws, "cartoons")
            row.status, row.current_period_end = "canceled", self.env.clock() + timedelta(days=3)
        self.assertTrue(self.decide().ok)
        self.env.clock.advance(days=4)
        self.assertEqual(self.decide().code, "ADDON")

    def test_billing_summary_lists_the_addon(self) -> None:
        body = self.c.get("/api/billing").json()
        self.assertEqual([a["key"] for a in body["addons"]], ["cartoons"])
        self.assertEqual(body["cartoonEpisodes"]["limit"], 10)


class AddonStripeTests(CartoonEnv):
    def sub_obj(self, *, status: str = "active", sid: str = "sub_addon_1", price: str = ADDON_PRICE, meta: dict | None = None) -> dict:
        start = self.env.clock()
        return {"id": sid, "customer": "cus_test_0001", "status": status, "cancel_at_period_end": False,
                "items": {"data": [{"price": {"id": price}, "current_period_start": int(start.timestamp()),
                                    "current_period_end": int((start + timedelta(days=30)).timestamp())}]},
                "metadata": {"workspace_id": self.ws, **(meta or {})}}

    def buy_plan(self) -> None:
        self.assertTrue(self.c.post("/api/billing/checkout", json={"plan": "starter"}).json()["url"].startswith("https://checkout.stripe.test/"))
        self.hook("checkout.session.completed", {"customer": "cus_test_0001", "subscription": "sub_plan_1", "client_reference_id": self.ws,
                                                 "metadata": {"workspace_id": self.ws}})
        plan = {"id": "sub_plan_1", "customer": "cus_test_0001", "status": "active", "items": {"data": [{"price": {"id": PRICES["starter"]}}]},
                "metadata": {"workspace_id": self.ws}}
        self.assertEqual(self.hook("customer.subscription.created", plan).json()["status"], "processed")

    def buy_addon(self) -> None:
        r = self.c.post("/api/billing/addons/cartoons/checkout")
        self.assertEqual(r.status_code, 200, r.text)
        co = self.env.stripe.checkouts[-1]
        self.assertEqual((co["price"], co["metadata"], co["customer"]), (ADDON_PRICE, {"addon": "cartoons"}, "cus_test_0001"))
        self.assertIn("addon=cartoons", co["success_url"])
        self.assertEqual(self.hook("checkout.session.completed", {"customer": "cus_test_0001", "subscription": "sub_addon_1", "client_reference_id": self.ws,
                                                                  "metadata": {"workspace_id": self.ws, "addon": "cartoons"}}).json()["status"], "processed")

    def test_addon_has_its_own_subscription_and_never_touches_the_plan(self) -> None:
        self.buy_plan()
        self.buy_addon()
        self.assertEqual(self.plan_sub().stripe_subscription_id, "sub_plan_1")
        self.assertEqual(self.addon().stripe_subscription_id, "sub_addon_1")
        self.assertEqual(self.hook("customer.subscription.created", self.sub_obj()).json()["status"], "processed")
        sub, row = self.plan_sub(), self.addon()
        self.assertEqual((sub.plan_key, sub.status, sub.stripe_subscription_id), ("starter", "active", "sub_plan_1"))
        self.assertEqual(row.status, "active")
        self.assertIsNotNone(row.current_period_end)
        self.assertTrue(self.c.get("/api/cartoons").json()["allowed"])
        # a payment problem on the add-on never puts the PLAN into past_due
        self.hook("invoice.payment_failed", {"customer": "cus_test_0001", "parent": {"subscription_details": {"subscription": "sub_addon_1"}}})
        self.assertEqual((self.plan_sub().status, self.addon().status), ("active", "past_due"))
        self.hook("invoice.paid", {"customer": "cus_test_0001", "subscription": "sub_addon_1"})
        self.assertEqual(self.addon().status, "active")
        # canceling the add-on keeps the plan
        self.hook("customer.subscription.deleted", {**self.sub_obj(status="canceled"), "ended_at": int(self.env.clock().timestamp())})
        self.assertEqual((self.plan_sub().status, self.addon().status), ("active", "canceled"))
        self.assertEqual(self.c.get("/api/cartoons").json()["code"], "ADDON")
        # and plan events still change the plan
        self.hook("invoice.payment_failed", {"customer": "cus_test_0001", "subscription": "sub_plan_1"})
        self.assertEqual(self.plan_sub().status, "past_due")

    def test_addon_recognized_by_price_without_metadata(self) -> None:
        self.buy_plan()
        self.hook("customer.subscription.created", {**self.sub_obj(sid="sub_addon_9"), "metadata": {"workspace_id": self.ws}})
        self.assertEqual((self.addon().status, self.addon().stripe_subscription_id, self.plan_sub().stripe_subscription_id),
                         ("active", "sub_addon_9", "sub_plan_1"))

    def test_checkout_refusals(self) -> None:
        self.env.settings.stripe_addon_prices = {}
        self.assertEqual(self.c.post("/api/billing/addons/cartoons/checkout").status_code, 503)
        self.env.settings.stripe_addon_prices = {"cartoons": ADDON_PRICE}
        self.assertEqual(self.c.post("/api/billing/addons/nope/checkout").status_code, 404)
        self.buy_plan()
        self.buy_addon()
        self.hook("customer.subscription.created", self.sub_obj())
        self.assertEqual(self.c.post("/api/billing/addons/cartoons/checkout").status_code, 409)

    def test_stale_addon_events_are_ignored(self) -> None:
        self.buy_plan()
        t = int(self.env.clock().timestamp()) + 1000
        self.hook("customer.subscription.updated", self.sub_obj(status="past_due"), created=t)
        self.assertEqual(self.hook("customer.subscription.updated", self.sub_obj(status="active"), created=t - 10).json()["status"], "stale")
        self.assertEqual(self.addon().status, "past_due")

    def test_granted_addon_ignores_stripe_and_plan_grant_does_not_block_addon_events(self) -> None:
        from saas import billing as BL

        self.buy_plan()
        self.grant()
        self.assertEqual(self.hook("customer.subscription.created", self.sub_obj(status="canceled")).json()["status"], "ignored")
        self.assertEqual(self.addon().status, "active")
        with self.env.platform.db.session() as s:
            self.assertTrue(BL.remove_addon_grant(s, self.env.platform, self.ws, "cartoons"))
            BL.grant_plan(s, self.env.platform, self.ws, "pro")
        self.assertEqual(self.hook("customer.subscription.updated", self.sub_obj(status="active")).json()["status"], "processed")
        self.assertEqual(self.plan_sub().plan_key, "pro")   # the plan grant is untouched by the add-on event


class EpisodeTests(CartoonEnv):
    def setUp(self) -> None:
        super().setUp()
        self.grant()
        from saas.jobs import FakeEngine

        self.fake = FakeEngine(Path(self.env.tmp.name) / "toon-engine", cost_per_paid_stage=0.0)
        self.env.platform.cartoon_engine_factory = lambda: self.fake

    def ledger_types(self) -> list[str]:
        from saas.models import UsageLedger

        with self.env.platform.db.session() as s:
            return list(s.scalars(select(UsageLedger.event_type).where(UsageLedger.workspace_id == self.ws).order_by(UsageLedger.id)))

    def test_show_gets_a_designed_cast_with_kokoro_voices(self) -> None:
        sid = self.show()
        body = self.c.get(f"/api/cartoons/shows/{sid}").json()
        voices = [c["voice"] for c in body["characters"]]
        self.assertTrue(all(v.startswith("kokoro:") for v in voices), voices)
        self.assertEqual(len(set(voices)), 2)
        self.assertEqual({c["look"]["species"] for c in body["characters"]}, {"robot", "fox"})
        self.assertEqual(self.c.post("/api/cartoons/shows", json={**SHOW, "characters": []}).status_code, 422)
        r = self.c.put(f"/api/cartoons/shows/{sid}", json={**SHOW, "characters": [{"name": "Pip", "voice": "piper:en_US-ryan-medium"}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["characters"][0]["voice"].startswith("kokoro:"))

    def test_episode_uses_the_addon_allowance_not_a_video_credit(self) -> None:
        from saas.jobs import Worker

        sid = self.show()
        r = self.episode(sid, "ep-1", length="short")
        self.assertEqual(r.status_code, 202, r.text)
        job = r.json()
        self.assertEqual(job["kind"], "cartoon")
        self.assertEqual(self.episode(sid, "ep-1").json()["id"], job["id"])   # idempotent
        Worker(self.env.platform, "w-toon").run_once()
        v = self.c.get(f"/api/videos/{job['videoId']}").json()
        self.assertEqual(v["status"], "ready")
        types = self.ledger_types()
        self.assertIn("CARTOON_EPISODE_RESERVED", types)
        self.assertIn("CARTOON_EPISODE_COMMITTED", types)
        self.assertFalse([t for t in types if t.startswith("VIDEO_GENERATION")])
        billing = self.c.get("/api/billing").json()
        self.assertEqual((billing["videoCreditsUsed"], billing["cartoonEpisodes"]["used"]), (0, 1))
        ep = self.c.get(f"/api/cartoons/shows/{sid}").json()["episodes"][0]
        self.assertEqual((ep["videoId"], ep["jobId"], ep["length"]), (job["videoId"], job["id"], "short"))

    def test_allowance_counts_queued_episodes_and_runs_out(self) -> None:
        from saas import billing as BL
        from saas.models import GenerationJob

        sid = self.show()
        with self.env.platform.db.session() as s:
            for i in range(9):   # as in production: every committed episode was reserved first
                BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id=f"old-{i}", event_type="CARTOON_EPISODE_RESERVED", idempotency_key=f"oldr{i}")
                BL.ledger(s, self.env.platform, workspace_id=self.ws, job_id=f"old-{i}", event_type="CARTOON_EPISODE_COMMITTED", idempotency_key=f"old{i}")
        self.assertEqual(self.episode(sid, "ep-a").status_code, 202)
        r = self.episode(sid, "ep-b")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "CREDITS"))
        # canceling before it starts returns nothing (it never reserved) and frees the slot
        jid = self.c.get("/api/jobs").json()[0]["id"]
        self.assertEqual(self.c.post(f"/api/jobs/{jid}/cancel").status_code, 200)
        self.assertEqual(self.episode(sid, "ep-c").status_code, 202)
        with self.env.platform.db.session() as s:
            self.assertEqual(s.scalar(select(GenerationJob.credit_state).where(GenerationJob.id == jid)), "none")

    def test_daily_platform_cap_is_fail_closed(self) -> None:
        sid = self.show()
        self.env.settings.platform_max_cartoon_episodes_per_day = 0
        r = self.episode(sid, "ep-cap")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "PLATFORM_CAP"))

    def test_spend_cap_is_separate_from_the_plan_cap(self) -> None:
        from saas import billing as BL

        sid = self.show()
        with self.env.platform.db.session() as s:
            BL.ledger(s, self.env.platform, workspace_id=self.ws, event_type="PLATFORM_COST", unit="usd", quantity=5.0, cost_usd=5.0, idempotency_key="toon-cost")
            from saas.models import UsageLedger

            s.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == "toon-cost")).cost_breakdown = {"cartoon_script": 5.0}
        r = self.episode(sid, "ep-spend")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "SPEND_CAP"))
        with self.env.platform.db.session() as s:   # Starter's plan cap is $10: the $5 of cartoon cost does not count toward it
            self.assertFalse(BL.workspace_spend_capped(s, self.env.platform, self.ws))
            self.assertEqual(BL.cartoon_spend(s, self.env.platform, self.ws, None), 5.0)

    def test_one_cartoon_render_at_a_time(self) -> None:
        from saas.jobs import DBJobQueue
        from saas.models import GenerationJob

        self.env.set_plan(self.ws, "pro")   # 3 concurrent jobs on the plan
        sid = self.show()
        a, b = self.episode(sid, "ep-1").json()["id"], self.episode(sid, "ep-2").json()["id"]
        q = DBJobQueue(self.env.platform)
        first = q.claim("w1")[0]
        self.assertIn(first, (a, b))
        self.assertIsNone(q.claim("w2"))
        with self.env.platform.db.session() as s:
            s.get(GenerationJob, first).state = "READY"
        self.assertEqual(q.claim("w2")[0], b if first == a else a)

    def test_drop_returns_the_episode(self) -> None:
        from saas.jobs import Worker

        sid = self.show()
        self.fake.fail_at, self.fake.error = "VISUALS", RuntimeError("boom")   # after the paid stages: NEEDS_ATTENTION, episode returned
        job = self.episode(sid, "ep-drop").json()
        Worker(self.env.platform, "w").run_once()
        self.assertEqual(self.c.get("/api/cartoons").json()["allowance"]["used"], 0)   # a stopped episode never uses the allowance
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/drop").status_code, 200)
        self.assertEqual(self.c.get("/api/cartoons").json()["allowance"]["used"], 0)
        self.assertIn("CARTOON_EPISODE_RELEASED", self.ledger_types())

    def test_tenant_isolation(self) -> None:
        sid = self.show()
        other = self.env.signup("other@example.com", workspace="Other")
        self.assertEqual(other.get(f"/api/cartoons/shows/{sid}").status_code, 404)
        self.assertEqual(other.post(f"/api/cartoons/shows/{sid}/episodes", json={"description": "Steal it", "requestId": "x"}).status_code, 404)


class CartoonEngineTests(CartoonEnv):
    """The real CartoonEngine with the vendored showrunner; only the CPU render is stubbed (render tests are below)."""

    def setUp(self) -> None:
        super().setUp()
        self.grant()
        self.renders: list[dict] = []

        def fake_render(project: dict, dest: Path, *, cache_dir: Path, progress: Any = None, stop: Any = None) -> dict:
            from scripts.cartoon_studio.facefree import valid

            valid(project)
            self.renders.append(project)
            if progress:
                progress(50, "Rendering scene 1/2")
            Path(dest).write_bytes(b"\x00\x00\x00\x18ftypmp42toon")
            Path(dest).with_suffix(".png").write_bytes(b"\x89PNG\r\n\x1a\ntoon")
            return {"duration": 42.5, "size": 20, "subtitles": "x.srt"}
        self.patches = [patch("scripts.cartoon_studio.facefree.render", side_effect=fake_render)]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        super().tearDown()

    def run_job(self, backend: Any = None, spent: float = 0.0) -> dict:
        from saas.cartoons import CartoonEngine
        from saas.jobs import Worker

        def fake_backend(engine_self: Any, run: Any) -> tuple:
            budget = SimpleNamespace(spent_usd=spent)
            return backend, budget
        with patch.object(CartoonEngine, "_backend", fake_backend):
            Worker(self.env.platform, "w-engine").run_once()
        return self.c.get("/api/jobs").json()[0]

    def test_offline_writer_makes_a_ready_episode(self) -> None:
        sid = self.show()
        job = self.episode(sid, "ep-off", length="short").json()
        done = self.run_job()
        self.assertEqual(done["state"], "READY", done)
        v = self.c.get(f"/api/videos/{job['videoId']}").json()
        self.assertEqual(v["title"], self.renders[0]["title"])
        self.assertTrue(all(c["voice"].startswith("kokoro:") for c in self.renders[0]["characters"].values()))
        self.assertEqual(self.c.post(f"/api/videos/{job['videoId']}/approve").status_code, 200)
        pkg = self.c.get(f"/api/videos/{job['videoId']}/package").json()
        self.assertEqual(pkg["title"], self.renders[0]["title"])
        self.assertIn("cartoon", pkg["tags"])
        ep = self.c.get(f"/api/cartoons/shows/{sid}").json()["episodes"][0]
        self.assertTrue(ep["summary"])
        work = Path(self.env.settings.work_root).resolve() / "tenants" / self.ws / "cartoons" / job["id"]
        self.assertFalse(work.exists())   # cleaned up once the video is stored

    def test_model_writer_cost_is_recorded_as_cartoon_cost(self) -> None:
        from saas import billing as BL
        from saas.models import UsageLedger

        sid = self.show()
        calls: list[str] = []

        def backend(system: str, prompt: str, max_tokens: int) -> str:
            calls.append(prompt)
            raise RuntimeError("model down")   # the showrunner falls back to the offline writer; the cost still counts
        self.episode(sid, "ep-model", length="short")
        self.assertEqual(self.run_job(backend, spent=0.07)["state"], "READY")
        self.assertTrue(calls)
        with self.env.platform.db.session() as s:
            row = s.scalar(select(UsageLedger).where(UsageLedger.event_type == "PLATFORM_COST", UsageLedger.workspace_id == self.ws))
            self.assertEqual(row.cost_breakdown, {"cartoon_script": 0.07})
            self.assertEqual(BL.cartoon_spend(s, self.env.platform, self.ws, None), 0.07)

    def test_second_episode_with_the_model_writer_sees_earlier_episodes(self) -> None:
        # Production 2026-11-26: episode 2 of a show crashed ('str' object has no attribute 'get') because the earlier episodes
        # reached the model writer as bare summary strings. The offline writer never reads them, so only a model backend shows it.
        sid = self.show()
        self.episode(sid, "ep-one", length="short")
        self.assertEqual(self.run_job()["state"], "READY")
        first = self.c.get(f"/api/cartoons/shows/{sid}").json()["episodes"][0]
        prompts: list[str] = []

        def backend(system: str, prompt: str, max_tokens: int) -> str:
            prompts.append(prompt)
            return "{}"
        self.episode(sid, "ep-two", length="short")
        done = self.run_job(backend)
        self.assertEqual(done["state"], "READY", done)
        self.assertTrue(any(first["summary"][:40] in p for p in prompts), "the model should be told what happened before")

    def test_a_retry_after_a_render_failure_does_not_write_the_script_again(self) -> None:
        from saas.jobs import InfrastructureError

        sid = self.show()
        job = self.episode(sid, "ep-retry", length="short").json()
        self.patches[0].stop()
        with patch("scripts.cartoon_studio.facefree.render", side_effect=InfrastructureError("ffmpeg died")):
            self.assertEqual(self.run_job()["state"], "QUEUED")   # retried automatically (no paid stage in flight)
        self.patches[0].start()
        calls: list[str] = []
        self.env.clock.advance(minutes=5)

        def backend(system: str, prompt: str, max_tokens: int) -> str:
            calls.append(prompt)
            return "{}"
        self.assertEqual(self.run_job(backend)["state"], "READY")
        self.assertEqual(calls, [])
        self.assertEqual(self.c.get("/api/cartoons").json()["allowance"]["used"], 1)
        del job


class VendoredRendererTests(unittest.TestCase):
    def test_validation_rejects_untrusted_projects(self) -> None:
        from scripts.cartoon_studio import facefree as F

        show, _ = F.develop(F.sanitize_show(SHOW))
        script = F.write_episode(show, {"id": "e1", "description": "A cake that floats.", "length": "short"})
        project = F.valid(F.build_project(show, script))
        name = next(iter(project["characters"]))
        bad = json.loads(json.dumps(project))
        bad["characters"][name]["voice"] = "piper:en_US-ryan-medium"
        self.assertRaises(ValueError, F.valid, bad)
        bad = json.loads(json.dumps(project))
        bad["lines"][0]["audio"] = "/etc/passwd"
        self.assertRaises(ValueError, F.valid, bad)
        bad = json.loads(json.dumps(project))
        bad["resolution"] = "1080p"
        self.assertRaises(ValueError, F.valid, bad)
        self.assertRaises(ValueError, F.write_episode, show, {"id": "e2", "description": "x"})

    def test_sanitize_drops_unknown_fields_and_bounds_values(self) -> None:
        from scripts.cartoon_studio import facefree as F

        show = F.sanitize_show({**SHOW, "audience": "hackers", "tone": ["comedic", "evil"], "locations": ["Mars", "Park"], "resolution": "4k",
                                "characters": [{"name": "A" * 80, "voice": "en-us"}] * 6, "extra": "x"})
        self.assertEqual((show["audience"], show["tone"], show["locations"], show["resolution"], show["fps"]), ("family", ["comedic"], ["Park"], "720p", 12))
        self.assertNotIn("extra", show)
        self.assertLessEqual(len(show["characters"]), 4)
        self.assertNotIn("voice", show["characters"][0])

    def test_no_piper_or_direct_model_calls_are_vendored(self) -> None:
        root = Path("scripts/cartoon_studio")
        src = "\n".join(p.read_text(encoding="utf-8") for p in root.glob("*.py"))
        self.assertNotIn("from piper", src)
        self.assertNotIn("api.anthropic.com", src)
        self.assertNotIn("11434", src)   # no Ollama
        from scripts.cartoon_studio import llm

        self.assertIsNone(llm.BACKEND)
        self.assertRaises(llm.LLMError, llm.complete_json, "s", "p")

    def test_kokoro_voices_exist_in_the_shipped_model(self) -> None:
        from scripts.cartoon_studio import voices

        if not voices.available():
            self.skipTest("Kokoro model not installed")
        from kokoro_onnx import Kokoro

        d = voices.model_dir()
        have = set(Kokoro(str(d / "kokoro-v1.0.onnx"), str(d / "voices-v1.0.bin")).get_voices())
        self.assertFalse(set(voices.ALL) - have)

    def test_a_one_line_episode_renders_with_voice_and_music(self) -> None:
        from scripts.cartoon_studio import facefree as F, voices

        if not voices.available() or not shutil.which("ffmpeg"):
            self.skipTest("needs Kokoro and FFmpeg")
        project = {"title": "Test", "setting": "Kitchen", "music": "calm", "resolution": "720p", "fps": 12,
                   "characters": {"Pip": {"species": "robot", "voice": "kokoro:am_michael", "speed": 160}},
                   "lines": [{"speaker": "Pip", "text": "Hello there.", "emotion": "happy", "gesture": "wave", "camera": "wide"}]}
        with tempfile.TemporaryDirectory() as tmp:
            meta = F.render(project, Path(tmp) / "ep.mp4", cache_dir=Path(tmp) / "cache")
            self.assertGreater(meta["duration"], 0.5)
            self.assertTrue((Path(tmp) / "ep.png").is_file() and (Path(tmp) / "ep.srt").is_file())
            self.assertTrue((Path(tmp) / "cache" / "music" / "calm_v1.wav").is_file())
            import subprocess

            streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(Path(tmp) / "ep.mp4")],
                                     capture_output=True, text=True).stdout.split()
            self.assertEqual(sorted(streams), ["audio", "video"])


class DialogueAudioAlignmentTests(unittest.TestCase):
    """Customer report 2026-11-26: cartoon voices were static. Odd-length silence shifted later lines by half a sample."""

    def test_silence_is_always_whole_samples(self) -> None:
        from scripts.cartoon_studio import engine

        for secs in (0.0, 0.29, 0.33, 0.35, 0.41, 1.4, 2.0833333, 3.7166666, 1 / 12, 7 / 12):
            self.assertEqual(len(engine.silence(secs)) % 2, 0, secs)
        self.assertEqual(engine.silence(-1), b"")

    def test_every_line_stays_sample_aligned(self) -> None:
        from scripts.cartoon_studio import engine

        captured: dict[str, bytes] = {}
        real_open = engine.wave.open

        def spy_open(path: Any, mode: str = "rb") -> Any:
            wf = real_open(path, mode)
            if "w" in mode and str(path).endswith("dialogue.wav"):
                orig = wf.writeframes
                wf.writeframes = lambda data: (captured.__setitem__("pcm", data), orig(data))[1]
            return wf

        project = {"characters": {"A": {"voice": "kokoro:am_adam"}}, "fps": 12, "music": "none", "resolution": "540p",
                   "lines": [{"speaker": "A", "text": "one", "pause": 0.33}, {"speaker": "A", "text": "two", "pause": 0.41}]}
        # An odd number of samples per line makes the frame-rounded pauses land on fractional sample counts.
        voice = b"\x01\x00" * 7001
        with tempfile.TemporaryDirectory() as tmp,                 patch.object(engine, "synthesize", return_value=True),                 patch.object(engine, "read_audio", return_value=voice),                 patch.object(engine.visemes, "rhubarb_cues", return_value=None),                 patch.object(engine.wave, "open", side_effect=spy_open),                 patch.object(engine, "create_frame", side_effect=RuntimeError("stop after audio")):
            with self.assertRaises(RuntimeError):
                engine.render(project, Path(tmp) / "x.mp4")
        pcm = captured["pcm"]
        self.assertEqual(len(pcm) % 2, 0)
        second = pcm.find(voice, len(voice))
        self.assertGreater(second, 0)
        self.assertEqual(second % 2, 0, "the second line must start on a whole sample")


if __name__ == "__main__":
    unittest.main()
