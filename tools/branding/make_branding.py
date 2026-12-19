"""Arcanix MIRA branding: app icons, brand mark and launch splash images, drawn with Pillow (reproducible).

    python tools/branding/make_branding.py          -> packaging/branding/*  (+ legacy copies in packaging/icons/)

Outputs (packaging/branding/):
    mira-process.ico / .png       "PR" tile, MIRA Process (teal accent)      .ico: 16 24 32 48 64 128 256, .png: 512
    mira-examine.ico / .png       "EX" tile, MIRA Examine (amber accent)
    mira-setup.ico / .png         brand mark on a tile (installer / updater / uninstaller)
    arcanix-mira-mark.png / .svg  brand mark (hexagon "lens"), transparent background
    tile-process.svg / tile-examine.svg   vector tiles (web favicons, UI)
    splash-process.png / @2x      launch splash 600x440 (1x) and 1200x880 (2x)
    splash-examine.png / @2x
Legacy copies, so existing shortcuts / build steps that point at the old paths keep their icons:
    packaging/icons/processor.ico, examiner.ico, setup.ico

Visual identity (our own; deliberately unlike other vendors' trade dress): deep indigo -> near-black background,
flat-top hexagon tile with a rounded outline, two-letter code, accent "cursor" bar under the letters; teal for
Process, amber for Examine. Font: Manrope (SIL OFL 1.1, bundled in web/src/ui/fonts with its licence).
The splash images carry no version number (it is drawn at run time), so they never go stale.
Deterministic: same Pillow + font -> byte-identical PNGs (no timestamps or metadata are written).
"""
from __future__ import annotations

import math
import os
import shutil

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "packaging", "branding")
LEGACY = os.path.join(ROOT, "packaging", "icons")
FONT = os.path.join(ROOT, "web", "src", "ui", "fonts", "manrope-latin-wght-normal.woff2")
FONT_FALLBACK = os.path.join(ROOT, "analyser", "features", "report_render", "fonts", "NotoSans-Bold.ttf")

# ------------------------------------------------------------------ palette
INDIGO_TOP = (43, 37, 99)        # #2B2563
INDIGO_BOTTOM = (14, 12, 31)     # #0E0C1F
BG_A = (30, 26, 74)              # splash gradient start  #1E1A4A
BG_B = (7, 7, 14)                # splash gradient end    #07070E
WHITE = (244, 245, 250)
MUTED = (154, 160, 184)
MIRA_FULL = "Multi-source Investigation & Review Analyzer"
TEAL = (45, 212, 191)            # #2DD4BF  MIRA Process
AMBER = (245, 184, 61)           # #F5B83D  MIRA Examine
APPS = {
    "process": {"code": "PR", "label": "Process", "accent": TEAL, "legacy": "processor",
                "tagline": "Create cases \u00b7 process evidence"},
    "examine": {"code": "EX", "label": "Examine", "accent": AMBER, "legacy": "examiner",
                "tagline": "Review \u00b7 search \u00b7 report"},
}
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]
SS = 8                            # supersampling factor


def hexcol(c) -> str:
    return "#%02X%02X%02X" % tuple(c[:3])


def font(size: float, weight: int = 800) -> ImageFont.FreeTypeFont:
    try:
        f = ImageFont.truetype(FONT, max(1, int(round(size))))
        try:
            f.set_variation_by_axes([weight])
        except (OSError, AttributeError):
            pass
        return f
    except OSError:
        return ImageFont.truetype(FONT_FALLBACK, max(1, int(round(size))))


# ------------------------------------------------------------------ geometry
def hexagon(cx: float, cy: float, r: float, rot: float = 0.0) -> list[tuple[float, float]]:
    """Flat-top hexagon (vertices at 0, 60, ... degrees)."""
    return [(cx + r * math.cos(math.radians(60 * i + rot)), cy + r * math.sin(math.radians(60 * i + rot)))
            for i in range(6)]


