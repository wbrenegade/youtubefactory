"""The automated showrunner.

Turns a show bible (concept + audience + described characters) into designed characters,
episode ideas and complete, directed screenplays that the renderer can turn into video.
Uses the configured language model when available and a procedural writer otherwise.
"""
import hashlib
import random
import re

from . import llm

SCENES = ['Garage', 'Office', 'Living Room', 'Kitchen', 'Park']
EMOTIONS = ['neutral', 'happy', 'angry', 'sad', 'curious', 'surprised']
GESTURES = ['none', 'wave', 'point', 'shrug', 'nod', 'cheer']
CAMERAS = ['wide', 'speaker', 'closeup', 'push', 'pan']
MUSIC = ['upbeat', 'calm', 'tense', 'quirky']
HAIRS = ['short', 'curly', 'long', 'spiky', 'bald', 'bob', 'bun']
OUTFITS = ['tee', 'overalls', 'jacket', 'hoodie', 'suit', 'sweater']
ACCESSORIES = ['none', 'glasses', 'sunglasses', 'beard', 'mustache', 'cap']
SPECIES = ['human', 'cat', 'dog', 'fox', 'bear', 'bunny', 'mouse', 'raccoon', 'pig', 'frog', 'bird', 'robot',
           'alien', 'monster']
HEX = re.compile(r'^#[0-9A-Fa-f]{6}$')
MAX_CAST = 4

AUDIENCES = {
    'preschool': {'label': 'Preschool (2–5)', 'words': 9, 'rules':
                  'Very simple words and short sentences. Gentle, warm, zero peril or meanness. Repetition and '
                  'counting/naming are welcome. Characters solve problems kindly. End with a clear, simple lesson.'},
    'kids': {'label': 'Kids (6–11)', 'words': 16, 'rules':
             'Energetic, silly, slapstick and wordplay. Mild cartoon conflict only, no real danger, no romance, '
             'no insults that are cruel. Friendship and problem solving; a light moral is fine but no preaching.'},
    'tweens': {'label': 'Tweens (10–13)', 'words': 18, 'rules':
               'Quick banter, embarrassment humor, school/friend-group stakes, light sarcasm. Nothing scary, '
               'no romance beyond a crush joke, no profanity.'},
    'teens': {'label': 'Teens (13–17)', 'words': 22, 'rules':
              'Witty, self-aware, sarcastic dialogue with real emotional beats. Pop-culture-flavored but original. '
              'No profanity beyond "heck/dang", no explicit content.'},
    'adults': {'label': 'Adults (18+)', 'words': 26, 'rules':
               'Dry wit, satire, absurdist escalation, workplace/relationship humor, callbacks. Mild language is '
               'acceptable; no slurs, no explicit sexual content, no graphic violence.'},
    'family': {'label': 'Family (all ages)', 'words': 18, 'rules':
               'Jokes that work on two levels: slapstick for kids, wit for parents. Warm heart, no meanness, '
               'no profanity, no scary content.'},
}
TONES = ['comedic', 'heartwarming', 'adventurous', 'educational', 'absurd', 'satirical', 'cozy', 'mystery']
LENGTHS = {'short': (10, 14, 2), 'standard': (18, 26, 4), 'long': (30, 40, 5)}

STOP = set('''a an the and or but if then so to of in on at by for with from into onto over under about after
before this that these those is are was were be been being it its his her their our your my we they he she you i
them him us me who whom which what when where why how all any some no not very just only also too can could will
would should must have has had do does did get gets got make makes made one two three up down out off again'''.split())


