"""Series (2026-11-26): the customer picks a theme and FaceFree makes a whole run of videos on it, on a schedule.

A series is an AutomationProfile with `series` settings, so it uses everything a schedule already has: slots, credit and plan checks,
"wait for my approval" or "post automatically", skipped-slot emails, the ready buffer. What a series adds:

* Episodes instead of a topic queue. When a slot is due the scheduler adds a placeholder episode topic (source "series_pending").
  The worker plans it before production starts (plan_episode): a model picks the next specific video for the theme, given every
  earlier episode, so the run never repeats itself. No model call ever happens in the scheduler or in a web request.
* A length: a number of videos, or None to keep going until the customer stops it. When the number is reached the series switches
  itself off and says so.
* Several posts a day: schedule["publish_times"] holds 1-4 times (slots for each time are merged in compute_slots).
* Title, description and cover: each can be made by FaceFree for every video (the default) or come from the customer: a title
  pattern, a description text, one cover image used for every video (apply_overrides, run when an episode finishes).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Asset, AutomationProfile, AutomationSlot, Channel, GenerationJob, Topic, Video
from .platform import Platform, audit, notify

PENDING = "series_pending"       # Topic.source of an episode the worker has not planned yet
PLANNED = "series"               # Topic.source of a planned episode
COVER_KIND = "image"              # stored like any other image; Series.coverAssetId points at it
MAX_TIMES_PER_DAY = 4
MAX_COUNT = 1000
REPEAT_THRESHOLD = 0.8           # episodes of one theme are close by nature ("Roman roads" / "Roman aqueducts" score 0.68): only near-copies count
PLAN_BUDGET_USD = 0.05           # one short model call (plus at most two retries when the idea repeats an earlier video)
DEFAULT_TITLE = "{series} #{n}: {topic}"
PLACEHOLDERS = ("{series}", "{n}", "{topic}")
FREQUENCIES = ("daily", "weekdays", "every_n_days")


# ---------------------------------------------------------------- settings

def is_series(p: AutomationProfile | None) -> bool:
    return bool(p is not None and p.series)


def clean_text(value: Any, limit: int) -> str:
    return str(value or "").replace("<", "").replace(">", "").strip()[:limit]


def normalize_schedule(raw: dict[str, Any], *, today: str) -> dict[str, Any]:
    """{frequency, weekdays, everyNDays, publishTimes, timezone, productionLeadHours} from the form -> the stored schedule. ValueError if invalid."""
    from ui.backend.automation import VALID_WEEKDAYS, validate_timezone

    freq = str(raw.get("frequency") or "daily")
    if freq not in FREQUENCIES:
        raise ValueError("Choose how often to post.")
    times = sorted({str(t).strip() for t in raw.get("publishTimes") or [] if str(t).strip()})
    if not times or len(times) > MAX_TIMES_PER_DAY or not all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) for t in times):
        raise ValueError(f"Choose 1 to {MAX_TIMES_PER_DAY} posting times in 24-hour HH:MM format.")
    days = [d for d in VALID_WEEKDAYS if d in [str(x).upper()[:3] for x in raw.get("weekdays") or []]]
    if freq == "weekdays" and not days:
        raise ValueError("Choose at least one day of the week.")
    every = int(raw.get("everyNDays") or 1)
    if freq == "every_n_days" and not 2 <= every <= 30:
        raise ValueError("Every N days must be between 2 and 30.")
    tz = str(raw.get("timezone") or "UTC")
    try:
        validate_timezone(tz)
    except ValueError as exc:
        raise ValueError("Unknown timezone.") from exc
    lead = raw.get("productionLeadHours")
    lead = int(lead) if lead else (24 if len(times) == 1 else 8)   # several posts a day: start each video closer to its post
    if not 1 <= lead <= 168:
        raise ValueError("Hours ahead must be between 1 and 168.")
    out = {"frequency_type": freq, "weekdays": days or ["MON", "WED", "FRI"], "every_n_days": every, "publish_time": times[0],
           "publish_times": times, "timezone": tz, "production_lead_hours": lead}
    if freq == "every_n_days":
        out["start_date"] = today     # the anchor: every N days counted from the day the series was made
    return out


def normalize_settings(body: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """The series JSON. Only keys present in body change (PATCH); ValueError for anything the customer must fix."""
    cfg = dict(existing or {"autoTitle": True, "autoDescription": True, "autoThumbnail": True, "titleTemplate": DEFAULT_TITLE, "description": ""})
    if "theme" in body:
        theme = clean_text(body["theme"], 500)
        if len(theme) < 3:
            raise ValueError("Describe the series topic in a few words.")
        cfg["theme"] = theme
    if "count" in body:
        n = body["count"]
        if n is not None and not (isinstance(n, int) and 1 <= n <= MAX_COUNT):
            raise ValueError(f"Choose between 1 and {MAX_COUNT} videos, or keep going until you stop it.")
        cfg["targetCount"] = n
    for k in ("autoTitle", "autoDescription", "autoThumbnail"):
        if k in body and body[k] is not None:
            cfg[k] = bool(body[k])
    if body.get("titleTemplate") is not None:
        cfg["titleTemplate"] = clean_text(body["titleTemplate"], 100) or DEFAULT_TITLE
    if body.get("description") is not None:
        cfg["description"] = str(body["description"]).replace("<", "").replace(">", "")[:4500]
    if "style" in body:      # the look every episode uses (checked by the caller); None = FaceFree switches looks
        cfg["style"] = body["style"] or None
    if "design" in body:     # and the customer's own colours, fonts and layout on top of it
        from scripts.youtube_factory.core.design import normalize

        cfg["design"] = normalize(body["design"])
    if not cfg.get("autoTitle") and "{topic}" not in cfg.get("titleTemplate", "") and "{n}" not in cfg.get("titleTemplate", ""):
        raise ValueError("Your title pattern needs {n} or {topic} so every video gets a different title.")
    if not cfg.get("autoDescription") and not cfg.get("description", "").strip():
        raise ValueError("Write the description to use, or let FaceFree write one for each video.")
    return cfg


def store_cover(s: Session, platform: Platform, workspace_id: str, upload_id: str) -> str:
    """An uploaded image -> the series cover (1280x720 JPEG, YouTube-ready). Returns the cover asset id. ValueError if unusable."""
    from .storage import store_bytes
    from .thumbnails import youtube_ready

    up = s.get(Asset, upload_id)
    if up is None or up.workspace_id != workspace_id or up.kind != "upload" or up.deleted_at is not None or not up.content_type.startswith("image/"):
        raise ValueError("That image was not found. Upload it again.")
    with platform.storage.open(up.storage_key) as fh:
        jpg = youtube_ready(fh.read())
    a = store_bytes(s, platform.storage, workspace_id=workspace_id, kind=COVER_KIND, data=jpg, content_type="image/jpeg", ext=".jpg")
    up.deleted_at = platform.now()
    return a.id


# ---------------------------------------------------------------- progress

def episodes_made(s: Session, p: AutomationProfile) -> int:
    """Videos the series has started or made. Canceled or dropped ones do not count (their episode is made again)."""
    return s.scalar(select(func.count()).select_from(AutomationSlot).join(GenerationJob, GenerationJob.id == AutomationSlot.job_id)
                    .where(AutomationSlot.profile_id == p.id, GenerationJob.state != "CANCELED")) or 0


def remaining(s: Session, p: AutomationProfile) -> int | None:
    target = (p.series or {}).get("targetCount")
    return None if target is None else max(0, int(target) - episodes_made(s, p))


def finish(s: Session, platform: Platform, p: AutomationProfile) -> None:
    """The series reached its number of videos: switch it off and tell the customer once."""
    n = (p.series or {}).get("targetCount")
    p.enabled = False
    p.status_reason = f"Series finished: all {n} videos are made or on their way."
    audit(s, "series.finished", workspace_id=p.workspace_id, target_type="automation", target_id=p.id, details={"count": n})
    notify(s, p.workspace_id, "series_finished", "Your series is finished", f"{p.name}: all {n} videos are made or on their way. Start it again any time to add more.", link="/app/series",
           dedupe_key=f"seriesdone:{p.id}:{n}")


def next_topic(s: Session, p: AutomationProfile, channel: Channel) -> Topic:
    """The episode for the next slot: an earlier planned episode whose video was dropped, else a new placeholder the worker plans."""
    again = s.scalar(select(Topic).where(Topic.workspace_id == p.workspace_id, Topic.series_id == p.id, Topic.status == "ready")
                     .order_by(Topic.episode).limit(1))
    look = {"style": (p.series or {}).get("style"), "design": (p.series or {}).get("design")}
    if again is not None:
        again.style, again.design = look["style"], look["design"]   # the series settings as they are now
        return again
    last = s.scalar(select(func.max(Topic.episode)).where(Topic.workspace_id == p.workspace_id, Topic.series_id == p.id)) or 0
    t = Topic(workspace_id=p.workspace_id, title=f"{p.name}: episode {last + 1}"[:240], domain=channel.domain_profile or "general_education",
              source=PENDING, status="ready", series_id=p.id, episode=last + 1, **look)
    s.add(t)
    s.flush()
    return t


# ---------------------------------------------------------------- planning (worker only)

SYSTEM = ("You plan episodes for a faceless educational YouTube series. Each episode is one researched, factual explainer video "
          "of about 8 minutes. Return JSON only.")


def plan_prompt(*, series_name: str, theme: str, episode: int, total: int | None, previous: list[str], avoid: list[str]) -> str:
    lines = [f"Series name: {series_name}", f"Series topic: {theme}",
             f"Plan episode {episode}" + (f" of {total}." if total else " (the series keeps going, so leave room for later episodes)."), ""]
    if previous:
        lines += ["Earlier episodes, in order (never repeat or closely overlap one of these):"] + [f"{i + 1}. {t}" for i, t in enumerate(previous)] + [""]
    if avoid:
        lines += ["These ideas were rejected because they repeat a video the channel already has:"] + [f"- {t}" for t in avoid] + [""]
    lines += ["Pick the single best next episode. It must:",
              "- fit the series topic and follow on naturally from the earlier episodes;",
              "- be one specific question or subject that can be answered with verifiable facts (no opinions, no news, no rumours);",
              "- be written the way a viewer would search for it, under 90 characters (for example 'Why do cats purr?').",
              'Return {"topic": "...", "why": "one sentence"}.']
    return "\n".join(lines)


def _valid(data: Any) -> list[str]:
    topic = str((data or {}).get("topic") or "").strip() if isinstance(data, dict) else ""
    if not 8 <= len(topic) <= 120:
        return ["'topic' must be 8-120 characters"]
    return []


class ModelPlanner:
    """The platform's metered model. Returns (topic, usd)."""

    def __init__(self, platform: Platform):
        self.platform = platform

    def __call__(self, *, workspace_id: str, prompt: str) -> tuple[str, float]:
        from scripts.youtube_factory.phase3.config import load_settings
        from scripts.youtube_factory.phase3.llm import LLMClient, RunBudget

        from .jobs import FactoryPipelineEngine

        root = FactoryPipelineEngine(self.platform).workspace_root(workspace_id, ai_visuals=False)
        budget = RunBudget(PLAN_BUDGET_USD)
        client = LLMClient(load_settings(root), allow_paid=True, run_budget=budget)
        data = client.generate_json(SYSTEM, prompt, purpose="series_episode", max_tokens=300, temperature=0.8, validator=_valid)
        return " ".join(str(data["topic"]).split()), round(budget.spent_usd, 6)


