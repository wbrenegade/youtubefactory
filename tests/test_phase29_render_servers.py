"""Phase 29: a second render server. Videos keep their work files on the server that started them, so a stopped video's
Try again goes back to that server; a video whose server went silent restarts from the beginning elsewhere."""

from __future__ import annotations

import unittest
from pathlib import Path

from sqlalchemy import select

from saas.config import SaasSettings, load_settings
from saas.jobs import NeedsAttention, Worker, pinned_host
from saas.models import GenerationJob, JobEvent, WorkerHeartbeat
from tests.test_phase16_jobs import JobBase, job_row


def worker(env, host: str, wid: str, kinds: list[str] | None = None) -> Worker:
    w = Worker(env.platform, wid)
    w.host = host
    if kinds is not None:
        env.platform.settings.worker_job_kinds = kinds
    return w


class RenderServerTests(JobBase):
    def stop_at_visuals(self) -> dict:
        self.env.engine.fail_at, self.env.engine.error = "VISUALS", NeedsAttention("Visual asset requires technical review", "Check scene 3.")
        job = self.enqueue()
        worker(self.env, "render2", "r2").run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "NEEDS_ATTENTION")
        self.env.engine.fail_at = None
        self.assertEqual(self.c.post(f"/api/jobs/{job['id']}/retry").status_code, 200)
        return job

    def test_new_job_records_the_server_that_runs_it(self) -> None:
        job = self.enqueue()
        worker(self.env, "render2", "r2").run_once()
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "READY")
        self.assertEqual(row.cost_estimate["meta"]["work_host"], "render2")
        with self.env.platform.db.session() as s:
            self.assertEqual(s.get(WorkerHeartbeat, "r2").info["host"], "render2")

    def test_try_again_waits_for_the_server_holding_the_files(self) -> None:
        job = self.stop_at_visuals()
        self.assertIsNone(worker(self.env, "main", "m1").run_once())     # render2 is alive: main leaves its video alone
        self.assertEqual(job_row(self.env, job["id"]).state, "QUEUED")
        worker(self.env, "render2", "r2").run_once()
        self.assertEqual(job_row(self.env, job["id"]).state, "READY")
        paid = [c for c in self.env.engine.paid_calls if c.startswith(job["id"])]
        self.assertEqual(paid.count(f"{job['id']}:RESEARCHING"), 1)       # research was not paid for twice

    def test_silent_server_hands_the_video_over_and_it_starts_again(self) -> None:
        job = self.stop_at_visuals()
        self.env.clock.advance(minutes=31)                                   # render2 stopped sending heartbeats
        self.assertEqual(worker(self.env, "main", "m1").run_once(), job["id"])
        row = job_row(self.env, job["id"])
        self.assertEqual(row.state, "READY")
        self.assertEqual(row.cost_estimate["meta"]["work_host"], "main")
        self.assertEqual(self.env.engine.paid_calls.count(f"{job['id']}:RESEARCHING"), 2)   # made again from the start
        self.assertEqual(row.credit_state, "committed")
        with self.env.platform.db.session() as s:
            msgs = [e.message for e in s.scalars(select(JobEvent).where(JobEvent.job_id == job["id"]))]
        self.assertIn("Moved to another render server; starting over", msgs)

    def test_jobs_from_before_multi_server_stay_on_main(self) -> None:
        job = self.enqueue()
        with self.env.platform.db.session() as s:
            j = s.get(GenerationJob, job["id"])
            j.attempt, j.cost_estimate = 1, {"meta": {"project": "old_slug"}}   # ran on the single server before this change
        self.assertEqual(pinned_host(job_row(self.env, job["id"])), "main")
        worker(self.env, "main", "m1").heartbeat()                           # main is alive
        self.assertIsNone(worker(self.env, "render2", "r2").run_once())
        self.assertEqual(job_row(self.env, job["id"]).state, "QUEUED")

    def test_fresh_jobs_go_to_any_server(self) -> None:
        job = self.enqueue()
        self.assertIsNone(pinned_host(job_row(self.env, job["id"])))
        worker(self.env, "main", "m1").heartbeat()
        self.assertEqual(worker(self.env, "render2", "r2").run_once(), job["id"])

    def test_job_kinds_limit_what_a_server_takes(self) -> None:
        job = self.enqueue()
        self.assertIsNone(worker(self.env, "render2", "r2", kinds=["cartoon"]).run_once())
        self.assertEqual(job_row(self.env, job["id"]).state, "QUEUED")
        self.assertEqual(worker(self.env, "render2", "r2", kinds=["generate", "cartoon"]).run_once(), job["id"])


class RenderServerConfigTests(unittest.TestCase):
    def test_defaults_keep_the_existing_server_as_main(self) -> None:
        st = load_settings({})
        self.assertEqual((st.worker_host, st.worker_job_kinds, st.work_host_takeover_minutes), ("main", [], 30))

    def test_env_values(self) -> None:
        st = load_settings({"WORKER_HOST": "Render2", "WORKER_JOB_KINDS": "generate, cartoon", "WORK_HOST_TAKEOVER_MINUTES": "2"})
        self.assertEqual((st.worker_host, st.worker_job_kinds, st.work_host_takeover_minutes), ("render2", ["generate", "cartoon"], 5))

    def test_bad_values_are_refused(self) -> None:
        bad = SaasSettings(mode="saas", worker_host="render 2!", worker_job_kinds=["render"])
        problems = " ".join(bad.validate())
        self.assertIn("WORKER_HOST", problems)
        self.assertIn("WORKER_JOB_KINDS", problems)


class TunnelForwarderTests(unittest.TestCase):
    def setUp(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("render_forward", Path(__file__).resolve().parents[1] / "deploy" / "render_link" / "forward.py")
        self.fw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.fw)

    def test_parse_forwards(self) -> None:
        self.assertEqual(self.fw.parse_forwards("5432=db:5432, 8333=10.77.0.1:8333"), [(5432, "db", 5432), (8333, "10.77.0.1", 8333)])
        for bad in ("", "5432", "x=db:5432", "5432=db"):
            with self.assertRaises(ValueError):
                self.fw.parse_forwards(bad)

    def test_allow_from(self) -> None:
        nets = self.fw.parse_allow("10.77.0.0/24")
        self.assertTrue(self.fw.allowed("10.77.0.2", nets))
        self.assertTrue(self.fw.allowed("::ffff:10.77.0.2", nets))
        self.assertFalse(self.fw.allowed("203.0.113.9", nets))
        self.assertFalse(self.fw.allowed("not-an-ip", nets))
        self.assertTrue(self.fw.allowed("203.0.113.9", []))   # no list: binding to the tunnel address is the guard

    def test_bytes_pass_both_ways(self) -> None:
        import asyncio

        async def run() -> bytes:
            async def echo(r, w):
                w.write(b"pong:" + await r.read(4))
                await w.drain()
                w.close()

            target = await asyncio.start_server(echo, "127.0.0.1", 0)
            tport = target.sockets[0].getsockname()[1]
            fwd = await asyncio.start_server(self.fw.handler("127.0.0.1", tport, 0, self.fw.parse_allow("127.0.0.0/8")), "127.0.0.1", 0)
            r, w = await asyncio.open_connection("127.0.0.1", fwd.sockets[0].getsockname()[1])
            w.write(b"ping")
            await w.drain()
            got = await asyncio.wait_for(r.read(100), 5)
            w.close()
            fwd.close()
            target.close()
            return got

        self.assertEqual(asyncio.run(run()), b"pong:ping")


if __name__ == "__main__":
    unittest.main()
