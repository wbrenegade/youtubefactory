"""Background music beds for FaceFree videos (2026-12-11): written here note by note, so there is no library to license and no
Content ID claim. Each mood is a seamless loop (~30 s) that ffmpeg repeats under the whole video, ducked under the narrator.

  MOODS                        the beds a customer can pick ("auto" and "none" are choices, not beds)
  pick_mood(fmt, domain)       the bed "auto" uses for a video type / topic profile ("none" for commentary: the footage has its own sound)
  music_spec(choice, ...)      what topic.json "music" holds and the render reads, or None for no music
  build(mood) / write_loop()   the loop as 16-bit stereo PCM / a .wav file (cached by mood + VERSION)
  mix_music(...)               narration + the looped bed, ducked whenever the narrator speaks, faded in and out
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np

VERSION = 1
RATE = 44100
MOODS = ("calm", "documentary", "upbeat", "inspiring", "tense", "mystery", "playful")
LABELS = {"calm": "Calm", "documentary": "Documentary", "upbeat": "Upbeat", "inspiring": "Inspiring", "tense": "Tense / breaking news",
          "mystery": "Mysterious", "playful": "Playful"}
DESCRIPTIONS = {"calm": "Soft piano-like chords, no drums", "documentary": "Steady and thoughtful, light beat",
                "upbeat": "Bright and bouncy, for lists and fun facts", "inspiring": "Warm chords that build", "tense": "A driving pulse for news",
                "mystery": "Dark and curious, for stories", "playful": "Light and cheerful"}
CHOICES = ("auto", "none", *MOODS)
DEFAULT_VOLUME = 0.16   # the bed's level before ducking (~-16 dB under a full-scale narrator); loudnorm sets the overall level after
MIN_VOLUME, MAX_VOLUME = 0.04, 0.35

MAJ, MIN, SUS, MAJ7, MIN7 = (0, 4, 7), (0, 3, 7), (0, 5, 7), (0, 4, 7, 11), (0, 3, 7, 10)
# bpm, [(root midi, chord)] x 4 (2 bars each), arpeggio pattern (chord-tone indexes per 8th, -1 = rest), drums, swing of the arp
SPEC: dict[str, dict[str, Any]] = {
    "calm": {"bpm": 70, "prog": [(57, MIN7), (53, MAJ7), (48, MAJ7), (55, SUS)], "arp": [0, -1, 2, -1, 1, -1, 3, -1], "drums": None, "bright": 0.35},
    "documentary": {"bpm": 84, "prog": [(50, MIN), (46, MAJ), (53, MAJ), (48, MAJ)], "arp": [0, 1, 2, 1, 3, 2, 1, 2], "drums": "soft", "bright": 0.45},
    "upbeat": {"bpm": 112, "prog": [(48, MAJ), (55, MAJ), (57, MIN), (53, MAJ)], "arp": [0, 2, 1, 2, 3, 2, 1, 2], "drums": "pop", "bright": 0.7},
    "inspiring": {"bpm": 96, "prog": [(53, MAJ7), (55, MAJ), (57, MIN7), (48, MAJ)], "arp": [0, 1, 2, 3, 2, 1, 2, 3], "drums": "build", "bright": 0.6},
    "tense": {"bpm": 100, "prog": [(45, MIN), (41, MAJ), (45, MIN), (40, MAJ)], "arp": [0, 0, -1, 0, 2, -1, 0, 1], "drums": "pulse", "bright": 0.4},
    "mystery": {"bpm": 76, "prog": [(50, MIN), (51, MAJ), (50, MIN), (46, MAJ)], "arp": [0, -1, 2, -1, -1, 1, -1, 3], "drums": None, "bright": 0.3},
    "playful": {"bpm": 124, "prog": [(48, MAJ), (53, MAJ), (55, MAJ), (48, MAJ)], "arp": [0, -1, 2, 1, -1, 2, 3, -1], "drums": "pop", "bright": 0.8},
}

# "auto": the bed a video type gets, then a topic profile's own leaning for explainers
FORMAT_MOOD = {"explainer": "documentary", "list": "upbeat", "news": "tense", "story": "mystery", "commentary": "none"}
DOMAIN_MOOD = {"personal_finance": "calm", "science": "inspiring", "technology": "inspiring", "history": "documentary",
               "entertainment": "upbeat", "gaming": "upbeat", "home_repair": "calm", "automotive": "documentary", "cars": "upbeat", "real_events": "tense"}


def pick_mood(fmt: str | None, domain: str | None = None) -> str:
    """The bed "auto" gives this video: by type first (a list is upbeat, news tense, a story mysterious), then by topic profile."""
    fmt = fmt or "explainer"
    if fmt != "explainer":
        return FORMAT_MOOD.get(fmt, "documentary")
    return DOMAIN_MOOD.get(domain or "", "documentary")


def normalize_choice(choice: str | None) -> str:
    """None/"" = "auto"; anything unknown is "auto" too (never a failed video over a setting)."""
    c = str(choice or "auto").strip().lower()
    return c if c in CHOICES else "auto"


def music_spec(choice: str | None, *, fmt: str | None = None, domain: str | None = None, volume: float | None = None) -> dict[str, Any] | None:
    """topic.json "music": {"mood", "volume", "chosen"} or None when the video has no music."""
    c = normalize_choice(choice)
    mood = pick_mood(fmt, domain) if c == "auto" else c
    if mood not in MOODS:
        return None
    vol = DEFAULT_VOLUME if volume is None else max(MIN_VOLUME, min(MAX_VOLUME, float(volume)))
    return {"mood": mood, "volume": round(vol, 3), "chosen": c}


# ---------------------------------------------------------------- synthesis
def _hz(m: float) -> float:
    return 440.0 * 2.0 ** ((m - 69) / 12.0)


def _env(n: int, attack: float, release: float, decay: float | None = None) -> np.ndarray:
    t = np.arange(n) / RATE
    e = np.minimum(1.0, t / max(attack, 1e-4))
    if decay is not None:
        e = e * np.exp(-t * decay)
    tail = np.minimum(1.0, (n - np.arange(n)) / max(1.0, release * RATE))
    return e * tail


def _tone(freq: float, n: int, harmonics: tuple[float, ...], detune: float = 0.0) -> np.ndarray:
    t = np.arange(n) / RATE
    out = np.zeros(n)
    for k, amp in enumerate(harmonics, start=1):
        out += amp * np.sin(2 * np.pi * freq * k * t)
        if detune:
            out += amp * 0.6 * np.sin(2 * np.pi * freq * k * (1 + detune) * t + 1.3)
    return out


def _add(buf: np.ndarray, start: int, sig: np.ndarray, pan: float = 0.0) -> None:
    """Add a mono signal into the stereo loop at start, wrapping past the end so the loop has no seam."""
    left, right = np.cos((pan + 1) * np.pi / 4), np.sin((pan + 1) * np.pi / 4)
    total = buf.shape[0]
    start %= total
    stereo = np.stack([sig * left, sig * right], axis=1)
    while len(stereo):
        take = min(len(stereo), total - start)
        buf[start:start + take] += stereo[:take]
        stereo, start = stereo[take:], 0


def _soften(x: np.ndarray, cutoff: float) -> np.ndarray:
    """A gentle 12 dB/octave low-pass done in the frequency domain: takes the edge off the synth tones, and being circular it keeps
    the loop seamless (no numpy-only IIR filter is fast enough on a million samples)."""
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1.0 / RATE)
    spec *= (1.0 / (1.0 + (f / cutoff) ** 2))[:, None]
    return np.fft.irfft(spec, n=x.shape[0], axis=0)


def build(mood: str) -> np.ndarray:
    """The loop for mood as int16 stereo samples (16 bars; the progression twice, the second time fuller)."""
    sp = SPEC[mood]
    bars = 16
    # the loop length is rounded to a multiple of 2**13 samples (a <1% tempo change) so the FFT low-pass below is fast
    total = int(round(bars * 4 * 60.0 / sp["bpm"] * RATE / 8192)) * 8192
    bar = total / bars / RATE
    beat = bar / 4
    buf = np.zeros((total, 2))
    rng = np.random.default_rng(sum(map(ord, mood)) * 7 + VERSION)
    bright = float(sp["bright"])
    for b in range(bars):
        root, chord = sp["prog"][(b // 2) % 4]
        t0 = int(b * bar * RATE)
        second_half = b >= 8
        if b % 2 == 0:   # pad: the chord held for two bars, voiced around middle C, slow attack
            n = int(2 * bar * RATE)
            for k, iv in enumerate(chord):
                sig = _tone(_hz(root + 12 + iv), n, (1.0, 0.35, 0.12), detune=0.003) * _env(n, 0.6, 0.8) * 0.055
                _add(buf, t0, sig, pan=(-0.4, 0.4, -0.15, 0.15)[k % 4])
        n = int(beat * 0.95 * RATE)   # bass: root on 1 and 3, fifth on 3 in the second half
        for q in range(4):
            if q in (0, 2):
                note = root - 12 + (7 if (second_half and q == 2) else 0)
                sig = _tone(_hz(note), n, (1.0, 0.25)) * _env(n, 0.01, 0.15, decay=2.5) * 0.2
                _add(buf, t0 + int(q * beat * RATE), sig)
        step = beat / 2   # arpeggio: plucked chord tones an octave up, panned a little
        tones = [root + 24 + iv for iv in chord] + [root + 36 + chord[0]]
        for k, ix in enumerate(sp["arp"]):
            if ix < 0 or (not second_half and k % 2 == 1 and mood in ("calm", "mystery")):
                continue
            n = int(step * 1.8 * RATE)
            vel = 0.05 + 0.03 * bright + (0.012 if k % 4 == 0 else 0.0)
            sig = _tone(_hz(tones[ix % len(tones)]), n, (1.0, 0.5 * bright, 0.25 * bright, 0.1 * bright)) * _env(n, 0.004, 0.05, decay=6.0) * vel
            _add(buf, t0 + int(k * step * RATE), sig, pan=0.3 if k % 2 else -0.3)
        drums = sp["drums"]
        if drums and not (drums == "build" and not second_half):
            for q in range(8):
                tq = t0 + int(q * step * RATE)
                if drums in ("pop", "build", "soft") and q in (0, 4) or drums == "pulse" and q % 2 == 0:   # kick: a falling sine
                    n = int(0.25 * RATE)
                    t = np.arange(n) / RATE
                    kick = np.sin(2 * np.pi * (45 + 90 * np.exp(-t * 30)) * t) * np.exp(-t * 14) * (0.16 if drums == "soft" else 0.26)
                    _add(buf, tq, kick)
                if drums in ("pop", "build") and q in (2, 6):   # snare/clap: a short noise burst
                    n = int(0.18 * RATE)
                    snare = rng.standard_normal(n) * np.exp(-np.arange(n) / RATE * 22) * 0.05
                    _add(buf, tq, snare, pan=0.1)
                if drums != "soft" or q % 2 == 1:   # hats: a tick of high noise
                    n = int(0.04 * RATE)
                    hat = np.diff(rng.standard_normal(n + 1)) * np.exp(-np.arange(n) / RATE * 90) * (0.018 if q % 2 else 0.026)
                    _add(buf, tq, hat, pan=-0.25)
    buf = _soften(buf, 2500 + 4000 * bright)
    # a little room: two quiet echoes, wrapped like everything else so the loop stays seamless
    for delay, gain in ((0.19, 0.22), (0.41, 0.12)):
        d = int(delay * RATE)
        buf = buf + gain * np.roll(buf[:, ::-1], d, axis=0)
    peak = float(np.max(np.abs(buf))) or 1.0
    return np.clip(buf / peak * 0.85 * 32767, -32767, 32767).astype("<i2")


def cache_dir() -> Path:
    return Path(os.environ.get("YTF_MUSIC_CACHE") or (Path(tempfile.gettempdir()) / "facefree_music"))


def write_loop(mood: str, path: Path | None = None) -> Path:
    """The mood's loop as a .wav (built once per VERSION; written atomically so parallel renders never read half a file)."""
    if mood not in SPEC:
        raise ValueError(f"unknown music mood {mood!r}")
    path = path or cache_dir() / f"{mood}_v{VERSION}.wav"
    if path.is_file() and path.stat().st_size > 1000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    data = build(mood)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(data.tobytes())
    os.replace(tmp, path)
    return path


