"""Narrator choices for FaceFree videos (2026-11-28): a built-in Kokoro voice or the customer's own cloned voice, plus a pace.

A topic (or the workspace default) stores `voice` as "kokoro:<id>" or "clone:<voice clone id>" and `pace` as one of PACES. The
SaaS job turns that into the topic.json "narration" override that core.narration_config merges over the profile, so the factory
CLI and the automotive baseline (no override) are unchanged.

Pace: Kokoro speaks about 158 wpm at speed 1.0 (am_michael), but the profile pauses (sentence gaps, scene gaps, commas) made a
real 890-word video run at ~125 wpm overall. "natural" is the new default: a little faster speech and shorter pauses.
"""

from __future__ import annotations

from typing import Any

DEFAULT_VOICE = "kokoro:am_michael"
DEFAULT_PACE = "natural"

# id, name, description. Curated from Kokoro v1.0's English voices (the clearest narrators).
NARRATORS: tuple[tuple[str, str, str], ...] = (
    ("am_michael", "Michael", "Calm American male (the classic FaceFree voice)"),
    ("af_heart", "Heart", "Warm American female"),
    ("am_fenrir", "Fenrir", "Deep American male"),
    ("af_bella", "Bella", "Bright, upbeat American female"),
    ("am_puck", "Puck", "Lively American male"),
    ("af_nicole", "Nicole", "Soft, close-up American female"),
    ("am_echo", "Echo", "Even, steady American male"),
    ("af_aoede", "Aoede", "Clear American female"),
    ("bm_george", "George", "Measured British male"),
    ("bf_emma", "Emma", "Clear British female"),
    ("bm_fable", "Fable", "British storyteller male"),
    ("bf_isabella", "Isabella", "Warm British female"),
)
NARRATOR_IDS = {n[0] for n in NARRATORS}

# Premium narrators (2026-12-07): ElevenLabs' stock voices through fal.ai, on paid plans ("eleven:<name>"). About $0.10 per 1000
# characters, ~$0.80 for a 10-minute video, recorded per request like the cloned voice. The customer said the Kokoro voices sound generic.
PREMIUM_NARRATORS: tuple[tuple[str, str], ...] = (
    ("Brian", "Deep, natural American male narrator"),
    ("Liam", "Energetic young American male"),
    ("Chris", "Casual, down-to-earth American male"),
    ("Eric", "Smooth, friendly American male"),
    ("Will", "Friendly, upbeat young male"),
    ("Roger", "Confident, laid-back male"),
    ("Bill", "Trustworthy older American male"),
    ("George", "Warm British storyteller"),
    ("Daniel", "Authoritative British newsreader"),
    ("Callum", "Intense, gravelly male for drama"),
    ("Charlie", "Laid-back Australian male"),
    ("Jessica", "Expressive young American female"),
    ("Matilda", "Warm, friendly American female"),
    ("Sarah", "Soft, clear female for news"),
    ("Laura", "Bright, upbeat female"),
    ("Aria", "Rich, expressive female"),
    ("Alice", "Confident British female"),
    ("Lily", "Warm British female narrator"),
    ("River", "Relaxed, neutral voice"),
)
PREMIUM_IDS = {n[0] for n in PREMIUM_NARRATORS}
PREMIUM_DEFAULT = "eleven:Brian"            # paid workspaces that never picked a voice
PREMIUM_STORY_DEFAULT = "eleven:George"     # the storyteller, for story videos

# pace -> narration override (speed for Kokoro, a tempo for cloned voices, and how long the pauses are)
PACES: dict[str, dict[str, Any]] = {
    "relaxed": {"label": "Relaxed", "speed": 1.0, "pause_multiplier": 1.0, "eleven_speed": 0.95},
    "natural": {"label": "Natural", "speed": 1.2, "pause_multiplier": 0.45, "eleven_speed": 1.05},
    "brisk": {"label": "Brisk", "speed": 1.32, "pause_multiplier": 0.35, "eleven_speed": 1.15},
}
# ElevenLabs already speaks at a natural YouTube pace (~150 wpm); its speed setting only accepts 0.7-1.2.


def parse_voice(value: str | None) -> tuple[str, str]:
    """("kokoro", id) or ("clone", id); anything unknown is the default narrator."""
    kind, _, ident = str(value or "").partition(":")
    if kind == "kokoro" and ident in NARRATOR_IDS:
        return "kokoro", ident
    if kind == "clone" and ident:
        return "clone", ident
    if kind == "eleven" and ident in PREMIUM_IDS:
        return "eleven", ident
    return "kokoro", DEFAULT_VOICE.split(":", 1)[1]


def is_premium(value: str | None) -> bool:
    return parse_voice(value)[0] == "eleven"


def narration_override(voice: str | None, pace: str | None, *, clone_sample: str | None = None) -> dict[str, Any]:
    """topic.json "narration" for this voice and pace. A clone needs `clone_sample` (a local audio file on the worker); without
    it the default narrator is used (e.g. the clone was deleted)."""
    p = PACES.get(str(pace or ""), PACES[DEFAULT_PACE])
    kind, ident = parse_voice(voice)
    out: dict[str, Any] = {"speed": p["speed"], "pause_multiplier": p["pause_multiplier"]}
    if kind == "clone" and clone_sample:
        out.update({"engine": "fal_chatterbox", "voice": DEFAULT_VOICE.split(":", 1)[1], "clone_sample": str(clone_sample), "clone_id": ident})
    elif kind == "eleven":
        out.update({"engine": "fal_elevenlabs", "voice": DEFAULT_VOICE.split(":", 1)[1], "eleven_voice": ident, "eleven_speed": p["eleven_speed"]})
    else:
        out["voice"] = ident if kind == "kokoro" else DEFAULT_VOICE.split(":", 1)[1]
    return out


def public_narrators() -> list[dict[str, str]]:
    return [{"id": f"kokoro:{i}", "name": n, "description": d} for i, n, d in NARRATORS]


def public_premium() -> list[dict[str, str]]:
    return [{"id": f"eleven:{n}", "name": n, "description": d} for n, d in PREMIUM_NARRATORS]


def public_paces() -> list[dict[str, str]]:
    return [{"id": k, "name": v["label"]} for k, v in PACES.items()]
