"""DRY-RUN report: how local desktop data WOULD map into a SaaS workspace. Default and only implemented mode: dry run (read-only).

    python -m saas.tools.migrate_local --target-workspace <id>            # prints a JSON report; writes nothing
    python -m saas.tools.migrate_local --target-workspace <id> --apply    # NOT IMPLEMENTED (refuses)

The report never contains tokens, OAuth values, file contents, or absolute secret paths. Nothing is uploaded, copied or changed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from saas.config import REPO_ROOT


def _read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def build_report(root: Path, target_workspace: str) -> dict[str, Any]:
    root = Path(root)
    projects, videos, topics = [], [], []
    for d in sorted((root / "projects").glob("*")):
        topic = _read(d / "topic.json", {}) or {}
        if not topic or topic.get("fixture"):
            continue
        acc = _read(d / "video_acceptance.json", {}) or {}
        state = ((_read(d / "status.json", {}) or {}).get("pipeline") or {}).get("state") or "legacy"
        has_video = (d / "ready_for_review" / "video.mp4").is_file()
        projects.append({"slug": d.name, "title": topic.get("question") or topic.get("idea"), "domain": topic.get("domain") or "automotive",
                         "pipelineState": state, "accepted": acc.get("decision") == "accepted", "published": bool(acc.get("published")),
                         "would_create": ["topic"] + (["video", "assets(video, thumbnail)"] if has_video else [])})
        if has_video:
            videos.append({"slug": d.name, "bytes": (d / "ready_for_review" / "video.mp4").stat().st_size})
    for item in ((_read(root / "queue" / "ideas.json", {}) or {}).get("ideas") or []):
        topics.append({"queueId": item.get("id"), "idea": item.get("idea"), "status": item.get("status"), "domain": item.get("domain")})
    channels = []
    for p in sorted((root / "profiles").glob("*.json")):
        pub = (_read(p, {}) or {}).get("publishing") or {}
        if pub.get("youtube_channel_id"):
            channels.append({"profile": p.stem, "youtubeChannelId": pub["youtube_channel_id"], "title": pub.get("youtube_channel_title"),
                             "credential": "NOT MIGRATED: the customer must reconnect through SaaS web OAuth (local tokens are never copied)"})
    automation = "automation profiles in ui/backend/data/automation.db are NOT migrated (they must be recreated and enabled by the customer)"
    analytics = "API-derived analytics are NOT migrated (re-synced from YouTube under the SaaS retention policy)"
    return {"mode": "DRY RUN (no writes)", "targetWorkspace": target_workspace, "projects": projects, "topicsFromQueue": topics, "videos": videos,
            "channels": channels, "automation": automation, "analytics": analytics,
            "totals": {"projects": len(projects), "queueTopics": len(topics), "videos": len(videos), "videoBytes": sum(v["bytes"] for v in videos)}}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target-workspace", required=True)
    ap.add_argument("--root", default=str(REPO_ROOT))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    if args.apply:
        print("NOT IMPLEMENTED: applying a migration is deliberately unavailable in Phase 16. Review the dry-run report first.", file=sys.stderr)
        return 3
    print(json.dumps(build_report(Path(args.root), args.target_workspace), indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
