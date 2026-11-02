"""Phase 13 Scheduled Full Automation unit and integration tests.

Covers all 31+ required scenarios from Section 33 with all external/paid APIs mocked.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts.youtube_factory.core.autopilot import Queue
from scripts.youtube_factory.phase3.project import Project
from ui.backend.automation import (
    AUTO_PUBLISH_CONFIRMATION_TEXT,
    AUTOMATION_REVIEWER,
    AutomationEngine,
    AutomationStore,
    compute_upcoming_slots,
    configure_windows_startup,
    default_profile_payload,
    evaluate_auto_render_acceptance,
    evaluate_auto_script_approval,
    evaluate_auto_visual_approval,
    evaluate_budget_limits,
    get_windows_startup_status,
    select_topic_for_slot,
    validate_and_normalize_profile,
)


import shutil

REAL_ROOT = Path(__file__).resolve().parents[1]


def _init_temp_factory(root: Path, *, lifetime_spend: float = 0.25, lifetime_cap: float = 5.0) -> None:
    """Create minimal factory directory structure inside a temporary directory."""
    (root / "projects").mkdir(parents=True, exist_ok=True)
    (root / "queue").mkdir(parents=True, exist_ok=True)
    (root / "profiles").mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "data" / "publishing").mkdir(parents=True, exist_ok=True)
    (root / "ui" / "backend" / "data").mkdir(parents=True, exist_ok=True)
    (root / "start_ui.ps1").write_text("# mock start_ui", encoding="utf-8")

    for prof_file in (REAL_ROOT / "profiles").glob("*.json"):
        shutil.copy2(prof_file, root / "profiles" / prof_file.name)
    if (REAL_ROOT / "themes").is_dir():
        shutil.copytree(REAL_ROOT / "themes", root / "themes", dirs_exist_ok=True)

    (root / ".env").write_text(f"YTF_MAX_SPEND_USD={lifetime_cap}\n", encoding="utf-8")
    (root / "logs" / "llm_spend.json").write_text(
        json.dumps(
            {
                "total_usd": lifetime_spend,
                "calls": [
                    {"at": "2026-10-18T08:00:00Z", "usd": lifetime_spend, "purpose": "initial test ledger"}
                ],
            }
        ),
        encoding="utf-8",
    )
    (root / "data" / "curated_topics.json").write_text(
        json.dumps(
            {
                "topics": [
                    {"question": "Why does my alternator whine when accelerating?", "usefulness": 0.9, "category": "electrical"},
                    {"question": "How to test a bad starter relay with a multimeter", "usefulness": 0.85, "category": "starting"},
                ]
            }
        ),
        encoding="utf-8",
    )
    shutil.copy2(REAL_ROOT / "data" / "visual_policy.json", root / "data" / "visual_policy.json")


def _create_ready_project(
    root: Path,
    slug: str,
    *,
    state: str = "review",
    blocking_flags: int = 0,
    warning_flags: int = 0,
    coverage_ready: bool = True,
    qc_passed: bool = True,
    ai_visual: bool = False,
    sensitive_visual: bool = False,
) -> Project:
    proj = Project(root, slug)
    proj.write("topic.json", {"question": f"Topic for {slug}", "domain": "automotive", "theme": "workshop_slate"})
    proj.write(
        "status.json",
        {
            "pipeline": {"state": state, "history": [{"state": state, "at": "2026-10-18T10:00:00Z"}]},
            "stages": {},
        },
    )
    proj.write(
        "script.json",
        {
            "topic": f"Topic for {slug}",
            "generated_by": "test-model",
            "word_count": 1200,
            "estimated_minutes": 7.5,
            "targets": {"min": 800, "max": 2000},
            "sections": [{"id": "s1", "kind": "intro", "title": "Intro", "scenes": [{"headline": "H1", "narration": "Test narration."}]}],
        },
    )
    proj.write("evidence.json", {"sources": [], "claims": []})
    proj.write("storyboard.json", {"scene_count": 1, "scenes": [{"scene_id": "scene_001", "duration": 10.0}]})
    proj.write("resolutions.json", {})
    proj.write("review.md", "# Review\nTest review packet.")
    proj.write("coverage_matrix.json", {"ready": coverage_ready, "blockers": [] if coverage_ready else ["missing tier 1 source"]})

    flags = []
    for i in range(blocking_flags):
        flags.append({"id": f"F{i+1:02d}", "severity": "block", "kind": "unsupported_claim", "where": "s1", "message": "Blocking claim error"})
    for j in range(warning_flags):
        flags.append({"id": f"W{j+1:02d}", "severity": "warn", "kind": "style_warn", "where": "s1", "message": "Minor style warning"})
    proj.write("flags.json", flags)

    # Visual package files
    vdir = proj.dir / "visuals"
    (vdir / "selected" / "scene_001").mkdir(parents=True, exist_ok=True)
    asset_file = vdir / "selected" / "scene_001" / "asset.png"
    asset_file.write_bytes(b"fake-png-content-for-scene-001")
    from scripts.youtube_factory.phase3.project import sha256_file

    ahash = sha256_file(asset_file)
    sb_hash = sha256_file(proj.path("storyboard.json"))
    goal = "Brake caliper piston cutaway diagram" if sensitive_visual else "Clean exterior view of a parked sedan"
    proj.write(
        "visuals/visual_plan.json",
        {
            "storyboard_sha256": sb_hash,
            "scenes": [
                {
                    "scene_id": "scene_001",
                    "purpose": "illustrate",
                    "duration": 10.0,
                    "narration": "Test",
                    "visual_goal": goal,
                    "allow_text_only": False,
                    "existing_visual": {"media_class": "text_fallback"},
                }
            ],
        },
    )
    proj.write(
        "visuals/selection_report.json",
        {
            "storyboard_sha256": sb_hash,
            "scenes": [
                {
                    "scene_id": "scene_001",
                    "purpose": "illustrate",
                    "visual_goal": goal,
                    "selected": {
                        "provider": "openai_image" if ai_visual else "pexels",
                        "provider_asset_id": "asset_1",
                        "origin": "ai_generated" if ai_visual else "web",
                        "media_type": "image",
                        "title": "Test visual",
                        "creator": "Tester",
                        "license_name": "Pexels License",
                        "source_page_url": "https://example.com/1",
                        "rights": {"status": "approved"},
                        "score": 0.92,
                        "score_parts": {"action_match": 0.9},
                        "flags": ["AI_TECHNICAL_REVIEW_REQUIRED"] if ai_visual else [],
                        "sha256": ahash,
                        "selected_path": str(asset_file),
                    },
                }
            ],
        },
    )

    # Render report & QC files
    video_file = proj.dir / "ready_for_review" / "video.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"fake-mp4-video-stream")
    thumb_file = proj.dir / "ready_for_review" / "thumbnail.png"
    thumb_file.write_bytes(b"fake-png-thumbnail")
    proj.write(
        "render_report.json",
        {
            "video": str(video_file),
            "thumbnail": str(thumb_file),
            "qc_report": str(proj.path("render_qc.json")),
            "duration_seconds": 450.0,
            "qc_passed": qc_passed,
            "rendered_at": "2026-10-18T11:00:00Z",
            "ffprobe": {"streams": [{"codec_type": "video", "width": 1920, "height": 1080}, {"codec_type": "audio"}]},
        },
    )
    proj.write(
        "render_qc.json",
        {
            "passed": qc_passed,
            "warnings": [],
            "visual_qc": {"passed": qc_passed, "errors": [], "nontext_share": 0.70},
        },
    )
    return proj


def _mark_rendered(proj: Project) -> None:
    """Simulate the render step between the script/visual gates and render acceptance: the pipeline reaches ready_to_upload."""
    status = proj.read("status.json") or {"stages": {}}
    status["pipeline"]["state"] = "ready_to_upload"
    status["pipeline"]["history"].append({"state": "ready_to_upload", "at": "2026-10-18T11:00:00Z"})
    proj.write("status.json", status)


class FakeJobManager:
    def __init__(self) -> None:
        self.active: str | None = None


class Phase13AutomationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _init_temp_factory(self.root)
        self.store = AutomationStore(self.root / "ui" / "backend" / "data" / "automation.db")
        self.jobs = FakeJobManager()
        self.published_records: list[dict[str, Any]] = []
        self.attempts_by_slug: dict[str, dict[str, Any]] = {}

        def fake_gate(slug: str, include_attempt: bool = True) -> dict[str, Any]:
            proj = Project(self.root, slug)
            acc = proj.read("video_acceptance.json") or {}
            published = bool(acc.get("published"))
            return {
                "slug": slug,
                "title": f"Title for {slug}",
                "description": f"Description for {slug}",
                "tags": ["automotive", "diagnostics"],
                "defaults": {"title": f"Title for {slug}", "description": f"Description for {slug}"},
                "channel": {"id": "UCWlvSA0Pl8dR5vcouJv0l0g", "title": "Before You Replace It"},
                "eligible": acc.get("decision") == "accepted" and not published,
                "published": published,
                "blockers": [] if acc.get("decision") == "accepted" else ["render not accepted"],
                "thumbnailAvailable": True,
            }

        def fake_normalise(payload: dict[str, Any], *, require_future: bool = True) -> dict[str, Any]:
            return {
                "title": payload.get("title") or "Default Title",
                "description": payload.get("description") or "Default Desc",
                "visibility": payload.get("visibility") or "private",
                "publishAt": payload.get("publishAt"),
                "timezone": payload.get("timezone") or "America/Los_Angeles",
            }

        def fake_save_draft(slug: str, draft: dict[str, Any]) -> dict[str, Any]:
            p = self.root / "ui" / "backend" / "data" / f"draft_{slug}.json"
            p.write_text(json.dumps(draft), encoding="utf-8")
            return draft

        def fake_create_attempt(slug: str, draft: dict[str, Any], gate: dict[str, Any], *, job_id: str, attempt_id: str) -> dict[str, Any]:
            att = {"id": attempt_id, "slug": slug, "status": "preparing", "jobId": job_id}
            self.attempts_by_slug[slug] = att
            return att

        def fake_run_publish(slug: str, draft: dict[str, Any], attempt_id: str, log: Any) -> dict[str, Any]:
            proj = Project(self.root, slug)
            acc = proj.read("video_acceptance.json") or {}
            acc["published"] = True
            proj.write("video_acceptance.json", acc)
            rec = {"slug": slug, "videoId": f"yt_{slug[:8]}", "title": draft["title"], "visibility": draft["visibility"]}
            self.published_records.append(rec)
            self.attempts_by_slug[slug] = {"id": attempt_id, "slug": slug, "status": "completed", "videoId": rec["videoId"]}
            return rec

        def fake_latest_attempt(slug: str) -> dict[str, Any] | None:
            return self.attempts_by_slug.get(slug)

        self.engine = AutomationEngine(
            self.root,
            self.store,
            self.jobs,
            publish_gate_fn=fake_gate,
            normalise_draft_fn=fake_normalise,
            save_draft_fn=fake_save_draft,
            create_attempt_fn=fake_create_attempt,
            run_publish_job_fn=fake_run_publish,
            latest_attempt_fn=fake_latest_attempt,
        )

    def tearDown(self) -> None:
        self.engine.stop_background_scheduler()
        self.tmp.cleanup()

    # 1-5: Profile creation, editing, enable/disable, pause/resume, pause-after-current
    def test_profile_lifecycle_and_safe_defaults(self) -> None:
        raw = default_profile_payload()
        prof = validate_and_normalize_profile(raw)
        saved = self.store.save_profile(prof, is_new=True)
        self.assertEqual(saved["mode"], "ASSISTED")
        self.assertFalse(saved["enabled"])
        self.assertFalse(saved["gates"]["auto_script_approval"])
        self.assertFalse(saved["gates"]["auto_visual_approval"])
        self.assertFalse(saved["gates"]["auto_ai_visual_approval"])
        self.assertFalse(saved["gates"]["auto_render_acceptance"])
        self.assertFalse(saved["gates"]["auto_publish"])

        # Edit profile
        edited = validate_and_normalize_profile(
            {"name": "MWF Automotive", "ready_buffer": 2},
            existing=saved,
        )
        saved2 = self.store.save_profile(edited)
        self.assertEqual(saved2["name"], "MWF Automotive")
        self.assertEqual(saved2["ready_buffer"], 2)

        # Enable, pause, resume, pause_after_current
        saved2["enabled"] = True
        saved2["paused"] = True
        saved2["pause_after_current"] = True
        saved3 = self.store.save_profile(saved2)
        self.assertTrue(saved3["enabled"])
        self.assertTrue(saved3["paused"])
        self.assertTrue(saved3["pause_after_current"])

    # 6-11: Schedule calculations (daily, Mon/Wed/Fri, every-N-days, IANA timezone, DST transition, lead time)
    def test_schedule_calculations_and_dst_handling(self) -> None:
        now_ref = datetime(2026, 10, 19, 12, 0, 0, tzinfo=timezone.utc)  # Monday

        # Daily schedule
        p_daily = validate_and_normalize_profile(
            {
                "name": "Daily Channel",
                "schedule": {
                    "frequency_type": "daily",
                    "publish_time": "09:00",
                    "timezone": "America/Los_Angeles",
                    "production_lead_hours": 24,
                },
            }
        )
        slots_daily = compute_upcoming_slots(p_daily, now_utc=now_ref, max_slots=3)
        self.assertEqual(len(slots_daily), 3)
        # 09:00 PDT (UTC-7) = 16:00 UTC; lead time 24h = previous day 16:00 UTC
        self.assertEqual(slots_daily[0]["scheduled_publish_utc"], "2026-10-19T16:00:00Z")
        self.assertEqual(slots_daily[0]["production_start_utc"], "2026-10-18T16:00:00Z")

        # Mon/Wed/Fri schedule
        p_mwf = validate_and_normalize_profile(
            {
                "name": "MWF Channel",
                "schedule": {
                    "frequency_type": "weekdays",
                    "weekdays": ["MON", "WED", "FRI"],
                    "publish_time": "09:00",
                    "timezone": "America/Los_Angeles",
                    "production_lead_hours": 12,
                },
            }
        )
        slots_mwf = compute_upcoming_slots(p_mwf, now_utc=now_ref, max_slots=3)
        self.assertEqual(
            [s["scheduled_publish_local"][:10] for s in slots_mwf],
            ["2026-10-19", "2026-10-21", "2026-10-23"],  # Mon, Wed, Fri
        )

        # Every-N-days schedule
        p_every3 = validate_and_normalize_profile(
            {
                "name": "Every 3 Days",
                "schedule": {
                    "frequency_type": "every_n_days",
                    "every_n_days": 3,
                    "start_date": "2026-10-19",
                    "publish_time": "14:00",
                    "timezone": "UTC",
                    "production_lead_hours": 6,
                },
            }
        )
        slots_e3 = compute_upcoming_slots(p_every3, now_utc=now_ref, max_slots=3)
        self.assertEqual(
            [s["scheduled_publish_local"][:10] for s in slots_e3],
            ["2026-10-19", "2026-10-22", "2026-10-25"],
        )

        # DST transition test: US fall-back on 2026-11-01 (PDT -0700 -> PST -0800)
        dst_ref = datetime(2026, 10, 31, 12, 0, 0, tzinfo=timezone.utc)
        slots_dst = compute_upcoming_slots(p_daily, now_utc=dst_ref, max_slots=2)
        # Oct 31 at 09:00 PDT (-0700) is 16:00 UTC; Nov 1 at 09:00 PST (-0800) is 17:00 UTC
        self.assertEqual(slots_dst[0]["scheduled_publish_utc"], "2026-10-31T16:00:00Z")
        self.assertEqual(slots_dst[1]["scheduled_publish_utc"], "2026-11-01T17:00:00Z")

    # 13-17: Topic selection (manual queue, empty queue blocking, auto discovery, mixed, duplicate prevention)
    def test_topic_selection_modes_and_deduplication(self) -> None:
        # 1. Empty Manual Queue -> blocks cleanly with QUEUE_EMPTY
        prof_manual = self.store.save_profile(
            validate_and_normalize_profile({"name": "Manual Topic Test", "topic_strategy": "MANUAL_QUEUE"})
        )
        res_empty = select_topic_for_slot(self.root, prof_manual, self.store)
        self.assertFalse(res_empty["ok"])
        self.assertEqual(res_empty["code"], "QUEUE_EMPTY")

        # 2. Manual Queue with an item -> picks the queued item
        q = Queue(self.root)
        q.add("Why does my brake pedal sink slowly at stoplights?", domain="automotive")
        q.save()
        res_manual = select_topic_for_slot(self.root, prof_manual, self.store)
        self.assertTrue(res_manual["ok"])
        self.assertEqual(res_manual["source"], "manual_queue")
        self.assertIn("brake pedal sink", res_manual["queue_item"]["idea"])

        # 3. Auto Discovery -> excludes duplicates and picks highest scoring curated/discovered candidate
        prof_auto = self.store.save_profile(
            validate_and_normalize_profile({"name": "Auto Discovery Test", "topic_strategy": "AUTO_DISCOVERY"})
        )
        res_disc = select_topic_for_slot(self.root, prof_auto, self.store)
        self.assertTrue(res_disc["ok"])
        self.assertEqual(res_disc["source"], "auto_discovery")
        self.assertEqual(res_disc["candidate"]["question"], "Why does my alternator whine when accelerating?")

        # 4. Mixed mode -> uses remaining manual queue first, then falls back to discovery when queue is assigned
        prof_mixed = self.store.save_profile(
            validate_and_normalize_profile({"name": "Mixed Test", "topic_strategy": "MIXED"})
        )
        # Mark existing queue items as completed so queue is empty
        q2 = Queue(self.root)
        for item in q2.items:
            item["status"] = "completed"
        q2.save()
        res_mixed = select_topic_for_slot(self.root, prof_mixed, self.store)
        self.assertTrue(res_mixed["ok"])
        self.assertEqual(res_mixed["source"], "auto_discovery")
        # Must NOT pick the alternator topic again since it is now in the queue corpus!
        self.assertEqual(res_mixed["candidate"]["question"], "How to test a bad starter relay with a multimeter")

    # 18-23: Assisted Mode vs Full Automation Script, Visual, and Render Gates
    def test_script_visual_and_render_approval_gates(self) -> None:
        # Assisted mode stops at script review
        prof_assisted = self.store.save_profile(
            validate_and_normalize_profile({"name": "Assisted Gate Test", "mode": "ASSISTED"})
        )
        _create_ready_project(self.root, "proj_assisted", state="review")
        s_assisted = evaluate_auto_script_approval(self.root, "proj_assisted", prof_assisted, self.store)
        self.assertFalse(s_assisted["approved"])
        self.assertTrue(s_assisted["waiting_for_review"])

        # Full Automation with clean script -> auto-approves with reviewer "YouTubeFactory Automation" (never "Tyler")
        prof_full = self.store.save_profile(
            validate_and_normalize_profile(
                {
                    "name": "Full Gate Test",
                    "mode": "FULL_AUTOMATION",
                    "visual_permissions": {"allow_web_visuals": True, "allow_ai_visuals": True},
                    "gates": {
                        "auto_script_approval": True,
                        "stop_on_warning": True,
                        "auto_visual_approval": True,
                        "auto_ai_visual_approval": False,
                        "auto_render_acceptance": True,
                    },
                }
            )
        )
        proj_clean = _create_ready_project(self.root, "proj_clean", state="review")
        s_clean = evaluate_auto_script_approval(self.root, "proj_clean", prof_full, self.store)
        self.assertTrue(s_clean["approved"])
        approval_json = proj_clean.read("approval.json")
        self.assertEqual(approval_json["reviewer"], AUTOMATION_REVIEWER)
        self.assertNotEqual(approval_json["reviewer"], "Tyler")
        self.assertEqual(approval_json["approval_mode"], "full_automation")

        # Full Automation stops when script warnings exist and stop_on_warning is True
        _create_ready_project(self.root, "proj_warn", state="review", warning_flags=1)
        s_warn = evaluate_auto_script_approval(self.root, "proj_warn", prof_full, self.store)
        self.assertFalse(s_warn["approved"])
        self.assertTrue(s_warn["waiting_for_review"])

        # Visual auto-approval: passes for clean web visual
        v_clean = evaluate_auto_visual_approval(self.root, "proj_clean", prof_full, self.store)
        self.assertTrue(v_clean["approved"])

        # Visual auto-approval: blocks AI visual when auto_ai_visual_approval is False
        _create_ready_project(self.root, "proj_ai_blocked", state="approved", ai_visual=True)
        v_ai_blocked = evaluate_auto_visual_approval(self.root, "proj_ai_blocked", prof_full, self.store)
        self.assertFalse(v_ai_blocked["approved"])
        self.assertIn("Auto AI Visual Approval is off", v_ai_blocked["reason"])

        # Visual auto-approval: even with auto_ai_visual_approval=True, technically sensitive cutaway AI image stops for human review
        prof_full["gates"]["auto_ai_visual_approval"] = True
        _create_ready_project(self.root, "proj_ai_sensitive", state="approved", ai_visual=True, sensitive_visual=True)
        v_ai_sens = evaluate_auto_visual_approval(self.root, "proj_ai_sensitive", prof_full, self.store)
        self.assertFalse(v_ai_sens["approved"])
        self.assertIn("technically sensitive AI visual", v_ai_sens["reason"])

        # The mechanical-accuracy keywords and the rust-colour hint are car checks: a non-automotive video passes both
        for slug, car in (("proj_rust_car", True), ("proj_rust_history", False)):
            p = _create_ready_project(self.root, slug, state="approved", ai_visual=True, sensitive_visual=True)
            sel = p.read("visuals/selection_report.json")
            sel["scenes"][0]["selected"]["flags"] = list(sel["scenes"][0]["selected"].get("flags") or []) + ["POSSIBLE_RUST_COLOR"]
            p.write("visuals/selection_report.json", sel)
            if not car:
                p.write("topic.json", {**p.read("topic.json"), "domain": "general_education"})
            res = evaluate_auto_visual_approval(self.root, slug, prof_full, self.store)
            self.assertEqual(res["approved"], not car, res.get("reason"))

        # Render auto-acceptance fails closed (no exception) while the project has not been rendered yet
        r_unrendered = evaluate_auto_render_acceptance(self.root, "proj_clean", prof_full, self.store)
        self.assertFalse(r_unrendered["accepted"])
        self.assertTrue(r_unrendered["waiting_for_review"])
        self.assertIn("not ready_to_upload", r_unrendered["reason"])
        self.assertIsNone(proj_clean.read("video_acceptance.json"))

        # Render auto-acceptance: passes when QC passes and visual package matches
        _mark_rendered(proj_clean)
        r_clean = evaluate_auto_render_acceptance(self.root, "proj_clean", prof_full, self.store)
        self.assertTrue(r_clean["accepted"])
        acc_json = proj_clean.read("video_acceptance.json")
        self.assertEqual(acc_json["reviewer"], AUTOMATION_REVIEWER)
        self.assertEqual(acc_json["approval_mode"], "full_automation")

        # Render auto-acceptance: stops when render QC fails
        _create_ready_project(self.root, "proj_qc_fail", state="ready_to_upload", qc_passed=False)
        r_fail = evaluate_auto_render_acceptance(self.root, "proj_qc_fail", prof_full, self.store)
        self.assertFalse(r_fail["accepted"])
        self.assertTrue(r_fail["waiting_for_review"])

    # 24-28: Auto-publish confirmation, Phase 12 publisher reuse, duplicate slot & multi-slot assignment prevention
    def test_auto_publish_confirmation_and_slot_uniqueness(self) -> None:
        # Cannot enable auto_publish without exact confirmation text
        with self.assertRaises(ValueError):
            validate_and_normalize_profile(
                {
                    "name": "Bad Confirm",
                    "mode": "FULL_AUTOMATION",
                    "gates": {"auto_publish": True, "auto_publish_confirmation": "yes"},
                }
            )

        # Succeeds with exact confirmation text
        prof = self.store.save_profile(
            validate_and_normalize_profile(
                {
                    "name": "Confirmed Auto Publish",
                    "mode": "FULL_AUTOMATION",
                    "publishing": {"publish_mode": "PUBLISH_WHEN_READY", "visibility": "private"},
                    "gates": {
                        "auto_script_approval": True,
                        "auto_visual_approval": True,
                        "auto_render_acceptance": True,
                        "auto_publish": True,
                        "auto_publish_confirmation": AUTO_PUBLISH_CONFIRMATION_TEXT,
                    },
                    "enabled": True,
                }
            )
        )

        # Create two slots and verify one project cannot be assigned to both
        slots = self.engine.sync_profile_slots(prof, now_utc=datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc))
        self.assertGreaterEqual(len(slots), 2)
        s1, s2 = slots[0], slots[1]

        proj = _create_ready_project(self.root, "proj_pub_1", state="review")
        self.assertTrue(evaluate_auto_script_approval(self.root, "proj_pub_1", prof, self.store, slot_id=s1["id"])["approved"])
        self.assertTrue(evaluate_auto_visual_approval(self.root, "proj_pub_1", prof, self.store, slot_id=s1["id"])["approved"])
        _mark_rendered(proj)
        self.assertTrue(evaluate_auto_render_acceptance(self.root, "proj_pub_1", prof, self.store, slot_id=s1["id"])["accepted"])

        self.store.update_slot(s1["id"], assigned_project="proj_pub_1", status="READY")
        with self.assertRaises(ValueError):
            self.store.update_slot(s2["id"], assigned_project="proj_pub_1", status="READY")

        # Execute slot publish via Phase 12 bridge and verify it publishes once and never twice
        res1 = self.engine._execute_slot_publish(prof, self.store.get_slot(s1["id"]), "proj_pub_1", now_utc=datetime(2026, 10, 19, 16, 5, tzinfo=timezone.utc))
        self.assertEqual(res1["action"], "published")
        self.assertEqual(len(self.published_records), 1)

        res2 = self.engine._execute_slot_publish(prof, self.store.get_slot(s1["id"]), "proj_pub_1", now_utc=datetime(2026, 10, 19, 16, 10, tzinfo=timezone.utc))
        self.assertEqual(res2["action"], "already_published")
        self.assertEqual(len(self.published_records), 1)

    # 29: Budget pause behavior
    def test_budget_limits_pause_automation(self) -> None:
        prof = self.store.save_profile(
            validate_and_normalize_profile(
                {
                    "name": "Tight Budget",
                    "enabled": True,
                    "budgets": {
                        "max_spend_per_video": 0.50,
                        "max_spend_per_day": 0.10,  # Ledger already has $0.25 today!
                        "max_spend_per_week": 5.00,
                        "min_remaining_lifetime_budget": 0.50,
                    },
                }
            )
        )
        ok, reason, _ = evaluate_budget_limits(
            self.root,
            prof,
            now_utc=datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc),
        )
        self.assertFalse(ok)
        self.assertIn("Budget Limit", reason)

        # Tick should transition profile to paused with Budget Limit
        self.engine.tick(now_utc=datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc), force_profile_id=prof["id"])
        updated = self.store.get_profile(prof["id"])
        self.assertTrue(updated["paused"])
        self.assertIn("Budget Limit", updated["status_reason"])
        self.assertEqual(self.engine.overview(now_utc=datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc))["status"], "BUDGET PAUSED")

    # 30-32: Missed-slot policies, restart recovery, and single-heavy-job lock
    def test_missed_slot_policies_recovery_and_heavy_job_lock(self) -> None:
        prof = self.store.save_profile(
            validate_and_normalize_profile(
                {
                    "name": "Recovery Profile",
                    "enabled": True,
                    "missed_slot_policy": "HOLD_FOR_NEXT_SLOT",
                }
            )
        )
        past_slot = self.store.ensure_slot(
            {
                "id": "recovery-profile__2026-10-16T09-00-America-Los_Angeles",
                "profile_id": prof["id"],
                "scheduled_publish_local": "2026-10-16T09:00:00-0700",
                "scheduled_publish_utc": "2026-10-16T16:00:00Z",
                "production_start_utc": "2026-10-15T16:00:00Z",
                "timezone": "America/Los_Angeles",
                "assigned_project": "proj_carried",
                "status": "READY",
            }
        )
        # Recover at a later date: past slot should become MISSED and carry 'proj_carried' to the next upcoming slot
        rec = self.engine.recover_on_startup(now_utc=datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc))
        self.assertIn(past_slot["id"], rec["missed_handled"])
        old_slot = self.store.get_slot(past_slot["id"])
        self.assertEqual(old_slot["status"], "MISSED")

        upcoming = [s for s in self.store.list_slots(prof["id"]) if s["id"] != past_slot["id"]]
        self.assertEqual(upcoming[0]["assigned_project"], "proj_carried")
        self.assertEqual(upcoming[0]["status"], "READY")

        # Single-heavy-job lock defers tick when JobManager is active
        self.jobs.active = "job_123456"
        tick_res = self.engine.tick(now_utc=datetime(2026, 10, 19, 16, 0, tzinfo=timezone.utc))
        self.assertEqual(tick_res["status"], "deferred_heavy_job")
        self.jobs.active = None

    def test_factory_autopilot_lock_blocks_tick_and_run_now(self) -> None:
        """A factory CLI/autopilot run holding queue/autopilot.lock must defer the scheduler and refuse Run Now (Phase 13 validation)."""
        import ui.backend.app as backend_app
        from scripts.youtube_factory.core.autopilot import lock_for

        prof = self.store.save_profile(validate_and_normalize_profile({"name": "Lock Test", "enabled": True}))
        self.assertFalse(self.engine.is_heavy_job_running())
        lock = lock_for(self.root)
        lock.acquire("factory.py autopilot (test)")
        try:
            self.assertTrue(self.engine.is_heavy_job_running())
            tick_res = self.engine.tick(force_profile_id=prof["id"])
            self.assertEqual(tick_res["status"], "deferred_heavy_job")
            with patch.object(backend_app, "automation_store", self.store), patch.object(backend_app, "automation_engine", self.engine):
                r = TestClient(backend_app.app).post(f"/api/automation/profiles/{prof['id']}/run-now")
            self.assertEqual(r.status_code, 409)
            self.assertFalse([e for e in self.store.list_events(limit=50) if e["event_type"].startswith("topic")])
        finally:
            lock.release()
        self.assertFalse(self.engine.is_heavy_job_running())

    # 33: FastAPI endpoints integration test
    def test_fastapi_automation_endpoints(self) -> None:
        import ui.backend.app as backend_app

        with patch.object(backend_app, "automation_store", self.store), patch.object(
            backend_app, "automation_engine", self.engine
        ):
            client = TestClient(backend_app.app)
            r0 = client.get("/api/automation")
            self.assertEqual(r0.status_code, 200)
            self.assertEqual(r0.json()["status"], "OFF")

            r_create = client.post(
                "/api/automation/profiles",
                json={"name": "API Test Profile", "mode": "ASSISTED", "ready_buffer": 2},
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            self.assertEqual(r_create.status_code, 201)
            pid = r_create.json()["id"]

            r_en = client.post(f"/api/automation/profiles/{pid}/enable", headers={"Origin": "http://127.0.0.1:8765"})
            self.assertEqual(r_en.status_code, 200)
            self.assertGreater(len(r_en.json()["upcomingSlots"]), 0)

            r_cal = client.get("/api/automation/calendar")
            self.assertEqual(r_cal.status_code, 200)
            self.assertGreater(len(r_cal.json()["slots"]), 0)

            r_skip = client.post(f"/api/automation/profiles/{pid}/skip-next", headers={"Origin": "http://127.0.0.1:8765"})
            self.assertEqual(r_skip.status_code, 200)
            self.assertEqual(r_skip.json()["skippedSlot"]["status"], "SKIPPED")

            r_pause = client.post(f"/api/automation/profiles/{pid}/pause", headers={"Origin": "http://127.0.0.1:8765"})
            self.assertEqual(r_pause.status_code, 200)
            self.assertTrue(r_pause.json()["paused"])

            from test_phase132_runtime import FakeSchtasks  # never the real Task Scheduler in tests

            with patch.object(backend_app, "WINDOWS_TASKS", FakeSchtasks()):
                r_win = client.post(
                    "/api/automation/windows-startup",
                    json={"startWithWindows": True, "runMinimized": True, "applyOsTask": False},
                    headers={"Origin": "http://127.0.0.1:8765"},
                )
            self.assertEqual(r_win.status_code, 200)
            self.assertTrue(r_win.json()["startWithWindows"])  # the saved preference ...
            self.assertEqual(r_win.json()["taskStatus"], "Not Installed")  # ... is not an installed task


if __name__ == "__main__":
    unittest.main()

