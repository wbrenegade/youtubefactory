"""Procedural background music loops (no downloads, no copyright): upbeat, calm, tense, quirky."""
import array
import math
import random
import wave
from pathlib import Path

from .paths import DATA_DIR

RATE = 32000
MOODS = ('none', 'upbeat', 'calm', 'tense', 'quirky')
DIR = DATA_DIR / 'music'
MAJ, MIN = (0, 4, 7, 12), (0, 3, 7, 12)

SPEC = {
    'upbeat': (118, [(48, MAJ), (55, MAJ), (57, MIN), (53, MAJ)], 'pluck'),
    'calm': (72, [(45, MIN), (41, MAJ), (48, MAJ), (43, MAJ)], 'pad'),
    'tense': (96, [(45, MIN), (46, MAJ), (45, MIN), (40, MAJ)], 'pulse'),
    'quirky': (132, [(48, MAJ), (53, MAJ), (55, MAJ), (48, MAJ)], 'bounce'),
}


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def note(buf, start, dur, freq, vol, kind='pluck'):
    n = int(dur * RATE)
    i0 = int(start * RATE)
    w = 2 * math.pi * freq / RATE
    for i in range(n):
        j = i0 + i
        if j >= len(buf):
            break
        t = i / RATE
        if kind == 'pluck':
            env = math.exp(-t * 7) * min(1, i / 60)
            v = math.sin(w * i) + 0.4 * math.sin(2 * w * i) + 0.15 * math.sin(3 * w * i)
        elif kind == 'pad':
            env = min(1, t / 0.25, max(0.0, (dur - t) / 0.3))
            v = math.sin(w * i) + 0.5 * math.sin(w * i * 1.003) + 0.2 * math.sin(2 * w * i)
        elif kind == 'bass':
            env = math.exp(-t * 4) * min(1, i / 80)
            v = math.sin(w * i) + 0.3 * math.sin(2 * w * i)
        else:
            env = math.exp(-t * 14) * min(1, i / 40)
            v = math.sin(w * i) + 0.2 * math.sin(3 * w * i)
        buf[j] += v * env * vol


def hat(buf, start, vol, rnd):
    i0 = int(start * RATE)
    for i in range(int(0.05 * RATE)):
        if i0 + i < len(buf):
            buf[i0 + i] += (rnd.random() * 2 - 1) * math.exp(-i / (0.012 * RATE)) * vol


def build(mood):
    bpm, prog, style = SPEC[mood]
    beat = 60.0 / bpm
    bars = 8
    buf = [0.0] * int(bars * 4 * beat * RATE)
    rnd = random.Random(mood)
    for bar in range(bars):
        root, chord = prog[bar % 4]
        t0 = bar * 4 * beat
        if style == 'pluck':
            for k in range(8):
                note(buf, t0 + k * beat / 2, beat * 0.9, hz(root + 12 + chord[(0, 1, 2, 1, 3, 2, 1, 2)[k]]), 0.22)
            for k in range(4):
                note(buf, t0 + k * beat, beat * 0.8, hz(root - 12 + (0 if k % 2 == 0 else 7)), 0.3, 'bass')
            for k in range(8):
                hat(buf, t0 + k * beat / 2, 0.05 if k % 2 else 0.09, rnd)
        elif style == 'pad':
            for c in chord[:3]:
                note(buf, t0, 4 * beat, hz(root + 12 + c), 0.12, 'pad')
            for k in range(8):
                note(buf, t0 + k * beat / 2, beat * 1.2, hz(root + 24 + chord[(0, 2, 1, 3, 2, 1, 0, 1)[k]]), 0.07)
            note(buf, t0, 4 * beat, hz(root - 12), 0.2, 'pad')
        elif style == 'pulse':
            for k in range(8):
                note(buf, t0 + k * beat / 2, beat * 0.45, hz(root - 12), 0.28 if k % 2 == 0 else 0.18, 'bass')
            for idx, k in enumerate((0, 3, 5)):
                note(buf, t0 + k * beat * 0.75, beat * 0.8, hz(root + 24 + chord[(1, 2, 1)[idx]]), 0.08)
            for k in range(4):
                hat(buf, t0 + k * beat + beat / 2, 0.07, rnd)
        else:
            scale = (0, 2, 4, 7, 9, 12)
            for k in (0, 2, 3, 5, 7):
                note(buf, t0 + k * beat / 2, beat * 0.25, hz(root + 12 + scale[(k * 3 + bar) % 6]), 0.2, 'blip')
            for k in range(4):
                note(buf, t0 + k * beat, beat * 0.5, hz(root - 12 + (0, 7, 12, 7)[k]), 0.3, 'bass')
            for k in range(4):
                hat(buf, t0 + k * beat + beat / 2, 0.08, rnd)
    peak = max(1e-6, max(abs(v) for v in buf))
    fade = int(0.02 * RATE)
    out = array.array('h')
    for i, v in enumerate(buf):
        g = min(1, i / fade, (len(buf) - i) / fade)
        out.append(int(max(-1, min(1, v / peak * 0.8 * g)) * 32767))
    return out


def track(mood):
    """Path of a looping wav for the mood, generated on first use. None for 'none' or unknown."""
    if mood not in SPEC:
        return None
    path = DIR / f'{mood}_v1.wav'
    if not path.exists():
        DIR.mkdir(parents=True, exist_ok=True)
        data = build(mood)
        with wave.open(str(path), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(RATE)
            wf.writeframes(data.tobytes())
    return path
