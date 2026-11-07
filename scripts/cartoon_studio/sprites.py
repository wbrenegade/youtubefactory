"""Procedural layered character art: body, arm and head parts with shading, outlines and expressions.

Coordinates are logical (960x540 frame). The actor origin is the floor point below the character's centre.
Parts are drawn once at GEN x resolution, then scaled to the render scale on demand and cached.
"""
import colorsys
import math
import functools
import hashlib
import json
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from .gfx import ScaledDraw

VERSION = 4
GEN = 4
INK = '#1b2230'
LOOK_KEYS = ('shirt', 'skin', 'hair_color', 'hair', 'outfit', 'accessory', 'species')
SPECIES = ('human', 'cat', 'dog', 'fox', 'bear', 'bunny', 'mouse', 'raccoon', 'pig', 'frog', 'bird', 'robot',
           'alien', 'monster')
FURRY = {'cat', 'dog', 'fox', 'bear', 'bunny', 'mouse', 'raccoon', 'monster'}
HAIRS = ('short', 'curly', 'long', 'spiky', 'bald', 'bob', 'bun')
OUTFITS = ('tee', 'overalls', 'jacket', 'hoodie', 'suit', 'sweater')
ACCESSORIES = ('none', 'glasses', 'sunglasses', 'beard', 'mustache', 'cap')
EMOTIONS = ('neutral', 'happy', 'angry', 'sad', 'curious', 'surprised')

SHOULDER_L, SHOULDER_R = (-70, -196), (70, -196)
HEAD_ORIGIN = (0, -255)
HEAD_PIVOT = (0, 58)
HEAD_BOX = (-115, -140, 115, 95)
BODY_BOX = (-115, -240, 175, 14)
ARM_BOX = (-26, -20, 26, 150)
ARM_PIVOT = (0, 0)


def rgb(c):
    c = c.lstrip('#')
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def hexc(t):
    return '#%02x%02x%02x' % tuple(max(0, min(255, int(v))) for v in t)


def tone(c, f):
    """Darken (f<1) or lighten (f>1) a hex colour."""
    r, g, b = rgb(c)
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    r, g, b = colorsys.hls_to_rgb(h, max(0, min(1, l * f)), s)
    return hexc((r * 255, g * 255, b * 255))


def look(cfg):
    return {
        'shirt': cfg.get('shirt', '#4f86c6'), 'skin': cfg.get('skin', '#f0c8a0'),
        'hair_color': cfg.get('hair_color', '#3b2a20'), 'hair': cfg.get('hair', 'short'),
        'outfit': cfg.get('outfit', 'tee'), 'accessory': cfg.get('accessory', 'none'),
        'species': cfg.get('species') if cfg.get('species') in SPECIES else 'human',
    }


def look_hash(lk):
    return hashlib.sha1(json.dumps([VERSION, lk], sort_keys=True).encode()).hexdigest()[:12]


class Layer:
    def __init__(self, box):
        self.box = box
        w, h = round((box[2] - box[0]) * GEN), round((box[3] - box[1]) * GEN)
        self.img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        self.d = ScaledDraw(ImageDraw.Draw(self.img), GEN, self.img, off=(-box[0], -box[1]))

    def sub(self):
        return Layer(self.box)

    def merge(self, other, clip=True):
        o = other.img
        if clip:
            a = ImageChops.multiply(o.getchannel('A'), self.img.getchannel('A'))
            o = o.copy()
            o.putalpha(a)
        self.img.alpha_composite(o)

    def outline(self, color=INK, px=2.6):
        a = self.img.getchannel('A')
        sig = px * GEN / 1.7
        ol = a.filter(ImageFilter.GaussianBlur(sig)).point(lambda v: 255 if v > 10 else 0)
        base = Image.new('RGBA', self.img.size, rgb(color) + (255,))
        base.putalpha(ol)
        base.alpha_composite(self.img)
        self.img = base
        self.d = ScaledDraw(ImageDraw.Draw(self.img), GEN, self.img, off=(-self.box[0], -self.box[1]))


def shaded(layer, fn):
    """Run fn(draw) on a temporary layer and composite it clipped to the layer's own shape."""
    tmp = layer.sub()
    fn(tmp.d)
    layer.merge(tmp)


def clear(layer, pts):
    layer.d.polygon(pts, fill=(0, 0, 0, 0))


# ---------------------------------------------------------------- species parts

def mask_color(lk):
    """Colour of the skin around the eyes (eyelids must match it)."""
    return tone(lk['skin'], 0.42) if lk['species'] == 'raccoon' else lk['skin']


