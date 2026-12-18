"""Picture intelligence (offline): perceptual fingerprints, picture-kind heuristics, QR finder detection,
and OPTIONAL small ONNX models (content tags, face detection).

Everything in the core path is Pillow + pure Python (no numpy), safe inside ingest worker processes.

Fingerprint (``fingerprint(im)``), all DERIVED from the decoded pixels, never from the file bytes:
  * ``phash``   64-bit DCT perceptual hash (32x32 luminance, low 8x8 frequencies vs their median)
  * ``dhash``   64-bit horizontal gradient hash (9x8 luminance)
  * ``phash_c1`` / ``phash_c2`` pHash of the central 90 % / 80 % (lets slightly cropped copies match)
  * ``hist``    64-bin RGB histogram signature (4x4x4), one byte per bin (hex)
  * ``feats``   measurements used by ``classify`` (flat areas, colour count, text-line structure ...)

Hashes are compared by Hamming distance (0..64). Typical: re-encode/resize 0-4, brightness/contrast 0-8,
unrelated pictures ~32. This is NOT a cryptographic identity: a match is an investigative lead that must be
verified by eye.

``classify(feats, ctx)`` -> (category, confidence, reasons). Categories: photo, screenshot, document, graphic,
meme, other. Rule based and transparent: every decision carries the rules that fired.

Optional AI (needs ``onnxruntime`` + ``numpy`` and model files, see ``MODELS``): ``ai_tags(im)`` (ImageNet
classifier, only investigative classes are reported) and ``detect_faces(im)`` (face boxes, no recognition).
Models are looked up in ``$ANALYSER_MODELS``, ``<repo>/tools/models`` and ``%LOCALAPPDATA%/CaseAnalyser/models``.
``python -m analyser.extract.picture_intel fetch-models [dir]`` downloads them (sha256 pinned).
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import sys
from typing import Optional

ALGO = 1                      # bump when the fingerprint definition changes (stored per row)
WORK_PX = 384                 # working size (longest side) for feature measurements
LINES_PX = 1100               # size used to look for rows of text
CROP_KEEPS = (0.90, 0.80)     # central parts hashed into phash_c1 / phash_c2 (slightly cropped copies)

CATEGORIES = ("photo", "screenshot", "document", "graphic", "meme", "other")
CATEGORY_LABEL = {"photo": "Photo", "screenshot": "Screenshot", "document": "Document / scan",
                  "graphic": "Graphic / logo / icon", "meme": "Text on image", "other": "Unclassified"}
METHOD = f"heuristic-v{ALGO}"

_COS = [[math.cos((2 * x + 1) * u * math.pi / 64.0) for x in range(32)] for u in range(8)]

# common screen sizes (short side, long side) - desktop and phone/tablet
_SCREENS = {(768, 1366), (1080, 1920), (900, 1440), (900, 1600), (1440, 2560), (800, 1280), (1024, 1280),
            (768, 1024), (720, 1280), (1050, 1680), (1200, 1920), (2160, 3840), (1600, 2560), (1800, 2880),
            (864, 1536), (1080, 2340), (1080, 2400), (1080, 2160), (1080, 2220), (1080, 2280), (1080, 2408),
            (1080, 2460), (720, 1520), (720, 1600), (720, 1560), (1440, 2960), (1440, 3040), (1440, 3200),
            (1440, 3120), (750, 1334), (1125, 2436), (828, 1792), (1242, 2688), (1170, 2532), (1284, 2778),
            (1179, 2556), (1290, 2796), (640, 1136), (1242, 2208), (1536, 2048), (1668, 2224), (1668, 2388),
            (2048, 2732), (1620, 2160), (1640, 2360), (1206, 2622), (1320, 2868), (1220, 2712), (1260, 2800),
            (1344, 2992), (1008, 2244), (1080, 2520), (1080, 2640), (1200, 2000), (1600, 2560)}


# ===================================================================== fingerprint
def _rgb(im):
    """First frame as an orientation-corrected RGB image (transparency flattened on white)."""
    from PIL import Image, ImageOps
    try:
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
    except Exception:
        pass
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    if alpha:
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg, rgba.split()[-1]
    if im.mode != "RGB":
        im = im.convert("RGB")
    return im, None


def _phash_of(gray32) -> int:
    px = gray32.tobytes()
    # rows -> 8 horizontal frequencies; then 8 vertical frequencies of those
    tmp = [[0.0] * 32 for _ in range(8)]          # tmp[u][y]
    for y in range(32):
        row = px[y * 32:(y + 1) * 32]
        for u in range(8):
            c = _COS[u]
            s = 0.0
            for x in range(32):
                s += row[x] * c[x]
            tmp[u][y] = s
    vals = []
    for v in range(8):
        cv = _COS[v]
        for u in range(8):
            t = tmp[u]
            s = 0.0
            for y in range(32):
                s += t[y] * cv[y]
            vals.append(s)
    rest = sorted(vals[1:])                         # median without the DC term
    med = (rest[31] + rest[32]) / 2.0 if len(rest) % 2 == 0 else rest[31]
    h = 0
    for s in vals:
        h = (h << 1) | (1 if s > med else 0)
    return h


def phash(im) -> int:
    from PIL import Image
    g = im.convert("L").resize((32, 32), Image.LANCZOS, reducing_gap=2.0)
    return _phash_of(g)


def dhash(im) -> int:
    from PIL import Image
    px = im.convert("L").resize((9, 8), Image.LANCZOS, reducing_gap=2.0).tobytes()
    h = 0
    for y in range(8):
        o = y * 9
        for x in range(8):
            h = (h << 1) | (1 if px[o + x] > px[o + x + 1] else 0)
    return h


def _center(im, keep: float):
    w, h = im.size
    dx, dy = int(round(w * (1 - keep) / 2)), int(round(h * (1 - keep) / 2))
    if w - 2 * dx < 8 or h - 2 * dy < 8:
        return im
    return im.crop((dx, dy, w - dx, h - dy))


def colour_hist(im) -> bytes:
    """4x4x4 RGB histogram, sqrt-scaled to one byte per bin (sum of squares ~ 255^2)."""
    from PIL import Image
    from PIL import ImageChops
    small = im if max(im.size) <= 128 else im.resize((96, 96), Image.BILINEAR, reducing_gap=2.0)
    r, g, b = small.convert("RGB").split()
    idx = ImageChops.add(ImageChops.add(r.point(lambda v: (v >> 6) << 4), g.point(lambda v: (v >> 6) << 2)),
                         b.point(lambda v: v >> 6))
    bins = idx.histogram()[:64]
    n = small.size[0] * small.size[1]
    return bytes(min(255, int(round(255.0 * math.sqrt(b / n)))) for b in bins)


def hist_similarity(a: bytes, b: bytes) -> float:
    """Bhattacharyya coefficient of two signatures, 0..1 (1 = same colour distribution)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    return min(1.0, sum(x * y for x, y in zip(a, b)) / 65025.0)


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def match_distance(a: dict, b: dict) -> tuple[int, str]:
    """Best pHash distance between two fingerprints (hex fields) and how it was found:
    'whole' (picture vs picture) or 'crop' (one picture vs the central 90 % / 80 % of the other)."""
    pa, pb = int(a["phash"], 16), int(b["phash"], 16)
    best, kind = (pa ^ pb).bit_count(), "whole"
    for k in ("phash_c1", "phash_c2"):
        for x, y in ((pa, b.get(k)), (pb, a.get(k))):
            if y:
                d = (x ^ int(y, 16)).bit_count()
                if d < best:
                    best, kind = d, "crop"
    return best, kind


