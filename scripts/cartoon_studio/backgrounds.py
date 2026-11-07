"""Pre-rendered, cached parallax backgrounds: far (walls/floor), mid (furniture) and near (foreground) layers."""
import functools
import math
import random
from PIL import Image, ImageDraw, ImageFilter
from .gfx import BlendDraw, ScaledDraw

MX, MY = 120, 70
WW, WH = 960 + 2 * MX, 540 + 2 * MY
FLOOR = 400
SCENES = ('Garage', 'Office', 'Living Room', 'Kitchen', 'Park')
FACTORS = {'far': 0.85, 'mid': 0.93, 'near': 1.22}
X0, X1, Y0, Y1 = -MX, 960 + MX, -MY, 540 + MY


class Canvas:
    def __init__(self, s):
        self.s = s
        self.img = Image.new('RGBA', (round(WW * s), round(WH * s)), (0, 0, 0, 0))
        self.d = ScaledDraw(BlendDraw(self.img), s, self.img, off=(MX, MY))

    def grad(self, box, top, bottom):
        self.d.gradient(box, top, bottom)

    def shadow(self, box, alpha=70, blur=10):
        layer = Image.new('RGBA', self.img.size, (0, 0, 0, 0))
        ScaledDraw(ImageDraw.Draw(layer), self.s, off=(MX, MY)).ellipse(box, fill=(0, 0, 0, alpha))
        layer = layer.filter(ImageFilter.GaussianBlur(blur * self.s))
        self.img.alpha_composite(layer)


def floor_planks(c, top, c1, c2, seam):
    c.grad((X0, top, X1, Y1), c1, c2)
    d = c.d
    y = top
    step = 12
    i = 0
    while y < Y1:
        d.line([(X0, y), (X1, y)], fill=seam, width=1.5)
        step *= 1.25
        y += step
        i += 1
    for k in range(-12, 24):
        d.line([(480 + k * 90, top), (480 + k * 170 - 480 * 0.0, Y1)], fill=seam, width=1)


def garage(s):
    far, mid, near = Canvas(s), Canvas(s), Canvas(s)
    far.grad((X0, Y0, X1, FLOOR), '#9aa3ae', '#737c88')
    d = far.d
    d.rounded_rectangle((150, 50, 810, 400), radius=6, fill='#c9ced6', outline='#4b5360', width=4)
    for i in range(6):
        y = 54 + i * 58
        far.grad((154, y, 806, y + 54), '#e3e7ec', '#bcc3cc')
        d.line([(154, y + 54), (806, y + 54)], fill='#8a929d', width=3)
    for i in range(4):
        d.rounded_rectangle((200 + i * 140, 70, 300 + i * 140, 100), radius=4, fill='#7e8aa0')
    d.rectangle((X0, FLOOR - 14, X1, FLOOR), fill='#5c6470')
    floor_planks(far, FLOOR, '#5d6571', '#3a414c', '#2f353f')
    far.shadow((100, 410, 860, 470), 60, 14)
    d = mid.d
    # pegboard and tools
    d.rectangle((-100, 120, 120, 330), fill='#b79a6b', outline='#6d5a38', width=3)
    for cx in range(-80, 110, 24):
        for cy in range(135, 320, 24):
            d.ellipse((cx - 1.5, cy - 1.5, cx + 1.5, cy + 1.5), fill='#6d5a38')
    d.line([(-60, 150), (-60, 230)], fill='#c0392b', width=7)
    d.ellipse((-78, 214, -42, 236), outline='#555d68', width=5)
    d.rectangle((0, 150, 8, 250), fill='#5b6b7b')
    d.rectangle((-8, 150, 16, 170), fill='#f0c040')
    d.line([(60, 160), (90, 230)], fill='#5b6b7b', width=6)
    # workbench
    d.rectangle((830, 290, 1100, 306), fill='#8d6a3f')
    d.rectangle((840, 306, 856, 410), fill='#6e5230')
    d.rectangle((1070, 306, 1086, 410), fill='#6e5230')
    d.rounded_rectangle((870, 262, 930, 290), radius=4, fill='#d6403a')
    d.rectangle((886, 252, 914, 262), fill='#9aa3ae')
    d.rounded_rectangle((960, 250, 1020, 290), radius=6, fill='#4b8bc0')
    # barrel
    d.rounded_rectangle((720, 330, 800, 420), radius=10, fill='#3f6fb0', outline='#233f66', width=3)
    for y in (350, 395):
        d.line([(720, y), (800, y)], fill='#233f66', width=4)
    # hanging lamp
    d.line([(480, Y0), (480, 24)], fill='#2d333d', width=3)
    d.polygon([(440, 56), (520, 56), (498, 24), (462, 24)], fill='#e6b73a', outline='#2d333d')
    d.ellipse((470, 52, 490, 66), fill='#fff6c9')
    mid.shadow((-120, 405, 140, 440), 50, 8)
    d = near.d
    near.shadow((760, 520, 1060, 600), 80, 16)
    d.rounded_rectangle((780, 480, 1000, 600), radius=14, fill='#2b323d', outline='#171c23', width=3)
    d.rectangle((830, 466, 950, 486), fill='#171c23')
    d.rounded_rectangle((-80, 500, 110, 640), radius=40, fill='#20252d', outline='#14171c', width=3)
    d.ellipse((-20, 520, 60, 600), fill='#2d333d')
    return far, mid, near


