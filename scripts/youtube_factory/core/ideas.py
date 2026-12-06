"""Idea intake (`new-idea`) and the manual idea queue (queue/ideas.json: `add-idea`, `ideas`, `next-idea`).

Intake: classify locally (free) -> pick profile + theme -> create projects/<slug>/ with topic.json, idea.json,
research_plan.json (generic + profile questions and coverage categories), status.json pipeline state 'classified'.
It stops before any paid research. No YouTube topic-discovery result is needed.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..phase3.project import ApprovalError, Project, slugify
from ..phase3.topics import similarity
from . import state
from .classify import classify
from .profiles import load_profile
from .questions import build_questions, coverage_categories
from .themes import select_theme

DUPLICATE_SIMILARITY = 0.62
DEFAULT_CHANNEL = "Before You Replace It"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def existing_ideas(root: Path) -> list[tuple[str, str]]:
    """(identifier, text) for every project question/idea and every queued idea."""
    out = []
    for path in sorted((root / "projects").glob("*/topic.json")):
        try:
            t = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not t.get("fixture"):
            out.append((f"projects/{path.parent.name}", str(t.get("idea") or t.get("question", ""))))
    for rec in IdeaQueue(root).ideas:
        out.append((f"queue/{rec['id']}", rec["idea"]))
    return out


def find_duplicates(root: Path, idea: str, exclude: set[str] | None = None) -> list[dict[str, Any]]:
    hits = []
    for ident, text in existing_ideas(root):
        if exclude and ident in exclude:
            continue
        sim = similarity(idea, text)
        if sim >= DUPLICATE_SIMILARITY or idea.strip().lower() == text.strip().lower():
            hits.append({"id": ident, "text": text, "similarity": round(sim, 3)})
    return sorted(hits, key=lambda h: -h["similarity"])


def unique_slug(root: Path, idea: str) -> str:
    base = slugify(idea.rstrip("?.! "))
    slug, n = base, 2
    while (root / "projects" / slug).exists():
        slug, n = f"{base}_{n}", n + 1
    return slug


def new_idea(root: Path, idea: str, *, domain: str | None = None, theme: str | None = None, allow_duplicate: str = "", slug: str | None = None,
             exclude: set[str] | None = None, fmt: str | None = None) -> Project:
    idea = " ".join(idea.split())
    if len(idea) < 8:
        raise ApprovalError("Idea is too short; describe the video question in a sentence.")
    dups = find_duplicates(root, idea, exclude)
    if dups and not allow_duplicate:
        listing = "\n".join(f"  {d['id']}: {d['text']} (similarity {d['similarity']})" for d in dups)
        raise ApprovalError(f"Idea looks like a duplicate of existing work:\n{listing}\nPass --allow-duplicate \"<why it is different>\" to create it anyway.")
    cls = classify(root, idea)
    chosen = domain or cls.domain
    profile = load_profile(root, chosen)
    slug = slug or unique_slug(root, idea)
    project = Project(root, slug)
    if project.exists():
        raise ApprovalError(f"Project '{slug}' already exists.")
    theme_id = select_theme(root, {"theme": theme}, profile)
    questions = build_questions(idea, profile)
    from .formats import DEFAULT_FORMAT, research_questions

    fmt = fmt or DEFAULT_FORMAT   # the format is chosen by the caller (SaaS: the customer, or detected from the title); CLI ideas stay explainers
    if fmt == "story":
        questions = []   # fiction: nothing to research
    elif fmt == "list":
        # A countdown is researched as named examples only. The explainer questions ("what mechanism explains Top 5 funniest
        # interviews?") pulled research toward the general idea and left the entries with no sourced facts (2026-12-06).
        questions = [dict(q, required=q["importance"] == "critical", origin="format:list") for q in research_questions(fmt, idea)]
    else:
        questions += [q for q in (dict(q, required=q["importance"] == "critical", origin=f"format:{fmt}") for q in research_questions(fmt, idea))]
    from .branding import branding as profile_branding

    topic = {"question": idea, "idea": idea, "slug": slug, "channel": profile_branding(profile)["channel_name"], "created_at": _now(), "fixture": False,
             "domain": chosen, "theme": theme_id, **({"format": fmt} if fmt != DEFAULT_FORMAT else {}), "origin": "idea", "related_to": dups, "allow_related_reason": allow_duplicate or None}
    project.write("topic.json", topic)
    project.write("idea.json", {"idea": idea, "created_at": _now(), "classification": cls.to_json(), "domain_override": domain})
    project.write("research_plan.json", {"idea": idea, "domain": chosen, "profile_label": profile["label"], "theme": theme_id,
                                         "questions": questions, "coverage_categories": coverage_categories(questions, profile),
                                         "preferred_source_types": profile["preferred_source_types"], "disallowed_source_types": profile["disallowed_source_types"],
                                         "prohibited_generalizations": profile["prohibited_generalizations"], "disclaimer": profile["disclaimer"],
                                         "note": "Questions are research targets, not claims. Nothing is assumed true until fetched, quoted and verified."})
    project.set_stage("created", origin="idea")
    state.init(project, "idea", idea=idea)
    state.advance(project, "classified", domain=chosen, confidence=cls.confidence, reason=cls.reason, theme=theme_id)
    project.logger().info("new idea: %r -> %s (%.2f) theme %s", idea, chosen, cls.confidence, theme_id)
    return project


# ---------------------------------------------------------------- queue

class IdeaQueue:
    STATUSES = ("pending", "project_created", "skipped")

    def __init__(self, root: Path):
        self.root = root
        self.path = root / "queue" / "ideas.json"
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"ideas": []}

    @property
    def ideas(self) -> list[dict[str, Any]]:
        return self.data["ideas"]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, idea: str, *, allow_duplicate: str = "", domain: str | None = None, theme: str | None = None) -> dict[str, Any]:
        idea = " ".join(idea.split())
        dups = find_duplicates(self.root, idea)
        if dups and not allow_duplicate:
            listing = "\n".join(f"  {d['id']}: {d['text']} (similarity {d['similarity']})" for d in dups)
            raise ApprovalError(f"Idea looks like a duplicate:\n{listing}\nPass --allow-duplicate \"<reason>\" to queue it anyway.")
        cls = classify(self.root, idea)
        rec = {"id": f"I{len(self.ideas) + 1}", "idea": idea, "added_at": _now(), "status": "pending", "domain": domain or cls.domain,
               "classification": {"domain": cls.domain, "confidence": cls.confidence, "alternate": cls.alternate}, "theme": theme,
               "allow_duplicate_reason": allow_duplicate or None, "project_slug": None}
        self.ideas.append(rec)
        return rec

    def next_pending(self) -> dict[str, Any] | None:
        return next((r for r in self.ideas if r["status"] in ("pending", "queued")), None)


def next_idea(root: Path) -> tuple[dict[str, Any], Project]:
    q = IdeaQueue(root)
    rec = q.next_pending()
    if rec is None:
        raise ApprovalError("No pending ideas. Add one with: factory.py add-idea \"<idea>\"")
    project = new_idea(root, rec["idea"], domain=rec.get("domain"), theme=rec.get("theme"),
                       allow_duplicate=rec.get("allow_duplicate_reason") or "", exclude={f"queue/{rec['id']}"})  # only its own queue entry is ignored
    rec.update({"status": "project_created", "project_slug": project.slug, "created_project_at": _now()})
    q.save()
    return rec, project