def _bezier(p0, p1, p2, n):
    for i in range(n + 1):
        t = i / n
        yield ((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
               (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1], t)


def stroke(d, p0, p1, p2, w0, w1, color, n=36, bands=None, tip=None):
    """Tapered curved stroke built from overlapping discs (tails, horns)."""
    for x, y, t in _bezier(p0, p1, p2, n):
        r = (w0 + (w1 - w0) * t) / 2
        c = color
        if bands and int(t * bands) % 2 == 1:
            c = tone(color, 0.45)
        if tip and t > 0.78:
            c = tip
        d.ellipse((x - r, y - r, x + r, y + r), fill=c)


def draw_tail(d, lk):
    sp, fur = lk['species'], lk['skin']
    hip = (34, -104)
    if sp == 'cat':
        stroke(d, hip, (150, -90), (132, -196), 15, 12, fur)
    elif sp == 'fox':
        stroke(d, hip, (160, -70), (138, -180), 16, 42, fur, tip='#f6f1ea')
    elif sp == 'dog':
        stroke(d, hip, (132, -104), (124, -166), 15, 9, fur)
    elif sp == 'mouse':
        stroke(d, hip, (164, -50), (140, -150), 7, 4, '#e7a3ad')
    elif sp == 'raccoon':
        stroke(d, hip, (158, -76), (136, -180), 22, 32, fur, bands=6)
    elif sp == 'monster':
        stroke(d, hip, (156, -64), (140, -150), 18, 4, fur)
        d.polygon([(126, -150), (140, -176), (154, -150), (140, -140)], fill=fur)
    elif sp == 'bunny':
        d.ellipse((76, -126, 112, -90), fill='#f7f3ee')
    elif sp == 'bear':
        d.ellipse((76, -122, 102, -96), fill=fur)
    elif sp == 'pig':
        stroke(d, hip, (90, -118), (100, -96), 7, 6, tone(fur, 0.9), n=14)
        stroke(d, (100, -96), (116, -84), (112, -112), 6, 5, tone(fur, 0.9), n=14)


def feet_color(lk):
    sp = lk['species']
    if sp in FURRY or sp in ('pig', 'frog', 'alien'):
        return tone(lk['skin'], 0.82)
    if sp == 'bird':
        return '#e39b34'
    if sp == 'robot':
        return '#5d6773'
    return '#1e2430'


def draw_ears(L, lk):
    """Ears, horns and antennae that sit behind the head outline."""
    sp, fur = lk['species'], lk['skin']
    d = L.d
    inner = '#f0a3b3'
    if sp in ('cat', 'fox'):
        tall = 120 if sp == 'fox' else 108
        inn = '#f6efe6' if sp == 'fox' else inner
        for sx in (-1, 1):
            d.polygon([(sx * 72, -22), (sx * 62, -tall), (sx * 14, -64)], fill=fur)
            d.polygon([(sx * 60, -40), (sx * 56, -tall + 20), (sx * 28, -64)], fill=inn)
            if sp == 'fox':
                d.polygon([(sx * 63, -tall + 2), (sx * 59, -tall + 22), (sx * 54, -tall + 10)], fill=tone(fur, 0.4))
    elif sp == 'bunny':
        for sx in (-1, 1):
            d.ellipse((sx * 34 - 17, -140, sx * 34 + 17, -46), fill=fur)
            d.ellipse((sx * 34 - 8, -128, sx * 34 + 8, -60), fill=inner)
    elif sp in ('bear', 'raccoon', 'mouse'):
        r, x, y = {'bear': (24, 54, -62), 'raccoon': (22, 52, -66), 'mouse': (38, 64, -58)}[sp]
        for sx in (-1, 1):
            cx = sx * x
            if sp == 'raccoon':
                d.polygon([(cx - r, y + 14), (cx + sx * 6, y - r - 8), (cx + r, y + 14)], fill=fur)
                d.polygon([(cx - r * 0.5, y + 8), (cx + sx * 4, y - r + 4), (cx + r * 0.5, y + 8)], fill='#f2ece6')
            else:
                d.ellipse((cx - r, y - r, cx + r, y + r), fill=fur)
                d.ellipse((cx - r * 0.55, y - r * 0.55, cx + r * 0.55, y + r * 0.55),
                          fill=inner if sp == 'mouse' else tone(fur, 1.25))
    elif sp == 'pig':
        for sx in (-1, 1):
            d.polygon([(sx * 66, -36), (sx * 70, -92), (sx * 28, -66)], fill=tone(fur, 0.92))
    elif sp == 'frog':
        for sx in (-1, 1):
            d.ellipse((sx * 32 - 28, -88, sx * 32 + 28, -32), fill=fur)
    elif sp == 'bird':
        for sx in (-1, 1):
            d.polygon([(sx * 56, -48), (sx * 70, -108), (sx * 26, -66)], fill=tone(fur, 0.8))
    elif sp == 'monster':
        for sx in (-1, 1):
            stroke(d, (sx * 40, -58), (sx * 66, -92), (sx * 54, -128), 24, 6, '#efe5cf', n=28)
            d.polygon([(sx * 70, -10), (sx * 104, -36), (sx * 70, 18)], fill=fur)
    elif sp == 'alien':
        for sx in (-1, 1):
            d.line([(sx * 22, -66), (sx * 40, -110), (sx * 46, -122)], fill=tone(fur, 0.75), width=6)
            d.ellipse((sx * 46 - 11, -134, sx * 46 + 11, -112), fill='#f4d35e')
    elif sp == 'robot':
        d.line([(0, -66), (0, -112)], fill='#6d7884', width=6)
        d.ellipse((-12, -134, 12, -110), fill='#e5484d')
        for sx in (-1, 1):
            d.rounded_rectangle((sx * 70 - 12, -28, sx * 70 + 12, 22), radius=6, fill='#7c8794')


def draw_face_base(L, lk):
    """Head shape, muzzle and nose on the base layer (under eyes and mouth)."""
    sp, skin = lk['species'], lk['skin']
    d = L.d
    if sp == 'robot':
        d.rounded_rectangle((-72, -72, 72, 64), radius=28, fill=skin)
        shaded(L, lambda dd: dd.rectangle((24, -80, 80, 70), fill=(0, 0, 0, 40)))
        shaded(L, lambda dd: dd.rounded_rectangle((-58, -62, -34, -20), radius=8, fill=(255, 255, 255, 70)))
        d.rounded_rectangle((-50, -36, 50, 18), radius=14, fill=tone(skin, 0.88))
        for sx in (-1, 1):
            d.ellipse((sx * 58 - 4, -62, sx * 58 + 4, -54), fill=tone(skin, 0.6))
            d.ellipse((sx * 58 - 4, 46, sx * 58 + 4, 54), fill=tone(skin, 0.6))
        return
    wide = sp in ('frog', 'pig', 'bear')
    box = (-78, -70, 78, 66) if wide else (-72, -74, 72, 66)
    d.ellipse(box, fill=skin)
    shaded(L, lambda dd: (dd.ellipse(box, fill=(0, 0, 0, 50)),
                         dd.ellipse((box[0] - 8, box[1] - 6, box[2] - 10, box[3] - 10), fill=(0, 0, 0, 0))))
    shaded(L, lambda dd: dd.ellipse((-52, -62, -22, -40), fill=(255, 255, 255, 45)))
    if sp == 'raccoon':
        d.polygon([(-74, -6), (-54, -34), (-8, -26), (0, -18), (8, -26), (54, -34), (74, -6), (40, 14),
                   (8, 6), (0, 10), (-8, 6), (-40, 14)], fill=mask_color(lk))
    if sp in ('cat', 'dog', 'fox', 'bear', 'mouse', 'raccoon', 'bunny', 'monster'):
        light = '#f6f0e8' if sp in ('fox', 'raccoon') else tone(skin, 1.22)
        mw = 36 if sp in ('dog', 'bear') else 30
        d.ellipse((-mw, 4, mw, 54), fill=light)
        small = sp in ('cat', 'bunny', 'mouse')
        nose = '#e58a9a' if small else '#2a2230'
        nw = 10 if small else 14
        d.polygon([(-nw, 8), (nw, 8), (0, 20)], fill=nose)
        d.ellipse((-nw, 4, nw, 14), fill=nose)
        d.line([(0, 18), (0, 26)], fill=INK, width=2.4)
    elif sp == 'pig':
        sc = tone(skin, 0.86)
        d.ellipse((-24, 2, 24, 30), fill=sc, outline=tone(skin, 0.6), width=2.5)
        for sx in (-1, 1):
            d.ellipse((sx * 9 - 4, 11, sx * 9 + 4, 21), fill=tone(skin, 0.45))
    elif sp == 'frog':
        d.ellipse((-60, 14, 60, 64), fill=tone(skin, 1.22))
        for sx in (-1, 1):
            d.ellipse((sx * 8 - 3, 12, sx * 8 + 3, 18), fill=tone(skin, 0.5))
    elif sp == 'bird':
        d.ellipse((-44, -46, 44, 40), fill=tone(skin, 1.25))
    elif sp == 'alien':
        for sx in (-1, 1):
            d.ellipse((sx * 7 - 3, 12, sx * 7 + 3, 18), fill=tone(skin, 0.55))


def draw_face_front(L, lk):
    """Things drawn over the mouth: whiskers, beaks, floppy ears."""
    sp, skin = lk['species'], lk['skin']
    d = L.d
    if sp in ('cat', 'mouse', 'fox', 'bunny', 'raccoon'):
        for sx in (-1, 1):
            for dy in (-4, 6):
                d.line([(sx * 30, 24 + dy * 0.4), (sx * 70, 18 + dy * 1.6)], fill=INK, width=1.6)
    elif sp == 'bird':
        d.polygon([(-16, 6), (16, 6), (0, 30)], fill='#eaa33c', outline=INK, width=2.4)
        d.line([(-14, 10), (14, 10)], fill=tone('#eaa33c', 0.7), width=2)
    elif sp == 'dog':
        ec = tone(skin, 0.62)
        for sx in (-1, 1):
            d.polygon([(sx * 46, -66), (sx * 90, -54), (sx * 96, 14), (sx * 80, 34), (sx * 64, 8), (sx * 58, -40)],
                      fill=ec, outline=INK, width=2.6)


def draw_tuft(fd, lk):
    """Animals get a small tuft of 'hair' instead of a full hairstyle."""
    hair, hc = lk['hair'], lk['hair_color']
    if hair == 'bald' or lk['species'] == 'robot':
        return
    if hair == 'spiky':
        for cx, h in ((-16, 26), (0, 36), (16, 26)):
            fd.polygon([(cx - 12, -64), (cx, -66 - h), (cx + 12, -64)], fill=hc)
    elif hair == 'curly':
        for cx, cy in ((-16, -74), (0, -82), (16, -74)):
            fd.ellipse((cx - 13, cy - 13, cx + 13, cy + 13), fill=hc)
    elif hair in ('long', 'bob'):
        fd.polygon([(-40, -64), (-10, -86), (30, -80), (46, -58), (18, -66), (-6, -58)], fill=hc)
    elif hair == 'bun':
        fd.ellipse((-18, -100, 18, -64), fill=hc)
    else:
        fd.polygon([(-24, -66), (-6, -90), (8, -72), (22, -86), (26, -62)], fill=hc)


def build_body(lk):
    L = Layer(BODY_BOX)
    d = L.d
    shirt, skin = lk['shirt'], lk['skin']
    outfit = lk['outfit']
    draw_tail(d, lk)
    shoe = feet_color(lk)
    pants = '#2f3b52'
    if outfit == 'suit':
        pants = '#2b2f3a'
    elif outfit == 'overalls':
        pants = '#3a5f9a'
    # legs and shoes
    for sx in (-1, 1):
        x0, x1 = (sx * 10, sx * 44) if sx > 0 else (sx * 44, sx * 10)
        d.rounded_rectangle((x0, -100, x1, -8), radius=10, fill=pants)
        d.ellipse((x0 - (6 if sx < 0 else 0), -20, x1 + (6 if sx > 0 else 0), 8), fill=shoe)
        if lk['species'] in FURRY:
            for tx in (0.33, 0.66):
                fx = x0 + (x1 - x0) * tx
                d.line([(fx, -2), (fx, 6)], fill=tone(shoe, 0.6), width=2.2)
    shaded(L, lambda dd: dd.rectangle((-5, -100, 5, 0), fill=(0, 0, 0, 55)))
    # neck
    d.rounded_rectangle((-15, -236, 15, -196), radius=6, fill=skin)
    d.rectangle((-15, -216, 15, -204), fill=tone(skin, 0.86))
    # torso
    tc = shirt
    if outfit == 'suit':
        tc = '#3b4252'
    d.rounded_rectangle((-70, -214, 70, -86), radius=30, fill=tc)
    if outfit == 'hoodie':
        d.ellipse((-44, -232, 44, -196), fill=tone(tc, 0.8))
    detail = L.sub()
    dd = detail.d
    if outfit == 'tee':
        dd.arc((-24, -230, 24, -190), 0, 180, fill=tone(tc, 0.78), width=7)
    elif outfit == 'hoodie':
        dd.rounded_rectangle((-34, -148, 34, -104), radius=10, fill=tone(tc, 0.85))
        dd.line([(-14, -206), (-14, -166)], fill='#e9edf2', width=3)
        dd.line([(14, -206), (14, -166)], fill='#e9edf2', width=3)
        dd.arc((-34, -222, 34, -178), 10, 170, fill=tone(tc, 0.7), width=6)
    elif outfit == 'jacket':
        dd.polygon([(-26, -214), (0, -214), (0, -90), (-26, -90)], fill=tone(tc, 1.08))
        dd.polygon([(-24, -214), (0, -214), (0, -150)], fill='#f3f5f8')
        dd.polygon([(24, -214), (0, -214), (0, -150)], fill='#f3f5f8')
        dd.line([(0, -214), (0, -90)], fill=tone(tc, 0.6), width=4)
        dd.polygon([(-26, -214), (-8, -214), (-18, -176)], fill=tone(tc, 0.75))
        dd.polygon([(26, -214), (8, -214), (18, -176)], fill=tone(tc, 0.75))
    elif outfit == 'overalls':
        dd.rounded_rectangle((-34, -170, 34, -86), radius=8, fill='#3a5f9a')
        for sx in (-1, 1):
            dd.polygon([(sx * 26, -170), (sx * 40, -170), (sx * 28, -214), (sx * 14, -214)], fill='#3a5f9a')
            dd.ellipse((sx * 29 - 5, -176, sx * 29 + 5, -166), fill='#e8c34a')
        dd.rectangle((-18, -138, 18, -118), outline=tone('#3a5f9a', 0.7), width=2)
    elif outfit == 'suit':
        dd.polygon([(-20, -214), (20, -214), (0, -150)], fill='#f3f5f8')
        dd.polygon([(-3, -208), (3, -208), (6, -190), (0, -140), (-6, -190)], fill='#b8323c')
        dd.polygon([(-30, -214), (-14, -214), (0, -150), (-8, -90), (-34, -90)], fill=tone(tc, 1.12))
        dd.polygon([(30, -214), (14, -214), (0, -150), (8, -90), (34, -90)], fill=tone(tc, 1.12))
    elif outfit == 'sweater':
        for y in range(-200, -90, 22):
            dd.line([(-70, y), (70, y)], fill=tone(tc, 1.22), width=7)
        dd.rounded_rectangle((-30, -228, 30, -204), radius=10, fill=tone(tc, 0.82))
    L.merge(detail)
    shaded(L, lambda dd: (dd.rounded_rectangle((-70, -214, 70, -86), radius=30, fill=(0, 0, 0, 55)),
                         dd.rounded_rectangle((-80, -214, 48, -86), radius=30, fill=(0, 0, 0, 0))))
    shaded(L, lambda dd: dd.ellipse((-62, -206, -40, -150), fill=(255, 255, 255, 40)))
    L.outline()
    return L


def build_arm(lk):
    L = Layer(ARM_BOX)
    d = L.d
    skin = lk['skin']
    long_sleeve = lk['outfit'] in ('jacket', 'hoodie', 'suit', 'sweater')
    sleeve = lk['shirt'] if lk['outfit'] != 'suit' else '#3b4252'
    sp = lk['species']
    d.rounded_rectangle((-14, -12, 14, 118), radius=14, fill=skin)
    if sp == 'bird':
        d.polygon([(-16, 100), (16, 100), (12, 132), (4, 146), (-2, 134), (-8, 144), (-14, 128)], fill=skin)
    elif sp == 'robot':
        d.ellipse((-15, 100, 15, 124), fill=tone(skin, 0.8))
        d.polygon([(-14, 116), (-20, 142), (-8, 140), (-4, 122)], fill='#6d7884')
        d.polygon([(14, 116), (20, 142), (8, 140), (4, 122)], fill='#6d7884')
    else:
        d.ellipse((-17, 104, 17, 140), fill=skin)
        if sp in FURRY:
            for fx in (-6, 6):
                d.line([(fx, 132), (fx, 139)], fill=tone(skin, 0.6), width=2)
        else:
            d.ellipse((6, 112, 22, 128), fill=skin)
    d.rounded_rectangle((-17, -16, 17, 108 if long_sleeve else 50), radius=14, fill=sleeve)
    shaded(L, lambda dd: dd.rectangle((4, -20, 20, 150), fill=(0, 0, 0, 50)))
    if long_sleeve:
        L.d.rectangle((-17, 90, 17, 108), fill=tone(sleeve, 0.85))
    L.outline()
    return L


def build_head_static(lk):
    """Return (back, base, top) layers for the head, excluding eyes, brows and mouth."""
    skin, hair, hc = lk['skin'], lk['hair'], lk['hair_color']
    acc = lk['accessory']
    back, base, top = Layer(HEAD_BOX), Layer(HEAD_BOX), Layer(HEAD_BOX)
    if lk['species'] != 'human':
        return build_creature_head(lk, back, base, top)
    # hair behind the head
    if hair in ('long', 'bob'):
        bottom = 125 if hair == 'long' else 52
        back.d.rounded_rectangle((-86, -88, 86, bottom), radius=44, fill=hc)
        shaded(back, lambda dd: dd.rectangle((20, -90, 90, 130), fill=(0, 0, 0, 45)))
    # head and ears
    for sx in (-1, 1):
        base.d.ellipse((sx * 72 - 13, -14, sx * 72 + 13, 18), fill=tone(skin, 0.95))
    base.d.ellipse((-72, -74, 72, 66), fill=skin)
    shaded(base, lambda dd: (dd.ellipse((-72, -74, 72, 66), fill=(0, 0, 0, 50)),
                            dd.ellipse((-80, -80, 62, 56), fill=(0, 0, 0, 0))))
    shaded(base, lambda dd: dd.ellipse((-52, -62, -22, -40), fill=(255, 255, 255, 45)))
    # nose
    base.d.arc((-9, 6, 9, 22), 20, 160, fill=tone(skin, 0.7), width=3)
    if acc == 'beard':
        bc = hc
        base.d.polygon([(-70, 0), (-60, 30), (-30, 66), (0, 72), (30, 66), (60, 30), (70, 0), (64, 38), (30, 56),
                        (0, 52), (-30, 56), (-64, 38)], fill=bc)
        base.d.polygon([(-64, 38), (-30, 70), (0, 76), (30, 70), (64, 38), (30, 56), (0, 52), (-30, 56)], fill=bc)
    base.outline()
    # front hair
    f = top
    fd = f.d
    if hair in ('short', 'long', 'bun'):
        fd.ellipse((-79, -92, 79, 20), fill=hc)
        clear(f, [(-110, -34), (-64, -44), (-26, -58), (14, -50), (40, -60), (110, -36), (110, 120), (-110, 120)])
        fd.polygon([(-76, -34), (-68, -34), (-68, -16), (-76, -16)], fill=hc)
        fd.polygon([(76, -34), (68, -34), (68, -16), (76, -16)], fill=hc)
        if hair == 'bun':
            fd.ellipse((-26, -126, 26, -78), fill=hc)
    elif hair == 'bob':
        fd.ellipse((-80, -92, 80, 24), fill=hc)
        clear(f, [(-110, -42), (-70, -46), (-20, -50), (30, -48), (70, -46), (110, -42), (110, 120), (-110, 120)])
        fd.polygon([(-80, -42), (-66, -42), (-66, 30), (-80, 30)], fill=hc)
        fd.polygon([(80, -42), (66, -42), (66, 30), (80, 30)], fill=hc)
    elif hair == 'curly':
        for i in range(9):
            a = math.pi * (1.04 + 0.92 * i / 8)
            fd.ellipse((math.cos(a) * 66 - 24, math.sin(a) * 62 - 20 - 24, math.cos(a) * 66 + 24, math.sin(a) * 62 - 20 + 24), fill=hc)
        fd.ellipse((-70, -90, 70, -30), fill=hc)
        clear(f, [(-110, -38), (-60, -44), (-20, -52), (30, -46), (110, -38), (110, 120), (-110, 120)])
    elif hair == 'spiky':
        fd.ellipse((-76, -86, 76, -10), fill=hc)
        for i, (cx, h) in enumerate([(-58, 38), (-30, 54), (0, 62), (30, 54), (58, 38)]):
            fd.polygon([(cx - 18, -64), (cx + 1, -64 - h - 10), (cx + 18, -64)], fill=hc)
        clear(f, [(-110, -34), (-60, -42), (-20, -52), (30, -46), (110, -34), (110, 120), (-110, 120)])
    if acc == 'cap':
        cc = tone(lk['shirt'], 0.9)
        f.img.paste((0, 0, 0, 0), (0, 0, f.img.width, f.img.height))
        fd.ellipse((-78, -96, 78, -6), fill=cc)
        clear(f, [(-110, -30), (110, -30), (110, 120), (-110, 120)])
        fd.rounded_rectangle((-84, -44, 84, -28), radius=8, fill=tone(cc, 0.8))
        fd.polygon([(10, -40), (110, -36), (112, -26), (10, -28)], fill=tone(cc, 0.7))
        fd.ellipse((-6, -96, 6, -84), fill=tone(cc, 1.3))
    f.outline()
    return back, base, top, accessory_layer(lk)


def build_creature_head(lk, back, base, top):
    hc, acc = lk['hair_color'], lk['accessory']
    draw_ears(back, lk)
    back.outline()
    draw_face_base(base, lk)
    if acc == 'beard':
        base.d.polygon([(-50, 30), (-30, 66), (0, 76), (30, 66), (50, 30), (30, 52), (0, 56), (-30, 52)], fill=hc)
    base.outline()
    fd = top.d
    if acc == 'cap':
        cc = tone(lk['shirt'], 0.9)
        fd.ellipse((-70, -96, 70, -14), fill=cc)
        clear(top, [(-110, -34), (110, -34), (110, 120), (-110, 120)])
        fd.rounded_rectangle((-76, -46, 76, -32), radius=7, fill=tone(cc, 0.8))
        fd.polygon([(10, -44), (104, -40), (106, -30), (10, -32)], fill=tone(cc, 0.7))
    else:
        draw_tuft(fd, lk)
    top.outline()
    ex = Layer(HEAD_BOX)
    draw_face_front(ex, lk)
    ex.merge(accessory_layer(lk), clip=False)
    return back, base, top, ex


def accessory_layer(lk):
    hc, acc = lk['hair_color'], lk['accessory']
    ex = Layer(HEAD_BOX)
    if acc == 'mustache':
        ex.d.polygon([(-30, 24), (-12, 18), (0, 22), (12, 18), (30, 24), (14, 32), (0, 28), (-14, 32)], fill=hc)
        ex.outline(px=1.2)
    elif acc in ('glasses', 'sunglasses'):
        for sx in (-1, 1):
            if acc == 'sunglasses':
                ex.d.rounded_rectangle((sx * 27 - 25, -26, sx * 27 + 25, 14), radius=12, fill='#141a26')
            else:
                ex.d.ellipse((sx * 27 - 24, -28, sx * 27 + 24, 16), outline='#2a3345', width=4)
        ex.d.line([(-4, -10), (4, -10)], fill='#2a3345', width=4)
        ex.d.line([(-52, -12), (-72, -14)], fill='#2a3345', width=3)
        ex.d.line([(52, -12), (72, -14)], fill='#2a3345', width=3)
        if acc == 'sunglasses':
            for sx in (-1, 1):
                ex.d.line([(sx * 27 - 14, -18), (sx * 27 - 4, -22)], fill=(255, 255, 255, 140), width=3)
    return ex


EYE_X = 27
EYE_Y = -8

# per emotion: (outer lid cover, inner lid cover, lower lid, brow outer dy, brow inner dy, eye ry)
EMO = {
    'neutral': (0.12, 0.12, 0.0, 0, 0, 19),
    'happy': (0.1, 0.1, 0.38, -6, -6, 18),
    'angry': (0.1, 0.5, 0.0, -2, 10, 19),
    'sad': (0.5, 0.1, 0.0, 6, -8, 19),
    'curious': (0.1, 0.1, 0.0, -2, -2, 19),
    'surprised': (0.0, 0.0, 0.0, -12, -12, 24),
}


def build_eyes(lk, emotion, blink, gaze):
    L = Layer(HEAD_BOX)
    skin = mask_color(lk)
    lid_c, lid_i, low, bo, bi, ry = EMO.get(emotion, EMO['neutral'])
    mask = Image.new('L', L.img.size, 0)
    md = ScaledDraw(ImageDraw.Draw(mask), GEN, off=(-HEAD_BOX[0], -HEAD_BOX[1]))
    rx = 16
    for sg in (-1, 1):
        ex, ey = sg * EYE_X, EYE_Y
        md.ellipse((ex - rx, ey - ry, ex + rx, ey + ry), fill=255)
    L.img.paste((0, 0, 0, 0), (0, 0) + L.img.size)
    inner = L.sub()
    d = inner.d
    for sg in (-1, 1):
        ex, ey = sg * EYE_X, EYE_Y
        d.ellipse((ex - rx, ey - ry, ex + rx, ey + ry), fill='#ffffff')
        pr = 7 if emotion == 'surprised' else 8.5
        px, py = ex + gaze * 5 + (-sg * gaze * 0), ey + 2
        d.ellipse((px - pr, py - pr, px + pr, py + pr), fill='#1d2433')
        d.ellipse((px - pr * 0.45 + 1.5, py - pr * 0.8, px + 1.5, py - pr * 0.1), fill='#ffffff')
        top = ey - ry
        inn = -sg
        co, ci = max(lid_c, blink), max(lid_i, blink)
        h = ry * 2
        pts = [(ex - inn * (rx + 4), top + co * h), (ex + inn * (rx + 4), top + ci * h)]
        if emotion == 'curious' and sg == 1:
            co = ci = max(0.0, blink)
            pts = [(ex - inn * (rx + 4), top + co * h), (ex + inn * (rx + 4), top + ci * h)]
        poly = [(ex - 24, top - 8), (ex + 24, top - 8), (pts[1][0] + inn * 8, pts[1][1]), (pts[0][0] - inn * 8, pts[0][1])]
        d.polygon(poly, fill=skin)
        d.line(pts, fill=INK, width=3.2)
        if low:
            d.ellipse((ex - 26, ey + ry - low * h * 1.2 + 4, ex + 26, ey + ry + 40), fill=skin)
            d.arc((ex - 26, ey + ry - low * h * 1.2 + 4, ex + 26, ey + ry + 40), 200, 340, fill=INK, width=3)
    inner.img.putalpha(ImageChops.multiply(inner.img.getchannel('A'), mask))
    L.img.alpha_composite(inner.img)
    for sg in (-1, 1):
        ex, ey = sg * EYE_X, EYE_Y
        L.d.ellipse((ex - rx, ey - ry, ex + rx, ey + ry), outline=INK, width=2.6)
    return L


def build_brows(lk, emotion):
    L = Layer(HEAD_BOX)
    _, _, _, bo, bi, _ = EMO.get(emotion, EMO['neutral'])
    col = tone(lk['hair_color'], 0.75) if lk['hair'] != 'bald' else tone(lk['skin'], 0.6)
    for sg in (-1, 1):
        ex = sg * EYE_X
        inn = -sg
        o, i = bo, bi
        if emotion == 'curious':
            o, i = (-14, -18) if sg == 1 else (3, 2)
        y = EYE_Y - 34
        L.d.line([(ex - inn * 18, y + o), (ex, y + (o + i) / 2 - 3), (ex + inn * 18, y + i)], fill=col, width=6.5)
    return L


def build_extras(lk, emotion):
    L = Layer(HEAD_BOX)
    if emotion in ('happy', 'surprised'):
        for sx in (-1, 1):
            L.d.ellipse((sx * 46 - 14, 12, sx * 46 + 14, 30), fill=(240, 120, 130, 90))
    return L


MOUTH_IN = '#5b1f2b'


def build_mouth(lk, shape, emotion):
    L = Layer(HEAD_BOX)
    d = L.d
    cy = 36
    smile = {'happy': 1, 'sad': -1, 'angry': -0.4}.get(emotion, 0.15)
    if emotion == 'surprised' and shape in ('X', 'A', 'B'):
        shape = 'F'

    def open_mouth(w, h, tongue=False, teeth=False):
        box = (-w / 2, cy - h / 2, w / 2, cy + h / 2)
        d.ellipse(box, fill=MOUTH_IN, outline=INK, width=2.6)
        t = L.sub()
        if tongue:
            t.d.ellipse((-w * 0.32, cy + h * 0.05, w * 0.32, cy + h * 0.7), fill='#e0707f')
        if teeth:
            t.d.rectangle((-w / 2, cy - h / 2, w / 2, cy - h * 0.2), fill='#ffffff')
        m = Image.new('L', L.img.size, 0)
        ScaledDraw(ImageDraw.Draw(m), GEN, off=(-HEAD_BOX[0], -HEAD_BOX[1])).ellipse(box, fill=255)
        t.img.putalpha(ImageChops.multiply(t.img.getchannel('A'), m))
        L.img.alpha_composite(t.img)
        d.ellipse(box, outline=INK, width=2.6)

    if shape in ('X', 'A'):
        w = 34 if shape == 'X' else 30
        if smile > 0.5:
            d.arc((-w / 2 - 4, cy - 22, w / 2 + 4, cy + 8), 15, 165, fill=INK, width=3.4)
        elif smile < -0.2:
            d.arc((-w / 2, cy - 2, w / 2, cy + 22), 205, 335, fill=INK, width=3.4)
        else:
            d.arc((-w / 2, cy - 10, w / 2, cy + 6), 20, 160, fill=INK, width=3.2)
    elif shape == 'B':
        open_mouth(34, 9, teeth=True)
    elif shape == 'C':
        open_mouth(30, 20, tongue=False)
    elif shape == 'D':
        open_mouth(38, 34, tongue=True)
    elif shape == 'E':
        open_mouth(22, 22)
    elif shape == 'F':
        open_mouth(14, 14)
    elif shape == 'G':
        d.rounded_rectangle((-15, cy - 7, 15, cy + 4), radius=4, fill='#ffffff', outline=INK, width=2.4)
        d.arc((-15, cy - 2, 15, cy + 10), 15, 165, fill=INK, width=3)
    elif shape == 'H':
        open_mouth(30, 20, tongue=True)
    else:
        d.arc((-17, cy - 10, 17, cy + 6), 20, 160, fill=INK, width=3.2)
    return L


class Character:
    def __init__(self, cfg):
        self.look = look(cfg)
        self.key = look_hash(self.look)
        self.raw = {}
        self.scaled = {}
        self.heads = {}
        self.static = None
        self.rot = {}

    def _scale(self, name, L, s):
        k = (name, s)
        if k not in self.scaled:
            im = L.img
            f = s / GEN
            self.scaled[k] = im.resize((max(1, round(im.width * f)), max(1, round(im.height * f))), Image.LANCZOS)
        return self.scaled[k]

    def body(self, s):
        if 'body' not in self.raw:
            self.raw['body'] = build_body(self.look)
        return self._scale('body', self.raw['body'], s), BODY_BOX[0], BODY_BOX[1]

    def arm(self, s):
        if 'arm' not in self.raw:
            self.raw['arm'] = build_arm(self.look)
        return self._scale('arm', self.raw['arm'], s), ARM_BOX[0], ARM_BOX[1]

    def head(self, s, emotion='neutral', blink=0.0, gaze=0, shape='X'):
        blink = round(blink * 2) / 2
        k = (s, emotion, blink, gaze, shape)
        im = self.heads.get(k)
        if im is None:
            if self.static is None:
                self.static = build_head_static(self.look)
            back, base, top, ex = self.static
            canvas = back.img.copy()
            canvas.alpha_composite(base.img)
            canvas.alpha_composite(build_extras(self.look, emotion).img)
            canvas.alpha_composite(build_eyes(self.look, emotion, blink, gaze).img)
            canvas.alpha_composite(build_brows(self.look, emotion).img)
            canvas.alpha_composite(build_mouth(self.look, shape, emotion).img)
            canvas.alpha_composite(ex.img)
            canvas.alpha_composite(top.img)
            f = s / GEN
            im = canvas.resize((round(canvas.width * f), round(canvas.height * f)), Image.LANCZOS)
            if len(self.heads) > 600:
                self.heads.clear()
            self.heads[k] = im
        return im, HEAD_BOX[0], HEAD_BOX[1]


@functools.lru_cache(maxsize=64)
def _get(key, items):
    return Character(dict(items))


def get_character(cfg):
    lk = look(cfg)
    return _get(look_hash(lk), tuple(sorted(lk.items())))
