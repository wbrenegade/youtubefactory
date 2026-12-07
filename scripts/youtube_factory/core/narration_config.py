"""Phase 8.1 per-profile narration: voice, speed, pauses and loudness from profiles/<id>.json -> narration,
engine paths from data/narration/default.json. Generic renders no longer read content/video_001_v2.json.

For automotive the generated `tts` block is identical to the one in content/video_001_v2.json (tested).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_LOUDNORM = "I=-16:TP=-1.5:LRA=11"  # renderer_v2's original audio normalization
DEFAULT_PAUSE_MULTIPLIER = 1.0
MIN_SENTENCE_PAUSE = 0.30
MIN_SCENE_TRANSITION = 0.45
MIN_SECTION_TRANSITION = 0.65
VOICE_FIELDS = ("voice", "speed", "sentence_pause", "section_pause", "lead_in", "first_lead_in", "tail", "last_tail", "normalization")


def defaults(root: Path) -> dict[str, Any]:
    return json.loads((root / "data" / "narration" / "default.json").read_text(encoding="utf-8"))


def narration_settings(profile: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    n = {"pause_multiplier": DEFAULT_PAUSE_MULTIPLIER, **(profile.get("narration") or {}), **(overrides or {})}
    missing = [f for f in VOICE_FIELDS if f not in n]
    if missing:
        raise ValueError(f"profile {profile.get('id')}: narration is missing {missing}")
    return n


def scale_pauses(n: dict[str, Any]) -> dict[str, float]:
    m = float(n.get("pause_multiplier", DEFAULT_PAUSE_MULTIPLIER))
    if m == 1.0:
        pauses = {"first_lead_in": n["first_lead_in"], "lead_in": n["lead_in"], "sentence": n["sentence_pause"], "tail": n["tail"], "last_tail": n["last_tail"]}
        if float(n["section_pause"]) != float(n["lead_in"]):
            pauses["section"] = n["section_pause"]  # extra pause before the first scene of a new section
        return pauses
    if not 0.3 <= m <= 2.0:
        raise ValueError(f"pause_multiplier must be between 0.3 and 2.0, got {m}")
    sentence = max(MIN_SENTENCE_PAUSE, round(float(n["sentence_pause"]) * m, 3))
    tail = round(float(n["tail"]) * m, 3)
    lead_in = round(float(n["lead_in"]) * m, 3)
    if tail + lead_in < MIN_SCENE_TRANSITION:
        lead_in = round(max(lead_in, MIN_SCENE_TRANSITION - tail), 3)
    if tail + lead_in <= sentence:
        lead_in = round(sentence - tail + 0.05, 3)
    section = max(
        round(float(n["section_pause"]) * m, 3),
        round(MIN_SECTION_TRANSITION - tail, 3),
        round(lead_in + 0.06, 3),
    )
    return {
        "first_lead_in": round(float(n["first_lead_in"]) * m, 3),
        "lead_in": lead_in,
        "sentence": sentence,
        "tail": tail,
        "last_tail": round(float(n["last_tail"]) * m, 3),
        "section": section,
        "multiplier": m,
    }


def tts_config(root: Path, profile: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    d, n = defaults(root), narration_settings(profile, overrides)
    pauses = scale_pauses(n)
    out = {"engine": d["engine"], "fallback_engine": d["fallback_engine"],
           "kokoro": {"model_path": d["kokoro"]["model_path"], "voices_path": d["kokoro"]["voices_path"], "voice": n["voice"], "speed": n["speed"], "lang": d["kokoro"]["lang"]},
           "sapi": dict(d["sapi"]), "pauses": pauses}
    if n.get("engine") == "fal_chatterbox" and n.get("clone_sample"):
        # the customer's own voice (FaceFree, 2026-11-28); if fal.ai fails the whole video falls back to Kokoro (one narrator)
        out.update({"engine": "fal_chatterbox", "fallback_engine": d["engine"],
                    "fal_chatterbox": {"sample": str(n["clone_sample"]), "clone_id": str(n.get("clone_id") or ""), "speed": n["speed"]}})
    if n.get("engine") == "fal_elevenlabs" and n.get("eleven_voice"):
        # premium narrator (2026-12-07); a fal.ai failure falls back to Kokoro for the whole video
        out.update({"engine": "fal_elevenlabs", "fallback_engine": d["engine"],
                    "fal_elevenlabs": {"voice": str(n["eleven_voice"]), "speed": float(n.get("eleven_speed") or 1.0)}})
    if n.get("spend_file"):
        for k in ("fal_chatterbox", "fal_elevenlabs"):
            if k in out:
                out[k]["spend_file"] = str(n["spend_file"])
    return out


def loudnorm(profile: dict[str, Any], overrides: dict[str, Any] | None = None) -> str:
    norm = narration_settings(profile, overrides)["normalization"]
    return f"I={norm['integrated_lufs']}:TP={norm['true_peak_db']}:LRA={norm['loudness_range']}"


def render_audio_settings(root: Path, profile: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """What to_render_content needs: the tts block and the audio normalization filter."""
    return {"tts": tts_config(root, profile, overrides), "audio": {"loudnorm": loudnorm(profile, overrides)}}
