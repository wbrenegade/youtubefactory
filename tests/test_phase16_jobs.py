"""Phase 16: job queue, worker, credits, retries, crashes, concurrency, cancellation, maintenance, platform caps, and the real
factory adapter driven by a FAKE pipeline (no OpenAI, no FFmpeg, no network)."""

from __future__ import annotations

import json
from typing import Any
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas import billing as BL
from saas.jobs import FactoryPipelineEngine, FakeEngine, InfrastructureError, NeedsAttention, Worker
from saas.models import GenerationJob, UsageLedger, Video, Workspace


def ledger_events(env: SaasEnv, job_id: str) -> list[str]:
    with env.platform.db.session() as s:
        return [r.event_type for r in s.scalars(select(UsageLedger).where(UsageLedger.job_id == job_id).order_by(UsageLedger.id))]


def job_row(env: SaasEnv, job_id: str) -> GenerationJob:
    with env.platform.db.session() as s:
        return s.get(GenerationJob, job_id)


class JobBase(unittest.TestCase):
    engine = None

    def setUp(self) -> None:
        self.env = SaasEnv(engine=self.engine)
        self.c = self.env.signup("owner@example.com", workspace="W")
        self.ws = self.env.workspace_id(self.c)
        self.env.set_plan(self.ws, "creator")
        self.n = 0

    def tearDown(self) -> None:
        self.env.close()

    def enqueue(self, title: str = "Why do onions make people cry?", client=None) -> dict:
        self.n += 1
        c = client or self.c
        t = c.post("/api/topics", json={"title": f"{title} #{self.n}"}).json()["id"]
        r = c.post("/api/generate", json={"topicId": t, "requestId": f"req-{self.n:08d}"})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()


