"""What "Before You Replace It" has already made or started, and overlap checks against it.

Sources scanned (read-only): content/*.json titles, projects/*/topic.json questions and selected
metadata titles (fixture projects skipped), youtube_publish.json (the uploaded title and tags),
and queue/topics.json records that already have a project.

Overlap levels:
- duplicate: same taxonomy concept as a catalog item, or title similarity >= 0.62 (the Phase 3
  near-duplicate threshold). Penalized and not eligible unless explicitly overridden.
- related:   the concept is declared related to a catalog concept (e.g. "bad alternator" vs the
  battery-drain video). Small penalty; still eligible, flagged in the report.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..phase3.topics import similarity
from .taxonomy import all_matches, are_related, classify

DUPLICATE_SIMILARITY = 0.62


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def scan_catalog(root: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    def add(ident: str, title: str, source: str, status: str) -> None:
        if not title:
            return
        match = classify(title)
        items.append({
            "id": ident, "title": title, "source": source, "status": status,
            "concept_id": match.concept.id if match else None,
            "concepts": sorted({m.concept.id for m in all_matches(title)}),
        })

    for path in sorted((root / "content").glob("*.json")):
        data = _read(path) or {}
        add(f"content/{path.name}", str(data.get("title", "")), "content", "rendered (Phase 1/2)")
    for topic_path in sorted((root / "projects").glob("*/topic.json")):
        topic = _read(topic_path) or {}
        if topic.get("fixture"):
            continue
        pdir = topic_path.parent
        status = "approved" if (pdir / "approval.json").exists() else "in progress"
        if (pdir / "render_report.json").exists():
            status = "rendered"
        add(f"projects/{pdir.name}", str(topic.get("question", "")), "project topic", status)
        meta = _read(pdir / "metadata.json") or {}
        titles = meta.get("titles") or []
        sel = (meta.get("selected") or {}).get("title")
        if isinstance(sel, int) and 0 <= sel < len(titles):
            add(f"projects/{pdir.name}#title", str(titles[sel]), "project selected title", status)
    publish = _read(root / "youtube_publish.json") or {}
    if publish.get("title"):
        add("youtube_publish.json", str(publish["title"]), "uploaded video (publish config)", "uploaded")
    queue = _read(root / "queue" / "topics.json") or {}
    for rec in queue.get("topics", []):
        if rec.get("project_slug") and rec.get("status") not in {"failed", "candidate"}:
            add(f"queue/{rec['topic_id']}", str(rec.get("working_title", "")), "queued project", rec.get("status", ""))
            items[-1]["concept_id"] = rec["topic_id"]  # the queue record knows its exact concept
            items[-1]["concepts"] = sorted(set(items[-1]["concepts"]) | {rec["topic_id"]})
    return items


def overlap(topic_id: str, texts: list[str], catalog: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare a candidate (its concept id plus title/question texts) against the catalog."""
    matches: list[dict[str, Any]] = []
    status = "none"
    for item in catalog:
        sim = max((similarity(t, item["title"]) for t in texts if t), default=0.0)
        if item["concept_id"] == topic_id or sim >= DUPLICATE_SIMILARITY:
            why = "same problem concept" if item["concept_id"] == topic_id else f"title similarity {sim:.2f}"
            matches.append({"catalog_id": item["id"], "title": item["title"], "level": "duplicate", "why": why, "similarity": round(sim, 3)})
            status = "duplicate"
        elif item["concept_id"] and are_related(topic_id, item["concept_id"]):
            matches.append({"catalog_id": item["id"], "title": item["title"], "level": "related", "why": f"related concept ({item['concept_id']})", "similarity": round(sim, 3)})
            if status == "none":
                status = "related"
    return {"status": status, "matches": matches}
