"""Canonical Phase 12 publish history (shared by the Publishing UI and Phase 13 topic duplicate checking).

Two sources, merged and de-duplicated by YouTube video id:
  1. ui/backend/data/publish-history.json: a JSON *list* of upload records written by the Phase 12 publisher (UI uploads and
     human reconciliations);
  2. factory pipeline history: every project's status.json "uploaded" events (videos published with factory.py).
There is no second history file; nothing here writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HISTORY_FILENAME = "publish-history.json"


def history_path(root: Path) -> Path:
    return Path(root) / "ui" / "backend" / "data" / HISTORY_FILENAME


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def saved_rows(root: Path) -> list[dict[str, Any]]:
    value = _read_json(history_path(root), [])
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def history_rows(root: Path) -> list[dict[str, Any]]:
    """All completed uploads, newest first (the same rows the Phase 12 Publishing History page shows)."""
    root = Path(root)
    rows = saved_rows(root)
    seen = {str(x.get("videoId")) for x in rows if x.get("videoId")}
    projects_dir = root / "projects"
    for project_dir in sorted(projects_dir.iterdir()) if projects_dir.is_dir() else []:
        if not project_dir.is_dir():
            continue
        status = _read_json(project_dir / "status.json", {})
        pipe = (status.get("pipeline") or {}) if isinstance(status, dict) else {}
        for event in (pipe.get("history") or []) if isinstance(pipe, dict) else []:
            video_id = event.get("video_id")
            if event.get("state") != "uploaded" or not video_id or str(video_id) in seen:
                continue
            config = _read_json(project_dir / "youtube_publish.json", {}) or {}
            topic = _read_json(project_dir / "topic.json", {}) or {}
            rows.append({"slug": project_dir.name, "title": config.get("title") or topic.get("question") or project_dir.name,
                         "channelId": config.get("expected_channel_id"), "channelTitle": config.get("expected_channel_title"),
                         "videoId": video_id, "watchUrl": f"https://youtu.be/{video_id}",
                         "visibility": "Scheduled" if config.get("publish_at") else str(config.get("privacy") or "Private").title(),
                         "uploadedAt": event.get("at"), "scheduledAt": config.get("publish_at"),
                         "status": "completed", "thumbnailResult": "recorded by factory uploader",
                         "metadataUsed": {"title": config.get("title"), "description": config.get("description", ""), "tags": config.get("tags") or []},
                         "factoryResult": {"uploaded": True, "videoId": video_id, "source": "factory pipeline history"}})
            seen.add(str(video_id))
    return sorted(rows, key=lambda x: x.get("uploadedAt") or "", reverse=True)


def published_topic_corpus(root: Path) -> list[tuple[str, str]]:
    """(label, text) pairs for duplicate-topic checks: every successfully published video's title, the metadata title used, and the
    project's original question (a published topic must never be produced again, even under a reworded title)."""
    root = Path(root)
    out: list[tuple[str, str]] = []
    for row in history_rows(root):
        if str(row.get("status") or "completed") != "completed":
            continue
        label = f"published/{row.get('slug') or row.get('videoId')}"
        texts = [row.get("title"), (row.get("metadataUsed") or {}).get("title")]
        slug = row.get("slug")
        if slug:
            topic = _read_json(root / "projects" / str(slug) / "topic.json", {}) or {}
            texts.append(topic.get("question") if isinstance(topic, dict) else None)
        for text in dict.fromkeys(t.strip() for t in texts if isinstance(t, str) and t.strip()):
            out.append((label, text))
    return out