class QueueTests(JobBase):
    def test_enqueue_claim_progress_complete(self) -> None:
        stages = []
        self.env.engine.on_stage = stages.append
        job = self.enqueue()
        self.assertEqual(job["state"], "QUEUED")
        self.assertEqual(ledger_events(self.env, job["id"]), [])   # no credit for queueing
        Worker(self.env.platform, "w1").run_once()
        done = self.c.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual(done["state"], "READY")
        self.assertEqual(stages, ["RESEARCHING", "SCRIPTING", "NARRATION", "VISUALS", "RENDERING", "QC"])
        self.assertTrue(all(st["state"] == "done" for st in done["steps"]))
        self.assertEqual(ledger_events(self.env, job["id"]), ["VIDEO_GENERATION_RESERVED", "PLATFORM_COST", "VIDEO_GENERATION_COMMITTED"])
        v = self.c.get(f"/api/videos/{job['videoId']}").json()
        self.assertEqual(v["status"], "ready")
        self.assertTrue(v["videoUrl"] and v["thumbnailUrl"])
        self.assertEqual(self.c.get(v["videoUrl"]).status_code, 200)
        self.assertNotIn("Traceback", json.dumps(done))

    def test_idempotent_request_never_creates_two_jobs(self) -> None:
        t = self.c.post("/api/topics", json={"title": "Why do cats purr when happy?"}).json()["id"]
        r1 = self.c.post("/api/generate", json={"topicId": t, "requestId": "same-request-1"}).json()
        r2 = self.c.post("/api/generate", json={"topicId": t, "requestId": "same-request-1"}).json()
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(len(self.c.get("/api/jobs").json()), 1)
        # every job carries its topic's title, so the customer can tell which video a card (and its Try again) belongs to
        self.assertEqual(r1["title"], "Why do cats purr when happy?")
        self.assertEqual(self.c.get("/api/jobs").json()[0]["title"], "Why do cats purr when happy?")
        self.assertEqual(self.c.get(f"/api/jobs/{r1['id']}").json()["title"], "Why do cats purr when happy?")

    def test_two_workers_never_claim_the_same_job(self) -> None:
        job = self.enqueue()
        q1, q2 = Worker(self.env.platform, "w1").queue, Worker(self.env.platform, "w2").queue
        self.assertIsNotNone(q1.claim("w1"))
        self.assertIsNone(q2.claim("w2"))
        self.assertEqual(job_row(self.env, job["id"]).lease_owner, "w1")

    def test_per_plan_concurrency_limit_is_enforced_by_the_backend(self) -> None:
        self.env.set_plan(self.ws, "starter")
        j1, j2 = self.enqueue(), self.enqueue()
        w = Worker(self.env.platform, "w1")
        self.assertIsNotNone(w.queue.claim("w1"))      # starter: 1 active
        self.assertIsNone(w.queue.claim("w2"))         # second waits even with a free worker
        self.assertEqual(sorted(job_row(self.env, j["id"]).state for j in (j1, j2)), ["QUEUED", "STARTING"])

    def test_queue_and_credit_limits(self) -> None:
        self.env.set_plan(self.ws, "starter")   # 4 videos / month, 1 concurrent, queue limit 3
        for _ in range(3):
            self.enqueue()
        t = self.c.post("/api/topics", json={"title": "Why is ice slippery underfoot?"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": t, "requestId": "req-over-queue"})
        self.assertEqual(r.status_code, 429)


class FailureTests(JobBase):
    def test_infrastructure_failure_retries_then_releases_credit(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "RENDERING", InfrastructureError("disk full")
        job = self.enqueue()
        w = Worker(self.env.platform, "w1")
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "QUEUED")   # retried automatically
        for _ in range(3):
            self.env.clock.advance(minutes=5)
            w.run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "FAILED")
        self.assertEqual(row.credit_state, "released")
        self.assertIn("credit was returned", row.public_message)
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        self.assertNotIn("disk full", self.c.get(f"/api/jobs/{job['id']}").text)   # internal detail never in the customer API

    def test_paid_stages_are_not_repeated_on_retry(self) -> None:
        calls = []
        self.env.engine.on_stage = calls.append
        self.env.engine.fail_at, self.env.engine.error = "RENDERING", InfrastructureError("worker disk hiccup")
        job = self.enqueue()
        w = Worker(self.env.platform, "w1")
        w.run_once()
        self.env.engine.fail_at = None
        self.env.clock.advance(minutes=5)
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")
        self.assertEqual(calls.count("RESEARCHING"), 1)
        self.assertEqual(calls.count("SCRIPTING"), 1)
        self.assertEqual(sum(1 for c in self.env.engine.paid_calls if c.startswith(job["id"])), 3)

    def test_worker_crash_during_paid_stage_is_never_auto_retried(self) -> None:
        self.env.engine.crash_in_paid = "SCRIPTING"
        job = self.enqueue()
        with self.assertRaises(SystemExit):
            Worker(self.env.platform, "w1").run_once()   # the worker process "dies" mid paid call
        self.env.clock.advance(minutes=10)               # lease expires
        self.env.engine.crash_in_paid = None
        Worker(self.env.platform, "w2").run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "NEEDS_ATTENTION")
        self.assertIn("not restarted automatically", row.public_message)
        self.assertEqual(row.credit_state, "released")   # a stopped video never uses a credit
        self.assertNotIn(f"{job['id']}:SCRIPTING", self.env.engine.paid_calls)   # the crashed paid call was never re-issued

    def test_stale_job_outside_paid_stage_is_recovered(self) -> None:
        job = self.enqueue()
        Worker(self.env.platform, "w1").queue.claim("w1")   # claimed, then the worker vanishes before any stage
        self.env.clock.advance(minutes=10)
        Worker(self.env.platform, "w2").run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")

    def test_needs_attention_returns_credit_and_retry_uses_one_only_when_finished(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "VISUALS", NeedsAttention("Visual asset requires technical review", "Check scene 3.")
        job = self.enqueue()
        w = Worker(self.env.platform, "w1")
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "NEEDS_ATTENTION")
        self.assertEqual(job_row(self.env, job["id"]).credit_state, "released")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        self.env.engine.fail_at = None
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 200)
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 1)   # the finished video uses exactly one credit
        self.assertEqual(job_row(self.env, job["id"]).credit_state, "committed")

    def test_retry_that_skips_every_paid_stage_still_uses_its_credit_when_finished(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "QC", NeedsAttention("Quality check", "Check the render.")
        job = self.enqueue()
        w = Worker(self.env.platform, "w1")
        w.run_once()
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        self.env.engine.fail_at = None
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 200)
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 1)   # never a free video

    def test_unexpected_error_after_paid_work_returns_the_credit(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "VISUALS", RuntimeError("boom")
        job = self.enqueue()
        Worker(self.env.platform, "w1").run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "NEEDS_ATTENTION")
        self.assertEqual(row.credit_state, "released")
        self.assertIn("credit was returned", row.public_message)
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)

    def test_dropping_a_stopped_video_returns_its_credit_once(self) -> None:
        self.env.engine.fail_at, self.env.engine.error = "VISUALS", NeedsAttention("Visual asset requires technical review", "Check scene 3.")
        job = self.enqueue()
        Worker(self.env.platform, "w1").run_once()
        self.assertEqual(job_row(self.env, job["id"]).credit_state, "released")   # already returned when it stopped
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        r = self.c.post(f"/api/jobs/{job['id']}/drop")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["state"], "CANCELED")
        row = job_row(self.env, job["id"])
        self.assertEqual(row.credit_state, "released")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/drop").status_code, 409)   # only once
        self.assertEqual([t["status"] for t in self.c.get("/api/topics").json()], ["ready"])   # the topic can be used again

    def test_a_running_or_finished_video_cannot_be_dropped(self) -> None:
        job = self.enqueue()
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/drop").status_code, 409)
        Worker(self.env.platform, "w1").run_once()
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/drop").status_code, 409)

    def test_stop_at_research_returns_the_credit_and_retry_takes_one_again(self) -> None:
        self.env.engine.fail_at = "RESEARCHING"
        self.env.engine.error = NeedsAttention("Not enough verified facts", "Try again.", ["coverage gate not met"], return_credit=True)
        job = self.enqueue()
        w = Worker(self.env.platform, "w1")
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "NEEDS_ATTENTION")
        self.assertEqual(job_row(self.env, job["id"]).credit_state, "released")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 0)
        self.env.engine.fail_at = None
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 200)
        w.run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")
        self.assertEqual(self.c.get("/api/billing").json()["videoCreditsUsed"], 1)


