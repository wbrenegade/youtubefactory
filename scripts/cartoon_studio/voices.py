"""Cartoon voices: Kokoro-82M (Apache-2.0), the same local CPU TTS FaceFree narrates with.

The original Cartoon Studio used Piper voices; the bundled ones (ryan: CC BY-NC-SA 4.0, amy: no licence stated) are not cleared for
commercial use, so the FaceFree build does not ship or load Piper at all. A character voice is 'kokoro:<voice id>'.
"""
import os
import re
import threading
import wave
from pathlib import Path

NAME_RE = re.compile(r'kokoro:[a-z]{2}_[a-z]{2,16}')
# Kokoro v1.0 English voices offered to cartoon characters (all in voices-v1.0.bin).
FEMALE = ['af_heart', 'af_bella', 'bf_emma', 'af_nicole', 'af_sarah', 'bf_isabella']
MALE = ['am_michael', 'am_adam', 'bm_george', 'bm_lewis', 'am_fenrir', 'am_puck']
ALL = FEMALE + MALE
DEFAULT = 'af_heart'
_lock = threading.Lock()
_engine = {}


def model_dir():
    shared = os.environ.get('YTF_KOKORO_DIR')
    if shared:
        return Path(shared)
    return Path(__file__).resolve().parents[2] / 'models' / 'kokoro'


def available():
    d = model_dir()
    if not ((d / 'kokoro-v1.0.onnx').is_file() and (d / 'voices-v1.0.bin').is_file()):
        return False
    try:
        import kokoro_onnx  # noqa: F401
        return True
    except Exception:
        return False


def voice_id(voice):
    """'kokoro:am_adam' -> 'am_adam'; anything else -> the default voice."""
    if isinstance(voice, str) and NAME_RE.fullmatch(voice) and voice.split(':', 1)[1] in ALL:
        return voice.split(':', 1)[1]
    return DEFAULT


def _kokoro():
    with _lock:
        if 'k' not in _engine:
            from scripts.youtube_factory.narration import load_espeak_in_place
            from kokoro_onnx import Kokoro

            load_espeak_in_place()
            d = model_dir()
            _engine['k'] = Kokoro(str(d / 'kokoro-v1.0.onnx'), str(d / 'voices-v1.0.bin'))
        return _engine['k']


def synthesize(text, voice, speed, dst):
    """Write a mono 16-bit wav for text. speed is Cartoon Studio's words-per-minute style value (80-320, 160 = normal)."""
    import numpy as np

    rate = max(0.6, min(1.6, float(speed or 160) / 160.0))
    lang = 'en-gb' if voice_id(voice).startswith('b') else 'en-us'
    samples, sr = _kokoro().create(text, voice=voice_id(voice), speed=rate, lang=lang)
    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype('<i2').tobytes()
    with wave.open(str(dst), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm)
    return Path(dst).exists() and Path(dst).stat().st_size > 44