def hex64(v: int) -> str:
    return f"{v & 0xFFFFFFFFFFFFFFFF:016x}"


def fingerprint(im, with_features: bool = True, orig_size: tuple | None = None, info: dict | None = None) -> dict:
    """Fingerprint a PIL image. ``orig_size`` = pixel size of the original when ``im`` was decoded reduced
    (JPEG draft mode); ``info`` = extra facts for the features (format, camera ...)."""
    from PIL import Image
    rgb, alpha = _rgb(im)
    w0, h0 = orig_size or rgb.size
    if rgb.size[0] < 1 or rgb.size[1] < 1:
        raise ValueError("empty image")
    work = rgb
    if max(rgb.size) > WORK_PX:
        work = rgb.copy()
        work.thumbnail((WORK_PX, WORK_PX), Image.BOX)
    gray = work.convert("L")
    out = {
        "algo": ALGO,
        "phash": hex64(_phash_of(gray.resize((32, 32), Image.LANCZOS))),
        "dhash": hex64(dhash(gray)),
        "phash_c1": hex64(phash(_center(gray, CROP_KEEPS[0]))),
        "phash_c2": hex64(phash(_center(gray, CROP_KEEPS[1]))),
        "hist": colour_hist(work).hex(),
        "width": int(w0), "height": int(h0),
    }
    if with_features:
        try:
            hi = None
            if max(rgb.size) > WORK_PX * 1.5:                 # text rows need more resolution than the hashes
                hi = rgb.convert("L")
                if max(hi.size) > LINES_PX:
                    hi.thumbnail((LINES_PX, LINES_PX), Image.BOX)
            out["feats"] = features(work, gray, (w0, h0), alpha, info or {}, hi)
        except Exception as e:  # features are best effort; the hashes stand on their own
            out["feats"] = {"error": type(e).__name__}
    return out


def fingerprint_bytes(data: bytes, with_features: bool = True) -> dict:
    """Fingerprint an encoded picture (used by the backfill job and search-by-image)."""
    import io
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 300_000_000
    im = Image.open(io.BytesIO(data))
    size = im.size
    info = _info_of(im)
    if im.format == "JPEG":
        try:
            im.draft("RGB", (512, 512))       # same reduced decode as the ingest thumbnail step (media.py)
        except Exception:
            pass
    try:
        from PIL import ImageOps  # orientation swaps the reported size
        if (im.getexif().get(0x0112) or 1) in (5, 6, 7, 8):
            size = (size[1], size[0])
    except Exception:
        pass
    return fingerprint(im, with_features, orig_size=size, info=info)