class StateChangeTests(JobBase):
    def test_subscription_expired_while_queued(self) -> None:
        job = self.enqueue()
        self.env.set_plan(self.ws, "creator", status="unpaid")
        Worker(self.env.platform, "w1").run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "CANCELED")
        self.assertEqual(ledger_events(self.env, job["id"]), [])   # never charged

    def test_workspace_deletion_while_queued(self) -> None:
        job = self.enqueue()
        with self.env.platform.db.session() as s:
            s.get(Workspace, self.ws).status = "deletion_pending"
        Worker(self.env.platform, "w1").run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "CANCELED")
        self.assertEqual(self.env.engine.paid_calls, [])

    def test_cancel_queued_and_active(self) -> None:
        j1 = self.enqueue()
        self.assertEqual(self.c.post(f"/api/jobs/{j1['id']}/cancel").json()["state"], "CANCELED")
        self.assertEqual(ledger_events(self.env, j1["id"]), [])
        j2 = self.enqueue()
        self.env.engine.on_stage = lambda name: name == "SCRIPTING" and self.c.post(f"/api/jobs/{j2['id']}/cancel")
        Worker(self.env.platform, "w1").run_once()
        row = job_row(self.env, j2["id"])
        self.assertEqual(row.state, "CANCELED")            # honored at the next stage boundary
        self.assertEqual(row.credit_state, "committed")    # paid research + script had run
        self.assertEqual(self.c.post(f"/api/jobs/{j2['id']}/cancel").status_code, 409)

    def test_maintenance_blocks_new_generation_but_not_reads(self) -> None:
        job = self.enqueue()
        with self.env.platform.db.session() as s:
            self.env.platform.set_setting(s, "maintenance", {"enabled": True, "message": "Back soon."}, None)
        t = self.c.post("/api/topics", json={"title": "Why do bridges have expansion joints?"}).json()["id"]
        r = self.c.post("/api/generate", json={"topicId": t, "requestId": "req-maint-01"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"]["code"], "MAINTENANCE")
        self.assertIsNone(Worker(self.env.platform, "w1").run_once())   # queued jobs wait during maintenance
        self.assertEqual(job_row(self.env, job["id"]).state, "QUEUED")
        self.assertEqual(self.c.get("/api/videos").status_code, 200)

    def test_platform_cost_cap_defers_without_touching_credits(self) -> None:
        self.env.settings.platform_max_daily_spend_usd = 0.0
        job = self.enqueue()
        Worker(self.env.platform, "w1").run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "QUEUED")
        self.assertIsNotNone(row.not_before)
        self.assertEqual(ledger_events(self.env, job["id"]), [])
        self.assertIn("shortly", self.c.get(f"/api/jobs/{job['id']}").json()["message"])


class FactoryEngineTests(unittest.TestCase):
    """The real adapter around the existing pipeline, with run_pipeline replaced by a fake (no paid calls)."""

    def test_factory_engine_runs_in_tenant_root_and_produces_video(self) -> None:
        env = SaasEnv()
        try:
            env.platform.engine_factory = lambda: FactoryPipelineEngine(env.platform)
            c = env.signup("f@example.com", workspace="F")
            ws = env.workspace_id(c)
            env.set_plan(ws, "creator")
            from scripts.youtube_factory.core.pipeline import RunResult
            from tests.test_phase13_automation import _create_ready_project, _mark_rendered

            seen_roots = []

            def fake_run(settings, project, *, allow_paid, progress=print, stages=None, max_steps=20):
                seen_roots.append(Path(settings.root))
                topic = project.read("topic.json")
                if not project.path("approval.json").exists():
                    _create_ready_project(settings.root, project.slug, state="review")
                    project.write("topic.json", {**topic, "domain": "automotive"} if False else topic)
                    return RunResult(project.slug, "review", "HUMAN GATE", ["script"])
                _mark_rendered(project)
                return RunResult(project.slug, "ready_to_upload", "HUMAN GATE: accept", ["render"])

            t = c.post("/api/topics", json={"title": "Why does my car shake when braking hard?", "domain": "automotive"}).json()["id"]
            job = c.post("/api/generate", json={"topicId": t, "requestId": "factory-req-1"}).json()
            with patch("scripts.youtube_factory.core.pipeline.run_pipeline", fake_run):
                Worker(env.platform, "w").run_once()
            row = job_row(env, job["id"])
            self.assertEqual(row.state, "READY", row.internal_error)
            expected_root = (Path(env.settings.work_root) / "tenants" / ws / "factory").resolve()
            self.assertTrue(all(r.resolve() == expected_root for r in seen_roots))
            self.assertFalse((expected_root / "secrets").exists())               # no credentials copied into the tenant root
            self.assertEqual(list((expected_root / "projects").iterdir())[0].name, row.cost_estimate["meta"]["project"])
            approval = json.loads(next((expected_root / "projects").glob("*/approval.json")).read_text(encoding="utf-8"))
            self.assertEqual(approval["reviewer"], "YouTubeFactory Standard Generation")
            self.assertEqual(c.get(f"/api/videos/{job['videoId']}").json()["status"], "ready")
        finally:
            env.close()

    def _run_with_stops(self, stops: list[Any], *, repair_findings: int = 1, conflicts_resolved: bool = True, dropped: int = 0) -> tuple[Any, dict[str, int]]:
        """Factory engine run whose first pipeline calls stop with the given RunResults, then finish normally."""
        env = SaasEnv()
        self.addCleanup(env.close)
        env.platform.engine_factory = lambda: FactoryPipelineEngine(env.platform)
        c = env.signup("r@example.com", workspace="R")
        env.set_plan(env.workspace_id(c), "creator")
        from scripts.youtube_factory.core.pipeline import RunResult
        from tests.test_phase13_automation import _create_ready_project, _mark_rendered

        calls = {"repair": 0, "conflicts": 0, "drop": 0}
        queue = list(stops)

        def fake_run(settings, project, *, allow_paid, progress=print, stages=None, max_steps=20):
            if queue:
                state, stopped = queue.pop(0)
                return RunResult(project.slug, state, stopped, [])
            if not project.path("approval.json").exists():
                _create_ready_project(settings.root, project.slug, state="review")
                return RunResult(project.slug, "review", "HUMAN GATE", ["script"])
            _mark_rendered(project)
            return RunResult(project.slug, "ready_to_upload", "HUMAN GATE: accept", ["render"])

        def fake_repair(settings, project, **kw):
            calls["repair"] += 1
            return {"findings": repair_findings, "cost_usd": 0.0}

        def fake_drop(settings, project, **kw):
            calls["drop"] += 1
            return {"dropped": dropped}

        def fake_conflicts(settings, project, log):
            calls["conflicts"] += 1
            return conflicts_resolved

        t = c.post("/api/topics", json={"title": "Why does my hybrid engine keep stalling at idle?", "domain": "automotive"}).json()["id"]
        job = c.post("/api/generate", json={"topicId": t, "requestId": "repair-req"}).json()
        with patch("scripts.youtube_factory.core.pipeline.run_pipeline", fake_run), \
                patch("scripts.youtube_factory.phase3.workflow.repair_blocking_flags", fake_repair),                 patch("scripts.youtube_factory.phase3.workflow.drop_blocking_sentences", fake_drop), \
                patch("saas.jobs.exclude_research_conflicts", fake_conflicts):
            Worker(env.platform, "w").run_once()
        return job_row(env, job["id"]), calls

    def test_blocking_script_flags_get_one_automatic_repair(self) -> None:
        row, calls = self._run_with_stops([("scripted", "1 blocking flag(s): fix them (review.md), then resume")])
        self.assertEqual((row.state, calls["repair"]), ("READY", 1), row.internal_error)
        row, calls = self._run_with_stops([("scripted", "1 blocking flag(s): fix them")] * 2)   # still blocked after the repair
        self.assertEqual((row.state, calls["repair"]), ("NEEDS_ATTENTION", 1))
        row, calls = self._run_with_stops([("scripted", "2 blocking flag(s): fix them")], repair_findings=0)   # nothing the repair can target
        self.assertEqual((row.state, calls["repair"]), ("NEEDS_ATTENTION", 1))

    def test_flagged_sentences_are_removed_when_the_repair_cannot_clear_them(self) -> None:
        # 2026-11-15 (job 7e130d2c): a failed repair no longer stops the video; the flagged sentences are cut once, then checked again
        row, calls = self._run_with_stops([("scripted", "1 blocking flag(s): fix them")], repair_findings=0, dropped=1)
        self.assertEqual((row.state, calls["repair"], calls["drop"]), ("READY", 1, 1), row.internal_error)
        row, calls = self._run_with_stops([("scripted", "1 blocking flag(s): fix them")] * 2, dropped=1)   # repaired, still blocked, then cut
        self.assertEqual((row.state, calls["repair"], calls["drop"]), ("READY", 1, 1), row.internal_error)
        row, calls = self._run_with_stops([("scripted", "1 blocking flag(s): fix them")] * 3, dropped=1)   # still blocked after both
        self.assertEqual((row.state, calls["drop"]), ("NEEDS_ATTENTION", 1))

    def _run_hidden_fact(self, dropped: int) -> tuple[Any, dict[str, int]]:
        """The script reaches review with one open possible_hidden_fact flag (job 78ae7c22, 2026-11-28)."""
        from types import SimpleNamespace

        from scripts.youtube_factory.phase3.project import ApprovalError, Project

        env = SaasEnv()
        self.addCleanup(env.close)
        env.platform.engine_factory = lambda: FactoryPipelineEngine(env.platform)
        c = env.signup("h@example.com", workspace="H")
        env.set_plan(env.workspace_id(c), "creator")
        from scripts.youtube_factory.core.pipeline import RunResult
        from tests.test_phase13_automation import _create_ready_project, _mark_rendered

        calls = {"drop": 0, "check": 0, "kinds": None}

        def fake_run(settings, project, *, allow_paid, progress=print, stages=None, max_steps=20):
            if not project.path("approval.json").exists():
                if not project.path("script.json").exists():
                    _create_ready_project(settings.root, project.slug, state="review")
                return RunResult(project.slug, "review", "HUMAN GATE", ["script"])
            _mark_rendered(project)
            return RunResult(project.slug, "ready_to_upload", "HUMAN GATE: accept", ["render"])

        from ui.backend.automation import evaluate_auto_script_approval as real_gate

        real_allowed = Project.check_render_allowed

        def allowed(project):
            if not calls["check"]:
                raise ApprovalError("1 unresolved flag")
            return real_allowed(project)

        def gate(root, slug, *a, **kw):
            return real_gate(root, slug, *a, **kw) if calls["check"] else {"approved": False, "reason": "1 warning flag(s) require human review"}

        def fake_drop(settings, project, **kw):
            calls["drop"] += 1
            calls["kinds"] = kw.get("kinds")
            return {"dropped": dropped}

        def fake_check(settings, project):
            calls["check"] += 1

        hidden = [SimpleNamespace(id="F2", kind="possible_hidden_fact", severity="review", message="m", where="s2")]
        t = c.post("/api/topics", json={"title": "Why does my hybrid engine hesitate when cold?", "domain": "automotive"}).json()["id"]
        job = c.post("/api/generate", json={"topicId": t, "requestId": "hidden-req"}).json()
        with patch("scripts.youtube_factory.core.pipeline.run_pipeline", fake_run),                 patch.object(Project, "check_render_allowed", allowed), patch.object(Project, "unresolved", lambda self: [] if calls["check"] else hidden),                 patch("ui.backend.automation.evaluate_auto_script_approval", gate),                 patch("scripts.youtube_factory.phase3.workflow.drop_blocking_sentences", fake_drop),                 patch("scripts.youtube_factory.phase3.workflow.check_and_storyboard", fake_check):
            Worker(env.platform, "w").run_once()
        return job_row(env, job["id"]), calls

    def test_a_possible_hidden_fact_sentence_is_cut_instead_of_stopping(self) -> None:
        row, calls = self._run_hidden_fact(dropped=1)
        self.assertEqual((row.state, calls["drop"], calls["check"]), ("READY", 1, 1), row.internal_error)
        self.assertEqual(calls["kinds"], ("possible_hidden_fact",))
        row, calls = self._run_hidden_fact(dropped=0)   # the cut was refused (too big): it still stops for review, once
        self.assertEqual((row.state, calls["drop"], calls["check"]), ("NEEDS_ATTENTION", 1, 0))

    def test_research_conflicts_are_excluded_then_research_rechecked(self) -> None:
        stop = ("researching", "coverage gate not met: varies_by_context has 1 unresolved conflicting claim(s)")
        row, calls = self._run_with_stops([stop])
        self.assertEqual((row.state, calls["conflicts"]), ("READY", 1), row.internal_error)
        row, calls = self._run_with_stops([stop, stop])   # the research rerun turned up a new conflict
        self.assertEqual((row.state, calls["conflicts"]), ("READY", 2), row.internal_error)
        row, calls = self._run_with_stops([stop] * 4)
        self.assertEqual((row.state, calls["conflicts"], row.credit_state), ("NEEDS_ATTENTION", 3, "released"))
        row, calls = self._run_with_stops([stop], conflicts_resolved=False)   # nothing left to exclude
        self.assertEqual((row.state, calls["conflicts"]), ("NEEDS_ATTENTION", 1))


if __name__ == "__main__":
    unittest.main()
