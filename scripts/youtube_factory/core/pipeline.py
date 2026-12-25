"""`factory.py make "<idea>"` / `resume <slug>` / `publish <slug>`: the resumable master pipeline.

Stages (state after the stage):
  intake          -> classified       (free: classify, profile, theme, research plan)
  research        -> researching / evidence_ready   (PAID: find-sources + close-gaps; needs --allow-paid and a project budget)
  script          -> scripted         (PAID: multipass writer; deterministic cards; needs --allow-paid)
  checks          -> review           (free: checks, storyboard, narration file)
  [HUMAN GATE]    approve the script  (factory.py approve ...)
  render          -> rendering -> rendered -> qc_passed   (free, local)
  package         -> ready_to_upload  (ready_for_review/ folder)
  [HUMAN GATE]    publish             (factory.py publish <slug> --confirm) -> uploaded

Every stage is idempotent (paid responses are cached), so a failed or interrupted run resumes at the failed stage.
Projects created before Phase 7 (no pipeline state) are reported read-only and never modified here.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..phase3.config import Settings
from ..phase3.project import ApprovalError, Project
from . import budget as B
from . import state as S
from .ideas import new_idea
from .profiles import load_profile
from .themes import apply_theme, select_theme


# ---------------------------------------------------------------- stage implementations (replaceable in tests)

def _research(settings: Settings, project: Project, cap: float, progress: Callable[[str], None]) -> float:
    from ..phase5.gaps import close_gaps
    from ..phase5.run import find_sources

    spent = 0.0
    if not project.path("source_discovery.json").exists():
        r = find_sources(settings, project, allow_paid=True, run_cap=cap, progress=progress)
        spent += r["cost"]["cost_usd"]
    left = max(0.0, cap - spent)
    if left > 0.005:
        r = close_gaps(settings, project, allow_paid=True, run_cap=left, progress=progress)
        spent += r["cost"]["cost_usd"]
    return spent


def _ledger_total(settings: Settings) -> float | None:
    try:
        from ..phase3.llm import SpendLedger

        return float(SpendLedger(settings.spend_ledger).total())
    except Exception:  # noqa: BLE001
        return None


def _paid_stage(settings: Settings, project: Project, stage: str, fn: Callable[[], float]) -> float:
    """Run a paid stage. If it raises AFTER paying for calls, the money is still recorded in the project budget (the lifetime
    ledger delta of this run; only one production project runs at a time), then the error propagates as before."""
    before = _ledger_total(settings)
    try:
        return fn()
    except Exception:
        after = _ledger_total(settings)
        if before is not None and after is not None and after - before > 1e-9:
            B.record(project, stage, round(after - before, 6), f"{stage} run that FAILED after paid calls (cost taken from the lifetime ledger)")
        raise


MIN_VERIFIED_FOR_SCRIPT = 5   # phase3.multipass.run_multipass refuses to write from fewer verified claims


def _coverage_ready(project: Project) -> tuple[bool, list[str]]:
    m = project.read("coverage_matrix.json", None)
    if not m:
        return False, ["no coverage matrix yet"]
    blockers = list(m.get("blockers", []))
    n = m.get("verified_claims")
    if n is not None and n < MIN_VERIFIED_FOR_SCRIPT:   # the script writer refuses below this: stop at research, where a retry searches again
        blockers.append(f"only {n} verified claim(s); the script needs at least {MIN_VERIFIED_FOR_SCRIPT}")
    return bool(m.get("ready")) and not blockers, blockers


def _script(settings: Settings, project: Project, cap: float, progress: Callable[[str], None]) -> float:
    from ..phase3.workflow import write_script_multipass

    script = write_script_multipass(settings, project, allow_paid=True, run_cap=cap, progress=progress)
    return float(script.get("paid_cost", {}).get("cost_usd", 0.0))


def _checks(settings: Settings, project: Project, progress: Callable[[str], None]) -> dict[str, Any]:
    from ..phase3.workflow import check_and_storyboard

    summary = check_and_storyboard(settings, project)
    write_narration_review(project)
    return summary


def _render(settings: Settings, project: Project, progress: Callable[[str], None], **render_kw: Any) -> dict[str, Any]:
    """render_kw: passed to workflow.render (Edit Scene passes reuse_unchanged_from)."""
    from ..phase3.workflow import render

    ensure_metadata(settings, project)
    topic = project.read("topic.json")
    profile = load_profile(settings.root, topic["domain"]) if topic.get("domain") else None
    theme = select_theme(settings.root, topic, profile)
    design = usable_design(settings, project, theme, topic.get("design"), progress)
    with apply_theme(settings.root, theme, design):
        return render(settings, project, **render_kw)


# What to give up, in order, when a custom design would fail the layout checks for this script (long words in a wide font, say)
DESIGN_FALLBACKS: tuple[tuple[str, ...], ...] = ((), ("titleSize", "captionSize"), ("titlePosition",), ("titleFont", "bodyFont"))


def usable_design(settings: Settings, project: Project, theme: str, design: dict[str, Any] | None, progress: Callable[[str], None]) -> dict[str, Any] | None:
    """The customer's design with anything that does not fit this script left out: a design never stops a video.
    The colours always stay (core/design.py already made them readable). Uses the renderer's own layout QC; free and local."""
    if not design:
        return None
    from ..phase3.scriptgen import word_targets
    from ..phase3.workflow import layout_preflight

    board = project.read("storyboard.json")
    wpm = ((project.read("script.json") or {}).get("targets") or word_targets(settings.root))["wpm"]
    left_out: list[str] = []
    for drop in DESIGN_FALLBACKS:
        left_out += [k for k in drop if k in design]
        trial = {k: v for k, v in design.items() if k not in left_out}
        if drop and not any(k in design for k in drop):
            continue
        with apply_theme(settings.root, theme, trial):
            errors = layout_preflight(settings, project, board, wpm)
        if not errors:
            break
        project.logger().warning("custom design without %s fails layout: %s", left_out or "changes", errors[:5])
    if left_out:
        progress(f"Your design was adjusted to fit this video's text (left out: {', '.join(left_out)}).")
    return trial


