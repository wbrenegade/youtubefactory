"""Mouth shape (viseme) selection using the Rhubarb Lip Sync shape names A-H and X.

If the `rhubarb` executable is on PATH its timed cues are used. Otherwise shapes are
estimated from the audio level and zero-crossing rate, which is an approximation only.
"""
import array
import json
import shutil
import subprocess
from bisect import bisect_right

RATE = 22050
SHAPES = 'ABCDEFGHX'


def rhubarb_cues(wav_path):
    exe = shutil.which('rhubarb')
    if not exe:
        return None
    try:
        done = subprocess.run([exe, '-f', 'json', '-q', str(wav_path)], capture_output=True, timeout=180)
        if done.returncode != 0:
            return None
        return parse_cues(done.stdout.decode('utf8', errors='replace'))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def parse_cues(text):
    cues = [(float(c['start']), float(c['end']), c['value']) for c in json.loads(text)['mouthCues'] if c.get('value') in SHAPES]
    return cues or None


def cue_at(cues, t):
    starts = [c[0] for c in cues]
    i = bisect_right(starts, t) - 1
    if i < 0 or t >= cues[i][1]:
        return 'X'
    return cues[i][2]


def _window(pcm, t):
    lo = int(max(0, t - 0.04) * RATE) * 2
    hi = int((t + 0.04) * RATE) * 2
    clip = pcm[lo:min(len(pcm), hi)]
    samples = array.array('h')
    samples.frombytes(clip[:len(clip) - len(clip) % 2])
    return samples


def estimate(pcm, t):
    samples = _window(pcm, t)
    if len(samples) < 8:
        return 'X'
    level = sum(abs(s) for s in samples[::3]) / len(samples[::3]) / 32768 * 14
    if level < 0.10:
        return 'X'
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if (a < 0) != (b < 0)) / len(samples)
    if crossings > 0.22:
        return 'B'
    if crossings > 0.15 and level < 0.4:
        return 'G'
    if level < 0.16 and crossings < 0.05:
        return 'A'
    if level > 0.7:
        return 'D'
    if level > 0.4:
        return 'C' if crossings > 0.07 else 'E'
    return 'F' if crossings < 0.04 else 'B'


def shape_at(pcm, t, cues=None):
    if cues:
        return cue_at(cues, t)
    if pcm and pcm.strip(b'\0'):
        return estimate(pcm, t)
    return 'XBCB'[int(t * 8) % 4]