def rounded(points: list[tuple[float, float]], radius: float, steps: int = 10) -> list[tuple[float, float]]:
    """Polygon with circular-arc corners (radius measured along the edges)."""
    out = []
    n = len(points)
    for i in range(n):
        p0, p1, p2 = points[i - 1], points[i], points[(i + 1) % n]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        d = min(radius, l1 / 2, l2 / 2)
        a = (p1[0] + v1[0] / l1 * d, p1[1] + v1[1] / l1 * d)
        b = (p1[0] + v2[0] / l2 * d, p1[1] + v2[1] / l2 * d)
        for k in range(steps + 1):     # quadratic Bezier a -> p1 -> b (close to an arc, cheap and smooth)
            t = k / steps
            out.append(((1 - t) ** 2 * a[0] + 2 * (1 - t) * t * p1[0] + t * t * b[0],
                        (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * p1[1] + t * t * b[1]))
    return out


def gradient(size: tuple[int, int], c1, c2, diagonal: bool = False) -> Image.Image:
    w, h = size
    small = Image.new("RGB", (256, 256))
    px = small.load()
    for y in range(256):
        for x in range(256):
            t = ((x + y) / 510) if diagonal else (y / 255)
            px[x, y] = tuple(int(round(c1[i] + (c2[i] - c1[i]) * t)) for i in range(3))
    return small.resize((w, h), Image.BICUBIC).convert("RGBA")


def text_center(draw: ImageDraw.ImageDraw, xy, text: str, f, fill, tracking: float = 0.0):
    """Draw text centred on xy (ink box), with optional letter tracking in px."""
    widths = [draw.textlength(ch, font=f) for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    box = draw.textbbox((0, 0), text, font=f, anchor="ls")
    top, bottom = box[1], box[3]
    x = xy[0] - total / 2
    y = xy[1] - (top + bottom) / 2
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=f, fill=fill, anchor="ls")
        x += w + tracking


def text_tracked(draw, xy, text, f, fill, tracking=0.0, anchor="ls"):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=f, fill=fill, anchor=anchor)
        x += draw.textlength(ch, font=f) + tracking
    return x


# ------------------------------------------------------------------ tiles / icons
def tile(size: int, code: str | None, accent, mark: bool = False) -> Image.Image:
    """One icon tile at its final pixel size (drawn supersampled, then reduced)."""
    S = size * SS
    small = size <= 24
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    r = S * 0.49
    cy = S / 2
    outline = rounded(hexagon(S / 2, cy, r), S * 0.09)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).polygon(outline, fill=255)
    img.paste(gradient((S, S), INDIGO_TOP, INDIGO_BOTTOM), (0, 0), mask)
    # accent outline: stroke = outer hexagon minus inset hexagon
    sw = S * (0.075 if small else 0.045)
    inner = rounded(hexagon(S / 2, cy, r - sw * 1.18), S * 0.07)
    ring = Image.new("L", (S, S), 0)
    rd = ImageDraw.Draw(ring)
    rd.polygon(outline, fill=255)
    rd.polygon(inner, fill=0)
    img.paste(Image.new("RGBA", (S, S), accent + (255,)), (0, 0), ring)
    d = ImageDraw.Draw(img)
    if mark:
        draw_mark(img, S / 2, cy, S * 0.30, inner_only=False)
    elif code:
        fs = S * (0.44 if small else 0.33)
        cy_text = cy - (0 if small else S * 0.035)
        text_center(d, (S / 2, cy_text), code, font(fs, 800), WHITE + (255,), tracking=S * (0.0 if small else 0.01))
        if not small:   # accent "cursor" bar under the letters
            bw, bh = S * 0.30, S * 0.042
            by = cy + S * 0.17
            d.rounded_rectangle([S / 2 - bw / 2, by, S / 2 + bw / 2, by + bh], radius=bh / 2, fill=accent + (255,))
    return img.resize((size, size), Image.LANCZOS)