@dataclass
class Stages:
    research: Callable[..., float] = _research
    coverage_ready: Callable[..., tuple[bool, list[str]]] = _coverage_ready
    script: Callable[..., float] = _script
    checks: Callable[..., dict[str, Any]] = _checks
    render: Callable[..., dict[str, Any]] = _render


@dataclass
class RunResult:
    slug: str
    state: str
    stopped: str
    actions: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"slug": self.slug, "state": self.state, "stopped": self.stopped, "actions": self.actions}


# ---------------------------------------------------------------- the loop

def run_pipeline(settings: Settings, project: Project, *, allow_paid: bool, progress: Callable[[str], None] = print, stages: Stages | None = None,
                 max_steps: int = 20) -> RunResult:
    st = stages or Stages()
    if not S.pipeline(project):
        inferred = S.infer_legacy_state(project)
        return RunResult(project.slug, inferred, "legacy project (created before Phase 7): managed with the Phase 3/5 commands; nothing changed")
    actions: list[str] = []
    for _ in range(max_steps):
        cur = S.resume_point(project)
        stage = None
        try:
            if cur == "idea":
                S.advance(project, "classified", note="resumed intake")
                continue
            if cur in ("classified", "researching"):
                stage = "research"
                fmt = (project.read("topic.json") or {}).get("format")
                if fmt in ("story", "commentary"):   # fiction, or commentary on the customer's own footage: nothing to research
                    S.advance(project, "evidence_ready", skip_ok=True, note=f"{fmt}: no research")
                    actions.append(f"{fmt}: research skipped")
                    continue
                if cur == "researching" or project.path("coverage_matrix.json").exists():
                    ready, blockers = st.coverage_ready(project)
                    if ready:
                        S.advance(project, "evidence_ready", skip_ok=True)
                        actions.append("coverage gate passed")
                        continue
                if not allow_paid:
                    return RunResult(project.slug, cur, "research plan ready; paid research needs --allow-paid --budget <USD>", actions)
                cap = B.require(project, "research")
                if cur == "classified":
                    S.advance(project, "researching")
                progress(f"[research] cap ${cap:.4f}")
                spent = _paid_stage(settings, project, "research", lambda: st.research(settings, project, cap, progress))
                B.record(project, "research", spent, "find-sources/close-gaps")
                actions.append(f"research ${spent:.4f}")
                ready, blockers = st.coverage_ready(project)
                if not ready:
                    return RunResult(project.slug, "researching", "coverage gate not met: " + "; ".join(blockers), actions)
                S.advance(project, "evidence_ready")
                actions.append("coverage gate passed")
                continue
            if cur == "evidence_ready":
                stage = "script"
                if not allow_paid:
                    return RunResult(project.slug, cur, "evidence ready; paid script generation needs --allow-paid --budget <USD>", actions)
                cap = B.require(project, "script")
                progress(f"[script] cap ${cap:.4f}")
                spent = _paid_stage(settings, project, "script", lambda: st.script(settings, project, cap, progress))
                B.record(project, "script", spent, "multipass writer")
                S.advance(project, "scripted")
                actions.append(f"script ${spent:.4f}")
                continue
            if cur == "scripted":
                stage = "checks"
                summary = st.checks(settings, project, progress)
                if summary.get("blocking"):
                    return RunResult(project.slug, cur, f"{summary['blocking']} blocking flag(s): fix them (review.md), then resume", actions)
                S.advance(project, "review")
                actions.append("checks passed")
                continue
            if cur == "review":
                try:
                    project.check_render_allowed()
                except ApprovalError:
                    return RunResult(project.slug, cur, "HUMAN GATE: " + S.HUMAN_GATES["review"].replace("<slug>", project.slug), actions)
                S.advance(project, "approved")
                continue
            if cur in ("approved", "rendering"):
                stage = "render"
                if cur == "approved":
                    S.advance(project, "rendering")
                report = st.render(settings, project, progress)
                S.advance(project, "rendered", video=report.get("video"))
                if not report.get("qc_passed"):
                    S.fail(project, "qc", "render QC failed; see render_qc.json")
                    return RunResult(project.slug, "failed", "render QC failed", actions)
                S.advance(project, "qc_passed")
                actions.append("rendered + QC passed")
                continue
            if cur in ("rendered", "qc_passed"):
                stage = "package"
                if cur == "rendered":
                    S.advance(project, "qc_passed", note="QC accepted on resume")
                files = assemble_ready_for_review(project)
                S.advance(project, "ready_to_upload", files=files)
                actions.append("ready_for_review/ assembled")
                continue
            if cur == "ready_to_upload":
                from .publishing import profile_for_project, publish_blockers

                topic = project.read("topic.json")
                blocked = publish_blockers(settings.root, profile_for_project(settings.root, topic), topic=topic)
                if blocked:  # Phase 8.1: the video is finished; publishing is a separate, blocked stage
                    return RunResult(project.slug, cur, "VIDEO READY for review in ready_for_review/; publishing BLOCKED: " + "; ".join(blocked), actions)
                return RunResult(project.slug, cur, "HUMAN GATE: " + S.HUMAN_GATES["ready_to_upload"].replace("<slug>", project.slug), actions)
            if cur == "uploaded":
                return RunResult(project.slug, cur, "done: uploaded", actions)
        except (B.ProjectBudgetExceeded,) as exc:
            return RunResult(project.slug, cur, f"budget: {exc}", actions)
        except Exception as exc:  # noqa: BLE001 - record and stop; resume retries this stage
            S.fail(project, stage or cur, f"{type(exc).__name__}: {exc}")
            return RunResult(project.slug, "failed", f"stage '{stage or cur}' failed: {exc}. Fix the cause, then: factory.py resume {project.slug}", actions)
    return RunResult(project.slug, S.resume_point(project), "step limit reached", actions)


