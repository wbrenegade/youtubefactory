"""Phase 9 tests: idea queue + autopilot with fake stages (no real projects, no network, no paid calls, no uploads).

Covers priority, duplicates, pause/resume/remove, the script-review stop, approved projects resuming before new ideas,
the video-review stop, accept-render, failures, budget exhaustion, the process lock (live, stale, old), crash recovery,
dry runs, pre-queue projects, reconcile, the launcher, and that nothing is ever auto-approved, auto-accepted or published."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.youtube_factory.core import autopilot as AP  # noqa: E402
from scripts.youtube_factory.core import state as S  # noqa: E402
from scripts.youtube_factory.phase3.config import Settings  # noqa: E402
from scripts.youtube_factory.phase3.project import ApprovalError, Project  # noqa: E402

IDEAS = ["Why do planes leave white trails in the sky?", "How does credit utilization affect a credit score?", "Why is the ocean salty?"]


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp())
    for d in ("profiles", "themes"):
        shutil.copytree(ROOT / d, tmp / d)
    (tmp / "data").mkdir()
    for d in ("research_policies", "publishing", "policies", "narration"):
        shutil.copytree(ROOT / "data" / d, tmp / "data" / d)
    for f in ("source_policy.json", "model_prices.json", "safety_rules.json"):
        shutil.copy(ROOT / "data" / f, tmp / "data" / f)
    for d in ("projects", "logs", "videos", "thumbnails"):
        (tmp / d).mkdir()
    return tmp


class FakeStages:
    """Duck-typed pipeline stages: no network, no models, no rendering. Writes just enough files for the REAL approve/accept checks."""

    def __init__(self, fail_research: bool = False, research_cost: float = 0.05):
        self.calls: list[str] = []
        self.fail_research = fail_research
        self.research_cost = research_cost

    def research(self, settings, project, cap, progress):
        self.calls.append(f"research:{project.slug}")
        if self.fail_research:
            raise RuntimeError("search API down")
        project.write("coverage_matrix.json", {"ready": True, "blockers": []})
        return self.research_cost

    def coverage_ready(self, project):
        m = project.read("coverage_matrix.json", {}) or {}
        return bool(m.get("ready")), m.get("blockers", [])

    def script(self, settings, project, cap, progress):
        self.calls.append(f"script:{project.slug}")
        project.write("script.json", {"sections": [{"id": "s1", "title": "T", "scenes": [{"sentences": [{"text": "A fact."}]}]}]})
        project.write("evidence.json", {"sources": [], "claims": []})
        project.write("storyboard.json", {"scenes": []})
        return 0.30

    def checks(self, settings, project, progress):
        self.calls.append(f"checks:{project.slug}")
        project.write("flags.json", [])
        project.path("review.md").write_text("# review\n", encoding="utf-8")
        return {"blocking": 0}

    def render(self, settings, project, progress):
        self.calls.append(f"render:{project.slug}")
        root = settings.root
        video, thumb, qc = root / "videos" / f"{project.video_id}.mp4", root / "thumbnails" / f"{project.video_id}.png", root / "logs" / f"{project.video_id}_qc.json"
        video.write_bytes(b"fake video " + project.slug.encode())
        thumb.write_bytes(b"fake thumb")
        qc.write_text(json.dumps({"passed": True, "errors": [], "warnings": [], "visual_qc": {"passed": True, "errors": [], "warnings": []}}), encoding="utf-8")
        shutil.copy2(qc, project.path("render_qc.json"))
        report = {"rendered_at": "now", "video": str(video), "thumbnail": str(thumb), "duration_seconds": 60.0, "qc_passed": True, "qc_report": str(qc)}
        project.write("render_report.json", report)
        return report


class Base(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.s = Settings(root=self.root)
        self.out: list[str] = []

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def add(self, idea, priority="normal"):
        q = AP.Queue(self.root)
        rec = q.add(idea, priority=priority)
        q.save()
        return rec

    def run_ap(self, stages, **kw):
        kw.setdefault("allow_paid", True)
        kw.setdefault("budget_per_project", 1.50)
        return AP.autopilot(self.s, stages=stages, progress=self.out.append, **kw)

    def approve(self, slug):
        Project(self.root, slug).approve("Tyler", confirm_reviewed=True)


class QueueTests(Base):
    def test_priority_then_oldest_first(self):
        a = self.add(IDEAS[0], "normal")
        b = self.add(IDEAS[1], "low")
        c = self.add(IDEAS[2], "high")
        self.assertEqual([r["id"] for r in AP.Queue(self.root).ordered()], [c["id"], a["id"], b["id"]])
        self.assertEqual(len({a["id"], b["id"], c["id"]}), 3)

    def test_duplicates_refused(self):
        self.add(IDEAS[0])
        with self.assertRaises(ApprovalError):
            self.add("why do planes leave white trails in the sky")

    def test_pause_resume_remove(self):
        a = self.add(IDEAS[0])
        AP.pause(self.root, a["id"])
        self.assertEqual(AP.Queue(self.root).ordered(), [])
        AP.resume_item(self.root, a["id"])
        self.assertEqual(AP.Queue(self.root).ordered()[0]["id"], a["id"])
        AP.remove(self.root, a["id"])
        self.assertEqual(AP.Queue(self.root).find(a["id"])["status"], "removed")


class FlowTests(Base):
    def test_full_lifecycle_with_human_gates(self):
        st = FakeStages()
        a = self.add(IDEAS[0])
        b = self.add(IDEAS[1])
        r = self.run_ap(st)
        self.assertEqual(r.status, "waiting_for_script_review")
        slug = r.project
        self.assertFalse(Project(self.root, slug).path("approval.json").exists())  # never auto-approved
        # script review: autopilot stops and does NOT start the next idea
        r2 = self.run_ap(st)
        self.assertEqual(r2.action, "stop")
        self.assertIn("waiting for script review", r2.stopped)
        self.assertEqual(AP.Queue(self.root).find(b["id"])["status"], "queued")
        # human approval -> approved project resumes before any new idea
        self.approve(slug)
        r3 = self.run_ap(st)
        self.assertEqual((r3.project, r3.status), (slug, "waiting_for_video_review"))
        self.assertIn(f"render:{slug}", st.calls)
        # video review: stop; not auto-accepted, not published
        r4 = self.run_ap(st)
        self.assertEqual(r4.action, "stop")
        self.assertIn("waiting for video review", r4.stopped)
        self.assertIsNone(AP.accepted(Project(self.root, slug)))
        self.assertEqual(S.current(Project(self.root, slug)), "ready_to_upload")
        # human acceptance -> completed; publishing untouched
        res = AP.accept_render(self.s, slug, reviewer="Tyler")
        self.assertEqual((res["status"], res["published"]), ("completed", False))
        self.assertEqual(S.current(Project(self.root, slug)), "ready_to_upload")  # not uploaded
        self.assertEqual(AP.Queue(self.root).find(a["id"])["status"], "completed")
        # only now the next idea starts
        r5 = self.run_ap(st)
        self.assertEqual(r5.item, b["id"])
        self.assertEqual(r5.status, "waiting_for_script_review")

    def test_failure_stops_autopilot_and_resumes_same_project(self):
        a = self.add(IDEAS[0])
        b = self.add(IDEAS[1])
        r = self.run_ap(FakeStages(fail_research=True))
        self.assertEqual(r.status, "failed")
        r2 = self.run_ap(FakeStages())
        self.assertEqual(r2.action, "stop")
        self.assertIn("failed", r2.stopped)
        self.assertEqual(AP.Queue(self.root).find(b["id"])["status"], "queued")  # never silently skipped to another idea
        failed_hist = [h for h in S.pipeline(Project(self.root, r.project))["history"] if h["state"] == "failed"]
        self.assertTrue(failed_hist)
        # after the human fixes the cause: resume-idea, and the SAME project continues (not restarted)
        AP.resume_item(self.root, a["id"])
        st = FakeStages()
        r3 = self.run_ap(st)
        self.assertEqual((r3.project, r3.status), (r.project, "waiting_for_script_review"))
        self.assertEqual(len(list((self.root / "projects").glob("*"))), 1)
        self.assertTrue([h for h in S.pipeline(Project(self.root, r.project))["history"] if h["state"] == "failed"])  # history preserved

    def test_budget_exhaustion_blocks_and_never_raises(self):
        self.add(IDEAS[0])
        self.add(IDEAS[1])
        r = self.run_ap(FakeStages(research_cost=0.598), budget_per_project=0.60)  # leaves $0.002 < the $0.005 minimum for the script stage
        p = Project(self.root, r.project)
        b = json.loads(p.path("budget.json").read_text(encoding="utf-8"))
        self.assertEqual(b["total"], 0.60)
        self.assertEqual(r.status, "blocked")
        self.assertIn("budget", r.stopped)
        r2 = self.run_ap(FakeStages(), budget_per_project=5.00)  # a bigger flag never raises an existing budget
        self.assertEqual(r2.action, "stop")
        self.assertEqual(json.loads(p.path("budget.json").read_text(encoding="utf-8"))["total"], 0.60)

    def test_without_allow_paid_stops_before_paid_stage(self):
        self.add(IDEAS[0])
        r = AP.autopilot(self.s, allow_paid=False, stages=FakeStages(), progress=self.out.append)
        self.assertEqual(r.status, "running")
        self.assertIn("needs --allow-paid", r.stopped)
        self.assertFalse(Project(self.root, r.project).path("budget.json").exists())

    def test_allow_paid_requires_budget(self):
        with self.assertRaises(ApprovalError):
            AP.autopilot(self.s, allow_paid=True, budget_per_project=None, stages=FakeStages())


class LockTests(Base):
    def test_live_lock_refuses_second_autopilot(self):
        self.add(IDEAS[0])
        lk = AP.lock_for(self.root)
        lk.acquire("other autopilot")  # held by this (live) process
        try:
            with self.assertRaises(ApprovalError) as ctx:
                self.run_ap(FakeStages())
            self.assertIn("Another autopilot is running", str(ctx.exception))
        finally:
            lk.release()

    def test_stale_lock_dead_pid_is_replaced_and_logged(self):
        self.add(IDEAS[0])
        path = self.root / "queue" / "autopilot.lock"
        path.write_text(json.dumps({"pid": 999999, "started_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        r = self.run_ap(FakeStages())
        self.assertEqual(r.status, "waiting_for_script_review")
        self.assertFalse(path.exists())  # released after the run
        self.assertIn("stale_lock_replaced", (self.root / "queue" / "autopilot_log.jsonl").read_text(encoding="utf-8"))

    def test_old_lock_is_stale(self):
        lk = AP.lock_for(self.root)
        old = (datetime.now(timezone.utc) - timedelta(hours=AP.LOCK_MAX_AGE_HOURS + 1)).isoformat()
        stale, why = lk.stale({"pid": os.getpid(), "started_at": old})
        self.assertTrue(stale)
        self.assertIn("old", why)

    def test_crash_recovery_resumes_the_same_project(self):
        a = self.add(IDEAS[0])
        self.add(IDEAS[1])
        st = FakeStages()
        r = AP.autopilot(self.s, allow_paid=False, stages=st, progress=self.out.append)  # project created, stopped before paid research
        # simulate a crash mid-run: stale lock left behind, item still 'running'
        (self.root / "queue" / "autopilot.lock").write_text(json.dumps({"pid": 999999, "started_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        r2 = self.run_ap(st)
        self.assertEqual((r2.item, r2.project), (a["id"], r.project))
        self.assertEqual(len(list((self.root / "projects").glob("*"))), 1)


class DryRunAndViewTests(Base):
    def test_dry_run_writes_nothing(self):
        self.add(IDEAS[0])
        qfile = self.root / "queue" / "ideas.json"
        before = qfile.read_bytes()
        r = self.run_ap(FakeStages(), dry_run=True)
        self.assertTrue(r.dry_run)
        self.assertEqual(r.action, "start")
        self.assertEqual(qfile.read_bytes(), before)
        self.assertEqual(list((self.root / "projects").glob("*")), [])
        self.assertFalse((self.root / "queue" / "autopilot.lock").exists())

    def test_dashboard_counts(self):
        self.add(IDEAS[0])
        self.add(IDEAS[1])
        self.run_ap(FakeStages())
        text = AP.dashboard(self.s)
        self.assertIn("WAITING FOR SCRIPT REVIEW:\n  1", text)
        self.assertIn("QUEUED:\n  1", text)
        self.assertIn(f"NEXT IDEA:\n  {IDEAS[1]}", text)


class AcceptRenderTests(Base):
    def _to_video_review(self):
        st = FakeStages()
        self.add(IDEAS[0])
        r = self.run_ap(st)
        self.approve(r.project)
        r = self.run_ap(st)
        self.assertEqual(r.status, "waiting_for_video_review")
        return Project(self.root, r.project)

    def test_refusals(self):
        st = FakeStages()
        self.add(IDEAS[0])
        r = self.run_ap(st)
        with self.assertRaises(ApprovalError):  # not rendered yet
            AP.accept_render(self.s, r.project, reviewer="Tyler")
        self.approve(r.project)
        self.run_ap(st)
        p = Project(self.root, r.project)
        qc = Path(p.read("render_report.json")["qc_report"])
        data = json.loads(qc.read_text(encoding="utf-8"))
        data["visual_qc"]["passed"] = False
        qc.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ApprovalError):  # visual QC failed
            AP.accept_render(self.s, p.slug, reviewer="Tyler")
        data["visual_qc"]["passed"] = True
        qc.write_text(json.dumps(data), encoding="utf-8")
        p.write("script.json", {"sections": [], "edited": True})  # script changed after approval -> approval invalid
        with self.assertRaises(ApprovalError):
            AP.accept_render(self.s, p.slug, reviewer="Tyler")

    def test_accept_records_hashes_and_never_publishes(self):
        p = self._to_video_review()
        video_before = Path(p.read("render_report.json")["video"]).read_bytes()
        res = AP.accept_render(self.s, p.slug, reviewer="Tyler")
        a = AP.accepted(p)
        self.assertEqual(a["reviewer"], "Tyler")
        self.assertFalse(a["published"])
        self.assertIn("ready_for_review/video.mp4", a["ready_for_review_sha256"])
        self.assertEqual(Path(p.read("render_report.json")["video"]).read_bytes(), video_before)
        self.assertEqual(S.current(p), "ready_to_upload")
        self.assertTrue(any(h.get("event") == "video_accepted" for h in S.pipeline(p)["history"]))
        with self.assertRaises(ApprovalError):
            AP.accept_render(self.s, p.slug, reviewer="Tyler")  # once only
        self.assertEqual(res["status"], "completed")

    def test_autopilot_never_publishes(self):
        import inspect
        src = inspect.getsource(AP)
        self.assertNotIn("publish(", src.replace("published", ""))
        self.assertNotIn(".approve(", src)


class PreQueueProjectTests(Base):
    def test_unqueued_project_awaiting_video_review_blocks_new_ideas_and_accept_registers_it(self):
        from scripts.youtube_factory.core.ideas import new_idea
        from scripts.youtube_factory.core.pipeline import run_pipeline
        from scripts.youtube_factory.core import budget as B
        st = FakeStages()
        p = new_idea(self.root, "Why does Wi-Fi get slower at night in apartments?")
        B.set_budget(p, 1.5)
        run_pipeline(self.s, p, allow_paid=True, stages=st, progress=self.out.append)
        p.approve("Tyler", confirm_reviewed=True)
        run_pipeline(self.s, p, allow_paid=True, stages=st, progress=self.out.append)
        self.assertEqual(S.current(p), "ready_to_upload")
        self.add(IDEAS[0])
        rows = AP.reconcile(self.root)
        self.assertEqual([r["status"] for r in rows if r["project"] == p.slug], ["waiting_for_video_review"])
        self.assertFalse((self.root / "queue" / "ideas.json").read_text(encoding="utf-8").count(p.slug))  # read-only
        r = self.run_ap(st)
        self.assertEqual(r.action, "stop")
        self.assertIn(p.slug, r.stopped)
        AP.accept_render(self.s, p.slug, reviewer="Tyler")
        rec = AP.Queue(self.root).find(p.slug)
        self.assertEqual((rec["status"], rec["origin"].startswith("pre-queue")), ("completed", True))
        r2 = self.run_ap(st)
        self.assertEqual(r2.status, "waiting_for_script_review")  # the queued idea starts only now


class LauncherTests(unittest.TestCase):
    def test_launcher_uses_project_venv(self):
        text = (ROOT / "run_autopilot.ps1").read_text(encoding="utf-8")
        self.assertIn(r".venv\Scripts\python.exe", text)
        code_lines = [ln for ln in text.splitlines() if not ln.strip().startswith("#")]
        self.assertFalse(any(ln.strip().startswith("python ") or "& python" in ln for ln in code_lines))
        self.assertIn("autopilot @args", text)


if __name__ == "__main__":
    unittest.main()