def plan_episode(platform: Platform, job_id: str, planner: Callable[..., tuple[str, float]] | None = None) -> float | None:
    """Worker, before production: give a placeholder episode its real topic. Returns the model cost, or None if nothing was planned.
    Raises NeedsAttention (credit returned) if no fitting new idea can be found."""
    from scripts.youtube_factory.phase3.topics import find_duplicates

    from .jobs import NeedsAttention

    with platform.db.session() as s:
        job = s.get(GenerationJob, job_id)
        t = s.get(Topic, job.topic_id) if job and job.topic_id else None
        if t is None or t.source != PENDING or t.workspace_id != job.workspace_id:
            return None
        p = s.get(AutomationProfile, t.series_id) if t.series_id else None
        if p is None or p.workspace_id != t.workspace_id or not p.series:
            raise NeedsAttention("This series was deleted", "The series this video belonged to no longer exists.", return_credit=True)
        cfg = dict(p.series)
        previous = list(s.scalars(select(Topic.title).where(Topic.workspace_id == t.workspace_id, Topic.series_id == p.id, Topic.source == PLANNED)
                                  .order_by(Topic.episode)))
        corpus = [(x.id, x.title) for x in s.scalars(select(Topic).where(Topic.workspace_id == t.workspace_id, Topic.id != t.id,
                                                                           Topic.source != PENDING))]
        ws, name, episode = t.workspace_id, p.name, t.episode or len(previous) + 1
    planner = planner or getattr(platform, "episode_planner", None) or ModelPlanner(platform)
    avoid: list[str] = []
    spent = 0.0
    for _ in range(3):
        try:
            topic, usd = planner(workspace_id=ws, prompt=plan_prompt(series_name=name, theme=cfg.get("theme", ""), episode=episode,
                                                                     total=cfg.get("targetCount"), previous=previous[-60:], avoid=avoid))
        except NeedsAttention:
            raise
        except Exception as exc:  # noqa: BLE001 - no model configured, a provider error, unusable output
            raise NeedsAttention("The next episode could not be planned", "FaceFree could not pick the next video for this series. "
                                 "Your credit was returned. Try again in a few minutes.", [f"{type(exc).__name__}: {str(exc)[:300]}"],
                                 return_credit=True) from None
        spent += float(usd or 0)
        if not find_duplicates(topic, corpus, threshold=REPEAT_THRESHOLD) and topic.casefold() not in {x.casefold() for x in previous}:
            break
        avoid.append(topic)
    else:
        raise NeedsAttention("The series ran out of new ideas", "Every idea for the next episode repeated a video you already have. "
                             "Your credit was returned. Try a broader series topic.", avoid, return_credit=True)
    with platform.db.session() as s:
        t = s.get(Topic, s.get(GenerationJob, job_id).topic_id)
        t.title, t.source, t.notes = topic[:240], PLANNED, f"Episode {episode} of the series “{name}”."
        job = s.get(GenerationJob, job_id)
        v = s.get(Video, job.video_id) if job.video_id else None
        if v is not None:
            v.title = topic[:240]
    return round(spent, 6)


