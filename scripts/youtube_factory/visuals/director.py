"""Model-written visual directions for scenes the deterministic planner cannot name (generic profiles: no visual-vocabulary hit, so the
planner falls back to narration word pairs like "pairs provide", which stock sites answer with camels and dogs).

One paid call per project (the research model) turns each such scene into a concrete, photographable subject, 2-3 short stock-search
queries and a one-sentence still-image idea. Directions only choose what to SHOW: they never add a claim to the approved script, and
the stock selector still scores every candidate against them. Profile-vocabulary scenes (automotive) are left exactly as planned.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from .models import now, visuals_dir, write_json
from .planner import _ai_prompt, profile_visuals, DEFAULT_STYLE

DIRECTED_SOURCE = "visual director (model)"
MAX_COST_USD = 0.10

SYSTEM = """You are the visual director for a narrated explainer video. For each scene, choose ONE concrete thing a camera could film or a
stock photo site would have, that fits what the narrator is saying. Prefer real, photographable subjects (people working, devices,
places, objects, nature) over abstract words. Never invent facts, statistics, brands, logos, real named people or on-screen text. A product, vehicle or place the narrator names
may be searched by that name (a video about a named car should show that car).
Return JSON only."""

PROMPT = """Topic: {topic}

For every scene below return an entry with:
- "scene_id": as given
- "subject": a concrete visual subject, 1-4 words (e.g. "data center servers", "person typing on laptop")
- "queries": 2-3 stock photo/video search queries, each 1-4 plain words, most specific first
- "broad": a wider kind of REAL footage that still fits this scene if the exact subject cannot be found, 1-3 words (e.g. "sports car",
  "race track", "car engine", "city traffic"); never one generic word like "car", "people" or "technology"