def make(settings: Settings, idea: str, *, allow_paid: bool = False, budget: float | None = None, research_budget: float | None = None,
         script_budget: float | None = None, domain: str | None = None, theme: str | None = None, allow_duplicate: str = "",
         progress: Callable[[str], None] = print, stages: Stages | None = None, exclude: set[str] | None = None) -> RunResult:
    """exclude: duplicate-check identifiers to ignore, e.g. {"queue/I3"} when producing queue item I3 itself (Phase 18)."""
    if allow_paid and not budget:
        raise ApprovalError("--allow-paid needs --budget <USD> (the project's total paid budget).")
    project = new_idea(settings.root, idea, domain=domain, theme=theme, allow_duplicate=allow_duplicate, exclude=exclude)
    progress(f"created projects/{project.slug} ({project.read('topic.json')['domain']}, theme {project.read('topic.json')['theme']})")
    if budget:
        B.set_budget(project, budget, research_budget, script_budget)
    return run_pipeline(settings, project, allow_paid=allow_paid, progress=progress, stages=stages)


def resume(settings: Settings, slug: str, *, allow_paid: bool = False, budget: float | None = None, research_budget: float | None = None,
           script_budget: float | None = None, progress: Callable[[str], None] = print, stages: Stages | None = None) -> RunResult:
    project = Project(settings.root, slug)
    if not project.exists():
        raise ApprovalError(f"No project '{slug}'.")
    if budget and S.pipeline(project):
        B.set_budget(project, budget, research_budget, script_budget)
    return run_pipeline(settings, project, allow_paid=allow_paid, progress=progress, stages=stages)


