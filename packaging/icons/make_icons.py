"""Generate the application icons (multi-size .ico + 256 px .png) with Pillow.

    python packaging/icons/make_icons.py        -> packaging/icons/{examiner,processor,setup}.{ico,png}

Examiner: magnifier over a document on blue.  Processor: gear over stacked layers on teal.
Setup (installer): stacked layers on slate.  Drawn at 1024 px and downsampled per size for crisp edges.
"""
from __future__ import annotations

import math
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
S = 1024
WHITE = (255, 255, 255, 255)


def _gradient(top, bottom):
    g = Image.new("RGBA", (S, S))
    d = ImageDraw.Draw(g)
    for y in range(S):
        t = y / (S - 1)
        d.line([(0, y), (S, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,))
    return g


def _tile(top, bottom):
    """Rounded square with a vertical gradient and a subtle inner highlight."""
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([40, 40, S - 40, S - 40], radius=200, fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(_gradient(top, bottom), (0, 0), mask)
    hl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(hl).rounded_rectangle([40, 40, S - 40, S - 40], radius=200, outline=(255, 255, 255, 60), width=10)
    return Image.alpha_composite(img, hl)


def _layers(d, cx, cy, w, h, gap, width, fill=None, outline=WHITE):
    """Three stacked isometric layers (evidence / data stack)."""
    for i in (2, 1, 0):
        y = cy + (i - 1) * gap
        pts = [(cx, y - h / 2), (cx + w / 2, y), (cx, y + h / 2), (cx - w / 2, y)]
        d.polygon(pts, fill=fill[i] if fill else None)
        d.line(pts + [pts[0]], fill=outline, width=width, joint="curve")


def _gear(d, cx, cy, r_out, r_in, teeth, hole, fill, bg):
    pts = []
    n = teeth * 4
    for k in range(n):
        a = 2 * math.pi * k / n - math.pi / 2
        r = r_out if (k % 4) in (0, 1) else r_in
        # widen tooth tips slightly by offsetting angles
        off = (math.pi / n) * (0.35 if (k % 4) in (0, 1) else -0.35) * (1 if k % 2 == 0 else -1)
        pts.append((cx + r * math.cos(a + off), cy + r * math.sin(a + off)))
    d.polygon(pts, fill=fill)
    d.ellipse([cx - hole, cy - hole, cx + hole, cy + hole], fill=bg)


def examiner():
    img = _tile((59, 130, 246), (29, 78, 216))
    d = ImageDraw.Draw(img)
    # document
    d.rounded_rectangle([250, 190, 640, 700], radius=40, fill=(255, 255, 255, 235))
    for i, y in enumerate((300, 380, 460, 540)):
        d.rounded_rectangle([310, y, 580 - (90 if i == 3 else 0), y + 34], radius=17, fill=(147, 197, 253, 255))
    # magnifier
    cx, cy, r = 600, 560, 190
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(219, 234, 254, 255))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=WHITE, width=70)
    a = math.radians(45)
    x0, y0 = cx + (r + 20) * math.cos(a), cy + (r + 20) * math.sin(a)
    d.line([(x0, y0), (x0 + 140, y0 + 140)], fill=WHITE, width=110)
    d.ellipse([x0 + 140 - 55, y0 + 140 - 55, x0 + 140 + 55, y0 + 140 + 55], fill=WHITE)
    return img


def processor():
    img = _tile((20, 184, 166), (15, 118, 110))
    d = ImageDraw.Draw(img)
    _layers(d, 430, 560, 560, 300, 120, 44,
            fill=[(110, 212, 200, 255), (160, 228, 220, 255), (222, 246, 243, 255)])
    _gear(d, 690, 330, 210, 160, 8, 70, WHITE, (17, 150, 138, 255))
    return img


def setup():
    img = _tile((71, 85, 105), (30, 41, 59))
    d = ImageDraw.Draw(img)
    _layers(d, 512, 540, 600, 320, 130, 48,
            fill=[(51, 140, 237, 255), (20, 184, 166, 255), (255, 255, 255, 230)])
    return img


def save(img: Image.Image, name: str):
    frames = [img.resize((s, s), Image.Resampling.LANCZOS) for s in SIZES]
    big = frames[-1]
    big.save(os.path.join(HERE, name + ".ico"), format="ICO", sizes=[(s, s) for s in SIZES],
             append_images=frames[:-1])
    big.save(os.path.join(HERE, name + ".png"))


def main():
    for name, fn in (("examiner", examiner), ("processor", processor), ("setup", setup)):
        save(fn(), name)
        print("wrote", os.path.join(HERE, name + ".ico"))


if __name__ == "__main__":
    main()