def office(s):
    far, mid, near = Canvas(s), Canvas(s), Canvas(s)
    far.grad((X0, Y0, X1, FLOOR), '#dde6ee', '#c1ced9')
    d = far.d
    d.rectangle((X0, 300, X1, FLOOR), fill='#b3c1ce')
    d.line([(X0, 300), (X1, 300)], fill='#8fa1b2', width=4)
    # window with skyline
    far.grad((560, 50, 880, 290), '#8fd0f2', '#d8f0fb')
    rnd = random.Random(4)
    x = 560
    while x < 880:
        w = rnd.randint(26, 50)
        h = rnd.randint(50, 140)
        d.rectangle((x, 290 - h, min(880, x + w), 290), fill='#6f8ca8')
        for wy in range(290 - h + 8, 285, 16):
            for wx in range(x + 6, min(878, x + w - 6), 12):
                d.rectangle((wx, wy, wx + 5, wy + 8), fill='#cfe6f5')
        x += w + 4
    d.rectangle((560, 50, 880, 290), outline='#e9eef3', width=8)
    d.line([(720, 50), (720, 290)], fill='#e9eef3', width=6)
    d.polygon([(560, 50), (610, 50), (560, 140)], fill=(255, 255, 255, 70))
    floor_planks(far, FLOOR, '#5e6f86', '#46546a', '#3f4c60')
    far.shadow((60, 408, 900, 470), 50, 14)
    d = mid.d
    # clock and poster
    d.ellipse((120, 70, 190, 140), fill='#fafafa', outline='#2e3a4a', width=5)
    d.line([(155, 105), (155, 82)], fill='#2e3a4a', width=3)
    d.line([(155, 105), (172, 112)], fill='#2e3a4a', width=3)
    d.rectangle((250, 70, 360, 170), fill='#f4f1e8', outline='#6a5230', width=6)
    d.polygon([(262, 160), (300, 100), (326, 140), (342, 118), (350, 160)], fill='#5d9b7a')
    d.ellipse((318, 84, 338, 104), fill='#f0c850')
    # bookshelf
    d.rectangle((-100, 140, 100, 420), fill='#7a5a3a', outline='#4e3a24', width=3)
    for i, y in enumerate((140, 210, 280, 350)):
        d.rectangle((-96, y + 62, 96, y + 70), fill='#5a432b')
        x = -90
        rnd = random.Random(i)
        while x < 86:
            w = rnd.randint(10, 18)
            h = rnd.randint(36, 58)
            d.rectangle((x, y + 62 - h, x + w, y + 62), fill=rnd.choice(['#c85a4a', '#4a7fc0', '#e0b84a', '#5aa070', '#8a6ab8']))
            x += w + 2
    # desk with monitor
    d.rectangle((600, 330, 960, 346), fill='#9b7a50')
    d.rectangle((612, 346, 628, 420), fill='#7b5f3c')
    d.rectangle((930, 346, 946, 420), fill='#7b5f3c')
    d.rounded_rectangle((690, 240, 830, 322), radius=6, fill='#222a36', outline='#101520', width=3)
    far_gradient = mid
    far_gradient.grad((698, 248, 822, 314), '#78c1ee', '#3c7fc0')
    d.rectangle((752, 322, 768, 332), fill='#222a36')
    d.rectangle((728, 330, 792, 336), fill='#222a36')
    # plant
    d.polygon([(900, 270), (940, 270), (934, 330), (906, 330)], fill='#b5683f')
    for ang, ln in ((-50, 50), (-20, 62), (10, 58), (40, 48)):
        a = math.radians(ang - 90)
        d.polygon([(920, 270), (920 + math.cos(a - .25) * ln, 270 + math.sin(a - .25) * ln), (920 + math.cos(a + .25) * ln, 270 + math.sin(a + .25) * ln)], fill='#3f8f56')
    mid.shadow((-110, 410, 120, 440), 50, 8)
    d = near.d
    near.shadow((-60, 540, 200, 620), 60, 14)
    d.polygon([(40, 560), (-60, 360), (-20, 340), (60, 470)], fill='#2f6b44')
    d.polygon([(40, 560), (-10, 330), (30, 330), (90, 480)], fill='#3a8353')
    d.polygon([(40, 560), (80, 380), (120, 400), (100, 520)], fill='#2f6b44')
    d.polygon([(0, 600), (90, 600), (80, 520), (10, 520)], fill='#b5683f')
    return far, mid, near