# ---------------------------------------------------------------- artifacts

def write_narration_review(project: Project) -> Path:
    script = project.read("script.json")
    out = []
    for sec in script["sections"]:
        out += [sec.get("title", sec["id"]).upper(), "", " ".join(st["text"] for sc in sec["scenes"] for st in sc.get("sentences", [])), ""]
    path = project.path("final_narration_review.txt")
    path.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    return path


def ensure_metadata(settings: Settings, project: Project) -> dict[str, Any]:
    """Local metadata generation when available; otherwise a deterministic fallback built from the project itself."""
    meta = project.read("metadata.json", None)
    if meta:
        return meta
    topic = project.read("topic.json")
    if topic.get("domain", "automotive") != "automotive":  # Phase 8: profile-aware deterministic metadata
        from .metadata_generic import build_metadata, thumbnail_input

        profile = load_profile(settings.root, topic["domain"])
        pack = project.evidence()
        sources = [{"title": s.title, "url": s.url, "domain": s.domain} for s in pack.sources if s.status == "ok"
                   and any(c.source_id == s.id and c.status == "verified" for c in pack.claims)]
        meta = build_metadata(idea=topic.get("idea") or topic["question"], profile=profile, script=project.read("script.json") or {}, sources=sources)
        meta["thumbnail"] = thumbnail_input(topic.get("idea") or topic["question"], profile)
        project.write("metadata.json", meta)
        return meta
    try:
        from ..phase3.workflow import make_metadata

        return make_metadata(settings, project)
    except Exception:  # noqa: BLE001 - local model unavailable: deterministic metadata
        profile = load_profile(settings.root, topic["domain"]) if topic.get("domain") else None
        script = project.read("script.json") or {}
        first = " ".join(st["text"] for sec in script.get("sections", [])[:1] for sc in sec["scenes"] for st in sc.get("sentences", []))
        disclaimer = (profile or {}).get("disclaimer", {})
        desc = first + ("\n\n" + disclaimer["text"] if disclaimer.get("needed") else "")
        meta = {"titles": [topic.get("idea") or topic["question"]], "thumbnail_headlines": [], "description": desc, "affiliate_categories": [],
                "generated_by": "deterministic fallback (no model)", "selected": {"title": 0}}
        project.write("metadata.json", meta)
        return meta


PACKAGE_NAMES = {"video": "video.mp4", "thumbnail": "thumbnail.png", "narration": "narration.txt", "research_report": "research_report.md",
                 "coverage_matrix": "coverage_matrix.md", "metadata": "metadata.json", "qc": "qc.json",
                 "captions": "captions.srt"}
FIXTURE_MARKER = "NON-PUBLISHABLE_TEST_FIXTURE.txt"


def package_ready_for_review(dest: Path, files: dict[str, Path | None], *, fixture: bool, publish_hint: str) -> list[str]:
    """Shared by production and fixtures: the same file names and checks. Fixture packages carry a non-publishable marker."""
    dest.mkdir(parents=True, exist_ok=True)
    copied, missing = [], []
    for key, name in PACKAGE_NAMES.items():
        src = files.get(key)
        if src and Path(src).exists():
            shutil.copy2(src, dest / name)
            copied.append(name)
        else:
            missing.append(name)
    if fixture:
        (dest / FIXTURE_MARKER).write_text("NON-PUBLISHABLE TEST FIXTURE\nSynthetic narration and TEST ONLY evidence. factory.py publish refuses this package.\n", encoding="utf-8")
        copied.append(FIXTURE_MARKER)
    readme = ("NON-PUBLISHABLE TEST FIXTURE - layout/render validation only.\n" if fixture else
              f"Review every file here. Publishing requires: {publish_hint}\n")
    (dest / "README.txt").write_text(readme + (f"Missing: {', '.join(missing)}\n" if missing else ""), encoding="utf-8")
    return copied


