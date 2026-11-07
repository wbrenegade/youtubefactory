"""Frame compositor: parallax backgrounds, animated layered actors, camera moves and overlays."""
import functools
import math
from PIL import Image, ImageDraw
from . import backgrounds as bg
from . import cartoon as legacy
from . import visemes
from .gfx import ScaledDraw, ease, lerp, paste_rotated, safe_composite
from .sprites import HEAD_BOX, HEAD_ORIGIN, HEAD_PIVOT, SHOULDER_L, SHOULDER_R, ARM_BOX, get_character, tone, rgb

FEET = 445
CAMERAS = ('wide', 'speaker', 'closeup', 'push', 'pan')
GESTURES = ('none', 'wave', 'point', 'shrug', 'nod', 'cheer')
REACT = {'angry': 'curious', 'sad': 'sad', 'happy': 'happy', 'surprised': 'surprised'}


def positions(n):
    return {1: [480], 2: [282, 677], 3: [170, 480, 790], 4: [150, 370, 590, 810]}[max(1, min(4, n))]


def scale_for(out_w):
    return 3 if out_w > 1300 else 2


def blink_amount(t, phase):
    p = (t + phase) % 3.6
    if p < 0.07 or 0.14 <= p < 0.17:
        return 0.5
    return 1.0 if 0.07 <= p < 0.14 else 0.0