def _info_of(im) -> dict:
    info = {"format": im.format, "mode": im.mode}
    try:
        ex = im.getexif()
        if ex.get(0x010F) or ex.get(0x0110):
            info["camera"] = True
        if ex.get(0x0131):
            info["software"] = str(ex.get(0x0131))[:80]
    except Exception:
        pass
    try:
        dpi = im.info.get("dpi")
        if dpi and float(dpi[0]) > 1:
            info["dpi"] = round(float(dpi[0]))
    except Exception:
        pass
    return info


def fingerprint_meta(im, meta: dict) -> Optional[dict]:
    """Ingest hook (analyser/extract/media.py): ``im`` is the already opened picture (possibly draft-decoded),
    ``meta`` the item meta being built (width/height/format/exif). Never raises."""
    try:
        exif = meta.get("exif") or {}
        info = {"format": meta.get("format"), "mode": meta.get("mode")}
        if exif.get("Make") or exif.get("Model"):
            info["camera"] = True
        if exif.get("Software"):
            info["software"] = str(exif["Software"])[:80]
        try:
            dpi = (im.info or {}).get("dpi")
            if dpi and float(dpi[0]) > 1:
                info["dpi"] = round(float(dpi[0]))
        except Exception:
            pass
        w, h = meta.get("width") or im.size[0], meta.get("height") or im.size[1]
        if exif.get("Orientation") in (5, 6, 7, 8):
            w, h = h, w
        return fingerprint(im, True, orig_size=(w, h), info=info)
    except Exception:
        return None


# ===================================================================== features
def _frac(hist, lo, hi, n):
    return sum(hist[lo:hi]) / float(n or 1)


def _morph(im, r: int, op):
    """Separable min/max filter of radius r (much faster than ImageFilter rank filters)."""
    from PIL import ImageChops
    out = im
    for k in range(1, r + 1):
        out = op(out, op(ImageChops.offset(im, k, 0), ImageChops.offset(im, -k, 0)))
    im2 = out
    for k in range(1, r + 1):
        out = op(out, op(ImageChops.offset(im2, 0, k), ImageChops.offset(im2, 0, -k)))
    return out


def _band_stats(gray, flatmask, ink, box):
    from PIL import ImageStat
    n = max(1, (box[2] - box[0]) * (box[3] - box[1]))
    f = ImageStat.Stat(flatmask.crop(box)).sum[0] / 255.0 / n
    i = ImageStat.Stat(ink.crop(box)).sum[0] / 255.0 / n
    return round(f, 4), round(i, 4)