def assemble_ready_for_review(project: Project) -> list[str]:
    report = project.read("render_report.json", {}) or {}
    files = {"video": Path(report["video"]) if report.get("video") else None, "thumbnail": Path(report["thumbnail"]) if report.get("thumbnail") else None,
             "narration": project.path("final_narration_review.txt"), "research_report": project.path("research_report.md"),
             "coverage_matrix": project.path("coverage_matrix.md"), "metadata": project.path("metadata.json"), "qc": project.path("render_qc.json"),
             "captions": project.path("captions.srt")}
    fixture = bool(project.read("topic.json").get("fixture"))
    copied = package_ready_for_review(project.path("ready_for_review"), files, fixture=fixture, publish_hint=f"factory.py publish {project.slug} --confirm")
    src, dest = project.path("shorts"), project.path("ready_for_review") / "shorts"   # vertical Shorts cut from this render (2026-11-19)
    if dest.exists():
        shutil.rmtree(dest)
    if (src / "shorts.json").is_file():
        dest.mkdir(parents=True)
        for f in [src / "shorts.json", *sorted(src.glob("short_*.mp4"))]:
            shutil.copy2(f, dest / f.name)
            copied.append(f"shorts/{f.name}")
    return copied


def invalidate_render(settings: Settings, slug: str, *, reason: str, affected: list[str] | None = None, reviewer: str = "human",
                      force: bool = False) -> dict[str, Any]:
    """Phase 8.5: reject a finished render after human review. Archives ready_for_review/ and the render report/QC under
    render_archive/<timestamp>/, records the event, and returns the project to 'approved' (approval stays valid)."""
    from datetime import datetime, timezone

    project = Project(settings.root, slug)
    if not project.exists():
        raise ApprovalError(f"No project '{slug}'.")
    if S.current(project) == "uploaded":
        raise ApprovalError(f"{slug} is already uploaded; invalidate-render never touches published videos.")
    project.check_render_allowed()  # the approval must still be valid; it is not changed here
    if S.current(project) == "rendering" and not force:  # checked BEFORE anything is archived or moved
        raise ApprovalError("a render is in progress (state is 'rendering'); invalidate-render would pull the state out from under it. Wait for it to finish. Use --force only if no render process is running (e.g. a crashed render left the state stuck).")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = project.path("render_archive") / stamp
    dest.mkdir(parents=True, exist_ok=True)
    moved = []
    rfr = project.path("ready_for_review")
    if not rfr.exists() and project.path("render_report.json").exists():
        assemble_ready_for_review(project)
    if rfr.exists():
        shutil.move(str(rfr), str(dest / "ready_for_review"))
        moved.append("ready_for_review/")
    for name in ("render_report.json", "render_qc.json", "visual_qc_prerender.json"):
        if project.path(name).exists():
            shutil.move(str(project.path(name)), str(dest / name))
            moved.append(name)
    for log_name in (f"{project.video_id}_qc.json", f"{project.video_id}_manifest.json"):
        log_file = settings.root / "logs" / log_name
        if log_file.exists():
            shutil.copy2(log_file, dest / log_file.name)
            moved.append(f"logs/{log_file.name} (copy)")
    nar_wav = settings.root / "videos" / ".build" / project.video_id / "narration_full.wav"
    if nar_wav.exists():
        shutil.copy2(nar_wav, dest / "narration_full.wav")
        moved.append(f"videos/.build/{project.video_id}/narration_full.wav (copy)")
    note = {"at": stamp, "reason": reason, "affected_scenes": affected or [], "reviewer": reviewer, "archived": moved,
            "note": "Defective render rejected after human review. Media files in videos/ and thumbnails/ are overwritten by the next render; "
                    "the archived ready_for_review/ keeps the rejected copies."}
    (dest / "REJECTED.json").write_text(json.dumps(note, indent=2, ensure_ascii=False), encoding="utf-8")
    S.invalidate_render(project, reason=reason, affected=affected, reviewer=reviewer, force=force)
    project.set_stage("render_rejected", reason=reason, archive=str(dest.relative_to(project.dir)), affected=affected or [])
    return {"archive": str(dest), "archived": moved, "state": S.current(project), "resume_point": S.resume_point(project)}