def draw_mark(img: Image.Image, cx: float, cy: float, r: float, inner_only: bool = False):
    """Brand mark: hexagon 'lens' - teal outer ring, amber pupil (pointy-top hexagon), notch gap at the right."""
    S = img.size[0]
    sw = r * 0.22
    ring = Image.new("L", img.size, 0)
    rd = ImageDraw.Draw(ring)
    rd.polygon(rounded(hexagon(cx, cy, r), r * 0.18), fill=255)
    rd.polygon(rounded(hexagon(cx, cy, r - sw), r * 0.12), fill=0)
    # notch: a gap in the ring on the right-hand vertex - the "aperture"
    rd.polygon([(cx + r * 0.62, cy - sw * 0.55), (cx + r * 1.2, cy - sw * 0.55), (cx + r * 1.2, cy + sw * 0.55),
                (cx + r * 0.62, cy + sw * 0.55)], fill=0)
    img.paste(gradient(img.size, TEAL, (34, 170, 200), diagonal=True), (0, 0), ring)
    pupil = Image.new("L", img.size, 0)
    ImageDraw.Draw(pupil).polygon(rounded(hexagon(cx, cy, r * 0.40, rot=30), r * 0.06), fill=255)
    img.paste(Image.new("RGBA", img.size, AMBER + (255,)), (0, 0), pupil)
    del S


def brand_mark(size: int) -> Image.Image:
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw_mark(img, S / 2, S / 2, S * 0.46)
    return img.resize((size, size), Image.LANCZOS)


def save_png(img: Image.Image, path: str):
    img.save(path, format="PNG", optimize=True)
    print("wrote", os.path.relpath(path, ROOT), f"({os.path.getsize(path) // 1024} KB)")


def save_ico(render, path: str):
    """Multi-size .ico, each size rendered natively (small sizes get their own, bolder layout)."""
    frames = {s: render(s) for s in ICO_SIZES}
    big = frames[256]
    big.save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES],
             append_images=[frames[s] for s in ICO_SIZES if s != 256])
    print("wrote", os.path.relpath(path, ROOT), f"({os.path.getsize(path) // 1024} KB)")


# ------------------------------------------------------------------ SVG (vector twins of the PNGs)
def _pts(points) -> str:
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in points)


def tile_svg(code: str, accent) -> str:
    S = 64
    outer = rounded(hexagon(S / 2, S / 2, S * 0.49), S * 0.09, steps=6)
    inner = rounded(hexagon(S / 2, S / 2, S * 0.49 - S * 0.045 * 1.18), S * 0.07, steps=6)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{hexcol(INDIGO_TOP)}"/>'
            f'<stop offset="1" stop-color="{hexcol(INDIGO_BOTTOM)}"/></linearGradient></defs>'
            f'<polygon points="{_pts(outer)}" fill="{hexcol(accent)}"/>'
            f'<polygon points="{_pts(inner)}" fill="url(#g)"/>'
            f'<text x="32" y="37.5" text-anchor="middle" font-family="Manrope, \'Segoe UI\', Arial, sans-serif" '
            f'font-weight="800" font-size="21" letter-spacing="0.6" fill="{hexcol(WHITE)}">{code}</text>'
            f'<rect x="22.4" y="42.9" width="19.2" height="2.7" rx="1.35" fill="{hexcol(accent)}"/></svg>\n')


def mark_svg() -> str:
    S, r = 64, 64 * 0.46
    cx = cy = S / 2
    sw = r * 0.22
    outer = rounded(hexagon(cx, cy, r), r * 0.18, steps=6)
    inner = rounded(hexagon(cx, cy, r - sw), r * 0.12, steps=6)
    pupil = rounded(hexagon(cx, cy, r * 0.40, rot=30), r * 0.06, steps=6)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}">'
            f'<defs><linearGradient id="t" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{hexcol(TEAL)}"/>'
            f'<stop offset="1" stop-color="#22AAC8"/></linearGradient>'
            f'<mask id="m"><rect width="{S}" height="{S}" fill="white"/>'
            f'<rect x="{cx + r * 0.62:.2f}" y="{cy - sw * 0.55:.2f}" width="{r * 0.6:.2f}" height="{sw * 1.1:.2f}" fill="black"/></mask></defs>'
            f'<path fill-rule="evenodd" mask="url(#m)" fill="url(#t)" d="M{_pts(outer)}Z M{_pts(inner)}Z"/>'
            f'<polygon points="{_pts(pupil)}" fill="{hexcol(AMBER)}"/></svg>\n')


