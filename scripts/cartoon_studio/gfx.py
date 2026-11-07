"""Shared drawing helpers: a supersampling-aware draw proxy, easing and rotated pasting."""
import functools
import math
from PIL import Image, ImageDraw, ImageOps


def ease(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def lerp(a, b, x):
    return a + (b - a) * x


@functools.lru_cache(maxsize=None)
def scaled_font(font, s):
    return font.font_variant(size=max(1, round(font.size * s)))


class BlendDraw:
    """ImageDraw wrapper that alpha-blends translucent colours instead of replacing pixels."""

    def __init__(self, image):
        self.image = image
        self.d = ImageDraw.Draw(image)

    def __getattr__(self, name):
        return getattr(self.d, name)

    @staticmethod
    def _translucent(kw):
        return any(isinstance(kw.get(k), (tuple, list)) and len(kw[k]) == 4 and kw[k][3] < 255 for k in ('fill', 'outline'))

    def _shape(self, name, xy, args, kw):
        if not self._translucent(kw):
            return getattr(self.d, name)(xy, *args, **kw)
        flat = [c for p in xy for c in p] if isinstance(xy[0], (tuple, list)) else list(xy)
        pad = int(kw.get('width', 1) or 1) + 2
        x0, y0 = int(min(flat[0::2])) - pad, int(min(flat[1::2])) - pad
        x1, y1 = int(max(flat[0::2])) + pad + 1, int(max(flat[1::2])) + pad + 1
        cx0, cy0, cx1, cy1 = max(0, x0), max(0, y0), min(self.image.width, x1), min(self.image.height, y1)
        if cx1 <= cx0 or cy1 <= cy0:
            return
        tmp = Image.new('RGBA', (cx1 - cx0, cy1 - cy0), (0, 0, 0, 0))
        pts = [v - (cx0 if i % 2 == 0 else cy0) for i, v in enumerate(flat)]
        getattr(ImageDraw.Draw(tmp), name)(pts, *args, **kw)
        self.image.alpha_composite(tmp, (cx0, cy0))

    def rectangle(self, xy, *a, **kw): self._shape('rectangle', xy, a, kw)
    def rounded_rectangle(self, xy, *a, **kw): self._shape('rounded_rectangle', xy, a, kw)
    def ellipse(self, xy, *a, **kw): self._shape('ellipse', xy, a, kw)
    def pieslice(self, xy, *a, **kw): self._shape('pieslice', xy, a, kw)
    def arc(self, xy, *a, **kw): self._shape('arc', xy, a, kw)
    def line(self, xy, *a, **kw): self._shape('line', xy, a, kw)
    def polygon(self, xy, *a, **kw): self._shape('polygon', xy, a, kw)


class ScaledDraw:
    """Draws in logical coordinates (plus an offset) onto a canvas that is s times larger."""

    def __init__(self, draw, s, image=None, off=(0, 0)):
        self.d, self.s, self.image, self.off = draw, s, image, off

    def _p(self, xy):
        flat = [c for p in xy for c in p] if isinstance(xy[0], (tuple, list)) else list(xy)
        return [(v + self.off[i % 2]) * self.s for i, v in enumerate(flat)]

    def _pts(self, pts):
        return [((x + self.off[0]) * self.s, (y + self.off[1]) * self.s) for x, y in pts]

    def _kw(self, kw):
        if 'width' in kw:
            kw['width'] = max(1, round(kw['width'] * self.s))
        if 'radius' in kw:
            kw['radius'] = kw['radius'] * self.s
        return kw

    def rectangle(self, xy, **kw): self.d.rectangle(self._p(xy), **self._kw(kw))
    def rounded_rectangle(self, xy, **kw): self.d.rounded_rectangle(self._p(xy), **self._kw(kw))
    def ellipse(self, xy, **kw): self.d.ellipse(self._p(xy), **self._kw(kw))
    def pieslice(self, xy, *a, **kw): self.d.pieslice(self._p(xy), *a, **self._kw(kw))
    def arc(self, xy, *a, **kw): self.d.arc(self._p(xy), *a, **self._kw(kw))

    def line(self, xy, round_caps=True, **kw):
        kw = self._kw(kw)
        pts = self._p(xy)
        self.d.line(pts, **kw)
        w = kw.get('width', 1)
        if round_caps and w > 3 * self.s:
            r = w / 2
            for i in (0, len(pts) - 2):
                self.d.ellipse((pts[i] - r, pts[i + 1] - r, pts[i] + r, pts[i + 1] + r), fill=kw.get('fill'))

    def polygon(self, pts, **kw):
        kw = self._kw(kw)
        self.d.polygon(self._pts(pts), **kw)
        if kw.get('outline'):
            self.d.line(self._pts(list(pts) + [pts[0]]), fill=kw['outline'], width=max(1, round(self.s)))

    def text(self, xy, text, font=None, **kw):
        self.d.text(((xy[0] + self.off[0]) * self.s, (xy[1] + self.off[1]) * self.s), text, font=scaled_font(font, self.s), **kw)

    def textbbox(self, xy, text, font=None, **kw):
        box = self.d.textbbox((xy[0] * self.s, xy[1] * self.s), text, font=scaled_font(font, self.s), **kw)
        return [v / self.s for v in box]

    def gradient(self, box, top, bottom, mask=None):
        """Vertical gradient fill of a logical box, optionally clipped by an 'L' mask the size of the box in pixels."""
        x0, y0, x1, y1 = [round((v + self.off[i % 2]) * self.s) for i, v in enumerate(box)]
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        g = ImageOps.colorize(Image.linear_gradient('L').resize((w, h), Image.BILINEAR), top, bottom)
        self.image.paste(g, (x0, y0), mask)


def paste_rotated(im, sprite, pivot, target, angle, cache=None, key=None):
    """Paste sprite rotated counter-clockwise by angle degrees about its pivot, with the pivot placed at target."""
    angle = round(angle * 4) / 4
    w, h = sprite.size
    rot = cache.get((key, angle)) if cache is not None and key else None
    if rot is None:
        rot = sprite.rotate(angle, resample=Image.BILINEAR, expand=True)
        if cache is not None and key:
            if len(cache) > 800:
                cache.clear()
            cache[(key, angle)] = rot
    a = math.radians(angle)
    vx, vy = pivot[0] - w / 2, pivot[1] - h / 2
    cx = target[0] - (vx * math.cos(a) + vy * math.sin(a))
    cy = target[1] - (-vx * math.sin(a) + vy * math.cos(a))
    pos = (round(cx - rot.width / 2), round(cy - rot.height / 2))
    safe_composite(im, rot, pos)


def safe_composite(dst, src, pos):
    """Alpha-composite src onto dst at pos, clipping anything outside dst. dst may be RGB or RGBA."""
    x, y = pos
    l, t = max(0, -x), max(0, -y)
    r, b = min(src.width, dst.width - x), min(src.height, dst.height - y)
    if r <= l or b <= t:
        return
    if (l, t, r, b) != (0, 0, src.width, src.height):
        src = src.crop((l, t, r, b))
    x, y = x + l, y + t
    if dst.mode == 'RGBA':
        dst.alpha_composite(src, (x, y))
    else:
        dst.paste(src, (x, y), src)