def publish(settings: Settings, slug: str, *, confirm: bool, runner: Callable[..., Any] = subprocess.run, progress: Callable[[str], None] = print,
            metadata_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Upload with the existing, unchanged uploader (publish_youtube.py) using a per-project config."""
    if not re.fullmatch(r"[a-z0-9_]+", slug):
        raise ApprovalError(f"Invalid project slug '{slug}'.")
    project = Project(settings.root, slug)
    if not project.exists():
        raise ApprovalError(f"No project '{slug}'.")
    from .publishing import build_upload_config, profile_for_project, publish_blockers, uploader_args

    topic = project.read("topic.json")
    is_fixture = bool(topic.get("fixture")) or (project.path("ready_for_review") / FIXTURE_MARKER).exists()
    if is_fixture:
        raise ApprovalError(f"{slug} is a NON-PUBLISHABLE TEST FIXTURE; publish refuses fixtures.")
    profile = profile_for_project(settings.root, topic)
    meta = project.read("metadata.json", {}) or {}
    blockers = publish_blockers(settings.root, profile, topic=topic, meta=meta)
    if blockers:  # profile/channel safety: checked before the --confirm branch, so --confirm cannot bypass it
        raise ApprovalError(f"Publishing {slug} is BLOCKED (profile '{profile['id']}'):\n  - " + "\n  - ".join(blockers)
                            + "\nThe video can still be made and reviewed; configure a production channel for this profile to publish.")
    if S.resume_point(project) != "ready_to_upload":
        raise ApprovalError(f"{slug} is at '{S.resume_point(project)}', not ready_to_upload. Run factory.py resume {slug} first.")
    project.check_render_allowed()  # approval must still be valid
    report = project.read("render_report.json", {}) or {}
    config = build_upload_config(profile, report=report, meta=meta, fallback_title=topic["question"])
    # UI review metadata stays separate from the accepted project metadata/render.
    # Channel, category, credentials, and synthetic-media policy remain profile-owned.
    if metadata_overrides:
        if "title" in metadata_overrides:
            config["title"] = metadata_overrides["title"]
        if "description" in metadata_overrides:
            config["description"] = metadata_overrides["description"]
        if "visibility" in metadata_overrides:
            config["privacy"] = metadata_overrides["visibility"]
        if "publish_at" in metadata_overrides:
            config["publish_at"] = metadata_overrides["publish_at"]
            if config["publish_at"]:
                # YouTube scheduling requires private upload status. It becomes public
                # at publishAt, matching the existing uploader's build_status behavior.
                config["privacy"] = "private"
    cfg_path = project.path("youtube_publish.json")
    cfg_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    progress(f"Upload plan: '{config['title']}' ({config['privacy']}) -> channel {config['expected_channel_title']} ({config['expected_channel_id']}) using {cfg_path.name}")
    if not confirm:
        return {"uploaded": False, "config": str(cfg_path), "note": "dry run: pass --confirm to upload"}
    proc = runner([sys.executable, str(settings.root / "publish_youtube.py"), "--config", str(cfg_path), "--yes", *uploader_args(settings.root, profile)],
                  cwd=str(settings.root), capture_output=True, text=True)
    out = (proc.stdout or "") + (proc.stderr or "")
    m = re.search(r"Video ID:\s*([A-Za-z0-9_-]{6,})", out)
    if proc.returncode != 0 or not m:
        S.fail(project, "publish", out[-400:])
        raise ApprovalError("Upload failed; see projects/" + slug + "/status.json")
    S.advance(project, "uploaded", video_id=m.group(1))
    project.set_stage("uploaded", video_id=m.group(1))
    return {"uploaded": True, "video_id": m.group(1), "config": str(cfg_path)}