def living_room(s):
    far, mid, near = Canvas(s), Canvas(s), Canvas(s)
    far.grad((X0, Y0, X1, FLOOR), '#efd3a8', '#dcb98a')
    d = far.d
    for x in range(X0, X1, 40):
        d.rectangle((x, Y0, x + 18, FLOOR), fill=(255, 255, 255, 28))
    d.rectangle((X0, 340, X1, FLOOR), fill='#c9a070')
    d.line([(X0, 340), (X1, 340)], fill='#a9803f', width=4)
    floor_planks(far, FLOOR, '#a77846', '#7b5430', '#5f4023')
    far.shadow((40, 408, 920, 470), 50, 14)
    d = mid.d
    # window with curtains
    far_sky = '#9bd7f5'
    mid.grad((520, 60, 760, 280), far_sky, '#e6f6fc')
    d.ellipse((600, 90, 660, 150), fill=(255, 255, 255, 220))
    d.ellipse((650, 110, 720, 160), fill=(255, 255, 255, 200))
    d.rectangle((520, 60, 760, 280), outline='#f8f4ec', width=8)
    d.line([(640, 60), (640, 280)], fill='#f8f4ec', width=6)
    d.polygon([(490, 50), (560, 50), (580, 300), (490, 310)], fill='#b94d52')
    d.polygon([(790, 50), (720, 50), (700, 300), (790, 310)], fill='#b94d52')
    for x in (505, 525, 545):
        d.line([(x, 50), (x + 6, 300)], fill=(0, 0, 0, 40), width=3)
    # pictures
    d.rectangle((120, 90, 230, 190), fill='#fbf7ee', outline='#6b4a2a', width=7)
    d.polygon([(130, 180), (165, 125), (190, 160), (205, 140), (222, 180)], fill='#6aa27c')
    d.ellipse((190, 105, 210, 125), fill='#f2c14e')
    d.rectangle((260, 110, 330, 170), fill='#fbf7ee', outline='#6b4a2a', width=6)
    d.ellipse((280, 125, 310, 155), fill='#d96a6a')
    # sofa
    d.rounded_rectangle((-60, 270, 330, 400), radius=30, fill='#4b7a93', outline='#2b4a5c', width=4)
    d.rounded_rectangle((-20, 330, 150, 410), radius=14, fill='#5a8ca8', outline='#2b4a5c', width=3)
    d.rounded_rectangle((160, 330, 330, 410), radius=14, fill='#5a8ca8', outline='#2b4a5c', width=3)
    d.rounded_rectangle((20, 280, 80, 340), radius=12, fill='#e0a24a', outline='#8a6420', width=3)
    # lamp
    d.rectangle((858, 200, 866, 400), fill='#3b3b3b')
    d.polygon([(820, 200), (904, 200), (884, 140), (840, 140)], fill='#f6e2a0', outline='#a3873a')
    mid.shadow((-70, 405, 340, 440), 50, 8)
    mid.shadow((820, 405, 920, 430), 50, 8)
    d = near.d
    near.shadow((700, 520, 1100, 620), 70, 14)
    d.rounded_rectangle((720, 470, 1060, 520), radius=14, fill='#8a5a30', outline='#4a2f18', width=3)
    d.rectangle((740, 520, 760, 620), fill='#5e3d20')
    d.rectangle((1020, 520, 1040, 620), fill='#5e3d20')
    d.ellipse((860, 430, 920, 474), fill='#e8e0d0')
    d.ellipse((866, 410, 914, 440), fill='#d96a6a')
    return far, mid, near