def features(work, gray, orig_size, alpha=None, info: dict | None = None, hires=None) -> dict:
    """Cheap, C-speed measurements on the working image (<= WORK_PX). All values are fractions 0..1 unless noted."""
    from PIL import Image, ImageChops, ImageStat
    info = info or {}
    w, h = work.size
    n = w * h
    f: dict = {"w": int(orig_size[0]), "h": int(orig_size[1])}
    for k in ("format", "camera", "software", "dpi"):
        if info.get(k):
            f[k] = info[k]
    if alpha is not None:
        try:
            ah = alpha.histogram()
            f["transparent"] = round(sum(ah[:16]) / float(sum(ah) or 1), 4)
        except Exception:
            pass
    # --- flatness: pixels identical to their right AND lower neighbour, then eroded (inside flat 5x5 areas)
    dx = ImageChops.difference(work, ImageChops.offset(work, -1, 0)).convert("L")
    dy = ImageChops.difference(work, ImageChops.offset(work, 0, -1)).convert("L")
    d = ImageChops.lighter(dx, dy)
    dh = d.histogram()
    f["eq"] = round(dh[0] / n, 4)                                   # exactly equal neighbours
    f["smooth"] = round(sum(dh[:4]) / n, 4)                         # nearly equal (JPEG tolerant)
    f["edges"] = round(sum(dh[48:]) / n, 4)                         # strong local contrast
    flat = d.point(lambda v: 255 if v <= 1 else 0)
    flat = _morph(flat, 2, ImageChops.darker)
    f["flat"] = round(ImageStat.Stat(flat).sum[0] / 255.0 / n, 4)
    # --- tone
    gh = gray.histogram()
    f["bright"] = round(_frac(gh, 200, 256, n), 4)
    f["dark"] = round(_frac(gh, 0, 60, n), 4)
    f["white"] = round(_frac(gh, 240, 256, n), 4)
    f["black"] = round(_frac(gh, 0, 20, n), 4)
    st = ImageStat.Stat(gray)
    f["mean"] = round(st.mean[0], 1)
    f["std"] = round(st.stddev[0], 1)
    sat = work.convert("HSV").split()[1]
    sh = sat.histogram()
    f["sat"] = round(ImageStat.Stat(sat).mean[0] / 255.0, 4)
    f["grey_px"] = round(_frac(sh, 0, 30, n), 4)                    # near-neutral pixels
    # --- colours (5 bits per channel on a coarse sample)
    small = work.resize((64, 64), Image.NEAREST).point(lambda v: v & 0xF8)
    cols = small.getcolors(4096) or []
    cols.sort(reverse=True)
    f["colours"] = len(cols)
    f["top1"] = round(cols[0][0] / 4096.0, 4) if cols else 0.0
    f["top4"] = round(sum(c for c, _ in cols[:4]) / 4096.0, 4)
    bg = cols[0][1] if cols else (255, 255, 255)
    bgl = int(0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2])
    f["bg"] = bgl
    # --- "ink": pixels clearly different from the dominant (background) tone -> text line structure
    ink = gray.point(lambda v: 255 if abs(v - bgl) > 70 else 0)
    f["ink"] = round(ImageStat.Stat(ink).sum[0] / 255.0 / n, 4)
    src = hires if hires is not None else gray
    hh = src.size[1]
    ink_hi = ink if hires is None else src.point(lambda v: 255 if abs(v - bgl) > 70 else 0)
    if hires is not None:
        f["ink"] = round(max(f["ink"], ImageStat.Stat(ink_hi).sum[0] / 255.0 / (src.size[0] * hh)), 4)
    rows = ink_hi.resize((1, hh), Image.BOX).tobytes()
    lines, in_line, run, heights = 0, False, 0, []
    for v in rows + b"\x00":
        on = v > 4                                                   # > 1.5 % of the row is ink
        if on:
            run += 1
            in_line = True
        elif in_line:
            if 2 <= run <= max(6, hh // 8):
                lines += 1
                heights.append(run)
            in_line, run = False, 0
    f["lines"] = lines
    if heights:
        heights.sort()
        med = heights[len(heights) // 2]
        f["line_reg"] = round(sum(1 for x in heights if abs(x - med) <= max(1, med // 3)) / len(heights), 3)
    # --- bands (top / middle / bottom): flat area + ink; outlined caption text (white glyphs on black outline)
    t, b = max(2, int(h * 0.22)), h - max(2, int(h * 0.22))
    f["top"] = _band_stats(gray, flat, ink, (0, 0, w, t))
    f["mid"] = _band_stats(gray, flat, ink, (0, t, w, b))
    f["bot"] = _band_stats(gray, flat, ink, (0, b, w, h))
    wm = gray.point(lambda v: 255 if v >= 235 else 0)
    bm = _morph(gray.point(lambda v: 255 if v <= 40 else 0), 2, ImageChops.lighter)
    cap = ImageChops.multiply(wm, bm)
    cs = lambda box: round(ImageStat.Stat(cap.crop(box)).sum[0] / 255.0 / max(1, (box[2] - box[0]) * (box[3] - box[1])), 4)
    f["cap"] = [cs((0, 0, w, t)), cs((0, t, w, b)), cs((0, b, w, h))]
    # --- status bar: a thin, flat strip at the very top with a little ink (clock, icons)
    sb = max(3, int(h * 0.035))
    f["sbar"] = _band_stats(gray, flat, ink, (0, 0, w, sb))
    # --- QR finder patterns (only when there is enough hard black/white structure)
    if f["edges"] > 0.02 and f["dark"] > 0.01 and f["bright"] > 0.03 and min(w, h) >= 40:
        try:
            q = qr_finders(gray)
            if q:
                f["qr"] = q
        except Exception:
            pass
    return f


# ===================================================================== QR finder patterns
_RUNS = re.compile(rb"\x00+|\x01+")


def _finder_hits(line: bytes, tol: float = 0.55):
    """Centres of dark:light:dark:light:dark runs in ratio 1:1:3:1:1 along one binarised line (1 = dark)."""
    runs = [(m.start(), m.end() - m.start(), line[m.start()]) for m in _RUNS.finditer(line)]
    out = []
    for i in range(len(runs) - 4):
        if runs[i][2] != 1:
            continue
        a, b, c, d, e = (runs[i + k][1] for k in range(5))
        tot = a + b + c + d + e
        if tot < 7:
            continue
        m = tot / 7.0
        t = m * tol
        if abs(a - m) <= t and abs(b - m) <= t and abs(d - m) <= t and abs(e - m) <= t and abs(c - 3 * m) <= 3 * t:
            out.append((runs[i + 2][0] + c / 2.0, m))
    return out


def qr_finders(gray) -> int:
    """Number of QR finder patterns (the three corner squares) seen in a greyscale image; >= 3 in an L-shape
    means a QR code is very likely present. Axis-aligned codes only (rotation beyond ~10 degrees is missed)."""
    from PIL import Image
    g = gray
    if max(g.size) > 512:
        g = g.copy()
        g.thumbnail((512, 512), Image.BILINEAR)
    w, h = g.size
    lo, hi = g.getextrema()
    if hi - lo < 80:
        return 0
    thr = (lo + hi) // 2
    px = g.point(lambda v: 1 if v < thr else 0).tobytes()
    cols = None
    cands = []                                   # (x, y, module)
    for y in range(0, h, 2):
        for cx, m in _finder_hits(px[y * w:(y + 1) * w]):
            x = int(cx)
            if cols is None:
                cols = {}
            col = cols.get(x)
            if col is None:
                col = cols[x] = px[x::w]
            for cy, m2 in _finder_hits(col):
                if abs(cy - y) <= 1.6 * m2 and 0.6 <= m / m2 <= 1.67:
                    cands.append((cx, cy, (m + m2) / 2.0))
                    break
    # cluster by centre
    centres = []
    for cx, cy, m in cands:
        for c in centres:
            if abs(c[0] - cx) <= 2.5 * c[2] and abs(c[1] - cy) <= 2.5 * c[2]:
                c[3] += 1
                break
        else:
            centres.append([cx, cy, m, 1])
    centres = [c for c in centres if c[3] >= 2]
    if len(centres) < 3:
        return len(centres) if len(centres) < 3 else 0
    # need three of similar module size forming a right-angled, equal-armed corner
    best = 0
    k = len(centres)
    for i in range(k):
        for j in range(k):
            if j == i:
                continue
            for l in range(j + 1, k):
                if l == i:
                    continue
                a, b, c = centres[i], centres[j], centres[l]
                ms = sorted((a[2], b[2], c[2]))
                if ms[2] > 1.6 * ms[0]:
                    continue
                v1 = (b[0] - a[0], b[1] - a[1])
                v2 = (c[0] - a[0], c[1] - a[1])
                l1, l2 = math.hypot(*v1), math.hypot(*v2)
                if l1 < 10 * ms[0] or l2 < 10 * ms[0]:
                    continue
                if abs(l1 - l2) > 0.2 * max(l1, l2):
                    continue
                cosang = abs(v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
                if cosang < 0.2:
                    best = 3
    return best if best else min(2, len(centres))


# ===================================================================== classification
def _screen_size(w: int, h: int) -> bool:
    s, l = min(w, h), max(w, h)
    if (s, l) in _SCREENS:
        return True
    # browser/phone captures that scroll keep the device width
    return False


def classify(f: dict, ctx: dict | None = None) -> tuple[str, float, list[str]]:
    """Picture kind from the stored measurements. ``ctx``: {camera: bool, text_len: int, ocr: bool, gps: bool,
    name: str}. Returns (category, confidence 0..1, reasons). Rule based; confidence is a rule score, not a
    calibrated probability."""
    ctx = ctx or {}
    if not f or f.get("error"):
        return "other", 0.0, ["no measurements"]
    w, h = int(f.get("w") or 0), int(f.get("h") or 0)
    s, l = min(w, h), max(w, h)
    aspect = (l / s) if s else 1.0
    flat, eq, smooth = f.get("flat", 0.0), f.get("eq", 0.0), f.get("smooth", 0.0)
    colours, top1, top4 = f.get("colours", 0), f.get("top1", 0.0), f.get("top4", 0.0)
    lines, ink = f.get("lines", 0), f.get("ink", 0.0)
    bright, white, sat = f.get("bright", 0.0), f.get("white", 0.0), f.get("sat", 0.0)
    camera = bool(ctx.get("camera") or f.get("camera"))
    fmt = (f.get("format") or "").upper()
    name = (ctx.get("name") or "").lower()
    text_len = int(ctx.get("text_len") or 0) if ctx.get("ocr") else 0
    top, mid, bot = f.get("top") or (0, 0), f.get("mid") or (0, 0), f.get("bot") or (0, 0)
    cap = f.get("cap") or [0, 0, 0]
    sbar = f.get("sbar") or (0, 0)
    synthetic = flat >= 0.18 or (eq >= 0.45 and colours <= 400)      # computer-drawn areas
    grey = sat < 0.03
    photo_like = flat < 0.06 and (colours >= 120 or (grey and colours >= 20 and eq < 0.2))
    sc: dict[str, float] = {c: 0.0 for c in CATEGORIES}
    why: dict[str, list[str]] = {c: [] for c in CATEGORIES}

    def add(cat, pts, reason):
        sc[cat] += pts
        why[cat].append(reason)

    # ---- photo
    if camera:
        add("photo", 0.55, "EXIF camera make/model")
    if ctx.get("gps"):
        add("photo", 0.1, "EXIF GPS position")
    if photo_like:
        add("photo", 0.45, "continuous tones, no flat computer-drawn areas")
    elif flat < 0.12 and colours >= 80:
        add("photo", 0.36, "mostly continuous tones")
    if fmt in ("JPEG", "MPO", "HEIF", "HEIC") and not synthetic:
        add("photo", 0.1, f"{fmt} without flat areas")
    if s and s < 160:
        sc["photo"] -= 0.15
    # ---- screenshot
    strong = False
    paper = bright >= 0.55 and sat <= 0.18
    if synthetic and s >= 300:
        add("screenshot", 0.3, "large flat computer-drawn areas")
        if _screen_size(w, h):
            add("screenshot", 0.35, f"exact screen resolution {w}x{h}")
            strong = True
        elif aspect >= 1.9 and h > w and s >= 540:
            add("screenshot", 0.25, "tall phone-screen proportions")
            strong = True
        if h > w and aspect >= 1.6 and sbar[0] >= 0.5 and 0.003 <= sbar[1] <= 0.35:
            add("screenshot", 0.2, "status-bar strip at the top")
            strong = True
        if lines >= 4 and not paper:
            add("screenshot", 0.2, "interface-like layout (rows of text on coloured or dark panels)")
            strong = True
        if lines >= 3:
            add("screenshot", 0.1, "rows of text")
        if fmt == "PNG":
            add("screenshot", 0.1, "PNG (lossless capture)")
        if colours >= 24:
            add("screenshot", 0.05, "several interface colours")
    if re.search(r"screen ?shot|screen[_-]?cap|^scr_|snip|capture", name):
        add("screenshot", 0.3, "file name says screenshot")
        strong = True
    if "screenshot" in str(f.get("software") or "").lower():
        add("screenshot", 0.3, "EXIF software says screenshot")
        strong = True
    if not strong:
        sc["screenshot"] *= 0.6          # flat areas alone do not make a screenshot
    if camera:
        sc["screenshot"] -= 0.4
    # ---- document / scan
    if paper and lines >= 6 and 0.01 <= ink <= 0.35:
        add("document", 0.45, f"light page with {lines} rows of text")
        if f.get("line_reg", 0) >= 0.6:
            add("document", 0.1, "regular line height")
        if 1.25 <= aspect <= 1.6:
            add("document", 0.15, "page proportions (A4/Letter)")
        if f.get("dpi") and f["dpi"] >= 150:
            add("document", 0.1, f"scan resolution {f['dpi']} dpi")
        if not synthetic:
            add("document", 0.1, "paper texture / scanner noise")
        if f.get("grey_px", 0) >= 0.9:
            add("document", 0.05, "black-and-white")
    elif paper and lines >= 3 and 0.005 <= ink <= 0.4 and not synthetic:
        add("document", 0.3, "light page with some rows of text")
    if text_len >= 400:
        add("document", 0.25, f"OCR found {text_len} characters")
    if fmt == "TIFF":
        add("document", 0.15, "TIFF (common scan format)")
    if re.search(r"scan|invoice|receipt|passport|licen[cs]e|statement|letter|form\b|aadhaa?r|pan ?card", name):
        add("document", 0.15, "file name suggests a document")
    if _screen_size(w, h):
        sc["document"] -= 0.25
    # ---- graphic / logo / icon
    if synthetic or (colours <= 48 and eq >= 0.3):
        if flat >= 0.4:
            add("graphic", 0.25, "mostly flat computer-drawn areas")
        if l and l <= 256:
            add("graphic", 0.55, f"small computer-drawn picture ({w}x{h})")
        if colours <= 32:
            add("graphic", 0.3, f"only {colours} colours")
        elif colours <= 96:
            add("graphic", 0.15, "few colours")
        if f.get("transparent", 0) >= 0.05:
            add("graphic", 0.3, "transparent background")
        if lines <= 2:
            add("graphic", 0.15, "little or no text")
        if top4 >= 0.85 and lines <= 4:
            add("graphic", 0.15, "a handful of flat colours")
        if fmt in ("GIF", "ICO", "WEBP", "BMP") or fmt == "PNG":
            add("graphic", 0.05, f"{fmt}")
        if not _screen_size(w, h) and aspect < 1.9:
            add("graphic", 0.05, "not a screen size")
    elif l and l <= 96:
        add("graphic", 0.5, f"icon-sized picture ({w}x{h})")
    # ---- text on image (meme / caption / poster)
    midphoto = mid[0] < 0.12
    capt = max(cap[0], cap[2])
    if capt >= 0.012 and capt >= 2.5 * max(cap[1], 0.002) and midphoto:
        add("meme", 0.6, "outlined caption text at the top/bottom of a photo")
    if midphoto and not camera:
        for band, label in ((top, "top"), (bot, "bottom")):
            if band[0] >= 0.5 and 0.02 <= band[1] <= 0.4 and mid[0] < 0.08:
                add("meme", 0.45, f"flat caption band with text at the {label}, photo beneath")
                break
    if text_len >= 12 and photo_like and not camera and sc["document"] < 0.4:
        add("meme", 0.4, f"OCR found text ({text_len} characters) on a photo-like picture")
    if camera:
        sc["meme"] -= 0.3

    order = sorted(sc.items(), key=lambda kv: -kv[1])
    cat, top_score = order[0]
    second = order[1][1]
    if top_score < 0.45:
        return "other", round(max(0.0, 1.0 - top_score), 2) if top_score <= 0 else 0.3, \
            ["no rule set reached the threshold"] + (why[cat][:2] if top_score > 0 else [])
    conf = max(0.5, min(0.95, 0.4 + 0.5 * top_score))
    margin = top_score - max(0.0, second)
    if margin < 0.15:
        conf = max(0.5, conf - 0.15)
        why[cat].append(f"close call with {CATEGORY_LABEL[order[1][0]].lower()}")
    return cat, round(conf, 2), why[cat]


# ===================================================================== optional ONNX models
MODELS = {
    "faces": {
        "file": "ultraface-rfb-320.onnx",
        "url": "https://raw.githubusercontent.com/Linzaer/Ultra-Light-Fast-Generic-Face-Detector-1MB/master/"
               "models/onnx/version-RFB-320.onnx",
        "sha256": "",
        "size": 1270727, "license": "MIT (Linzaer/Ultra-Light-Fast-Generic-Face-Detector-1MB)",
        "name": "Ultra-Light-Fast face detector RFB-320",
    },
    "tags": {
        "file": "squeezenet1.0-imagenet.onnx",
        "url": "https://raw.githubusercontent.com/microsoft/onnxruntime/main/onnxruntime/test/testdata/"
               "squeezenet/model.onnx",
        "sha256": "", "size": 4952232,
        "license": "BSD-2-Clause model (SqueezeNet 1.0, forresti/SqueezeNet), distributed in microsoft/onnxruntime (MIT)",
        "name": "SqueezeNet 1.0 ImageNet classifier",
    },
}
MODELS["faces"]["sha256"] = "34cd7e60aeff28744c657de7a3dc64e872d506741de66987f3426f2b79f88017"
MODELS["tags"]["sha256"] = "700a29fc35872fae87e712c4ded01db596d41153e959228fac9f1c977828a136"

FACE_MIN_SCORE = 0.85
TAG_MIN_SCORE = 0.45

# ImageNet-1k classes of investigative interest -> broad tag. Everything else is ignored on purpose: the model
# is small (about 57 % top-1 on ImageNet) and unrelated labels would only add noise.
IMAGENET_TAGS = {
    413: ("assault rifle", "weapon-like"), 763: ("revolver", "weapon-like"), 764: ("rifle", "weapon-like"),
    456: ("bow", "weapon-like"), 499: ("cleaver", "weapon-like"), 596: ("hatchet", "weapon-like"),
    623: ("letter opener / knife", "weapon-like"), 657: ("missile", "weapon-like"), 744: ("projectile", "weapon-like"),
    471: ("cannon", "weapon-like"), 847: ("tank", "weapon-like"), 597: ("holster", "weapon-like"),
    465: ("bulletproof vest", "weapon-like"),
    407: ("ambulance", "vehicle"), 436: ("estate car", "vehicle"), 468: ("taxi", "vehicle"),
    479: ("car wheel", "vehicle"), 511: ("convertible", "vehicle"), 555: ("fire engine", "vehicle"),
    569: ("garbage truck", "vehicle"), 573: ("go-kart", "vehicle"), 575: ("golf cart", "vehicle"),
    609: ("jeep", "vehicle"), 627: ("limousine", "vehicle"), 654: ("minibus", "vehicle"),
    656: ("minivan", "vehicle"), 665: ("moped", "vehicle"), 670: ("motor scooter", "vehicle"),
    671: ("mountain bike", "vehicle"), 675: ("moving van", "vehicle"), 705: ("passenger car (rail)", "vehicle"),
    717: ("pickup truck", "vehicle"), 734: ("police van", "vehicle"), 751: ("racing car", "vehicle"),
    757: ("recreational vehicle", "vehicle"), 779: ("school bus", "vehicle"), 817: ("sports car", "vehicle"),
    829: ("tram", "vehicle"), 864: ("tow truck", "vehicle"), 866: ("tractor", "vehicle"),
    867: ("lorry", "vehicle"), 874: ("trolleybus", "vehicle"), 444: ("bicycle", "vehicle"),
    404: ("airliner", "vehicle"), 472: ("canoe", "vehicle"), 554: ("fireboat", "vehicle"),
    814: ("speedboat", "vehicle"), 628: ("ocean liner", "vehicle"), 510: ("container ship", "vehicle"),
    487: ("mobile phone", "device"), 620: ("laptop", "device"), 527: ("desktop computer", "device"),
    590: ("handheld computer", "device"), 592: ("hard disk", "device"), 664: ("monitor", "device"),
    782: ("screen", "device"), 681: ("notebook computer", "device"), 605: ("iPod / media player", "device"),
    759: ("camera", "device"), 732: ("instant camera", "device"), 662: ("modem", "device"),
    480: ("cash machine", "money"), 771: ("safe", "money"), 893: ("wallet", "money"), 748: ("purse", "money"),
    719: ("piggy bank", "money"),
    720: ("pill bottle", "drugs-related"), 845: ("syringe", "drugs-related"),
    796: ("ski mask", "clothing"), 570: ("gas mask", "clothing"), 652: ("military uniform", "clothing"),
}

_SESS: dict = {}


def model_dirs() -> list[str]:
    out = []
    if os.environ.get("ANALYSER_MODELS"):
        out.append(os.environ["ANALYSER_MODELS"])
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    out.append(os.path.join(here, "tools", "models"))
    if getattr(sys, "frozen", False):
        out.append(os.path.join(os.path.dirname(sys.executable), "tools", "models"))
    la = os.environ.get("LOCALAPPDATA")
    if la:
        out.append(os.path.join(la, "CaseAnalyser", "models"))
    return out


def model_path(kind: str) -> Optional[str]:
    for d in model_dirs():
        p = os.path.join(d, MODELS[kind]["file"])
        if os.path.isfile(p):
            return p
    return None


def _runtime() -> Optional[str]:
    try:
        import numpy  # noqa: F401
        import onnxruntime
        return onnxruntime.__version__
    except Exception:
        return None


def ai_capabilities() -> dict:
    rt = _runtime()
    out = {"onnxruntime": rt, "model_dirs": model_dirs()}
    for kind, m in MODELS.items():
        p = model_path(kind)
        out[kind] = {"available": bool(rt and p), "model": m["name"], "license": m["license"], "file": m["file"],
                     "installed": bool(p), "size": m["size"]}
    return out


def _session(kind: str):
    if kind in _SESS:
        return _SESS[kind]
    s = None
    p = model_path(kind)
    if p and _runtime():
        try:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.log_severity_level = 3
            so.intra_op_num_threads = 1
            from analyser.core import accel   # CUDA provider with onnxruntime-gpu when allowed, else CPU
            try:
                s = ort.InferenceSession(p, sess_options=so, providers=accel.ort_providers())
            except Exception as ex:  # noqa: BLE001
                accel.gpu_failed("onnxruntime", ex)
                s = ort.InferenceSession(p, sess_options=so, providers=["CPUExecutionProvider"])
        except Exception:
            s = None
    _SESS[kind] = s
    return s


def ai_tags(im) -> Optional[list[dict]]:
    """AI-suggested content tags (None = model not available). Only classes in IMAGENET_TAGS, score >= TAG_MIN_SCORE."""
    s = _session("tags")
    if s is None:
        return None
    import numpy as np
    from PIL import Image
    rgb, _ = _rgb(im)
    x = np.asarray(rgb.resize((224, 224), Image.BILINEAR), dtype=np.float32)
    x = x[:, :, ::-1] - np.array([104.0, 117.0, 123.0], dtype=np.float32)       # Caffe BGR mean subtraction
    x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
    p = s.run(None, {s.get_inputs()[0].name: x})[0].reshape(-1)
    out = []
    for i in np.argsort(-p)[:3]:
        i = int(i)
        if p[i] >= TAG_MIN_SCORE and i in IMAGENET_TAGS:
            label, tag = IMAGENET_TAGS[i]
            out.append({"tag": tag, "label": label, "score": round(float(p[i]), 3), "class": i})
    return out


def detect_faces(im, min_score: float = FACE_MIN_SCORE) -> Optional[list[dict]]:
    """Face boxes [{x, y, w, h (fractions of the picture), score}] or None when the model is not available.
    Detection only - no identification or matching of persons."""
    s = _session("faces")
    if s is None:
        return None
    import numpy as np
    from PIL import Image
    rgb, _ = _rgb(im)
    x = (np.asarray(rgb.resize((320, 240), Image.BILINEAR), dtype=np.float32) - 127.0) / 128.0
    scores, boxes = s.run(None, {s.get_inputs()[0].name: np.ascontiguousarray(x.transpose(2, 0, 1)[None])})
    sc = scores[0, :, 1]
    keep = sc >= min_score
    sc, bx = sc[keep], boxes[0][keep]
    out = []
    order = list(np.argsort(-sc))
    while order:
        i = order.pop(0)
        b = bx[i]
        out.append({"x": round(float(max(0.0, b[0])), 4), "y": round(float(max(0.0, b[1])), 4),
                    "w": round(float(min(1.0, b[2]) - max(0.0, b[0])), 4),
                    "h": round(float(min(1.0, b[3]) - max(0.0, b[1])), 4), "score": round(float(sc[i]), 3)})
        rest = []
        for j in order:
            c = bx[j]
            iw = max(0.0, min(b[2], c[2]) - max(b[0], c[0]))
            ih = max(0.0, min(b[3], c[3]) - max(b[1], c[1]))
            inter = iw * ih
            union = (b[2] - b[0]) * (b[3] - b[1]) + (c[2] - c[0]) * (c[3] - c[1]) - inter
            if inter / (union + 1e-9) < 0.3:
                rest.append(j)
        order = rest
    return [f for f in out if f["w"] > 0.01 and f["h"] > 0.01]


def fetch_models(dest: str | None = None, kinds=None) -> list[dict]:
    """Download the optional models (installer step). Verifies size and sha256; returns one record per model."""
    import urllib.request
    dest = dest or model_dirs()[1 if not os.environ.get("ANALYSER_MODELS") else 0]
    os.makedirs(dest, exist_ok=True)
    res = []
    for kind in (kinds or MODELS):
        m = MODELS[kind]
        path = os.path.join(dest, m["file"])
        rec = {"kind": kind, "path": path, "ok": False}
        try:
            if not (os.path.isfile(path) and _sha(path) == m["sha256"]):
                tmp = path + ".part"
                with urllib.request.urlopen(m["url"], timeout=120) as r, open(tmp, "wb") as f:
                    while True:
                        b = r.read(1 << 16)
                        if not b:
                            break
                        f.write(b)
                if _sha(tmp) != m["sha256"]:
                    os.remove(tmp)
                    raise ValueError("sha256 mismatch - download rejected")
                os.replace(tmp, path)
            rec["ok"] = True
        except Exception as e:  # noqa: BLE001
            rec["error"] = f"{type(e).__name__}: {e}"
        res.append(rec)
    _SESS.clear()
    return res


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "fetch-models":
        for r in fetch_models(sys.argv[2] if len(sys.argv) > 2 else None):
            print(("OK   " if r["ok"] else "FAIL ") + r["path"] + ("" if r["ok"] else "  " + r.get("error", "")))
    else:
        import json
        print(json.dumps(ai_capabilities(), indent=2))