- "image_idea": one sentence describing a still image for this scene (no text, logos or real people's faces)

Scenes:
{scenes}

Also return "named_subject": the specific make and model (or named product, place or thing) the WHOLE video is about, 1-3 words exactly
as the topic names it (e.g. "ford mustang", "rimac nevera"), or "" when the topic names none.

Return {{"named_subject": "...", "scenes": [...]}} with one entry per scene, in order."""


def needs_direction(scene: dict[str, Any], topic_text: str = "") -> bool:
    """Scenes with no profile-vocabulary subject, and scenes whose vocabulary subject is off-topic for this video: the automotive
    vocabulary is a brake-repair one, so in "what is the fastest production car" a line about engine torque became "torque wrench
    lug nuts" (2026-11-11: that video got no pictures). A vocabulary subject that shares a word with the topic stays as planned."""
    if scene.get("allow_text_only"):
        return False
    if scene.get("subject_source") != "scene narration":
        return True
    if not topic_text:
        return False
    topic_words = {_stem(w) for w in re.findall(r"[a-z0-9]+", topic_text.lower()) if len(w) > 2 and w not in DESCRIPTIVE}
    subject_words = {_stem(w) for x in scene.get("subjects") or [] for w in re.findall(r"[a-z0-9]+", str(x).lower()) if len(w) > 2}
    return bool(subject_words) and not (subject_words & topic_words)


def _words(q: str) -> str:
    return " ".join(re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", q)[:4]).lower()


DESCRIPTIVE = {"ancient", "old", "modern", "historic", "historical", "early", "new", "great", "large", "small", "big", "the", "and", "of"}


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def anchored(query: str, subject: str) -> bool:
    """A query may stand in for the subject (as a relevance alias) only if it shares a distinctive word with it: "pyramids desert
    landscape" can vouch for "egyptian pyramids", but "stone transport river" cannot vouch for "nile cargo boat" (it matched a bridge)."""
    core = {_stem(w) for w in subject.split() if len(w) > 2 and w not in DESCRIPTIVE}
    return bool(core & {_stem(w) for w in query.split()})


def named_subject(data: Any, topic_text: str) -> str:
    """The model the whole video is about, kept only when every word of it is in the topic itself (never a model's guess), with
    digit-bearing chassis codes ("s550") dropped because stock sites do not tag them."""
    topic_words = set(re.findall(r"[a-z0-9][a-z0-9'-]*", topic_text.lower()))
    words = [w for w in _words(str((data or {}).get("named_subject") or "")).split() if not re.search(r"\d", w)]
    return " ".join(words) if words and all(w in topic_words for w in words) else ""


def validate(data: Any, ids: list[str]) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list):
        return ['top level must be {"scenes": [...]}']
    errors, got = [], {}
    for e in data["scenes"]:
        if not isinstance(e, dict) or e.get("scene_id") not in ids:
            errors.append(f"unknown scene entry {str(e)[:60]}")
            continue
        if not _words(str(e.get("subject", ""))):
            errors.append(f"{e['scene_id']}: subject is empty")
        if not [q for q in e.get("queries") or [] if _words(str(q))]:
            errors.append(f"{e['scene_id']}: no queries")
        got[e["scene_id"]] = e
    errors += [f"{i}: missing" for i in ids if i not in got]
    return errors


def direct(settings: Any, project: Any, plan: dict[str, Any], *, client: Any = None) -> dict[str, Any]:
    """Rewrite subjects/queries/AI prompts for the scenes that need it, in place; writes visual_plan.json. Returns a summary."""
    from ..core import budget as B
    from ..core.profiles import load_profile
    from ..phase3.llm import LLMClient, RunBudget

    topic = project.read("topic.json") or {}
    topic_text = " ".join(str(topic.get(k) or "") for k in ("title", "idea", "question"))
    todo = [s for s in plan["scenes"] if needs_direction(s, topic_text)]
    if not todo:
        return {"directed": [], "usd": 0.0}
    profile = load_profile(settings.root, topic["domain"]) if topic.get("domain") else None
    style = profile_visuals(profile).get("style", DEFAULT_STYLE)
    run_budget = RunBudget(cap_usd=MAX_COST_USD)
    llm = client
    if llm is None:
        if settings.llm_provider in ("", "none") and settings.script_provider == "openai_compatible":   # SaaS: only the script model is set
            settings = replace(settings, llm_provider="openai_compatible", llm_model=settings.research_model)
        llm = LLMClient(settings, audit_dir=project.dir / "logs", allow_paid=True, run_budget=run_budget)
    ids = [s["scene_id"] for s in todo]
    scenes = "\n".join(f"{s['scene_id']}: {s['narration'][:400]}" for s in todo)
    data = llm.generate_json(SYSTEM, PROMPT.format(topic=topic.get("idea") or topic.get("question", ""), scenes=scenes), purpose="visual_director",
                             max_tokens=6000, validator=lambda d: validate(d, ids))
    usd = round(float(run_budget.spent_usd), 6)
    if usd:
        B.record(project, "visual_director", usd, f"visual directions for {len(todo)} scene(s)")
    by_id = {e["scene_id"]: e for e in data["scenes"]}
    named = named_subject(data, topic_text) if profile_visuals(profile).get("named_subject_required") else ""
    for s in todo:
        e = by_id[s["scene_id"]]
        subject = _words(e["subject"])
        queries = list(dict.fromkeys(q for q in (_words(str(x)) for x in e["queries"]) if q))[:3]
        idea = str(e.get("image_idea") or "").strip()
        if idea and (not s.get("visual_goal") or s.get("action_cues")):  # the AI planner skips scenes with no goal; without this no generic topic
            s["visual_goal"] = idea[:200]                               # ever got an AI image. A profile action cue (brake job) no longer applies.
        s.update(action_cues=[], action_prefer=[], action_primary_prefer=[], visual_goal_query="")
        broad = _words(str(e.get("broad") or ""))
        if named and not all(w in broad.split() for w in named.split()):
            broad = named   # a named-model video falls back to other photos of THAT model, never "a sports car" (2026-11-15)
        s["broad_subjects"] = [broad] if broad and broad != subject and len(broad.split()) <= 3 else []
        if s["broad_subjects"] and broad not in queries:   # second search (only 2 run per scene): the broader real footage to fall back on
            queries = (queries[:1] + [broad] + queries[1:])[:4]
        s.update(subjects=[subject], subject_source=DIRECTED_SOURCE, subject_kinds={subject: "subject"},
                 subject_aliases={subject: list(dict.fromkeys([subject, *(q for q in queries if anchored(q, subject))]))}, search_queries=queries,
                 visual_concepts=[f"{subject} ({s['purpose'].replace('_', ' ')})"], image_idea=str(e.get("image_idea") or "")[:300],
                 ai_prompt=_ai_prompt(str(e.get("image_idea") or subject).rstrip("."), s["purpose"], style,
                                      [a for a in s.get("must_not_show", []) if " " not in a], s.get("evidence_sensitive", False)))
    if named:   # every scene, directed or not: the selector rejects stock media that does not name the model
        for s in plan["scenes"]:
            s["named_subject"] = named
    plan["director"] = {"at": now(), "named_subject": named, "scenes": ids, "usd": usd, "model": getattr(getattr(llm, "s", None), "llm_model", None)}
    write_json(visuals_dir(project) / "visual_plan.json", plan)
    return {"directed": ids, "usd": usd}


def summary(plan: dict[str, Any]) -> str:
    return json.dumps({s["scene_id"]: s["search_queries"] for s in plan["scenes"] if s.get("subject_source") == DIRECTED_SOURCE}, indent=1)