def kitchen(s):
    far, mid, near = Canvas(s), Canvas(s), Canvas(s)
    far.grad((X0, Y0, X1, FLOOR), '#f3efe4', '#e2dccb')
    d = far.d
    for x in range(X0, X1, 48):
        d.line([(x, 150), (x, 340)], fill=(0, 0, 0, 25), width=1.5)
    for y in range(150, 340, 36):
        d.line([(X0, y), (X1, y)], fill=(0, 0, 0, 25), width=1.5)
    # checker floor
    far.grad((X0, FLOOR, X1, Y1), '#cfd6dc', '#aeb7bf')
    n = 0
    y = FLOOR
    step = 16
    while y < Y1:
        x = X0 - 100
        k = n
        while x < X1 + 100:
            if k % 2 == 0:
                d.polygon([(480 + (x - 480) * (1 + (y - FLOOR) / 500), y), (480 + (x + 70 - 480) * (1 + (y - FLOOR) / 500), y),
                           (480 + (x + 70 - 480) * (1 + (y + step - FLOOR) / 500), y + step), (480 + (x - 480) * (1 + (y + step - FLOOR) / 500), y + step)], fill=(60, 70, 85, 70))
            x += 70
            k += 1
        y += step
        step *= 1.15
        n += 1
    far.shadow((40, 408, 920, 470), 45, 14)
    d = mid.d
    # window
    mid.grad((60, 70, 250, 220), '#9bd7f5', '#e6f6fc')
    d.rectangle((60, 70, 250, 220), outline='#ffffff', width=8)
    d.line([(155, 70), (155, 220)], fill='#ffffff', width=5)
    d.rectangle((300, 60, 380, 120), fill='#f6f3ea', outline='#7d5b3a', width=5)
    # counters
    mid.grad((470, 250, 1100, 400), '#bd8d5a', '#9b6f3f')
    d.rectangle((470, 236, 1100, 254), fill='#e8e6e2', outline='#a9a59c', width=2)
    for x in range(470, 1100, 105):
        d.rounded_rectangle((x + 8, 268, x + 98, 388), radius=6, outline='#7d5731', width=3)
        d.ellipse((x + 82, 322, x + 90, 330), fill='#e4d9b8')
    d.rectangle((480, 90, 760, 180), fill='#bd8d5a', outline='#7d5731', width=3)
    d.rectangle((600, 90, 604, 180), fill='#7d5731')
    # fridge
    d.rounded_rectangle((820, 80, 940, 400), radius=14, fill='#dfe5ea', outline='#8e99a3', width=4)
    d.line([(820, 220), (940, 220)], fill='#8e99a3', width=4)
    d.rounded_rectangle((912, 120, 922, 190), radius=4, fill='#8e99a3')
    d.rounded_rectangle((912, 240, 922, 320), radius=4, fill='#8e99a3')
    # pot on counter
    d.rounded_rectangle((520, 210, 600, 238), radius=6, fill='#c0392b')
    d.ellipse((520, 202, 600, 218), fill='#7f241b')
    mid.shadow((-10, 405, 1050, 430), 40, 8)
    d = near.d
    near.shadow((-100, 520, 260, 620), 70, 14)
    d.rounded_rectangle((-80, 470, 250, 640), radius=24, fill='#bd8d5a', outline='#7d5731', width=4)
    d.rectangle((-90, 462, 262, 484), fill='#e8e6e2', outline='#a9a59c', width=2)
    d.ellipse((20, 420, 110, 470), fill='#e0443a')
    d.ellipse((90, 430, 170, 472), fill='#f0b02a')
    return far, mid, near