def seeded(*parts):
    h = hashlib.sha256('|'.join(str(p) for p in parts).encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def words(text):
    return re.findall(r"[a-z][a-z'-]*", (text or '').lower())


# ---------------------------------------------------------------- character design

GENDER_F = {'she', 'her', 'hers', 'girl', 'woman', 'women', 'mom', 'mother', 'grandma', 'grandmother', 'aunt',
            'sister', 'daughter', 'queen', 'princess', 'lady', 'female', 'wife', 'ms', 'mrs', 'miss', 'niece'}
GENDER_M = {'he', 'him', 'his', 'boy', 'man', 'men', 'dad', 'father', 'grandpa', 'grandfather', 'uncle', 'brother',
            'son', 'king', 'prince', 'guy', 'male', 'husband', 'mr', 'sir', 'nephew', 'dude'}
COLOR_WORDS = {'red': '#c8443c', 'crimson': '#a3243a', 'orange': '#e2812e', 'yellow': '#e8c23a', 'gold': '#d4a72c',
               'green': '#3f9b5a', 'lime': '#8cc63f', 'teal': '#2a9d8f', 'blue': '#2f6fb5', 'navy': '#27386b',
               'purple': '#6a4fa3', 'violet': '#7f5ab6', 'pink': '#e27aa8', 'brown': '#7a5236', 'black': '#2a2a33',
               'white': '#e9edf2', 'gray': '#7d8794', 'grey': '#7d8794', 'turquoise': '#2bb3b1', 'maroon': '#7a2532'}
HAIR_COLORS = {'blonde': '#e3c16f', 'blond': '#e3c16f', 'redhead': '#b5502d', 'ginger': '#c0622f',
               'red-haired': '#b5502d', 'brunette': '#5a3a22', 'gray-haired': '#a9adb3', 'grey-haired': '#a9adb3',
               'white-haired': '#e6e6e6', 'silver': '#c4c8cf', 'old': '#b5b7bc', 'elderly': '#c9cbd0',
               'grandpa': '#c9cbd0', 'grandma': '#d7d7db', 'pink-haired': '#e78fb3', 'blue-haired': '#4f7fd0',
               'green-haired': '#57a85c', 'purple-haired': '#8b5cc4', 'black-haired': '#1e1e24'}
CREATURE_SKIN = {'robot': '#b8c4cc', 'android': '#c3ccd3', 'alien': '#8fd16a', 'monster': '#8a74d6',
                 'ghost': '#e8eef5', 'frog': '#7cc56b', 'raccoon': '#9a9aa3', 'bear': '#8a5a3b', 'fox': '#e07a3a',
                 'cat': '#d9a066', 'dog': '#c48a5a', 'mouse': '#b9b0aa', 'zombie': '#9cbf8a', 'vampire': '#e4e0ea',
                 'dragon': '#5fae6a', 'goblin': '#86b04f', 'troll': '#7f9a6a', 'penguin': '#3a3f4a',
                 'pig': '#f0a8b0', 'bunny': '#eee6e0', 'rabbit': '#eee6e0', 'squirrel': '#b36b3c', 'owl': '#9b7b58',
                 'tiger': '#e8913a', 'lion': '#d9a441', 'wolf': '#8d96a3', 'panda': '#f2f0ec', 'hamster': '#e3b07a',
                 'rat': '#9a918b', 'duck': '#f2d24b', 'chicken': '#f4f1ea', 'parrot': '#4caf50', 'kitten': '#d9a066',
                 'puppy': '#c48a5a', 'hare': '#cdb79e', 'toad': '#8a9a4f', 'crow': '#3a3d48', 'demon': '#c4454a',
                 'devil': '#c4454a', 'imp': '#b0506a', 'piglet': '#f4b6bd', 'martian': '#8fd16a', 'cyborg': '#b8c4cc'}
SPECIES_WORDS = {'cat': 'cat', 'cats': 'cat', 'kitten': 'cat', 'kitty': 'cat', 'tiger': 'cat', 'lion': 'cat',
                 'dog': 'dog', 'dogs': 'dog', 'puppy': 'dog', 'pup': 'dog', 'hound': 'dog', 'fox': 'fox',
                 'wolf': 'fox', 'squirrel': 'fox', 'bear': 'bear', 'panda': 'bear', 'bunny': 'bunny',
                 'rabbit': 'bunny', 'hare': 'bunny', 'mouse': 'mouse', 'rat': 'mouse', 'hamster': 'mouse',
                 'raccoon': 'raccoon', 'pig': 'pig', 'piglet': 'pig', 'hog': 'pig', 'frog': 'frog', 'toad': 'frog',
                 'bird': 'bird', 'owl': 'bird', 'penguin': 'bird', 'duck': 'bird', 'chicken': 'bird',
                 'parrot': 'bird', 'crow': 'bird', 'robot': 'robot', 'android': 'robot', 'cyborg': 'robot',
                 'bot': 'robot', 'alien': 'alien', 'martian': 'alien', 'monster': 'monster', 'dragon': 'monster',
                 'goblin': 'monster', 'troll': 'monster', 'demon': 'monster', 'devil': 'monster', 'imp': 'monster'}
SPECIES_SKIN = {'cat': '#d9a066', 'dog': '#c48a5a', 'fox': '#e07a3a', 'bear': '#8a5a3b', 'bunny': '#eee6e0',
                'mouse': '#b9b0aa', 'raccoon': '#9a9aa3', 'pig': '#f0a8b0', 'frog': '#7cc56b', 'bird': '#9b7b58',
                'robot': '#b8c4cc', 'alien': '#8fd16a', 'monster': '#8a74d6'}


def detect_species(text):
    """Return (species, animal word) from a description, e.g. 'a grumpy old cat' -> ('cat', 'cat')."""
    for wd in words(text.lower()):
        if wd in SPECIES_WORDS:
            return SPECIES_WORDS[wd], wd
    return 'human', None
SKINS = ['#f0c8a0', '#c98c61', '#99623f', '#e8b48a', '#6e4428', '#f4d3b5', '#b57a50', '#d9a273']
SHIRTS = ['#2787a5', '#b34a52', '#3f9b5a', '#6a4fa3', '#d98a2b', '#2a9d8f', '#c35b8f', '#4d6fb0']
HAIR_DEFAULT = ['#2d2832', '#5a3a22', '#1c1c1c', '#8a5a2b', '#d9a441', '#3b2a20']
EYES = ['#3b2a20', '#2f6fb5', '#3f7d4a', '#5a3a22']

TRAITS = {
    'optimist': 'cheerful happy upbeat optimistic energetic bubbly enthusiastic excited hopeful sunny bright peppy',
    'grump': 'grumpy sarcastic cynical lazy moody grouchy cranky dry jaded tired bored deadpan sleepy grumbly snarky',
    'brain': 'smart nerdy clever scientist inventor genius curious logical bookish engineer tech hacker know-it-all',
    'goof': 'silly clumsy goofy chaotic wacky weird random funny prankster dumb dim ditzy hyper zany',
    'leader': 'bossy confident brave bold captain leader ambitious competitive proud determined fearless',
    'worrier': 'anxious nervous shy cautious timid worried scared jumpy paranoid awkward careful',
    'kind': 'kind sweet caring gentle nice friendly helpful loyal warm patient generous calm wise motherly fatherly',
}
TRAIT_OF = {w: k for k, v in TRAITS.items() for w in v.split()}
ARCH_ORDER = ['leader', 'goof', 'brain', 'grump', 'optimist', 'worrier', 'kind']
ARCH_PERSONALITY = {'optimist': 'relentlessly upbeat, sees the bright side of every disaster',
                    'grump': 'dry, sarcastic and allergic to effort, secretly cares',
                    'brain': 'over-thinks everything, explains too much, usually right eventually',
                    'goof': 'chaotic, impulsive and accidentally brilliant',
                    'leader': 'confident planner whose plans are bigger than their skills',
                    'worrier': 'anxious and cautious, imagines the worst outcome first',
                    'kind': 'warm and patient, the heart of the group'}
ARCH_CATCH = {'optimist': 'This is the best worst day ever!', 'grump': 'Wake me when it is over.',
              'brain': 'Technically, I was right.', 'goof': 'I meant to do that!',
              'leader': 'Trust me, I have a plan.', 'worrier': 'This is how it starts...',
              'kind': 'We do it together, or not at all.'}

from .voices import FEMALE as KOKORO_F, MALE as KOKORO_M  # FaceFree build: Kokoro voices only (voices.py)


def detect_gender(text):
    w = set(words(text))
    f, m = len(w & GENDER_F), len(w & GENDER_M)
    return 'female' if f > m else 'male' if m > f else 'neutral'


def archetype(char, index=0, taken=()):
    text = ' '.join(str(char.get(k, '')) for k in ('personality', 'description', 'role'))
    counts = {}
    for w in words(text):
        if w in TRAIT_OF:
            counts[TRAIT_OF[w]] = counts.get(TRAIT_OF[w], 0) + 1
    if counts:
        return max(counts, key=counts.get)
    free = [a for a in ARCH_ORDER if a not in taken] or ARCH_ORDER
    return free[index % len(free)] if not taken else free[0]


def pick_voice(gender, used, piper_installed=None, rng=None):
    """A Kokoro voice for the gender, preferring one no other cast member uses (FaceFree build: no Piper/eSpeak)."""
    if gender == 'neutral':
        gender = rng.choice(['female', 'male']) if rng else 'female'
    pool = [f'kokoro:{v}' for v in (KOKORO_F if gender == 'female' else KOKORO_M)]
    for v in pool:
        if v not in used:
            return v
    return pool[len(used) % len(pool)]


def heuristic_look(char, index, rng):
    """Map a free-text description onto the renderer's parametric character model."""
    text = (char.get('description', '') + ' ' + char.get('personality', '') + ' ' + char.get('role', '')).lower()
    w = set(words(text))
    look = {}
    species, animal = detect_species(text)
    look['species'] = species
    hair = None
    for key, opts in (('bald', 'bald'), ('curly', 'curly'), ('afro', 'curly'), ('ponytail', 'long'),
                      ('long', 'long'), ('spiky', 'spiky'), ('punk', 'spiky'), ('mohawk', 'spiky'),
                      ('bun', 'bun'), ('bob', 'bob'), ('pigtails', 'bob'), ('buzz', 'short')):
        if key in w:
            hair = opts
            break
    gender = char.get('gender') or detect_gender(text)
    if not hair:
        if w & {'grandma', 'librarian', 'teacher', 'principal'}:
            hair = 'bun'
        elif w & {'robot', 'android', 'alien', 'ghost'} or species in ('robot', 'alien', 'frog', 'bird'):
            hair = 'bald'
        elif species != 'human':
            hair = rng.choice(['bald', 'short', 'spiky', 'curly'])
        elif w & {'rebel', 'rocker', 'skater', 'hyper', 'chaotic', 'wild'}:
            hair = 'spiky'
        else:
            hair = rng.choice(['long', 'bob', 'curly', 'bun'] if gender == 'female' else
                              ['short', 'spiky', 'curly', 'short'] if gender == 'male' else HAIRS[:-1])
    look['hair'] = hair
    outfit = 'tee'
    for keys, val in ((('suit', 'boss', 'ceo', 'lawyer', 'business', 'manager', 'mayor', 'banker', 'agent'), 'suit'),
                      (('mechanic', 'farmer', 'plumber', 'overalls', 'builder', 'handyman', 'janitor'), 'overalls'),
                      (('hoodie', 'gamer', 'hacker', 'teen', 'teenager', 'student', 'coder', 'streamer'), 'hoodie'),
                      (('jacket', 'biker', 'cool', 'detective', 'pilot', 'rebel', 'adventurer', 'explorer'), 'jacket'),
                      (('sweater', 'cozy', 'grandpa', 'grandma', 'teacher', 'librarian', 'professor', 'mom', 'dad'),
                       'sweater')):
        if w & set(keys):
            outfit = val
            break
    look['outfit'] = outfit
    acc = 'none'
    for keys, val in ((('glasses', 'nerd', 'nerdy', 'bookish', 'scientist', 'professor', 'librarian', 'genius'),
                       'glasses'), (('sunglasses', 'shades', 'cool'), 'sunglasses'),
                      (('beard', 'bearded', 'lumberjack', 'wizard', 'captain'), 'beard'),
                      (('mustache', 'moustache'), 'mustache'), (('cap', 'baseball', 'hat', 'skater', 'coach'), 'cap')):
        if w & set(keys):
            acc = val
            break
    look['accessory'] = acc
    shirt = None
    for cw, hexv in COLOR_WORDS.items():
        if re.search(rf'\b{cw}\b(?!-haired)', text):
            shirt = hexv
            break
    look['shirt'] = shirt or SHIRTS[(index * 3 + rng.randrange(2)) % len(SHIRTS)]
    hc = None
    for hw, hexv in HAIR_COLORS.items():
        if hw in text:
            hc = hexv
            break
    look['hair_color'] = hc or rng.choice(HAIR_DEFAULT)
    skin = None
    if animal:  # 'an orange cat' -> orange fur, not an orange shirt
        m = re.search(r'\b(' + '|'.join(COLOR_WORDS) + r')(?:[\s-]+\w+)?[\s-]+' + animal + r'\b', text)
        if m:
            skin = COLOR_WORDS[m.group(1)]
            if look['shirt'] == COLOR_WORDS[m.group(1)]:
                look['shirt'] = SHIRTS[(index * 3 + 1) % len(SHIRTS)]
    for cw, hexv in CREATURE_SKIN.items():
        if skin:
            break
        if cw in w:
            skin = hexv
            break
    if not skin:
        if w & {'pale', 'fair'}:
            skin = '#f4d3b5'
        elif w & {'tan', 'tanned', 'olive'}:
            skin = '#c98c61'
        elif w & {'dark-skinned', 'black'} and 'hair' not in text:
            skin = '#6e4428'
    look['skin'] = skin or SKINS[(index * 5 + rng.randrange(3)) % len(SKINS)]
    look['eye_color'] = rng.choice(EYES)
    speed = 160
    if w & {'fast', 'fast-talking', 'hyper', 'energetic', 'excited', 'bubbly', 'chaotic', 'zany'}:
        speed = 188
    elif w & {'slow', 'calm', 'old', 'elderly', 'sleepy', 'lazy', 'wise', 'deadpan', 'grandpa', 'grandma'}:
        speed = 136
    return look, gender, speed


def normalize_look(raw, fallback):
    look = dict(fallback)
    if not isinstance(raw, dict):
        return look
    for key, allowed in (('hair', HAIRS), ('outfit', OUTFITS), ('accessory', ACCESSORIES), ('species', SPECIES)):
        v = str(raw.get(key, '')).lower().strip()
        if v in allowed:
            look[key] = v
    for key in ('shirt', 'skin', 'hair_color', 'eye_color'):
        v = str(raw.get(key, '')).strip()
        if HEX.fullmatch(v):
            look[key] = v.lower()
    return look


def clean_name(name):
    name = re.sub(r'[^\w .\'-]', '', str(name or '')).strip()[:24]
    return name


def develop_show(show, piper_installed=(), redesign=False):
    """Fill in logline, characters' looks/voices/personalities, music and locations. Returns (show, note)."""
    rng = seeded(show.get('id'), show.get('title'), show.get('concept'), 'develop', random.random() if redesign else 0)
    chars = [c for c in show.get('characters', []) if clean_name(c.get('name'))][:MAX_CAST]
    note = ''
    ai = {}
    try:
        ai = _ai_develop(show, chars)
    except llm.LLMError as ex:
        if str(ex) != 'Offline mode':
            note = f'AI unavailable ({ex}); used the offline designer.'
    ai_chars = {}
    for c in ai.get('characters', []) if isinstance(ai.get('characters'), list) else []:
        if isinstance(c, dict) and clean_name(c.get('name')):
            ai_chars[clean_name(c['name']).lower()] = c
    if not chars:
        # invent a cast
        if ai_chars:
            chars = [{'name': clean_name(c['name']), 'description': str(c.get('description', ''))[:400]}
                     for c in list(ai_chars.values())[:3]]
        else:
            chars = _offline_cast(show, rng)
    out, used, archs = [], set(), []
    for i, c in enumerate(chars):
        c = dict(c)
        c['name'] = clean_name(c['name'])
        a = ai_chars.get(c['name'].lower(), {})
        if a.get('description') and not c.get('description'):
            c['description'] = str(a['description'])[:400]
        base_look, gender, speed = heuristic_look(c, i, rng)
        g = str(a.get('gender', '')).lower()
        if g in ('female', 'male', 'neutral'):
            gender = g
        keep_look = isinstance(c.get('look'), dict) and c['look'] and not redesign
        c['look'] = normalize_look(c['look'], base_look) if keep_look else normalize_look(a.get('look'), base_look)
        if not keep_look and base_look['species'] != 'human' and c['look']['species'] == 'human':
            c['look']['species'] = base_look['species']  # the description says "cat"; trust it over the model
        if not keep_look and c['look']['species'] != base_look['species'] and c['look']['skin'] == base_look['skin']:
            c['look']['skin'] = SPECIES_SKIN.get(c['look']['species'], c['look']['skin'])
        c['gender'] = gender
        for field, limit in (('role', 80), ('personality', 220), ('catchphrase', 90)):
            if redesign or not c.get(field):
                v = a.get(field)
                c[field] = str(v)[:limit] if isinstance(v, str) and v.strip() else c.get(field, '')
        arch = archetype(c, i, archs)
        archs.append(arch)
        c.setdefault('personality', '')
        if not c['personality']:
            c['personality'] = ARCH_PERSONALITY[arch]
        if not c.get('catchphrase') or any(o.get('catchphrase') == c['catchphrase'] for o in out):
            taken = {o.get('catchphrase') for o in out}
            c['catchphrase'] = next((ARCH_CATCH[k] for k in [arch] + ARCH_ORDER if ARCH_CATCH[k] not in taken), '')
        if not c.get('role'):
            c['role'] = ['the lead', 'the sidekick', 'the wildcard', 'the voice of reason'][i % 4]
        fresh_voice = redesign or not c.get('voice')
        if fresh_voice:
            c['voice'] = pick_voice(gender, used, piper_installed, rng)
        shared = c['voice'] in used
        used.add(c['voice'])
        s = a.get('speed')
        if redesign or not c.get('speed'):
            c['speed'] = int(s) if isinstance(s, (int, float)) and 110 <= s <= 230 else speed
            if shared and fresh_voice:  # same voice as a castmate: make them sound different
                others = [o['speed'] for o in out if o.get('voice') == c['voice']]
                if others and abs(c['speed'] - others[0]) < 25:
                    c['speed'] = others[0] + 30 if others[0] < 170 else others[0] - 30
        out.append(c)
    show['characters'] = out
    for field, limit in (('logline', 300),):
        if (redesign or not show.get(field)) and isinstance(ai.get(field), str):
            show[field] = ai[field][:limit]
    if not show.get('logline'):
        show['logline'] = _offline_logline(show)
    if ai.get('music') in MUSIC and (redesign or not show.get('music')):
        show['music'] = ai['music']
    show.setdefault('music', _guess_music(show))
    locs = [l for l in (ai.get('locations') or []) if l in SCENES] if isinstance(ai.get('locations'), list) else []
    if not show.get('locations'):
        show['locations'] = locs or _guess_locations(show.get('concept', ''), default=SCENES)
    if isinstance(ai.get('themes'), list) and (redesign or not show.get('themes')):
        show['themes'] = [str(t)[:40] for t in ai['themes'][:6]]
    return show, note


def _bible_text(show, include_looks=False):
    aud = AUDIENCES.get(show.get('audience'), AUDIENCES['family'])
    lines = [f"SHOW: {show.get('title', 'Untitled')}",
             f"CONCEPT: {show.get('concept', '')}",
             f"LOGLINE: {show.get('logline', '')}" if show.get('logline') else '',
             f"AUDIENCE: {aud['label']}. {aud['rules']}",
             f"TONE: {', '.join(show.get('tone') or ['comedic'])}",
             f"NOTES FROM CREATOR: {show['notes']}" if show.get('notes') else '',
             'CHARACTERS:']
    for c in show.get('characters', []):
        bits = [c.get('role', ''), c.get('description', ''), ('Personality: ' + c['personality']) if c.get('personality') else '',
                ('Catchphrase: "' + c['catchphrase'] + '"') if c.get('catchphrase') else '']
        lines.append(f"- {c['name']}: " + ' '.join(b for b in bits if b))
    return '\n'.join(l for l in lines if l)


def _ai_develop(show, chars):
    q = lambda xs: '|'.join(xs)
    system = ('You are a showrunner and character designer for an original 2D animated series. '
              'Characters are drawn with a simple parametric upright cartoon rig: a species (human or an upright '
              'cartoon animal/creature that wears clothes), with skin meaning fur/skin color. Invent nothing copyrighted.')
    have = '\n'.join(f"- {c['name']}: {c.get('description', '')}" for c in chars) or \
        '(none given - invent 2 or 3 contrasting, funny original characters that fit the concept)'
    prompt = (f"Develop this show.\nTITLE: {show.get('title', '')}\nCONCEPT: {show.get('concept', '')}\n"
              f"AUDIENCE: {AUDIENCES.get(show.get('audience'), AUDIENCES['family'])['label']}\n"
              f"TONE: {', '.join(show.get('tone') or ['comedic'])}\nCHARACTERS:\n{have}\n\n"
              'Return JSON: {"logline":string (one sentence),"themes":[string],"music":"' + q(MUSIC) + '",'
              '"locations":["' + q(SCENES) + '", ...] (2-5 that fit),"characters":[{"name":string (keep given names),'
              '"description":string,"role":string (e.g. "the lead"),"personality":string (one vivid sentence),'
              '"catchphrase":string (short, original),"gender":"female|male|neutral","speed":int 120-210 (speech rate),'
              '"look":{"species":"' + q(SPECIES) + '","hair":"' + q(HAIRS) + '" (animals: bald or a tuft),"outfit":"' + q(OUTFITS) + '","accessory":"' + q(ACCESSORIES) + '",'
              '"shirt":"#rrggbb","skin":"#rrggbb","hair_color":"#rrggbb","eye_color":"#rrggbb"}}]}. '
              f'At most {MAX_CAST} characters. Make the cast visually distinct (different shirt colors and hair).')
    return llm.complete_json(system, prompt, max_tokens=2500)


def _offline_cast(show, rng):
    pool = [('Pip', 'an excitable inventor boy with spiky hair; he never stops building things'),
            ('Mabel', 'a sarcastic but loyal best friend; she lives in a purple hoodie'),
            ('Gus', 'a clumsy, cheerful neighbor guy with a beard and a cap'),
            ('Dot', 'a nervous, bookish girl with glasses and a bob'),
            ('Rex', 'a bossy, confident leader; he wears a red jacket'),
            ('Juniper', 'a calm, kind gardener; she has long green-haired curls'),
            ('Biscuit', 'a cheerful orange cat who is always hungry; he wears a cozy sweater'),
            ('Nibbles', 'a nervous little mouse with glasses who reads everything'),
            ('Bolt', 'a bossy robot with big plans and a red jacket')]
    rng.shuffle(pool)
    return [{'name': n, 'description': d} for n, d in pool[:3]]


def _offline_logline(show):
    names = [c['name'] for c in show.get('characters', [])]
    who = ', '.join(names[:-1]) + (' and ' + names[-1] if len(names) > 1 else (names[0] if names else 'the gang'))
    concept = first_sentence(show.get('concept', '')) or 'Everyday life gets out of hand'
    return f'{concept[:1].upper() + concept[1:]}. Starring {who}.'[:300]


def _guess_music(show):
    tone = set(show.get('tone') or [])
    if tone & {'mystery'}:
        return 'tense'
    if tone & {'cozy', 'heartwarming', 'educational'}:
        return 'calm'
    if tone & {'absurd', 'satirical'}:
        return 'quirky'
    return 'upbeat'


LOC_WORDS = {
    'Garage': 'garage car cars workshop tool tools engine mechanic repair invent invention inventor robot machine '
              'build garage band bike motor gadget lab experiment',
    'Office': 'office work job boss meeting computer business coworker coworkers email desk company school class '
              'classroom homework study test exam library interview startup',
    'Living Room': 'home house couch tv movie party sleepover game games family living room sofa birthday guests '
                   'apartment roommate roommates visit',
    'Kitchen': 'kitchen cook cooking bake baking food cake dinner breakfast lunch recipe pizza cookie cookies snack '
               'snacks chef soup fridge restaurant cafe',
    'Park': 'park outside outdoors picnic tree trees dog dogs walk garden adventure camping beach forest town '
            'playground street neighborhood bike race treasure nature',
}


def _guess_locations(text, default=None):
    w = words(text)
    score = {}
    for loc, keys in LOC_WORDS.items():
        ks = set(keys.split())
        hits = [i for i, x in enumerate(w) if x in ks]
        if hits:
            score[loc] = (len(hits), -hits[0])
    ranked = sorted(score, key=score.get, reverse=True)
    return ranked or list(default or ['Living Room', 'Park', 'Kitchen'])


def first_sentence(text):
    text = ' '.join((text or '').split())
    m = re.match(r'(.+?[.!?])(\s|$)', text)
    s = (m.group(1) if m else text)[:160]
    return s.rstrip('.!? ')


def lower_first(s):
    return s[:1].lower() + s[1:] if s and not s[:2].isupper() else s


# ---------------------------------------------------------------- episode ideas

IDEA_GOALS = [('throw a surprise party', 'Living Room', 'Surprise!'),
              ('win the neighborhood talent show', 'Park', 'Talent Show Trouble'),
              ('fix a gadget that keeps exploding', 'Garage', 'Kaboom Repair'),
              ('find a runaway pet', 'Park', 'The Great Escape Artist'),
              ('cook a fancy dinner for a very picky guest', 'Kitchen', 'The Picky Guest'),
              ('keep a huge secret for one whole day', 'Living Room', 'Lips Sealed'),
              ('get a perfect group photo', 'Park', 'Say Cheese'),
              ('survive a surprise inspection', 'Office', 'Inspection Day'),
              ('build the ultimate pillow fort', 'Living Room', 'Fort Knocks'),
              ('solve the mystery of the strange noise', 'Garage', 'The Mystery Noise'),
              ('bake a cake for a contest', 'Kitchen', 'Half-Baked'),
              ('organize the most efficient meeting ever', 'Office', 'This Meeting Could Have Been an Email'),
              ('return a library book that is very, very overdue', 'Office', 'Overdue'),
              ('teach an old robot a new trick', 'Garage', 'Old Bot, New Tricks'),
              ('plant a garden before the rain', 'Park', 'Race the Rain'),
              ('swap jobs for a day', 'Office', 'Switcheroo')]
IDEA_TWISTS = ['but {b} has a completely different plan', 'but everything that can go wrong does',
               'but {b} accidentally makes it ten times harder', 'with only one hour to do it',
               'while trying not to let {b} find out', 'but a misunderstanding snowballs out of control']


def suggest_ideas(show, count=5, existing=()):
    count = max(1, min(12, int(count)))
    try:
        return _ai_ideas(show, count, existing), ''
    except llm.LLMError as ex:
        note = '' if str(ex) == 'Offline mode' else f'AI unavailable ({ex}); used offline ideas.'
    rng = seeded(show.get('id'), len(existing), random.random())
    names = [c['name'] for c in show.get('characters', [])] or ['The gang']
    allowed = set(show.get('locations') or SCENES)
    goals = [g for g in IDEA_GOALS if g[1] in allowed] or IDEA_GOALS
    rng.shuffle(goals)
    ideas = []
    for i in range(count):
        goal, _, gtitle = goals[i % len(goals)]
        a = names[i % len(names)]
        b = names[(i + 1) % len(names)] if len(names) > 1 else 'fate'
        twist = rng.choice(IDEA_TWISTS).format(b=b)
        ideas.append({'title': gtitle,
                      'description': f'{a} tries to {goal}, {twist}.'})
    return ideas, note


def _ai_ideas(show, count, existing):
    system = 'You are the head writer of an original animated series. Pitch fresh, specific episode premises.'
    prior = '\n'.join(f'- {t}' for t in list(existing)[-15:]) or '(none yet)'
    prompt = (_bible_text(show) + f"\nLOCATIONS AVAILABLE: {', '.join(show.get('locations') or SCENES)}\n"
              f'EPISODES ALREADY MADE (do not repeat):\n{prior}\n\n'
              f'Pitch {count} new episodes. Each premise is 1-2 sentences naming which characters drive it, the goal and '
              'the complication. Return JSON: {"ideas":[{"title":string,"description":string}]}')
    data = llm.complete_json(system, prompt, max_tokens=1500)
    ideas = [{'title': str(i.get('title', 'Untitled'))[:80], 'description': str(i.get('description', ''))[:600]}
             for i in data.get('ideas', []) if isinstance(i, dict) and i.get('description')]
    if not ideas:
        raise llm.LLMError('No ideas returned')
    return ideas[:count]


# ---------------------------------------------------------------- episode writing

def parse_scene_list(text):
    out = []
    for raw in (text or '').splitlines():
        s = re.sub(r'^\s*(?:scene\s*\d+\s*[:.)-]|\d+\s*[:.)-]|[-*•])\s*', '', raw, flags=re.I).strip()
        if len(s) >= 3:
            out.append(s[:400])
    return out[:12]


def write_episode(show, episode, previous=(), seed_extra=''):
    """Return dict(title, summary, music, lines, note) for an episode description."""
    names = [c['name'] for c in show['characters']][:MAX_CAST]
    lo, hi, n_scenes = LENGTHS.get(episode.get('length'), LENGTHS['standard'])
    scene_list = parse_scene_list(episode.get('scenes_text', ''))
    note = ''
    try:
        raw = _ai_episode(show, episode, previous, scene_list, lo, hi, n_scenes)
        title, summary, music, scenes = normalize_script(raw, show)
        count = sum(len(s['lines']) for s in scenes)
        if count < max(4, lo // 2):
            raise llm.LLMError(f'script too short ({count} lines)')
    except llm.LLMError as ex:
        if str(ex) != 'Offline mode':
            note = f'AI writer unavailable ({ex}); used the offline writer.'
        rng = seeded(show.get('id'), episode.get('id'), episode.get('description'), seed_extra)
        title, summary, music, scenes = offline_episode(show, episode, scene_list, lo, hi, n_scenes, rng)
    lines = direct(scenes, names, show)
    if episode.get('title') and not episode.get('auto_title'):
        title = episode['title']
    return {'title': title or episode.get('title') or 'Untitled Episode', 'summary': summary, 'music': music,
            'lines': lines, 'note': note}


def _schema_text(names, scene_hint):
    q = lambda xs: '|'.join(xs)
    return ('Return JSON: {"title":string,"summary":string (2 sentences, for continuity),"music":"' + q(MUSIC) + '",'
            '"scenes":[{"location":"' + q(SCENES) + '","description":string,"lines":[{"speaker":"' + q(names) + '",'
            '"to":"' + q(names) + '" (who they address),"text":string (spoken words only, no stage directions, '
            'max 200 chars),"emotion":"' + q(EMOTIONS) + '","gesture":"' + q(GESTURES) + '","camera":"' + q(CAMERAS) +
            '"}]}]}. ' + scene_hint)


def _ai_episode(show, episode, previous, scene_list, lo, hi, n_scenes):
    names = [c['name'] for c in show['characters']][:MAX_CAST]
    aud = AUDIENCES.get(show.get('audience'), AUDIENCES['family'])
    system = ('You are the head writer AND director of an original 2D animated series. You write tight, funny, '
              'speakable cartoon dialogue and choose acting and camera for every line. Only the listed characters '
              'exist on screen; there is no narrator. Never use copyrighted characters or quote existing shows.')
    prev = '\n'.join(f"- {p['title']}: {p['summary']}" for p in list(previous)[-6:] if p.get('summary'))
    if scene_list:
        scene_hint = (f'Write exactly {len(scene_list)} scenes, in this order, each dramatizing the matching beat:\n' +
                      '\n'.join(f'{i + 1}. {s}' for i, s in enumerate(scene_list)))
    else:
        scene_hint = f'Use {max(2, n_scenes - 1)}-{n_scenes} scenes with a clear setup, escalating complication, turn and payoff.'
    prompt = (_bible_text(show) +
              f"\nLOCATIONS YOU MAY USE: {', '.join(show.get('locations') or SCENES)}\n" +
              (f'PREVIOUS EPISODES (keep continuity, callbacks welcome):\n{prev}\n' if prev else '') +
              f"\nEPISODE TO WRITE: {episode.get('description', '')}\n" +
              (f"TITLE: {episode['title']}\n" if episode.get('title') and not episode.get('auto_title') else '') +
              f'\nRULES: {lo}-{hi} spoken lines total. Keep each line under {aud["words"]} words. Every character '
              'speaks and sounds like their personality. Use each catchphrase at most once, where it lands. Vary '
              'emotions, gestures and cameras: wide for scene openings, closeup for reactions and punchlines, '
              'push for tension, pan for big reveals. End on a strong button joke.\n' + _schema_text(names, scene_hint))
    return llm.complete_json(system, prompt, max_tokens=6000)


DIRECTION_RE = re.compile(r'\([^)]*\)|\[[^\]]*\]|\*[^*]*\*')


def clean_text(text, names=()):
    text = DIRECTION_RE.sub(' ', str(text or ''))
    for n in names:
        text = re.sub(rf'^\s*{re.escape(n)}\s*:\s*', '', text, flags=re.I)
    text = text.replace('“', '"').replace('”', '"').replace('’', "'").replace('…', '...')
    text = ' '.join(text.split()).strip(' "\'')
    return text


def split_long(text, limit=200):
    if len(text) <= limit:
        return [text]
    parts, cur = [], ''
    for sent in re.split(r'(?<=[.!?])\s+', text):
        if len(cur) + len(sent) + 1 <= limit:
            cur = (cur + ' ' + sent).strip()
        else:
            if cur:
                parts.append(cur)
            cur = sent[:limit]
    if cur:
        parts.append(cur)
    return parts[:3]


def match_name(value, names):
    v = str(value or '').strip().lower()
    for n in names:
        if n.lower() == v:
            return n
    for n in names:
        if v and (v in n.lower() or n.lower().split()[0] == v.split()[0]):
            return n
    return None


def normalize_script(raw, show):
    names = [c['name'] for c in show['characters']][:MAX_CAST]
    allowed = show.get('locations') or SCENES
    scenes_raw = raw.get('scenes') if isinstance(raw.get('scenes'), list) else None
    if scenes_raw is None and isinstance(raw.get('lines'), list):
        scenes_raw = [{'location': raw.get('setting'), 'lines': raw['lines']}]
    scenes = []
    last_loc = allowed[0]
    for sc in scenes_raw or []:
        if not isinstance(sc, dict):
            continue
        loc = sc.get('location') if sc.get('location') in SCENES else match_name(sc.get('location'), SCENES) or last_loc
        last_loc = loc
        lines = []
        for ln in sc.get('lines') or []:
            if not isinstance(ln, dict):
                continue
            spk = match_name(ln.get('speaker'), names)
            if not spk:
                continue
            for piece in split_long(clean_text(ln.get('text'), names)):
                if len(piece) < 1:
                    continue
                lines.append({'speaker': spk, 'text': piece,
                              'to': match_name(ln.get('to'), names),
                              'emotion': ln.get('emotion') if ln.get('emotion') in EMOTIONS else None,
                              'gesture': ln.get('gesture') if ln.get('gesture') in GESTURES else None,
                              'camera': ln.get('camera') if ln.get('camera') in CAMERAS else None})
        if lines:
            scenes.append({'location': loc, 'description': str(sc.get('description', ''))[:300], 'lines': lines})
    title = clean_text(raw.get('title', ''))[:100]
    summary = clean_text(raw.get('summary', ''))[:500]
    music = raw.get('music') if raw.get('music') in MUSIC else show.get('music', 'upbeat')
    return title, summary, music, scenes


# ---------------------------------------------------------------- auto-director

EMO_HINTS = [('sad', r"\b(sorry|sad|miss|lost|alone|fault|ruined|cry|crying|failed|never mind)\b"),
             ('angry', r"\b(ugh|stop|enough|how dare|seriously\?|you broke|what did you do|grr|no way)\b"),
             ('surprised', r"\b(wow|whoa|what\?!|no way!|huh\?!|wait,? what|look out|oh no)\b"),
             ('happy', r"\b(yay|hooray|great|love|awesome|perfect|we did it|best|amazing|ha ha|haha|thank)\b"),
             ('curious', r"\b(why|how come|what if|wonder|hmm|mystery|strange|weird)\b")]
GEST_HINTS = [('wave', r"\b(hi|hello|hey|bye|goodbye|see you|welcome)\b"),
              ('cheer', r"\b(we did it|hooray|yay|victory|woo|yes!)"),
              ('shrug', r"\b(i don't know|whatever|maybe|who knows|i guess|beats me|technically)\b"),
              ('point', r"\b(look|over there|you|that one|this is it)\b"),
              ('nod', r"\b(yes|right|exactly|okay|agreed|of course|sure|deal)\b")]


def infer_emotion(text):
    t = text.lower()
    for emo, pat in EMO_HINTS:
        if re.search(pat, t):
            return emo
    if t.endswith('?'):
        return 'curious'
    if t.endswith('!'):
        return 'happy'
    return 'neutral'


def infer_gesture(text, rng):
    t = text.lower()
    for g, pat in GEST_HINTS:
        if re.search(pat, t) and rng.random() < 0.75:
            return g
    return 'none'


def direct(scenes, names, show):
    """Automatic direction pass: fill/fix emotion, gesture, camera, listener and pauses."""
    rng = seeded(show.get('id'), sum(len(s['lines']) for s in scenes))
    out = []
    prev_speaker = None
    for si, sc in enumerate(scenes):
        n = len(sc['lines'])
        for li, ln in enumerate(sc['lines']):
            text = ln['text']
            emo = ln.get('emotion') or infer_emotion(text)
            gest = ln.get('gesture') or infer_gesture(text, rng)
            cam = ln.get('camera')
            if not cam:
                if li == 0:
                    cam = 'pan' if si and rng.random() < 0.35 else 'wide'
                elif li == n - 1 and si == len(scenes) - 1:
                    cam = 'closeup'
                elif emo in ('surprised', 'angry') or text.endswith('!'):
                    cam = 'closeup' if rng.random() < 0.6 else 'push'
                elif text.endswith('?'):
                    cam = 'speaker'
                else:
                    cam = rng.choice(['speaker', 'speaker', 'wide', 'push'])
            if li == 0 and cam == 'closeup':
                cam = 'wide'
            to = ln.get('to')
            if not to or to == ln['speaker']:
                to = prev_speaker if prev_speaker and prev_speaker != ln['speaker'] else None
            pause = 0.3
            if text.endswith('?'):
                pause = 0.25
            elif text.endswith('...'):
                pause = 0.6
            elif text.endswith('!'):
                pause = 0.4
            if li == n - 1:
                pause = 1.0 if si < len(scenes) - 1 else 1.4
            line = {'speaker': ln['speaker'], 'text': text[:240], 'emotion': emo, 'gesture': gest,
                    'camera': cam, 'setting': sc['location'], 'pause': round(pause, 2)}
            if to and to in names:
                line['to'] = to
            out.append(line)
            prev_speaker = ln['speaker']
    # break up runs of 3+ identical cameras
    for i in range(2, len(out)):
        if out[i]['camera'] == out[i - 1]['camera'] == out[i - 2]['camera']:
            out[i]['camera'] = 'wide' if out[i]['camera'] != 'wide' else 'speaker'
    return out[:80]


# ---------------------------------------------------------------- offline writer

def _thing(text, names):
    lowered = [n.lower() for n in names]
    toks = re.findall(r"[A-Za-z][A-Za-z'-]*", text or '')
    dets = {'the', 'a', 'an', 'his', 'her', 'their', 'its', 'my', 'our', 'your'}
    places = {w for v in LOC_WORDS.values() for w in v.split()} | {'room', 'house', 'shop', 'town', 'home'}
    found = []
    for i, t in enumerate(toks):
        if t.lower() in dets:
            grab = []
            for nxt in toks[i + 1:i + 3]:
                if nxt.lower() in STOP or nxt.lower() in lowered:
                    break
                grab.append(nxt.lower())
            if grab and len(grab[-1]) >= 3:
                found.append((grab[-1] not in places, len(grab), i, ' '.join(grab)))
    if not found:
        return 'this whole situation'
    return 'the ' + max(found)[3]


R = {
    'open': ['Okay, everybody, listen up. {premise}.', 'You will not believe this. {premise}.',
             'Big news, everyone! {premise}!', 'So... funny story. {premise}.'],
    'react': {
        'optimist': ['This is going to be the best day ever!', 'Ooh, I love a challenge!', 'How hard could it be?'],
        'grump': ['Great. Just great. I was having such a quiet day.', 'Why is it always us?',
                  'I am going back to bed. Wake me when it is fixed.'],
        'brain': ['Statistically speaking, this is a terrible idea.', 'Hold on. Let me think about {thing} logically.',
                  'I read about this once. Well, I read the cover.'],
        'goof': ['Wait. Is {thing} edible?', 'I will handle it! What are we handling?', 'Did anyone else just hear a kazoo?'],
        'leader': ['Nobody panic. I have a plan.', 'Alright team, we have handled worse.', 'Follow my lead, everyone!'],
        'worrier': ['Oh no. Oh no, no, no. This is bad.', 'What if it all goes wrong?', 'Can we maybe... not?'],
        'kind': ["Don't worry. We'll figure it out together.", 'Is everyone okay? That is what matters.',
                 'Let us take a deep breath first.'],
    },
    'plan': ['Here is the plan: we deal with {thing}, we fix this, and nobody tells anyone.',
             'Step one: {thing}. Step two... I will get back to you on step two.',
             'We split up, find out what is going on with {thing}, and meet back in five minutes.'],
    'plan_react': {
        'optimist': ['Love it! Let us go!'], 'grump': ['That plan has more holes than my socks.'],
        'brain': ['I calculated our odds. Please do not ask.'], 'goof': ['Can I be in charge of snacks?'],
        'leader': ['Trust me. This will work.'], 'worrier': ['Splitting up? That is exactly how it goes wrong.'],
        'kind': ['I will help however I can.']},
    'complication': ['Uh, guys? We have a small problem.', 'That was not supposed to happen!',
                     'Okay. So the plan made things worse. Much worse.', 'Has anyone seen {thing}? Anyone?'],
    'blame': {'optimist': ['Look on the bright side. At least it is not on fire!'],
              'grump': ['What did you do?!'], 'brain': ['Technically, this is everyone\'s fault.'],
              'goof': ['In my defense, the button was very shiny.'], 'leader': ['Everyone stay calm! Especially me!'],
              'worrier': ['I knew it! I said this would happen!'], 'kind': ['Hey, it is nobody\'s fault. Mostly.']},
    'low': ['Maybe we are just not cut out for this.', 'I am sorry. This is all my fault.',
            'So that is it? We just give up?'],
    'turn': {'brain': ['Wait a second. I have got it!'], 'leader': ['No. We are not giving up. New plan!'],
             'kind': ['What if we stop trying so hard and just work together?'], 'goof': ['Hey, what does this do?'],
             'optimist': ['We have come too far to quit now!'], 'grump': ['Fine. FINE. I will help. Once.'],
             'worrier': ['I am scared, but... I think I know what to do.']},
    'resolve': ['We did it! We actually did it!', 'And {thing} is finally sorted. Mostly.',
                'See? Teamwork. I was totally not panicking.'],
    'button': {'grump': ['Next time, I am staying home.'], 'goof': ['So... same time tomorrow?'],
               'brain': ['For the record, my calculations were correct.'], 'leader': ['Exactly as I planned. Roughly.'],
               'optimist': ['Best. Day. Ever.'], 'worrier': ['Okay. I need a very long nap.'],
               'kind': ['I am just glad we did it together.']},
    'scene_intro': ['Okay, here is what is happening: {desc}.', 'Everyone, look! {desc}.', 'So, um... {desc}.',
                    'Right. Next problem: {desc}.'],
}
LESSONS = ['asking for help is brave', 'it is okay to make mistakes', 'friends work better together',
           'telling the truth makes things easier', 'being patient pays off', 'sharing makes everyone happier']


def offline_episode(show, episode, scene_list, lo, hi, n_scenes, rng):
    chars = show['characters'][:MAX_CAST]
    names = [c['name'] for c in chars]
    arch = {}
    for i, c in enumerate(chars):
        arch[c['name']] = archetype(c, i, list(arch.values()))
    desc = episode.get('description', '').strip()
    premise = first_sentence(desc) or 'something strange is going on'
    thing = _thing(desc, names)
    mentioned = [n for n in names if n.lower() in desc.lower()]
    lead = mentioned[0] if mentioned else names[0]
    others = [n for n in names if n != lead] or [lead]
    show_locs = show.get('locations') or SCENES
    guessed = _guess_locations(desc + ' ' + ' '.join(scene_list), default=[])
    locs = list(dict.fromkeys([l for l in guessed if l in show_locs] + list(show_locs) + guessed))
    used_catch = set()

    def fmt(t, **kw):
        return t.format(premise=premise, thing=thing, **kw)

    def say(who, text, **kw):
        return {'speaker': who, 'text': text, **kw}

    def arch_line(key, who):
        return fmt(rng.choice(R[key].get(arch[who]) or R[key]['optimist']))

    def maybe_catch(who):
        c = next((c for c in chars if c['name'] == who), {})
        if c.get('catchphrase') and who not in used_catch and rng.random() < 0.5:
            used_catch.add(who)
            return say(who, clean_text(c['catchphrase'])[:200])
        return None

    scenes = []
    if scene_list:
        for i, sd in enumerate(scene_list):
            loc = _guess_locations(sd, default=[locs[i % len(locs)]])[0]
            in_scene = [n for n in names if n.lower() in sd.lower()] or [lead] + others[:2]
            speaker = in_scene[0]
            rest = [n for n in names if n != speaker] or [speaker]
            desc_clause = sd.rstrip('.!? ')
            named = any(n.lower() in sd.lower() for n in names)
            intro_by = rest[-1] if named and rest[-1] != speaker else speaker
            lines = [say(intro_by, fmt(rng.choice(R['scene_intro']), desc=desc_clause))]
            if i == 0:
                lines.append(say(rest[0], arch_line('react', rest[0])))
                lines.append(say(speaker, fmt(rng.choice(R['plan']))))
                if len(rest) > 1:
                    lines.append(say(rest[1], arch_line('plan_react', rest[1])))
            elif i == len(scene_list) - 1:
                lines.append(say(rest[0], arch_line('turn', rest[0])))
                lines.append(say(speaker, fmt(rng.choice(R['resolve']))))
                for o in rest[:2]:
                    lines.append(say(o, arch_line('button', o)))
            else:
                lines.append(say(rest[0], arch_line('blame', rest[0])))
                lines.append(say(speaker, fmt(rng.choice(R['complication']))))
                if len(rest) > 1:
                    lines.append(say(rest[1], arch_line('react', rest[1])))
            c = maybe_catch(rng.choice(in_scene))
            if c:
                lines.insert(len(lines) - 1, c)
            scenes.append({'location': loc, 'description': sd, 'lines': lines})
    else:
        a, b = others[0], others[1 % len(others)]
        c3 = others[2 % len(others)] if len(others) > 2 else a
        outsiders = [n for n in names if n not in mentioned]
        narr = outsiders[0] if outsiders else others[0]
        s1 = [say(narr, fmt(rng.choice(R['open'])))]
        for o in [n for n in names if n != narr]:
            s1.append(say(o, arch_line('react', o)))
        s1.append(say(lead, fmt(rng.choice(R['plan']))))
        s1.append(say(b, arch_line('plan_react', b)))
        s2 = [say(a, fmt(rng.choice(R['complication'])))]
        s2.append(say(lead, arch_line('blame', lead)))
        s2.append(say(b, arch_line('blame', b)))
        x = maybe_catch(rng.choice(others))
        if x:
            s2.append(x)
        s2.append(say(a, 'It is getting worse!' if rng.random() < .5 else f'Why is {thing} doing that?!'))
        s3 = [say(lead, rng.choice(R['low']))]
        s3.append(say(c3, arch_line('turn', c3)))
        s3.append(say(lead, 'Wait... say that again.'))
        s3.append(say(c3, 'Together. We do it together.' if arch[c3] == 'kind' else f'We use {thing} to our advantage!'))
        s4 = [say(lead, fmt(rng.choice(R['resolve'])))]
        aud = show.get('audience')
        if aud == 'preschool':
            s4.append(say(a, f'Today we learned that {rng.choice(LESSONS)}!'))
        for o in others[:2]:
            s4.append(say(o, arch_line('button', o)))
        x = maybe_catch(lead)
        if x:
            s4.append(x)
        plan = [s1, s2, s3, s4]
        if n_scenes <= 2:
            plan = [s1 + s2, s3 + s4]
        elif n_scenes >= 5:
            extra = [say(b, 'Okay, plan B.'), say(lead, 'There is no plan B!'),
                     say(a, arch_line('react', a)), say(b, f'Then we improvise. With {thing}.')]
            plan = [s1, s2, extra, s3, s4]
        scenes = [{'location': locs[i % len(locs)] if i < len(plan) - 1 else locs[0], 'description': '', 'lines': p}
                  for i, p in enumerate(plan)]
    for sc in scenes:  # merge back-to-back lines by the same character
        merged = []
        for ln in sc['lines']:
            if merged and merged[-1]['speaker'] == ln['speaker'] and len(merged[-1]['text']) + len(ln['text']) < 200:
                merged[-1]['text'] += ' ' + ln['text']
            else:
                merged.append(ln)
        sc['lines'] = merged
    title = (episode.get('title') if not episode.get('auto_title') else '') or (
        ' '.join(w.capitalize() for w in thing.split()) if thing != 'this whole situation' else premise[:40].title())
    summary = f'{lead} and the gang dealt with {thing}. {premise}.'
    return title[:100], summary[:500], show.get('music') or 'upbeat', scenes


# ---------------------------------------------------------------- add a scene

def write_scene(show, project, description):
    """Write one additional scene from a description; returns directed lines to append."""
    names = [c['name'] for c in show['characters']][:MAX_CAST]
    recent = '\n'.join(f"{l['speaker']}: {l['text']}" for l in project.get('lines', [])[-14:])
    note = ''
    try:
        system = ('You are the head writer and director of an original animated series. Continue the episode '
                  'with ONE new scene. Spoken dialogue only, no narrator, no stage directions.')
        prompt = (_bible_text(show) + f"\nLOCATIONS YOU MAY USE: {', '.join(show.get('locations') or SCENES)}\n"
                  f"EPISODE SO FAR (last lines):\n{recent}\n\nNEW SCENE TO WRITE: {description}\n"
                  'Write 4-8 lines. ' + _schema_text(names, 'Exactly one scene.'))
        raw = llm.complete_json(system, prompt, max_tokens=2000)
        _, _, _, scenes = normalize_script(raw, show)
        if not scenes:
            raise llm.LLMError('empty scene')
        scenes = scenes[:1]
    except llm.LLMError as ex:
        if str(ex) != 'Offline mode':
            note = f'AI unavailable ({ex}); used the offline writer.'
        rng = seeded(show.get('id'), description, len(project.get('lines', [])))
        _, _, _, scenes = offline_episode(show, {'description': description}, [description] * 3, 4, 8, 1, rng)
        scenes = scenes[1:2]
    return direct(scenes, names, show), note
