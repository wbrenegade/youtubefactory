"""queue/topics.json: selected topic opportunities and their production status.

`next-topic` prepares a project for research and stops. It never runs research, script
generation (paid), rendering, approval or upload.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..phase3.config import Settings
from ..phase3.project import ApprovalError, Project, slugify
from ..phase3.topics import existing_topics, find_duplicates
from .catalog import overlap, scan_catalog
from .discovery import SCHEMA

STATUSES = ("candidate", "queued", "researching", "scripted", "review", "approved", "rendered", "uploaded", "failed")
TRANSITIONS = {
    "candidate": {"queued", "failed"},
    "queued": {"candidate", "researching", "failed"},
    "researching": {"queued", "scripted", "failed"},
    "scripted": {"researching", "review", "failed"},
    "review": {"scripted", "approved", "failed"},
    "approved": {"review", "rendered", "failed"},
    "rendered": {"approved", "uploaded", "failed"},
    "uploaded": set(),
    "failed": {"candidate", "queued"},
}
IN_PRODUCTION = {"researching", "scripted", "review", "approved", "rendered", "uploaded"}


class QueueError(ApprovalError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_candidates(root: Path) -> dict[str, Any]:
    path = root / "data" / "topic_candidates.json"
    if not path.exists():
        raise QueueError("No data/topic_candidates.json. Run: factory.py discover-topics")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA:
        raise QueueError("data/topic_candidates.json is not a Phase 4 discovery file. Run: factory.py discover-topics")
    return doc


class TopicQueue:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "queue" / "topics.json"
        self.data: dict[str, Any] = {"topics": []}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    @property
    def topics(self) -> list[dict[str, Any]]:
        return self.data["topics"]

    def find(self, topic_id: str) -> dict[str, Any] | None:
        return next((t for t in self.topics if t["topic_id"] == topic_id), None)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, cand: dict[str, Any], *, status: str = "queued", reason: str = "", allow_duplicate: str = "", run_id: str = "") -> dict[str, Any]:
        if status not in ("candidate", "queued"):
            raise QueueError("New queue records start as 'candidate' or 'queued'.")
        if cand["overlap"]["status"] == "duplicate" and not allow_duplicate:
            raise QueueError(f"'{cand['topic']}' duplicates existing channel work ({', '.join(x['catalog_id'] for x in cand['overlap']['matches'])}). "
                             "Pass --allow-duplicate \"<why this is a distinct video>\" to override.")
        existing = self.find(cand["topic_id"])
        if existing and existing["status"] in IN_PRODUCTION:
            raise QueueError(f"'{cand['topic']}' is already in production (status {existing['status']}, project {existing['project_slug']}).")
        record = existing or {"topic_id": cand["topic_id"], "created_at": _now(), "project_slug": None, "history": []}
        record.update({
            "topic": cand["topic"],
            "working_title": cand["working_title"],
            "question": cand["question"],
            "score": cand["score"],
            "score_breakdown": {k: v["points"] for k, v in cand["components"].items()} | {"penalty": cand["penalty"], "total": cand["score"]},
            "reason_selected": reason or " ".join(cand["reasons"]),
            "source_search_phrases": cand["source_search_phrases"],
            "rank_at_selection": cand["rank"],
            "discovery_run_id": run_id,
            "overlap": cand["overlap"]["status"],
            "allow_duplicate_reason": allow_duplicate or None,
            "updated_at": _now(),
        })
        if not existing:
            record["status"] = status
            record["history"].append({"at": _now(), "status": status, "note": "added"})
            self.topics.append(record)
        elif record["status"] != status:
            self.set_status(record["topic_id"], status, note="re-added")
        return record

    def set_status(self, topic_id: str, status: str, *, note: str = "") -> dict[str, Any]:
        if status not in STATUSES:
            raise QueueError(f"Unknown status '{status}'. Allowed: {', '.join(STATUSES)}")
        record = self.find(topic_id)
        if record is None:
            raise QueueError(f"No queued topic '{topic_id}'.")
        current = record["status"]
        if status != current and status not in TRANSITIONS[current]:
            raise QueueError(f"Cannot move '{topic_id}' from {current} to {status}. Allowed next: {', '.join(sorted(TRANSITIONS[current])) or 'none'}")
        slug = record.get("project_slug")
        pdir = self.root / "projects" / slug if slug else None
        if status in IN_PRODUCTION and not (pdir and (pdir / "topic.json").exists()):
            raise QueueError(f"Status '{status}' needs a project; run factory.py next-topic first.")
        if status == "approved" and not (pdir / "approval.json").exists():
            raise QueueError("Status 'approved' requires the project's real approval (factory.py approve). The queue never approves.")
        if status == "rendered" and not (pdir / "render_report.json").exists():
            raise QueueError("Status 'rendered' requires a render_report.json in the project.")
        if status == "uploaded" and not note:
            raise QueueError("Status 'uploaded' needs --note with the YouTube video ID/URL.")
        record["status"] = status
        record["updated_at"] = _now()
        record["history"].append({"at": _now(), "status": status, "note": note})
        return record


def eligible_candidates(doc: dict[str, Any], queue: TopicQueue, catalog: list[dict[str, Any]], root: Path, allow_duplicate: str = "") -> list[tuple[dict[str, Any], list[str]]]:
    """Ranked candidates with the reasons each was skipped (empty list = eligible)."""
    out = []
    legacy = existing_topics(root)
    for cand in doc["candidates"]:
        why = [r for r in cand["ineligible_reasons"] if not (allow_duplicate and r.startswith("already covered"))]
        rec = queue.find(cand["topic_id"])
        if rec and rec["status"] in IN_PRODUCTION | {"failed"}:
            why.append(f"already in queue with status {rec['status']}")
        own = _own_ids(rec)  # a queued topic's own project is not a duplicate of itself
        live = overlap(cand["topic_id"], [cand["topic"], cand["working_title"], cand["question"]], [c for c in catalog if c["id"] not in own])  # catalog may have changed since discovery
        if live["status"] == "duplicate" and not allow_duplicate:
            why.append("duplicates current catalog: " + ", ".join(x["catalog_id"] for x in live["matches"] if x["level"] == "duplicate"))
        dups = [d for d in find_duplicates(cand["question"], legacy) if d["id"] not in own]
        if dups and not allow_duplicate:
            why.append(f"Phase 3 near-duplicate check: {dups[0]['id']} ({dups[0]['similarity']})")
        out.append((cand, sorted(set(why))))
    return out


ACTIVE = IN_PRODUCTION - {"uploaded"}


def _own_ids(rec: dict[str, Any] | None) -> set[str]:
    if not rec or not rec.get("project_slug"):
        return set()
    slug = rec["project_slug"]
    return {f"projects/{slug}", f"projects/{slug}#title", f"queue/{rec['topic_id']}"}


def unique_slug(root: Path, base: str) -> str:
    slug, n = base, 2
    while (root / "projects" / slug).exists():
        slug = f"{base}_{n}"
        n += 1
    return slug


def next_topic(settings: Settings, *, allow_duplicate: str = "", dry_run: bool = False, allow_parallel: bool = False) -> dict[str, Any]:
    from ..phase3.workflow import create_project

    root = settings.root
    doc = load_candidates(root)
    queue = TopicQueue(root)
    active = [t for t in queue.topics if t["status"] in ACTIVE]
    if active and not allow_parallel:
        listing = ", ".join(f"{t['project_slug']} ({t['status']})" for t in active)
        raise QueueError(f"A project is already active: {listing}. Finish it, set it back to 'queued', or pass --allow-parallel.")
    catalog = scan_catalog(root)
    ranked = eligible_candidates(doc, queue, catalog, root, allow_duplicate)
    pick = next((c for c, why in ranked if not why), None)
    skipped = [{"rank": c["rank"], "topic": c["topic"], "why": why} for c, why in ranked if why][:15]
    if pick is None:
        raise QueueError("No eligible topic in the current candidates. Re-run discovery or queue one with an explicit override.")
    rec = queue.find(pick["topic_id"])
    reuse = bool(rec and rec.get("project_slug") and (root / "projects" / rec["project_slug"] / "topic.json").exists())
    slug = rec["project_slug"] if reuse else unique_slug(root, slugify(pick["topic"].split(":")[0]))  # "Code P0420: Catalyst ..." -> code_p0420
    result = {"candidate": pick, "slug": slug, "reused_project": reuse, "skipped_higher_or_ineligible": [s for s in skipped if s["rank"] < pick["rank"]]}
    if dry_run:
        return result
    reason = f"Highest-ranked eligible opportunity (rank {pick['rank']}, score {pick['score']}). " + " ".join(pick["reasons"])
    project = Project(root, slug) if reuse else create_project(settings, pick["question"], slug=slug, allow_related=allow_duplicate)
    evidence = {
        "selected_at": _now(),
        "discovery_run_id": doc["run_id"],
        "discovery_generated_at": doc["generated_at"],
        "disclaimer": doc["disclaimer"],
        "reason_selected": reason,
        "skipped_higher_ranked": result["skipped_higher_or_ineligible"],
        "scoring": doc["scoring"],
        "candidate": pick,
    }
    videos_path = root / "data" / "topic_videos.json"
    if videos_path.exists():
        ids = set(pick["supporting_video_ids"])
        evidence["supporting_videos"] = [v for v in json.loads(videos_path.read_text(encoding="utf-8"))["videos"] if v["video_id"] in ids]
    project.write("discovery_evidence.json", evidence)
    topic = project.read("topic.json")
    topic.update({"working_title": pick["working_title"], "discovery_topic_id": pick["topic_id"], "discovery_score": pick["score"]})
    project.write("topic.json", topic)
    project.set_stage("discovery", topic_id=pick["topic_id"], score=pick["score"], run_id=doc["run_id"])
    queue.add(pick, status="queued", reason=reason, allow_duplicate=allow_duplicate, run_id=doc["run_id"])
    rec = queue.find(pick["topic_id"])
    rec["project_slug"] = slug
    queue.set_status(pick["topic_id"], "researching", note=f"project {slug} created by next-topic")
    queue.save()
    project.logger().info("next-topic: selected %s (score %s) from discovery run %s", pick["topic_id"], pick["score"], doc["run_id"])
    result["project_dir"] = str(project.dir)
    return result
