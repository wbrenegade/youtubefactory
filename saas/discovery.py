"""Topic discovery for SaaS automation (AUTO_DISCOVERY / MIXED strategies).

CuratedDiscovery (default): suggestions from the curated topic lists shipped with the product (data/curated_topics.json for automotive,
saas/curated_topics.json for the other profiles). No network, no cost, no quota. Each suggestion is checked against the workspace's
own topics with the factory's duplicate detector so automation never makes the same video twice.

YouTube-search discovery (the local Phase 4 'discover-topics', 100 quota units per search.list call) is NOT enabled in the hosted beta:
it needs the quota extension and the derived-data policy review first.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import REPO_ROOT
from .models import Topic


class CuratedDiscovery:
    name = "curated"

    def __init__(self, repo_root: Path | None = None):
        self.root = Path(repo_root or REPO_ROOT)

    def suggestions(self, domain: str) -> list[str]:
        out: list[str] = []
        generic = self.root / "saas" / "curated_topics.json"
        if generic.is_file():
            out += [str(q) for q in (json.loads(generic.read_text(encoding="utf-8")).get(domain) or [])]
        if domain == "automotive":
            auto = self.root / "data" / "curated_topics.json"
            if auto.is_file():
                out += [str(t.get("question")) for t in json.loads(auto.read_text(encoding="utf-8")).get("topics") or [] if t.get("question")]
        return [q for q in out if q.strip()]


def discover_topic(s: Session, workspace_id: str, domain: str, *, provider: Any = None, created_by: str | None = None) -> Topic | None:
    from scripts.youtube_factory.phase3.topics import find_duplicates

    provider = provider or CuratedDiscovery()
    corpus = [(t.id, t.title) for t in s.scalars(select(Topic).where(Topic.workspace_id == workspace_id))]
    for q in provider.suggestions(domain):
        if find_duplicates(q, corpus):
            continue
        t = Topic(workspace_id=workspace_id, title=" ".join(q.split())[:240], domain=domain, source="discovery", status="ready",
                  notes=f"Discovered automatically ({provider.name} list).", created_by=created_by)
        s.add(t)
        s.flush()
        return t
    return None
