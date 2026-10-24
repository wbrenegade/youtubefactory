"""Per-video project directories, review state, and approval rules."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .checks import Flag, load_flags
from .evidence import EvidencePack

PROTECTED_VIDEO_IDS = ("video_001", "video_001_v2")
APPROVAL_FILES = ("script.json", "evidence.json", "storyboard.json", "resolutions.json")


class ApprovalError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:max_len].rstrip("_") or "untitled"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


@dataclass
class Project:
    root: Path
    slug: str

    @property
    def dir(self) -> Path:
        return self.root / "projects" / self.slug

    def path(self, name: str) -> Path:
        return self.dir / name

    @property
    def video_id(self) -> str:
        return f"p3_{self.slug}"[:64]

    def exists(self) -> bool:
        return self.path("topic.json").exists()

    def read(self, name: str, default: Any = None) -> Any:
        p = self.path(name)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    def write(self, name: str, data: Any) -> Path:
        p = self.path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return p

    def evidence(self) -> EvidencePack:
        return EvidencePack.load(self.path("evidence.json"))

    def logger(self) -> logging.Logger:
        logger = logging.getLogger(f"ytf.project.{self.slug}")
        if not any(isinstance(h, logging.FileHandler) for h in logger.handlers):
            (self.dir / "logs").mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(self.dir / "logs" / "factory.log", encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            logger.addHandler(fh)
            logging.getLogger("ytf").addHandler(fh)
            logging.getLogger("ytf").setLevel(logging.INFO)
            logger.setLevel(logging.INFO)
        return logger

    # ---- status

    def set_stage(self, stage: str, **info: Any) -> None:
        status = self.read("status.json", {"stages": {}})
        status["stages"][stage] = {"at": now(), **info}
        status["updated_at"] = now()
        self.write("status.json", status)

    def stage(self, stage: str) -> dict[str, Any] | None:
        return self.read("status.json", {"stages": {}})["stages"].get(stage)

    # ---- review & approval

    def flags(self) -> list[Flag]:
        return load_flags(self.path("flags.json"))

    def resolutions(self) -> dict[str, Any]:
        return self.read("resolutions.json", {})

    def resolve(self, flag_id: str, reviewer: str, note: str) -> None:
        flag = next((f for f in self.flags() if f.id == flag_id), None)
        if flag is None:
            raise ApprovalError(f"No flag {flag_id} in {self.slug}.")
        if flag.severity == "block":
            raise ApprovalError(f"{flag_id} is a blocking flag ({flag.kind}): fix the script or evidence, then re-run checks. It cannot be waived.")
        if not reviewer.strip() or len(note.strip()) < 10:
            raise ApprovalError("A reviewer name and a note of at least 10 characters are required.")
        res = self.resolutions()
        res[flag_id] = {"reviewer": reviewer.strip(), "note": note.strip(), "at": now(), "message": flag.message, "where": flag.where}
        self.write("resolutions.json", res)
        self.invalidate_approval("flag resolution changed")

    def unresolved(self) -> list[Flag]:
        res = self.resolutions()
        out = []
        for f in self.flags():
            r = res.get(f.id)
            # a resolution only counts for the same flag text (flags are re-numbered when checks re-run)
            if f.severity == "block" or not r or r.get("message") != f.message or r.get("where") != f.where:
                out.append(f)
        return out

    def hashes(self) -> dict[str, str]:
        return {name: sha256_file(self.path(name)) for name in APPROVAL_FILES}

    def approve(self, reviewer: str, *, confirm_reviewed: bool) -> dict[str, Any]:
        if not confirm_reviewed:
            raise ApprovalError("Approval requires --i-have-reviewed: confirm you read review.md, the sources, and the script.")
        if not reviewer.strip():
            raise ApprovalError("Approval requires --reviewer NAME.")
        for name in ("script.json", "evidence.json", "storyboard.json", "flags.json", "review.md"):
            if not self.path(name).exists():
                raise ApprovalError(f"Cannot approve: {name} is missing. Run the earlier steps first.")
        pending = self.unresolved()
        if pending:
            listing = "\n".join(f"  {f.id} [{f.severity}] {f.where}: {f.message}" for f in pending[:30])
            raise ApprovalError(f"Cannot approve: {len(pending)} unresolved flag(s):\n{listing}")
        approval = {"reviewer": reviewer.strip(), "approved_at": now(), "hashes": self.hashes(), "script_generated_by": (self.read("script.json") or {}).get("generated_by")}
        self.write("approval.json", approval)
        self.set_stage("approved", reviewer=reviewer.strip())
        return approval

    def invalidate_approval(self, reason: str) -> None:
        p = self.path("approval.json")
        if p.exists():
            old = json.loads(p.read_text(encoding="utf-8"))
            old["invalidated_at"], old["invalidated_reason"] = now(), reason
            self.write("approval_invalidated.json", old)
            p.unlink()

    def check_render_allowed(self) -> dict[str, Any]:
        approval = self.read("approval.json")
        if not approval:
            raise ApprovalError(f"Project {self.slug} is not approved. Review projects/{self.slug}/review.md, resolve flags, then run: factory.py approve {self.slug} --reviewer NAME --i-have-reviewed")
        current = self.hashes()
        changed = [k for k, v in approval["hashes"].items() if current.get(k) != v]
        if changed:
            raise ApprovalError(f"Approval is stale: {changed} changed after approval on {approval['approved_at']}. Re-review and approve again.")
        pending = self.unresolved()
        if pending:
            raise ApprovalError(f"{len(pending)} unresolved flags remain; approval no longer valid.")
        if self.video_id.startswith(PROTECTED_VIDEO_IDS):
            raise ApprovalError("Refusing to render into a protected video id.")
        return approval


def write_review(project: Project) -> Path:
    """Human-readable review packet: every scene with its citations, quotes, source URLs and flags."""
    script = project.read("script.json")
    pack = project.evidence()
    flags = project.flags()
    res = project.resolutions()
    board = project.read("storyboard.json") or {}
    topic = project.read("topic.json") or {}
    lines = [f"# Review: {script['topic']}", ""]
    if topic.get("fixture"):
        lines += ["> **FIXTURE PROJECT** — human-authored test data for pipeline integration. Not AI-generated. Do not publish.", ""]
    lines += [
        f"- Script generated by: `{script.get('generated_by')}`",
        f"- Words: {script.get('word_count')} (target {script.get('targets', {}).get('min')}-{script.get('targets', {}).get('max')}), estimated {script.get('estimated_minutes')} min",
        f"- Evidence: {len(pack.sources)} sources fetched ({sum(s.status == 'ok' for s in pack.sources)} ok), {len(pack.claims)} claims ({len(pack.verified_claims())} verified)",
        f"- Flags: {len(flags)} total, {sum(f.severity == 'block' for f in flags)} blocking, {len(project.unresolved())} unresolved",
        f"- Storyboard: {board.get('scene_count', '?')} scenes, ~{board.get('average_scene_seconds', '?')} s per scene, unsupported visuals: {len(board.get('unsupported_visuals', []))}",
        "",
        "## Flags",
        "",
    ]
    for f in flags:
        state = "RESOLVED: " + res[f.id]["note"] if f.id in res and f not in project.unresolved() else ("BLOCKING — must edit" if f.severity == "block" else "OPEN")
        lines.append(f"- **{f.id}** [{f.severity}/{f.kind}] `{f.where}` — {f.message}  \n  _{state}_")
    if not flags:
        lines.append("- none")
    if board.get("unsupported_visuals"):
        lines += ["", "## Visuals the renderer cannot produce (flagged, replaced with original diagrams)", ""]
        lines += [f"- {u['scene_headline']}: {u['requested']} → {u['fallback']}" for u in board["unsupported_visuals"]]
    lines += ["", "## Sources", ""]
    for s in pack.sources:
        lines.append(f"- **{s.id}** tier {s.tier} [{s.status}] {s.title or s.domain} — {s.url}" + (f" — _{s.error}_" if s.error else ""))
    lines += ["", "## Script", ""]
    claims = {c.id: c for c in pack.claims}
    for sec in script["sections"]:
        lines += [f"### {sec['id']} · {sec['kind']} · {sec['title']}", ""]
        for i, sc in enumerate(sec["scenes"], start=1):
            lines.append(f"**Scene {i} — {sc.get('headline', '')}** (visual: `{sc.get('visual', {}).get('type')}`)  ")
            lines.append(f"> {sc['narration']}")
            for cid in sc.get("claim_ids", []):
                c = claims.get(cid)
                if c:
                    src = pack.source(c.source_id)
                    lines.append(f"- {cid} [{c.status}] {c.text} — quote: “{c.quote}” — {src.url if src else c.source_id}")
                else:
                    lines.append(f"- {cid} [MISSING CLAIM]")
            lines.append("")
    path = project.path("review.md")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
