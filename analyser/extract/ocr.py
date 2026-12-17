"""OCR for scanned PDFs, multipage TIFF scans and (optionally) pictures.

Engines (picked per process, cached):
  * tesseract — the Tesseract CLI (``tesseract`` on PATH, common Windows install dirs, a portable copy in
    ``<repo>/tools/Tesseract-OCR/``, or env ``ANALYSER_TESSERACT``). Best quality, many languages (eng, hin, ...).
  * rapidocr  — pip-only fallback (``rapidocr`` + ``onnxruntime``; models ship inside the wheel, no download,
    Windows wheels). Latin + Chinese only (no Devanagari).

Everything here runs inside ingest worker processes. Tesseract is limited to one thread per call
(``OMP_THREAD_LIMIT=1``) because ingest already parallelises across workers. Nothing is cached on disk.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Iterable, Optional

RENDER_DPI = 300
MAX_RENDER_PIXELS = 40_000_000       # cap per rendered page (huge posters/maps)
SCANNED_PAGE_MIN_CHARS = 25          # a page with fewer text-layer chars (and images) is treated as scanned
MIN_PICTURE_SIDE = 200               # pictures smaller than this are never OCR'd
PICTURE_MIN_CONF = 60.0              # word confidence required for picture OCR (photos produce junk)
PICTURE_MIN_WORDS = 3

# ISO 639-1 -> Tesseract traineddata names (users may type either)
ISO_TO_TESS = {"en": "eng", "hi": "hin", "ur": "urd", "bn": "ben", "pa": "pan", "ta": "tam", "te": "tel",
               "mr": "mar", "gu": "guj", "kn": "kan", "ml": "mal", "or": "ori", "ne": "nep", "sa": "san",
               "ar": "ara", "fa": "fas", "zh": "chi_sim", "ru": "rus", "fr": "fra", "de": "deu", "es": "spa",
               "pt": "por", "it": "ita", "nl": "nld", "tr": "tur", "uk": "ukr", "pl": "pol", "ja": "jpn",
               "ko": "kor", "th": "tha", "vi": "vie", "id": "ind"}
RAPID_LANGS = ["eng", "chi_sim"]

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW: no console flashes on Windows
_TESS: Optional[dict] = None          # cached probe result (per process)
_RAPID: Optional[dict] = None
_RAPID_ENGINE = None


class OcrUnavailable(Exception):
    pass


# ------------------------------------------------------------------ discovery

def _tesseract_candidates() -> list[str]:
    exe = "tesseract.exe" if os.name == "nt" else "tesseract"
    out = []
    env = os.environ.get("ANALYSER_TESSERACT")
    if env:
        out.append(os.path.join(env, exe) if os.path.isdir(env) else env)
    w = shutil.which("tesseract")
    if w:
        out.append(w)
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    out.append(os.path.join(repo, "tools", "Tesseract-OCR", exe))
    if os.name == "nt":
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                out.append(os.path.join(base, "Tesseract-OCR", exe))
                out.append(os.path.join(base, "Programs", "Tesseract-OCR", exe))
        out += [r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Tesseract-OCR\tesseract.exe"]
    else:
        out += ["/usr/bin/tesseract", "/usr/local/bin/tesseract", "/opt/homebrew/bin/tesseract"]
    seen, res = set(), []
    for p in out:
        if p and p not in seen:
            seen.add(p)
            res.append(p)
    return res


def _run(cmd: list, timeout: float, data: bytes | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["OMP_THREAD_LIMIT"] = "1"
    # Bundled language data (setup downloads e.g. hin.traineddata into <repo>/tools/tessdata,
    # so Hindi works even when the system Tesseract was installed without it).
    local = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools", "tessdata")
    eng = os.path.join(local, "eng.traineddata")
    if "TESSDATA_PREFIX" not in env and os.path.isfile(eng) and os.path.getsize(eng) > 100_000:
        env["TESSDATA_PREFIX"] = local
    return subprocess.run(cmd, input=data, capture_output=True, timeout=timeout, env=env,
                          creationflags=_NO_WINDOW)


def tesseract_info(refresh: bool = False) -> Optional[dict]:
    """{'path', 'version', 'languages'} or None if Tesseract is not installed."""
    global _TESS
    if _TESS is not None and not refresh:
        return _TESS or None
    _TESS = {}
    for p in _tesseract_candidates():
        if not os.path.isfile(p):
            continue
        try:
            v = _run([p, "--version"], 20)
            out = (v.stdout or b"").decode("utf-8", "replace") + (v.stderr or b"").decode("utf-8", "replace")
            m = re.search(r"tesseract\s+v?([\d.]+\S*)", out, re.I)
            ll = _run([p, "--list-langs"], 20)
            lines = ((ll.stdout or b"") + b"\n" + (ll.stderr or b"")).decode("utf-8", "replace").splitlines()
            langs = sorted({x.strip() for x in lines
                            if x.strip() and " " not in x.strip() and ":" not in x and x.strip() != "osd"})
            if not langs:
                continue
            _TESS = {"name": "tesseract", "path": p, "version": m.group(1) if m else "?", "languages": langs}
            break
        except (OSError, subprocess.SubprocessError):
            continue
    return _TESS or None


def rapidocr_info() -> Optional[dict]:
    global _RAPID
    if _RAPID is not None:
        return _RAPID or None
    _RAPID = {}
    try:
        from importlib import metadata
        import importlib.util
        if importlib.util.find_spec("rapidocr") and importlib.util.find_spec("onnxruntime"):
            _RAPID = {"name": "rapidocr", "version": metadata.version("rapidocr"), "languages": list(RAPID_LANGS)}
    except Exception:  # noqa: BLE001
        _RAPID = {}
    return _RAPID or None


def available_engines() -> list[dict]:
    """Installed engines in preference order: [{'name', 'version', 'languages', ('path')}]."""
    return [e for e in (tesseract_info(), rapidocr_info()) if e]


def capabilities() -> dict:
    """Capability report for /api/system and the UI."""
    engines = available_engines()
    langs = sorted({lang for e in engines for lang in e["languages"]})
    hint = None
    if not engines:
        hint = ("No OCR engine installed: scanned PDFs will not be searchable. Install Tesseract "
                "(Windows: UB-Mannheim installer, tick Hindi) or `pip install rapidocr onnxruntime`.")
    elif not any(e["name"] == "tesseract" for e in engines):
        hint = "Using RapidOCR fallback (English/Chinese only). Install Tesseract for Hindi and other languages."
    return {"available": bool(engines), "engines": engines, "languages": langs,
            "default_langs": "eng+hin", "preferred": engines[0]["name"] if engines else None, "hint": hint}


def resolve_langs(requested: str | None, installed: Iterable[str]) -> str:
    """'eng+hin' / 'en,hi' -> '+'-joined list filtered to installed languages (falls back to eng)."""
    inst = list(installed)
    want = []
    for tok in re.split(r"[+,;\s]+", (requested or "eng+hin").strip()):
        t = tok.strip()
        if not t:
            continue
        t = ISO_TO_TESS.get(t.lower(), t)
        if t in inst and t not in want:
            want.append(t)
    if not want:
        want = ["eng"] if "eng" in inst else inst[:1]
    return "+".join(want)


# ------------------------------------------------------------------ engines

class Engine:
    name = ""
    version = ""
    langs = ""

    def ocr(self, im, timeout: float, min_conf: float = -1) -> tuple[str, Optional[float], int]:
        """Return (text, mean word confidence 0-100 or None, word count)."""
        raise NotImplementedError


class TesseractEngine(Engine):
    name = "tesseract"

    def __init__(self, info: dict, langs: str):
        self.path, self.version = info["path"], info["version"]
        self.langs = resolve_langs(langs, info["languages"])

    def ocr(self, im, timeout, min_conf=-1):
        buf = io.BytesIO()
        if im.mode not in ("L", "1", "RGB"):
            im = im.convert("L")
        im.save(buf, format="PNG", compress_level=1)
        # Tesseract reads the image from stdin and writes TSV (text + word confidences) to stdout.
        r = _run([self.path, "stdin", "stdout", "-l", self.langs, "--psm", "3", "-c", "tessedit_create_tsv=1"], timeout, buf.getvalue())
        if r.returncode != 0 and not r.stdout:
            raise RuntimeError((r.stderr or b"").decode("utf-8", "replace")[-300:] or f"exit {r.returncode}")
        return _tsv_text(r.stdout.decode("utf-8", "replace"), min_conf)


def _tsv_text(tsv: str, min_conf: float) -> tuple[str, Optional[float], int]:
    lines: dict = {}
    order: list = []
    confs: list[float] = []
    for row in tsv.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5":
            continue
        word = c[11].strip()
        try:
            conf = float(c[10])
        except ValueError:
            conf = -1
        if not word or conf < min_conf:
            continue
        key = (int(c[1]), int(c[2]), int(c[3]), int(c[4]))   # page, block, par, line
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append(word)
        if conf >= 0:
            confs.append(conf)
    out, prev = [], None
    for key in order:
        if prev is not None and key[:3] != prev[:3]:
            out.append("")                                   # blank line between paragraphs
        out.append(" ".join(lines[key]))
        prev = key
    avg = round(sum(confs) / len(confs), 1) if confs else None
    return "\n".join(out).strip(), avg, len(confs)


class RapidEngine(Engine):
    name = "rapidocr"

    def __init__(self, info: dict, langs: str):
        self.version = info["version"]
        self.langs = "+".join(RAPID_LANGS)

    def _engine(self):
        global _RAPID_ENGINE
        if _RAPID_ENGINE is None:
            import logging
            from rapidocr import RapidOCR
            _RAPID_ENGINE = RapidOCR(params={"Global.log_level": "error",
                                             "EngineConfig.onnxruntime.intra_op_num_threads": 1,
                                             "EngineConfig.onnxruntime.inter_op_num_threads": 1})
            logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        return _RAPID_ENGINE

    def ocr(self, im, timeout, min_conf=-1):
        import numpy as np
        arr = np.asarray(im.convert("RGB"))
        r = self._engine()(arr)
        txts = list(getattr(r, "txts", None) or [])
        scores = list(getattr(r, "scores", None) or [])
        boxes = getattr(r, "boxes", None)
        items = []
        for i, t in enumerate(txts):
            s = float(scores[i]) * 100 if i < len(scores) else 0.0
            if not t or s < min_conf:
                continue
            y = x = 0.0
            if boxes is not None and i < len(boxes):
                y, x = float(boxes[i][0][1]), float(boxes[i][0][0])
            items.append((y, x, t, s))
        # reading order: rows (by top y, ~line height tolerance) then left to right
        items.sort(key=lambda z: (z[0], z[1]))
        rows: list[list] = []
        for it in items:
            if rows and abs(it[0] - rows[-1][0][0]) < 12:
                rows[-1].append(it)
            else:
                rows.append([it])
        text = "\n".join(" ".join(z[2] for z in sorted(row, key=lambda z: z[1])) for row in rows)
        sc = [z[3] for z in items]
        words = sum(len(z[2].split()) for z in items)
        return text, (round(sum(sc) / len(sc), 1) if sc else None), words


_ENGINES: dict = {}


def get_engine(langs: str | None = None, prefer: str | None = None) -> Optional[Engine]:
    """Best available engine (per-process cache). prefer: 'auto' | 'tesseract' | 'rapidocr'."""
    key = (langs or "", prefer or "auto")
    if key in _ENGINES:
        return _ENGINES[key]
    order = ["tesseract", "rapidocr"]
    if prefer == "rapidocr":
        order.reverse()
    eng = None
    for n in order:
        if n == "tesseract" and tesseract_info():
            eng = TesseractEngine(tesseract_info(), langs or "eng+hin")
            break
        if n == "rapidocr" and rapidocr_info():
            eng = RapidEngine(rapidocr_info(), langs or "")
            break
    _ENGINES[key] = eng
    return eng


# ------------------------------------------------------------------ helpers used by extractors

class Run:
    """Accumulates per-document OCR statistics -> meta['ocr']."""

    def __init__(self, eng: Engine):
        self.eng = eng
        self.pages = 0
        self.confs: list[tuple[float, int]] = []
        self.timeouts = 0
        self.errors = 0
        self.t0 = time.monotonic()
        self.last_error = None

    def page(self, im, timeout: float, min_conf: float = -1) -> str:
        try:
            text, conf, words = self.eng.ocr(im, timeout, min_conf)
        except subprocess.TimeoutExpired:
            self.timeouts += 1
            return ""
        except Exception as e:  # noqa: BLE001 - one bad page must not stop the document
            self.errors += 1
            self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
            return ""
        self.pages += 1
        if conf is not None and words:
            self.confs.append((conf, words))
        return text

    def meta(self) -> dict:
        m = {"engine": self.eng.name, "engine_version": self.eng.version, "langs": self.eng.langs,
             "pages_ocr": self.pages, "secs": round(time.monotonic() - self.t0, 2)}
        w = sum(n for _, n in self.confs)
        if w:
            m["avg_confidence"] = round(sum(c * n for c, n in self.confs) / w, 1)
        if self.timeouts:
            m["timeouts"] = self.timeouts
        if self.errors:
            m["errors"] = self.errors
            m["last_error"] = self.last_error
        return m


def _prep(im):
    """Normalise a scan/page image for OCR: grayscale, cap pixel count."""
    from PIL import Image
    if im.mode == "1":
        im = im.convert("L")
    elif im.mode != "L":
        if im.mode in ("RGBA", "LA", "P", "PA"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg
        im = im.convert("L")
    px = im.width * im.height
    if px > MAX_RENDER_PIXELS:
        s = (MAX_RENDER_PIXELS / px) ** 0.5
        im = im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))))
    # tiny scans (fax/thumbnail resolution) read better when upscaled
    if max(im.width, im.height) < 1000:
        s = 1000 / max(im.width, im.height)
        im = im.resize((int(im.width * s), int(im.height * s)), Image.LANCZOS)
    return im


def ocr_pdf_pages(src, pages: list[int], opts, password: str | None = None) -> tuple[dict, Optional[dict]]:
    """OCR the given 0-based pages of a PDF. src: path, bytes or seekable binary stream.

    Returns ({page_index: text}, meta_ocr) — meta_ocr None if no engine is available.
    """
    eng = get_engine(getattr(opts, "ocr_langs", None), getattr(opts, "ocr_engine", None))
    if eng is None:
        return {}, None
    import pypdfium2 as pdfium
    if hasattr(src, "seek"):
        src.seek(0)
    doc = pdfium.PdfDocument(src, password=password or None)
    run = Run(eng)
    out: dict = {}
    try:
        limit = max(0, int(getattr(opts, "ocr_max_pages", 200)))
        todo = pages[:limit]
        for i in todo:
            page = doc[i]
            try:
                w, h = page.get_size()
                scale = RENDER_DPI / 72.0
                if w * h * scale * scale > MAX_RENDER_PIXELS:
                    scale = (MAX_RENDER_PIXELS / max(1.0, w * h)) ** 0.5
                im = page.render(scale=scale, grayscale=True).to_pil()
            finally:
                page.close()
            out[i] = run.page(_prep(im), float(getattr(opts, "ocr_timeout", 60)))
        m = run.meta()
        if len(pages) > len(todo):
            m["pages_skipped"] = len(pages) - len(todo)
        return out, m
    finally:
        doc.close()


def pdf_page_has_images(page) -> bool:
    """pypdf page -> True if its resources (or one level of form XObjects) contain an image."""
    try:
        res = page.get("/Resources")
        res = res.get_object() if res is not None else None
        if not res:
            return False
        xo = res.get("/XObject")
        xo = xo.get_object() if xo is not None else None
        if not xo:
            return False
        for k in list(xo.keys())[:200]:
            o = xo[k].get_object()
            st = o.get("/Subtype")
            if st == "/Image":
                return True
            if st == "/Form":
                r2 = o.get("/Resources")
                r2 = r2.get_object() if r2 is not None else None
                x2 = r2.get("/XObject") if r2 else None
                x2 = x2.get_object() if x2 is not None else None
                if x2 and any(x2[j].get_object().get("/Subtype") == "/Image" for j in list(x2.keys())[:50]):
                    return True
    except Exception:  # noqa: BLE001
        return True   # unreadable resources: let OCR decide
    return False


def picture_may_have_text(im) -> bool:
    """Cheap heuristic: screenshots/scans have a dominant flat background and many sharp edges."""
    from PIL import ImageFilter
    if min(im.width, im.height) < MIN_PICTURE_SIDE:
        return False
    try:
        g = im.convert("L")
        g.thumbnail((400, 400))
        hist = g.histogram()
        n = max(1, g.width * g.height)
        bins = [sum(hist[i:i + 16]) for i in range(0, 256, 16)]
        dominant = max(bins) / n
        e = g.filter(ImageFilter.FIND_EDGES).histogram()
        edges = sum(e[60:]) / n
        return dominant >= 0.30 and edges >= 0.015
    except Exception:  # noqa: BLE001
        return False


def ocr_image_frames(f, opts, picture: bool) -> tuple[str, Optional[dict]]:
    """OCR an image file (all frames of a multipage TIFF). picture=True applies confidence filtering."""
    from PIL import Image, ImageSequence
    eng = get_engine(getattr(opts, "ocr_langs", None), getattr(opts, "ocr_engine", None))
    if eng is None:
        return "", None
    Image.MAX_IMAGE_PIXELS = 300_000_000
    f.seek(0)
    im = Image.open(f)
    run = Run(eng)
    parts = []
    nframes = getattr(im, "n_frames", 1)
    limit = max(1, int(getattr(opts, "ocr_max_pages", 200)))
    min_conf = PICTURE_MIN_CONF if picture else -1
    for i, fr in enumerate(ImageSequence.Iterator(im)):
        if i >= limit:
            break
        t = run.page(_prep(fr.copy()), float(getattr(opts, "ocr_timeout", 60)), min_conf)
        if picture and len(t.split()) < PICTURE_MIN_WORDS:
            t = ""
        if t.strip():
            parts.append((f"--- Page {i + 1} (OCR) ---\n" if nframes > 1 else "") + t)
    m = run.meta()
    if nframes > limit:
        m["pages_skipped"] = nframes - limit
    text = "\n\n".join(p for p in parts if p.strip()).strip()
    return text, m


if __name__ == "__main__":  # python -m analyser.extract.ocr  -> capability report
    import json
    json.dump(capabilities(), sys.stdout, indent=2)
    print()
