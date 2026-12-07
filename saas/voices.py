"""Narrator voices (2026-11-28): the built-in Kokoro narrators for everyone, and the customer's own cloned voice (Creator/Pro).

A cloned voice is just a short recording kept in private storage (mono MP3). Nothing is trained or uploaded when it is saved: at render
time the worker sends the sample inline to fal.ai Chatterbox with each sentence (scripts/youtube_factory/narration.py). The web
container only converts and checks the recording with ffmpeg (stdin/stdout, no network).

Consent: saving a voice needs the customer to confirm it is their own voice or that they have the speaker's permission; the wording
and time are stored with the voice. Deleting a voice deletes its sample.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import billing as BL
from .models import Asset, Topic, VoiceClone, Workspace
from .platform import Platform, audit
from .storage import store_bytes
from .tenancy import TenantContext, get_owned

MAX_VOICES = 3
MIN_SECONDS, MAX_SECONDS, KEEP_SECONDS = 8.0, 180.0, 30.0
CONSENT_TEXT = ("I confirm this recording is my own voice, or I have the speaker's permission to create and use a copy of their voice. "
                "I will use it only for my own videos and never to impersonate or mislead.")
AUDIO_TYPES = ("audio/webm", "audio/ogg", "audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave", "audio/mp4", "audio/x-m4a", "audio/aac",
               "video/webm", "application/octet-stream")


def _ffmpeg(args: list[str], data: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", *args], input=data, capture_output=True, timeout=60)


def prepare_sample(data: bytes) -> tuple[bytes, float]:
    """Any short recording -> (mono 24 kHz MP3 of at most KEEP_SECONDS with silence trimmed, its length in seconds)."""
    if len(data) < 2000:
        raise HTTPException(status_code=422, detail="That recording is empty. Record or upload at least 10 seconds of speech.")
    pcm = _ffmpeg(["-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"], data)
    if pcm.returncode != 0 or not pcm.stdout:
        raise HTTPException(status_code=422, detail="FaceFree couldn't read that file. Use an MP3, WAV, M4A or WebM recording.")
    seconds = len(pcm.stdout) / 2 / 16000
    if seconds < MIN_SECONDS:
        raise HTTPException(status_code=422, detail=f"The recording is {seconds:.0f} seconds long. Speak for at least 10 seconds (20-30 is best).")
    if seconds > MAX_SECONDS:
        raise HTTPException(status_code=422, detail="Keep the recording under 3 minutes. 20-30 seconds of clear speech is best.")
    trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.2"
    mp3 = _ffmpeg(["-i", "pipe:0", "-af", trim, "-t", str(KEEP_SECONDS), "-ac", "1", "-ar", "24000", "-b:a", "64k", "-f", "mp3", "pipe:1"], data)
    if mp3.returncode != 0 or len(mp3.stdout) < 2000:
        raise HTTPException(status_code=422, detail="FaceFree couldn't find speech in that recording. Try again somewhere quiet.")
    return mp3.stdout, round(min(seconds, KEEP_SECONDS), 1)


def public_voice(v: VoiceClone) -> dict[str, Any]:
    return {"id": f"clone:{v.id}", "name": v.name, "seconds": v.seconds, "createdAt": v.created_at}


def list_voices(s: Session, workspace_id: str) -> list[VoiceClone]:
    return list(s.scalars(select(VoiceClone).where(VoiceClone.workspace_id == workspace_id, VoiceClone.deleted_at.is_(None))
                          .order_by(VoiceClone.created_at)))


def create_voice(s: Session, platform: Platform, ctx: TenantContext, *, name: str, data: bytes, consent: bool) -> VoiceClone:
    BL.can_clone_voice(s, platform, ctx.workspace_id).raise_if_denied()
    if not consent:
        raise HTTPException(status_code=422, detail="Confirm that this is your voice, or that you have the speaker's permission.")
    name = " ".join(str(name or "").split())[:60] or "My voice"
    if len(list_voices(s, ctx.workspace_id)) >= MAX_VOICES:
        raise HTTPException(status_code=409, detail=f"You can keep up to {MAX_VOICES} voices. Delete one to add another.")
    mp3, seconds = prepare_sample(data)
    asset = store_bytes(s, platform.storage, workspace_id=ctx.workspace_id, kind="voice", data=mp3, content_type="audio/mpeg", ext=".mp3")
    v = VoiceClone(workspace_id=ctx.workspace_id, name=name, sample_asset_id=asset.id, seconds=seconds, consent_text=CONSENT_TEXT,
                   consent_at=platform.now(), created_by=ctx.user_id, created_at=platform.now())
    s.add(v)
    s.flush()
    audit(s, "voice.create", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="voice", target_id=v.id)
    return v


def delete_voice(s: Session, platform: Platform, ctx: TenantContext, voice_id: str) -> None:
    v = get_owned(s, VoiceClone, voice_id, ctx)
    if v.deleted_at is not None:
        return
    v.deleted_at = platform.now()
    a = s.get(Asset, v.sample_asset_id)
    if a is not None and a.workspace_id == v.workspace_id and a.deleted_at is None:
        try:
            platform.storage.delete(a.storage_key)
        except Exception:  # noqa: BLE001 - the row is gone either way; the storage sweep removes stragglers
            pass
        a.deleted_at = platform.now()
    ref = f"clone:{v.id}"
    ws = s.get(Workspace, v.workspace_id)
    if ws is not None and ws.voice == ref:
        ws.voice = None
    for t in s.scalars(select(Topic).where(Topic.workspace_id == v.workspace_id, Topic.voice == ref)):
        t.voice = None
    audit(s, "voice.delete", actor=ctx.user_id, workspace_id=ctx.workspace_id, target_type="voice", target_id=v.id)


def checked_voice(s: Session, platform: Platform, workspace_id: str, voice: str | None) -> str | None:
    """None/"" (the default), a built-in narrator, or one of this workspace's own voices (plan permitting)."""
    from scripts.youtube_factory.core.voices import NARRATOR_IDS

    if not voice:
        return None
    kind, _, ident = voice.partition(":")
    if kind == "kokoro" and ident in NARRATOR_IDS:
        return voice
    if kind == "eleven":
        from scripts.youtube_factory.core.voices import PREMIUM_IDS

        if ident not in PREMIUM_IDS:
            raise HTTPException(status_code=422, detail="Choose one of the listed voices.")
        BL.can_use_premium_voice(s, platform, workspace_id).raise_if_denied()
        return voice
    if kind == "clone":
        v = s.get(VoiceClone, ident)
        if v is None or v.workspace_id != workspace_id or v.deleted_at is not None:
            raise HTTPException(status_code=422, detail="That voice was deleted. Pick another one.")
        BL.can_clone_voice(s, platform, workspace_id).raise_if_denied()
        return voice
    raise HTTPException(status_code=422, detail="Choose one of the listed voices.")


def checked_pace(pace: str | None) -> str | None:
    from scripts.youtube_factory.core.voices import PACES

    if not pace:
        return None
    if pace not in PACES:
        raise HTTPException(status_code=422, detail="Choose Relaxed, Natural or Brisk.")
    return pace


def sample_for_job(s: Session, platform: Platform, workspace_id: str, voice: str | None, dest_dir: Path) -> Path | None:
    """The cloned voice's sample as a local file for the worker, or None (built-in narrator, voice deleted, plan no longer allows it)."""
    kind, _, ident = str(voice or "").partition(":")
    if kind != "clone":
        return None
    v = s.get(VoiceClone, ident)
    if v is None or v.workspace_id != workspace_id or v.deleted_at is not None or not BL.can_clone_voice(s, platform, workspace_id).ok:
        return None
    a = s.get(Asset, v.sample_asset_id)
    if a is None or a.workspace_id != workspace_id or a.deleted_at is not None:
        return None
    dest = Path(dest_dir) / f"{v.id}.mp3"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with platform.storage.open(a.storage_key) as fh:
        dest.write_bytes(fh.read())
    return dest