def park(s):
    far, mid, near = Canvas(s), Canvas(s), Canvas(s)
    far.grad((X0, Y0, X1, 330), '#6ec3ef', '#d9f2fb')
    d = far.d
    rnd = random.Random(8)
    for cx, cy, sc in ((120, 80, 1.2), (480, 50, 0.9), (780, 110, 1.3), (330, 140, 0.7)):
        for dx, dy, r in ((0, 0, 30), (28, 8, 24), (-30, 10, 22), (12, -16, 22)):
            d.ellipse((cx + dx * sc - r * sc, cy + dy * sc - r * sc, cx + dx * sc + r * sc, cy + dy * sc + r * sc), fill=(255, 255, 255, 235))
    d.polygon([(X0, 340), (100, 250), (260, 320), (440, 230), (620, 320), (800, 250), (X1, 330), (X1, 400), (X0, 400)], fill='#7fb88a')
    d.polygon([(X0, 370), (160, 310), (360, 360), (560, 300), (760, 360), (X1, 320), (X1, 420), (X0, 420)], fill='#5fa36d')
    far.grad((X0, 395, X1, Y1), '#6dbb5b', '#4b9a45')
    d.polygon([(380, 395), (580, 395), (760, Y1), (200, Y1)], fill='#d9c08c')
    d.polygon([(420, 395), (540, 395), (640, Y1), (320, Y1)], fill='#e6d1a0')
    far.shadow((40, 408, 920, 470), 40, 14)
    d = mid.d
    for tx, th, tc in ((60, 250, '#3f8f4e'), (860, 280, '#357f45'), (1010, 240, '#3f8f4e'), (-60, 230, '#357f45')):
        d.rectangle((tx - 14, 400 - th * 0.55, tx + 14, 410), fill='#7a5230')
        for dx, dy, r in ((0, -th * 0.45, 70), (-40, -th * 0.25, 52), (40, -th * 0.25, 52), (0, -th * 0.65, 50)):
            d.ellipse((tx + dx - r, 400 + dy - r, tx + dx + r, 400 + dy + r), fill=tc)
        d.ellipse((tx - 40, 400 - th * 0.75, tx - 10, 400 - th * 0.6), fill=(255, 255, 255, 30))
    # bench
    d.rectangle((200, 330, 360, 342), fill='#8d6a3f')
    d.rectangle((200, 304, 360, 316), fill='#8d6a3f')
    d.rectangle((210, 342, 220, 400), fill='#3a3f47')
    d.rectangle((340, 342, 350, 400), fill='#3a3f47')
    d.rectangle((210, 304, 220, 342), fill='#3a3f47')
    d.rectangle((340, 304, 350, 342), fill='#3a3f47')
    mid.shadow((180, 398, 380, 416), 50, 6)
    d = near.d
    rnd = random.Random(3)
    for i in range(70):
        x = rnd.uniform(X0, X1)
        y = rnd.uniform(500, Y1)
        h = rnd.uniform(26, 60)
        lean = rnd.uniform(-10, 10)
        g = rnd.choice(['#3f8c3c', '#4aa046', '#357a35'])
        d.polygon([(x - 4, y + 40), (x + lean, y - h), (x + 4, y + 40)], fill=g)
    for i in range(10):
        x = rnd.uniform(X0, X1)
        y = rnd.uniform(505, 560)
        d.line([(x, y), (x, y + 50)], fill='#2f7a33', width=3)
        d.ellipse((x - 9, y - 9, x + 9, y + 9), fill=rnd.choice(['#f5d142', '#f27ea6', '#ffffff']))
        d.ellipse((x - 3, y - 3, x + 3, y + 3), fill='#d9822b')
    return far, mid, near


_BUILD = {'Garage': garage, 'Office': office, 'Living Room': living_room, 'Kitchen': kitchen, 'Park': park}
_cache = {}


def layers(setting, s):
    key = (setting if setting in _BUILD else 'Garage', s)
    if key not in _cache:
        if len(_cache) > 6:
            _cache.clear()
        far, mid, near = _BUILD[key[0]](s)
        _cache[key] = {'far': far.img, 'mid': mid.img, 'near': near.img}
    return _cache[key]