# ------------------------------------------------------------------ splash
def splash(kind: str, scale: int) -> Image.Image:
    """600x440 (x scale) launch splash: wordmark ARCANIX / MIRA, divider, tile + app name, footer.
    The band y 352..392 (1x) is left empty for the run-time status text / progress bar."""
    app = APPS[kind]
    W, H = 600 * scale, 440 * scale
    k = scale
    img = gradient((W, H), BG_A, BG_B, diagonal=True)
    # ghost hexagon watermark, bottom right (cropped by the edge)
    ghost = Image.new("L", (W, H), 0)
    gd = ImageDraw.Draw(ghost)
    gr = 210 * k
    gd.polygon(rounded(hexagon(W - 40 * k, H + 10 * k, gr), 30 * k), fill=10)
    gd.polygon(rounded(hexagon(W - 40 * k, H + 10 * k, gr - 30 * k), 24 * k), fill=0)
    img.paste(Image.new("RGBA", (W, H), WHITE + (255,)), (0, 0), ghost)
    d = ImageDraw.Draw(img)
    x0 = 48 * k
    # brand mark + wordmark
    mark = brand_mark(30 * k)
    img.alpha_composite(mark, (x0, 44 * k))
    text_tracked(d, (x0 + 42 * k, 66 * k), "ARCANIX", font(17 * k, 700), (201, 204, 224, 255), tracking=5.2 * k)
    text_tracked(d, (x0 - 3 * k, 160 * k), "MIRA", font(92 * k, 800), WHITE + (255,), tracking=3 * k)
    # MIRA full form, between the wordmark and the divider
    text_tracked(d, (x0, 183 * k), MIRA_FULL, font(12.5 * k, 600), (201, 204, 224, 255), tracking=0.6 * k)
    # divider: hairline + accent segment
    yd = 196 * k
    hair = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(hair).rectangle([x0, yd, W - x0, yd + max(1, k) - 1], fill=(255, 255, 255, 52))
    img.alpha_composite(hair)
    d.rectangle([x0, yd - k, x0 + 56 * k, yd + k], fill=app["accent"] + (255,))
    # tile + app name
    ts = 92 * k
    t = tile(ts, app["code"], app["accent"])
    ty = 228 * k
    img.alpha_composite(t, (x0 - 3 * k, ty))
    d.text((x0 + ts + 18 * k, ty + 50 * k), app["label"], font=font(38 * k, 700), fill=WHITE + (255,), anchor="ls")
    d.text((x0 + ts + 20 * k, ty + 76 * k), app["tagline"], font=font(14 * k, 500), fill=MUTED + (255,), anchor="ls")
    # footer
    d.text((x0, H - 28 * k), "\u00a9 Arcanix", font=font(12 * k, 600), fill=MUTED + (255,), anchor="ls")
    return img.convert("RGB")


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(LEGACY, exist_ok=True)
    for kind, app in APPS.items():
        render = (lambda s, a=app: tile(s, a["code"], a["accent"]))
        ico = os.path.join(OUT, f"mira-{kind}.ico")
        save_ico(render, ico)
        save_png(render(512), os.path.join(OUT, f"mira-{kind}.png"))
        shutil.copyfile(ico, os.path.join(LEGACY, app["legacy"] + ".ico"))
        with open(os.path.join(OUT, f"tile-{kind}.svg"), "w", encoding="utf-8", newline="\n") as f:
            f.write(tile_svg(app["code"], app["accent"]))
        save_png(splash(kind, 1), os.path.join(OUT, f"splash-{kind}.png"))
        save_png(splash(kind, 2), os.path.join(OUT, f"splash-{kind}@2x.png"))
    setup = (lambda s: tile(s, None, TEAL, mark=True))
    save_ico(setup, os.path.join(OUT, "mira-setup.ico"))
    save_png(setup(512), os.path.join(OUT, "mira-setup.png"))
    shutil.copyfile(os.path.join(OUT, "mira-setup.ico"), os.path.join(LEGACY, "setup.ico"))
    save_png(brand_mark(512), os.path.join(OUT, "arcanix-mira-mark.png"))
    with open(os.path.join(OUT, "arcanix-mira-mark.svg"), "w", encoding="utf-8", newline="\n") as f:
        f.write(mark_svg())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