def draw_actor(layer, s, cs, x, cfg, name, t, tg, speaking, emotion, gesture, shape, gaze, phase, amp, side):
    """Draw one actor onto the world-sized RGBA layer. side is +1 if the conversation partner is to the right."""
    M = (bg.MX, bg.MY)

    def px(wx, wy):
        return ((wx + M[0]) * s, (wy + M[1]) * s)

    breath = math.sin(tg * 2.1 + phase) * 1.6
    talk = (math.sin(tg * 11 + phase) * 1.8 * min(1.0, amp * 6 + 0.4)) if speaking else 0
    bob = breath + talk
    g = ease(t / 0.35)
    arm_l, arm_r = -5 + math.sin(tg * 1.7 + phase) * 2, 5 - math.sin(tg * 1.7 + phase) * 2
    head_tilt = math.sin(tg * 1.3 + phase) * 1.2
    head_dy = 0.0
    if speaking:
        arm_r += math.sin(tg * 5 + phase) * 6 * side
        head_tilt += math.sin(tg * 4.3 + phase) * 1.6
    if emotion == 'curious':
        head_tilt += 5 * side * g
    elif emotion == 'sad':
        head_tilt -= 3 * side * g
        head_dy += 4 * g
    elif emotion == 'angry':
        head_dy += 2 * g
    elif emotion == 'surprised':
        head_dy -= 3 * g
    if speaking and gesture == 'none' and emotion == 'happy':
        arm_l -= 10 * math.sin(tg * 6 + phase) ** 2
    if gesture == 'wave':
        arm_r = lerp(arm_r, 150 + math.sin(tg * 11) * 16, g)
    elif gesture == 'point':
        if side > 0:
            arm_r = lerp(arm_r, 88 + math.sin(tg * 6) * 3, g)
        else:
            arm_l = lerp(arm_l, -88 - math.sin(tg * 6) * 3, g)
    elif gesture == 'shrug':
        arm_l = lerp(arm_l, -42, g)
        arm_r = lerp(arm_r, 42, g)
        head_tilt += 5 * g
        bob -= 5 * g
    elif gesture == 'nod':
        head_dy += (math.sin(tg * 7) * 5 + 3) * g
        head_tilt += math.sin(tg * 7) * 2 * g
    elif gesture == 'cheer':
        pump = math.sin(tg * 9) * 12
        arm_l = lerp(arm_l, -158 - pump, g)
        arm_r = lerp(arm_r, 158 + pump, g)
        bob -= abs(math.sin(tg * 9)) * 7 * g
    ox, oy = x, FEET

    # ground shadow
    sh = Image.new('RGBA', (round(200 * s), round(36 * s)), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse((0, 0, sh.width - 1, sh.height - 1), fill=(0, 0, 0, 70))
    p = px(ox - 100, oy - 14)
    safe_composite(layer, sh, (round(p[0]), round(p[1])))

    body, bx, by = cs.body(s)
    p = px(ox + bx, oy + by + bob * 0.4)
    safe_composite(layer, body, (round(p[0]), round(p[1])))

    arm, ax, ay = cs.arm(s)
    for ang, sho in ((arm_l, SHOULDER_L), (arm_r, SHOULDER_R)):
        tgt = px(ox + sho[0], oy + sho[1] + bob * 0.4)
        paste_rotated(layer, arm, (-ax * s, -ay * s), tgt, ang, cs.rot, ('arm', s))

    head, hx, hy = cs.head(s, emotion, blink_amount(tg, phase), gaze, shape)
    key = ('head', s, emotion, round(blink_amount(tg, phase) * 2) / 2, gaze, shape)
    tgt = px(ox + HEAD_ORIGIN[0] + HEAD_PIVOT[0], oy + HEAD_ORIGIN[1] + HEAD_PIVOT[1] + bob + head_dy)
    paste_rotated(layer, head, ((HEAD_PIVOT[0] - hx) * s, (HEAD_PIVOT[1] - hy) * s), tgt, round(head_tilt * 2) / 2, cs.rot, key)


def camera(mode, t, dur, speaker_x, stage_x):
    """Return (cx, cy, zoom) in logical coordinates for the main view."""
    p = t / max(0.1, dur)
    wide = (480 + math.sin(t * 0.5) * 8, 270, 1.0 + 0.03 * p)
    if mode == 'speaker':
        tgt = (480 + (speaker_x - 480) * 0.45, 262, 1.28)
    elif mode == 'closeup':
        tgt = (480 + (speaker_x - 480) * 0.9, 232, 1.7)
    elif mode == 'push':
        tgt = (480 + (speaker_x - 480) * 0.3 * p, 270 - 14 * p, 1.0 + 0.22 * p)
        return tgt
    elif mode == 'pan':
        return (480 - 70 + 140 * ease(p), 270, 1.12)
    else:
        return wide
    k = ease(t / 0.55)
    return tuple(lerp(a, b, k) for a, b in zip(wide, tgt))


def crop_box(cx, cy, zoom, f, s):
    hw, hh = 480 / zoom, 270 / zoom
    ccx = 480 + (cx - 480) * f
    ccy = 270 + (cy - 270) * f
    ccx = min(max(ccx, hw - bg.MX + 2), 960 + bg.MX - hw - 2)
    ccy = min(max(ccy, hh - bg.MY + 2), 540 + bg.MY - hh - 2)
    return ((ccx - hw + bg.MX) * s, (ccy - hh + bg.MY) * s, (ccx + hw + bg.MX) * s, (ccy + hh + bg.MY) * s)


@functools.lru_cache(maxsize=8)
def vignette(w, h):
    sw, sh = 48, 27
    small = Image.new('L', (sw, sh))
    px = small.load()
    for y in range(sh):
        for x in range(sw):
            dx, dy = (x / (sw - 1) - 0.5) * 2, (y / (sh - 1) - 0.5) * 2
            r = math.sqrt(dx * dx * 0.8 + dy * dy)
            px[x, y] = int(max(0, min(1, (r - 0.55) / 0.75)) ** 1.6 * 110)
    mask = small.resize((w, h), Image.BICUBIC)
    im = Image.new('RGBA', (w, h), (8, 10, 20, 0))
    im.putalpha(mask)
    return im


def frame(project, line, index, t, duration, pcm, size=(960, 540)):
    OW, OH = size
    s = scale_for(OW)
    k = OW / 960
    setting = line.get('setting') or project.get('setting', 'Garage')
    names = list(project['characters'])[:4]
    n = len(names)
    xs = positions(n)
    speaker = line['speaker'] if line['speaker'] in names else names[0]
    si = names.index(speaker)
    tg = line.get('_t0', 0.0) + t
    voice_secs = line.get('_voice', duration)
    speaking = t < voice_secs
    shape = visemes.shape_at(pcm, t, line.get('_cues')) if speaking else 'X'
    amp = legacy.amp_at(pcm, t) if pcm else 0.0
    emotion = line.get('emotion', 'neutral')
    gesture = line.get('gesture', 'none')
    mode = line.get('camera', 'wide')
    if mode not in CAMERAS:
        mode = 'wide'
    listener = names.index(line['to']) if line.get('to') in names else (si + 1) % n
    cx, cy, zoom = camera(mode, t, duration, xs[si], xs)

    layers = bg.layers(setting, s)
    canvas = Image.new('RGBA', layers['far'].size, (0, 0, 0, 0))
    for i, nm in enumerate(names):
        cfg = project['characters'][nm]
        cs = get_character(cfg)
        spk = i == si
        if n == 1:
            target = xs[i]
        else:
            target = xs[si] if not spk else xs[listener]
        gdir = 0 if abs(target - xs[i]) < 1 else (1 if target > xs[i] else -1)
        if int(tg * 0.7 + i * 1.7) % 6 == 5:
            gdir = 0
        side = 1 if target >= xs[i] else -1
        emo = emotion if spk else REACT.get(emotion, 'neutral')
        draw_actor(canvas, s, cs, xs[i], cfg, nm, t, tg, spk and speaking,
                   emo, gesture if spk else 'none', shape if spk else 'X', gdir, i * 1.37, amp if spk else 0.0, side)

    out = None
    for name, f in (('far', bg.FACTORS['far']), ('mid', bg.FACTORS['mid'])):
        box = crop_box(cx, cy, zoom, f, s)
        part = layers[name].resize((OW, OH), Image.BILINEAR, box=box)
        if out is None:
            out = part
        else:
            out.alpha_composite(part)
    out.alpha_composite(canvas.resize((OW, OH), Image.BICUBIC, box=crop_box(cx, cy, zoom, 1.0, s)))
    out.alpha_composite(layers['near'].resize((OW, OH), Image.BILINEAR, box=crop_box(cx, cy, zoom, bg.FACTORS['near'], s)))
    out.alpha_composite(vignette(OW, OH))

    ov = Image.new('RGBA', (OW, OH), (0, 0, 0, 0))
    d = ScaledDraw(ImageDraw.Draw(ov), k)
    draw_overlays(d, project, line, index, t, duration, speaker, names)
    out.alpha_composite(ov)
    fade = line.get('_fade_in', 0.0)
    if fade and t < fade:
        black = Image.new('RGBA', (OW, OH), (0, 0, 0, int(255 * (1 - t / fade))))
        out.alpha_composite(black)
    return out.convert('RGB')


def draw_overlays(d, project, line, index, t, duration, speaker, names):
    if line.get('_caption'):
        a = min(ease(t / 0.4), ease((2.6 - t) / 0.4))
        if a > 0.01:
            face = legacy.font(20, True)
            text = line['_caption'].upper()
            w = d.textbbox((0, 0), text, face)[2] + 36
            d.rounded_rectangle((36, 30, 36 + w, 66), radius=10, fill=(14, 22, 34, int(190 * a)))
            d.rectangle((36, 36, 41, 60), fill=(240, 190, 70, int(255 * a)))
            d.text((54, 36), text, font=face, fill=(240, 244, 248, int(255 * a)))
    text = line.get('text', '')
    face = legacy.font(23)
    rows = _wrap(d, text, face, 800)
    h = 22 + 30 * len(rows)
    top = 530 - h
    d.rounded_rectangle((50, top, 910, 524), radius=14, fill=(12, 18, 30, 205))
    cfg = project['characters'][speaker]
    col = cfg.get('shirt', '#4f86c6')
    nf = legacy.font(15, True)
    nw = d.textbbox((0, 0), speaker.upper(), nf)[2] + 24
    d.rounded_rectangle((64, top - 14, 64 + nw, top + 10), radius=9, fill=tone(col, 0.85), outline='#ffffff', width=1.5)
    d.text((76, top - 11), speaker.upper(), font=nf, fill='#ffffff')
    for i, row in enumerate(rows):
        d.text((72, top + 16 + i * 30), row, font=face, fill='#f4f7fa')


def _wrap(d, text, face, max_w):
    words, rows, cur = text.split(), [], ''
    for w in words:
        test = (cur + ' ' + w).strip()
        if d.textbbox((0, 0), test, face)[2] <= max_w:
            cur = test
        else:
            if cur:
                rows.append(cur)
            cur = w
    if cur:
        rows.append(cur)
    return rows[:3] or ['']