# ---------------------------------------------------------------- the customer's own title / description / cover

def fill(template: str, *, series: str, n: int | None, topic: str) -> str:
    return template.replace("{series}", series).replace("{n}", str(n or "")).replace("{topic}", topic)


def apply_overrides(s: Session, platform: Platform, job: GenerationJob, v: Video) -> None:
    """A finished series episode: put the customer's title pattern, description and cover in place of FaceFree's where they asked.
    The rendered thumbnail is kept, so Reset on the video page brings it back."""
    from .autopost import video_metadata
    from .storage import store_bytes
    from .thumbnails import CUSTOM

    t = s.get(Topic, job.topic_id) if job.topic_id else None
    p = s.get(AutomationProfile, t.series_id) if t is not None and t.series_id else None
    if p is None or not p.series or p.workspace_id != v.workspace_id:
        return
    cfg, topic = p.series, t.title
    meta = None
    if not cfg.get("autoTitle", True):
        title = " ".join(fill(cfg.get("titleTemplate") or DEFAULT_TITLE, series=p.name, n=t.episode, topic=topic).split())[:100] or topic[:100]
        v.title = title
        meta = video_metadata(platform, s, v)
        meta["titles"], meta["selected"] = [title] + [x for x in meta.get("titles") or [] if x != title], {**(meta.get("selected") or {}), "title": 0}
    if not cfg.get("autoDescription", True) and (cfg.get("description") or "").strip():
        meta = meta if meta is not None else video_metadata(platform, s, v)
        meta["description_full"] = meta["description"] = fill(cfg["description"], series=p.name, n=t.episode, topic=topic)[:5000]
    if meta is not None:
        for old in s.scalars(select(Asset).where(Asset.workspace_id == v.workspace_id, Asset.video_id == v.id, Asset.kind == "metadata",
                                                  Asset.deleted_at.is_(None))):
            old.deleted_at = platform.now()
        store_bytes(s, platform.storage, workspace_id=v.workspace_id, kind="metadata", data=json.dumps(meta, ensure_ascii=False).encode("utf-8"),
                    content_type="application/json", ext=".json", video_id=v.id)
    cover = s.get(Asset, cfg.get("coverAssetId")) if not cfg.get("autoThumbnail", True) and cfg.get("coverAssetId") else None
    if cover is not None and cover.workspace_id == v.workspace_id and cover.deleted_at is None:
        with platform.storage.open(cover.storage_key) as fh:
            data = fh.read()
        a = store_bytes(s, platform.storage, workspace_id=v.workspace_id, kind="thumbnail", data=data, content_type="image/jpeg", ext=".jpg",
                        video_id=v.id, original_name=CUSTOM)
        v.thumbnail_asset_id = a.id


# ---------------------------------------------------------------- schedule

def compute_slots(profile: dict[str, Any], *, now_utc: datetime, max_slots: int) -> list[dict[str, Any]]:
    """compute_upcoming_slots for every posting time of the day, merged in time order (a plain schedule has one time)."""
    from ui.backend.automation import compute_upcoming_slots

    sched = profile["schedule"]
    times = sched.get("publish_times") or [sched["publish_time"]]
    out: list[dict[str, Any]] = []
    for t in times:
        out += compute_upcoming_slots({**profile, "schedule": {**sched, "publish_time": t}}, now_utc=now_utc, max_slots=max_slots)
    out.sort(key=lambda x: x["scheduled_publish_utc"])
    return out[:max_slots]


def started_at(p: AutomationProfile) -> datetime | None:
    raw = (p.series or {}).get("startedAt")
    return datetime.fromisoformat(raw) if raw else None


def lead(p: AutomationProfile) -> timedelta:
    return timedelta(hours=int((p.schedule or {}).get("production_lead_hours", 24)))
