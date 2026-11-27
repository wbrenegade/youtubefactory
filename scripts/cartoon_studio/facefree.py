"""FaceFree entry point for the Cartoon Studio add-on: show bible -> cast -> episode script -> rendered MP4 (+ SRT, thumbnail).

Everything here is local CPU work except the optional script writer (llm.BACKEND, FaceFree's metered client). Without a backend the
showrunner's offline designer/writer is used, so an episode can always be made. Rendering is deterministic 2D (Pillow + FFmpeg),
voices are Kokoro (voices.py) and music loops are generated procedurally (music.py: no samples, nothing to license).

Customer input is untrusted: sanitize_show() keeps only known fields, lengths and enum values, and valid() re-checks the finished
project before anything is rendered (the same rules as the original app's editor).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from . import engine, llm, music, showrunner, voices
from .backgrounds import SCENES
from .sprites import SPECIES

COLOR = re.compile(r'^#[A-Fa-f0-9]{6}$')
EMOTIONS = {'neutral', 'happy', 'angry', 'sad', 'curious', 'surprised'}
GESTURES = {'none', 'wave', 'point', 'shrug', 'nod', 'cheer'}
CAMERAS = {'wide', 'speaker', 'closeup', 'push', 'pan'}
MUSIC = {'none', 'upbeat', 'calm', 'tense', 'quirky'}
HAIRS = {'short', 'curly', 'long', 'spiky', 'bald', 'bob', 'bun'}
OUTFITS = {'tee', 'overalls', 'jacket', 'hoodie', 'suit', 'sweater'}
ACCESSORIES = {'none', 'glasses', 'sunglasses', 'beard', 'mustache', 'cap'}
# FaceFree renders on a small shared CPU worker: 720p at 12 fps only, and no 'long' episodes (30-40 lines).
LENGTHS = ('short', 'standard')
RESOLUTION, FPS = '720p', 12
MAX_CAST = showrunner.MAX_CAST


def options() -> dict[str, Any]:
    """What the customer UI may offer."""
    return {'audiences': {k: v['label'] for k, v in showrunner.AUDIENCES.items()}, 'tones': list(showrunner.TONES),
            'locations': list(SCENES), 'music': sorted(MUSIC), 'lengths': list(LENGTHS), 'species': list(SPECIES),
            'voices': {'female': list(voices.FEMALE), 'male': list(voices.MALE)}, 'maxCast': MAX_CAST}


def _text(v: Any, limit: int) -> str:
    return str(v or '').strip()[:limit]


def sanitize_show(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """A show bible from customer input (unknown fields dropped, every value bounded)."""
    if not isinstance(data, dict):
        raise ValueError('Show must be an object')
    show = dict(existing or {})
    show['title'] = _text(data.get('title', show.get('title')), 100) or 'Untitled Show'
    show['concept'] = _text(data.get('concept', show.get('concept')), 2000)
    show['notes'] = _text(data.get('notes', show.get('notes')), 1500)
    show['logline'] = _text(data.get('logline', show.get('logline')), 300)
    aud = data.get('audience', show.get('audience', 'family'))
    show['audience'] = aud if aud in showrunner.AUDIENCES else 'family'
    tone = data.get('tone', show.get('tone', ['comedic']))
    show['tone'] = [t for t in tone if t in showrunner.TONES][:4] if isinstance(tone, list) else ['comedic']
    locs = data.get('locations', show.get('locations', []))
    show['locations'] = [x for x in locs if x in SCENES] if isinstance(locs, list) else []
    m = data.get('music', show.get('music', ''))
    show['music'] = m if m in MUSIC else ''
    show['resolution'], show['fps'] = RESOLUTION, FPS
    if 'characters' in data or 'characters' not in show:
        old = {c['name']: c for c in show.get('characters', []) if isinstance(c, dict) and c.get('name')}
        chars, seen = [], set()
        for c in data.get('characters') or [] if isinstance(data.get('characters'), list) else []:
            if not isinstance(c, dict):
                continue
            name = showrunner.clean_name(c.get('name'))
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            prev = old.get(name, {})
            item: dict[str, Any] = {'name': name}
            for f, lim in (('description', 600), ('role', 80), ('personality', 220), ('catchphrase', 90)):
                item[f] = _text(c.get(f, prev.get(f)), lim)
            g = c.get('gender', prev.get('gender'))
            if g in ('female', 'male', 'neutral'):
                item['gender'] = g
            look = c.get('look', prev.get('look'))
            if isinstance(look, dict) and look:
                item['look'] = showrunner.normalize_look(look, {})
            v = c.get('voice', prev.get('voice'))
            if isinstance(v, str) and v.startswith('kokoro:') and voices.voice_id(v) == v.split(':', 1)[1]:
                item['voice'] = v
            sp = c.get('speed', prev.get('speed'))
            if isinstance(sp, (int, float)) and not isinstance(sp, bool) and 110 <= sp <= 230:
                item['speed'] = int(sp)
            chars.append(item)
            if len(chars) >= MAX_CAST:
                break
        show['characters'] = chars
    return show


def develop(show: dict[str, Any], *, redesign: bool = False) -> tuple[dict[str, Any], str]:
    """Fill in looks, voices, personalities, logline, music and locations (AI when llm.BACKEND is set, else the offline designer)."""
    if not show.get('characters'):
        raise ValueError('Add at least one character to the show')
    show, note = showrunner.develop_show(dict(show), (), redesign)
    for c in show['characters']:   # the designer may only hand out Kokoro voices; anything else is replaced
        if not (isinstance(c.get('voice'), str) and c['voice'].startswith('kokoro:') and voices.voice_id(c['voice']) == c['voice'].split(':', 1)[1]):
            c['voice'] = showrunner.pick_voice(c.get('gender') or 'neutral', {x.get('voice') for x in show['characters'] if x is not c})
    show['developed'] = True
    return show, note


def _previous(items: Any) -> list[dict[str, str]]:
    """Earlier episodes as dict(title, summary) for the showrunner; a bare summary string is accepted too."""
    out = []
    for p in items or ():
        if isinstance(p, str):
            p = {'summary': p}
        if isinstance(p, dict) and _text(p.get('summary'), 600):
            out.append({'title': _text(p.get('title'), 100) or 'Earlier episode', 'summary': _text(p.get('summary'), 600)})
    return out


def write_episode(show: dict[str, Any], episode: dict[str, Any], previous: tuple[Any, ...] = ()) -> dict[str, Any]:
    """dict(title, summary, music, lines, note). The episode dict needs id, description, optional title/scenes_text/length.
    previous: earlier episodes of the show as dict(title, summary) (or bare summary strings), oldest first."""
    ep = {'id': _text(episode.get('id'), 40) or 'episode', 'description': _text(episode.get('description'), 2000),
          'title': _text(episode.get('title'), 100), 'scenes_text': _text(episode.get('scenes_text'), 4000),
          'length': episode.get('length') if episode.get('length') in LENGTHS else 'standard'}
    ep['auto_title'] = not ep['title']
    if len(ep['description']) < 4:
        raise ValueError('Describe the episode in 4-2000 characters')
    return showrunner.write_episode(show, ep, _previous(previous)[-6:], seed_extra=ep['id'])


def build_project(show: dict[str, Any], script: dict[str, Any]) -> dict[str, Any]:
    cast = {c['name']: c for c in show['characters']}
    speaking: list[str] = []
    for ln in script['lines']:
        if ln['speaker'] in cast and ln['speaker'] not in speaking:
            speaking.append(ln['speaker'])
    order = [n for n in cast if n in speaking] or list(cast)[:1]
    chars = {}
    for n in order[:4]:
        c = cast[n]
        look = c.get('look') or {}
        voice = c.get('voice') if isinstance(c.get('voice'), str) and c['voice'].startswith('kokoro:') else f'kokoro:{voices.DEFAULT}'
        chars[n] = {**{k: v for k, v in look.items() if k in ('shirt', 'skin', 'hair_color', 'eye_color', 'hair', 'outfit', 'accessory', 'species')},
                    'voice': f'kokoro:{voices.voice_id(voice)}', 'speed': int(c.get('speed', 160))}
    lines = [dict(x) for x in script['lines'] if x['speaker'] in chars]
    for x in lines:
        if x.get('to') not in chars:
            x.pop('to', None)
    m = show.get('music') if show.get('music') == 'none' else (script.get('music') or show.get('music') or 'upbeat')
    return {'title': _text(script['title'], 120) or 'Untitled Episode', 'setting': lines[0].get('setting', 'Living Room') if lines else 'Living Room',
            'music': m if m in MUSIC else 'upbeat', 'resolution': RESOLUTION, 'fps': FPS, 'characters': chars, 'lines': lines}


def valid(project: dict[str, Any]) -> dict[str, Any]:
    """The original editor's project rules, with Kokoro as the only voice and FaceFree's fixed video settings."""
    if not isinstance(project, dict):
        raise ValueError('Project must be an object')
    if len(json.dumps(project)) > 100000:
        raise ValueError('Project is too large')
    if not isinstance(project.get('title'), str) or len(project['title']) > 120:
        raise ValueError('Invalid title')
    if project.get('setting', 'Garage') not in SCENES or project.get('music', 'none') not in MUSIC:
        raise ValueError('Invalid background or music')
    characters = project.get('characters')
    if not isinstance(characters, dict) or not 1 <= len(characters) <= 4:
        raise ValueError('Provide 1-4 characters')
    for name, char in characters.items():
        if not isinstance(name, str) or not 1 <= len(name) <= 24 or not isinstance(char, dict):
            raise ValueError('Invalid character')
        for f in ('shirt', 'skin', 'hair_color', 'eye_color'):
            if f in char and (not isinstance(char[f], str) or not COLOR.fullmatch(char[f])):
                raise ValueError('Invalid color')
        if (char.get('hair', 'short') not in HAIRS or char.get('outfit', 'tee') not in OUTFITS or char.get('accessory', 'none') not in ACCESSORIES
                or char.get('species', 'human') not in SPECIES):
            raise ValueError('Invalid character look')
        if not voices.NAME_RE.fullmatch(str(char.get('voice', ''))) or voices.voice_id(char['voice']) != char['voice'].split(':', 1)[1]:
            raise ValueError('Invalid voice')
        if not isinstance(char.get('speed', 160), int) or not 80 <= char.get('speed', 160) <= 320:
            raise ValueError('Voice speed must be 80-320')
    lines = project.get('lines')
    if not isinstance(lines, list) or not 1 <= len(lines) <= 60:
        raise ValueError('Provide 1-60 dialogue lines')
    for i, line in enumerate(lines):
        if not isinstance(line, dict) or line.get('speaker') not in characters:
            raise ValueError(f'Invalid speaker in line {i + 1}')
        if not isinstance(line.get('text'), str) or not 1 <= len(line['text'].strip()) <= 240:
            raise ValueError(f'Invalid dialogue in line {i + 1}')
        if line.get('setting', project.get('setting', 'Garage')) not in SCENES:
            raise ValueError('Invalid scene background')
        if line.get('emotion', 'neutral') not in EMOTIONS or line.get('gesture', 'none') not in GESTURES or line.get('camera', 'wide') not in CAMERAS:
            raise ValueError('Invalid acting setting')
        if not isinstance(line.get('pause', 0.35), (float, int)) or not 0 <= line.get('pause', 0.35) <= 3:
            raise ValueError('Pause must be 0-3 seconds')
        if line.get('audio'):
            raise ValueError('External audio paths are not accepted')
    if project.get('resolution') != RESOLUTION or project.get('fps') != FPS:
        raise ValueError('Invalid video settings')
    return project


def render(project: dict[str, Any], dest: Path, *, cache_dir: Path, progress: Callable[[int, str], None] | None = None,
           stop: Any = None) -> dict[str, Any]:
    """Render to dest (.mp4) plus dest.srt and dest.png. Needs FFmpeg and the Kokoro model."""
    if not voices.available():
        raise RuntimeError('Kokoro voices are not installed (models/kokoro or YTF_KOKORO_DIR)')
    music.DIR = Path(cache_dir) / 'music'
    return engine.render(valid(project), Path(dest), progress=progress, stop=stop)


def metadata(show: dict[str, Any], script: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
    """Upload text for the download package: title, description and tags (no claims, no links)."""
    cast = ', '.join(project['characters'])
    logline = show.get('logline') or ''
    parts = [p for p in (script.get('summary'), logline, f"Starring {cast}." if cast and 'Starring' not in logline else '') if p]
    tags = [show.get('title', ''), 'cartoon', 'animation', 'animated short'] + list(project['characters'])
    description = '\n\n'.join(parts)[:4500]
    return {'titles': [project['title'][:100]], 'title': project['title'][:100], 'description': description, 'description_full': description,
            'tags': [t[:30] for t in dict.fromkeys(x for x in tags if x)][:15], 'kind': 'cartoon_episode'}