def mix_filter(*, volume: float, duration: float) -> str:
    """filter_complex for [0] = narration, [1] = the looped bed: the bed ducks ~10 dB while the narrator talks, fades in over 1.5 s and out
    over the last 3 s, keeps a dip at 2.5 kHz so speech stays clear, and the mix is never louder than the narration track was meant to be (loudnorm runs after)."""
    fade_at = max(0.0, duration - 3.0)
    return (f"[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[n][key];"
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,volume={volume:.3f},highpass=f=50,equalizer=f=2500:t=q:w=1.2:g=-4,afade=t=in:d=1.5,"
            f"afade=t=out:st={fade_at:.3f}:d=3,atrim=0:{duration:.3f}[bed];"
            f"[bed][key]sidechaincompress=threshold=0.015:ratio=8:attack=40:release=600:makeup=1[ducked];"
            f"[n][ducked]amix=inputs=2:duration=first:normalize=0[out]")


def mix_music(narration: Path, music: dict[str, Any], out: Path, *, duration: float, ffmpeg: str = "ffmpeg") -> Path | None:
    """The narration with the bed under it, as a .wav at out; None when the bed can't be made or mixed (the video keeps narration only)."""
    mood = str(music.get("mood") or "")
    if mood not in SPEC or duration <= 0:
        return None
    try:
        loop = write_loop(mood)
    except Exception:  # noqa: BLE001 - a missing bed never fails a video
        return None
    vol = max(MIN_VOLUME, min(MAX_VOLUME, float(music.get("volume") or DEFAULT_VOLUME)))
    args = [ffmpeg, "-v", "error", "-y", "-i", str(narration), "-stream_loop", "-1", "-i", str(loop),
            "-filter_complex", mix_filter(volume=vol, duration=duration), "-map", "[out]", "-c:a", "pcm_s16le", str(out)]
    try:
        r = subprocess.run(args, capture_output=True, timeout=900)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if r.returncode == 0 and out.is_file() and out.stat().st_size > 1000 else None


def write_sample(mood: str, out: Path, *, seconds: float = 16.0, ffmpeg: str = "ffmpeg") -> Path:
    """A short MP3 preview of the bed for the picker (ui/frontend/public/assets/music), faded in and out."""
    loop = write_loop(mood)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(loop), "-t", f"{seconds:.1f}", "-af",
                    f"afade=t=in:d=0.5,afade=t=out:st={seconds - 2.5:.1f}:d=2.5", "-c:a", "libmp3lame", "-b:a", "96k", str(out)], check=True, timeout=120)
    return out


if __name__ == "__main__":   # python -m scripts.youtube_factory.music <out dir>: (re)make the picker samples
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "ui/frontend/public/assets/music")
    for m in MOODS:
        print(write_sample(m, target / f"{m}.mp3"))
