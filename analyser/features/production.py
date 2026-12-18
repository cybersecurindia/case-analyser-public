"""Redaction and productions (review workflow, part 2 — see review.py for coding and batches).

Renditions
  Every document is redacted / produced from a PDF *rendition*:
    * a PDF item          -> its native bytes (not derived);
    * a picture           -> one page holding the image (derived);
    * anything else       -> a PDF typeset from the item's extracted text (derived — clearly banner-marked; it is
                             NOT a facsimile of the original layout).
  Originals are never modified. Redaction boxes are data (review_redactions, page fractions, origin top-left).

Burn-in is real: every page that carries a box is rasterised at 200 dpi, the boxes are painted black on the
bitmap and the page is replaced by that image — the text, vector and image objects of the page are gone, not
covered. Pages without boxes are copied unchanged.

Endpoints (under /api/cases/{c}):
  GET    /review/items/{id}/rendition                 {pages: [{w, h}], derived, kind, note}
  GET    /review/items/{id}/rendition/page/{n}        PNG (?width=1100, ?redacted=1 for the burned-in page)
  GET    /review/items/{id}/rendition.pdf             the rendition (?redacted=1 = burned-in copy)
  GET    /review/items/{id}/redactions                active boxes
  POST   /review/items/{id}/redactions                {boxes: [{page, x0, y0, x1, y1}], reason, note?, origin?, term?}
                                                                                              review.redaction.add
  POST   /review/items/{id}/redactions/find           {term, regex?, case_sensitive?, whole_word?} -> proposals
  PUT    /review/redactions/{rid}                     {reason?, note?}                        review.redaction.update
  DELETE /review/redactions/{rid}                     (soft delete, kept for the audit trail) review.redaction.delete
  GET    /review/productions            POST /review/productions {name, source?, settings?}   production.draft
  GET    /review/productions/next-number?prefix=
  GET    /review/productions/{id}       PUT (draft only)   DELETE (draft only)
  POST   /review/productions/{id}/run   {wait?}  -> {job_id} | result                         production.create / .rerun
  GET    /review/productions/{id}/file?path=          download one produced file

Production output: <case>/exports/production-<id>/ with PDF/, NATIVES/, TEXT/, DATA/<name>.dat|.opt|.csv,
privilege-log.csv|.docx, manifest.json (sha256 of every file). Numbering is assigned once, when the production is
locked by its first run; a re-run rebuilds the files from the stored snapshot with identical numbers.
"""
from __future__ import annotations

import csv
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
from collections import OrderedDict

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, Response

from analyser.api import content as cm
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

from .review import (_begin, _bad, _dict, _need_item, coding_of, ensure_fields, load_fields, resolve_source)

router = APIRouter()

REASONS = ("Privileged", "Personal data", "Other")
BURN_DPI = 200
TEXT_RENDITION_CAP = 400_000          # characters of extracted text typeset into a derived rendition
NATIVE_CAP = 400 * 1024 * 1024
MAX_PAGE_PX = 3000
SPREADSHEET_CATS = ("Spreadsheet",)
DAT_SEP, DAT_QUOTE, DAT_NL = "\x14", "\u00fe", "\u00ae"      # Concordance: field ¶ (ASCII 20), quote þ, newline ®
DAT_FIELDS = ["BEGDOC", "ENDDOC", "BEGATTACH", "ENDATTACH", "CUSTODIAN", "FROM", "TO", "CC", "SUBJECT", "DATESENT",
              "DOCDATE", "FILENAME", "FILEEXT", "MD5", "SHA256", "PAGECOUNT", "NATIVEPATH", "TEXTPATH",
              "WITHHELD", "REDACTED"]
DEFAULT_SETTINGS = {
    "prefix": "PROD", "start": None, "padding": 7, "numbering": "page",       # page | document
    "endorse_number": True, "confidentiality": "", "natives": "spreadsheets",  # none | spreadsheets | all
    "privileged": "placeholder",                                               # placeholder | exclude | produce
    "withhold": {"field": "privilege", "values": ["Privileged"]},
    "apply_redactions": True, "include_text": True, "coding_fields": None, "volume": "VOL001", "sort": "id",
}
DEFAULT_SOURCE = {"type": "coding", "coding": {"relevance": ["Relevant"]}}
DERIVED_NOTE = ("Derived rendition typeset by Case Analyser from the extracted text of the item. It is not a "
                "facsimile of the original file; the original is unchanged in the case.")
_RL_LOCK = threading.RLock()


# ============================================================================================ renditions
class Rendition:
    __slots__ = ("pdf", "derived", "kind", "note", "pages")

    def __init__(self, pdf: bytes, derived: bool, kind: str, note: str | None):
        self.pdf, self.derived, self.kind, self.note = pdf, derived, kind, note
        self.pages = page_sizes(pdf)


_CACHE: "OrderedDict[tuple, Rendition]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 12


def _pdfium():
    import pypdfium2
    return pypdfium2


def page_sizes(pdf: bytes) -> list[tuple[float, float]]:
    doc = _pdfium().PdfDocument(pdf)
    try:
        return [tuple(doc[i].get_size()) for i in range(len(doc))]
    finally:
        doc.close()


def _native(case, row) -> bytes | None:
    try:
        src = cm.locate(case, row)
    except Exception:  # noqa: BLE001
        src = None
    if not src or src[2] > NATIVE_CAP:
        return None
    return cm.read_range(case, src, 0, src[2])


def _image_pdf(data: bytes) -> bytes:
    from PIL import Image, ImageOps
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if max(im.size) > 6000:
        im.thumbnail((6000, 6000))
    w, h = im.size
    k = min(1.0, 792 / max(w, h)) if max(w, h) * 0.48 > 792 else 0.48      # 150 px per inch, capped at 11 in
    pw, ph = max(72.0, w * k), max(72.0, h * k)
    buf = io.BytesIO()
    with _RL_LOCK:
        c = canvas.Canvas(buf, pagesize=(pw, ph), invariant=1)
        c.drawImage(ImageReader(im), 0, 0, pw, ph)
        c.showPage()
        c.save()
    return buf.getvalue()


def _text_pdf(con, row) -> bytes:
    """Typeset the extracted text (with a provenance header) — deterministic for the same input."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .report_render import pdf_render as R
    t = con.execute("SELECT content FROM fts_items WHERE rowid=?", (row["id"],)).fetchone()
    text = (t[0] if t else None) or ""
    truncated = len(text) > TEXT_RENDITION_CAP
    text = text[:TEXT_RENDITION_CAP]
    em = con.execute("SELECT * FROM emails WHERE item_id=?", (row["id"],)).fetchone()
    head = [("File", row["name"])]
    if em:
        frm = (f"{em['from_name']} <{em['from_addr']}>" if em["from_name"] else em["from_addr"]) or ""
        head += [("From", frm), ("To", "; ".join(jloads(em["to_addrs"], []) or [])),
                 ("Cc", "; ".join(jloads(em["cc_addrs"], []) or [])), ("Subject", em["subject"] or ""),
                 ("Sent", (iso(em["sent_at"]) or "").replace("T", " ").replace("Z", " UTC"))]
    head = [(k, v) for k, v in head if v]
    with R._LOCK, _RL_LOCK:
        R.register_fonts()
        body = ParagraphStyle("b", fontName=R.SANS, fontSize=9.5, leading=13)
        small = ParagraphStyle("s", fontName=R.SANS, fontSize=7.5, leading=10, textColor=colors.HexColor("#555555"))
        lab = ParagraphStyle("l", fontName=R.SANS_B, fontSize=9, leading=12)
        story = [Paragraph(R.markup(DERIVED_NOTE)[0], small), Spacer(1, 6)]
        tbl = Table([[Paragraph(k, lab), Paragraph(R.markup(str(v)[:2000])[0], body)] for k, v in head],
                    colWidths=[60, 455])
        tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                                 ("TOPPADDING", (0, 0), (-1, -1), 2), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                 ("LINEBELOW", (0, -1), (-1, -1), 0.6, colors.HexColor("#999999"))]))
        story += [tbl, Spacer(1, 10)]
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if not text.strip():
            story.append(Paragraph("[No extractable text in this item]", small))
        for i in range(0, len(lines), 30):                      # modest paragraphs keep layout fast
            block = "\n".join(ln[:4000] for ln in lines[i:i + 30])
            if block.strip():
                story.append(Paragraph(R.markup(block)[0], body))
            else:
                story.append(Spacer(1, 6))
        if truncated:
            story.append(Paragraph(f"[Text truncated at {TEXT_RENDITION_CAP:,} characters in this rendition]", small))
        buf = io.BytesIO()
        SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=44, bottomMargin=54,
                          invariant=1, title=str(row["name"])[:200]).build(story)
    return buf.getvalue()


def rendition(case, row) -> Rendition:
    key = (case.path, row["id"], row["sha256"])
    with _CACHE_LOCK:
        r = _CACHE.get(key)
        if r:
            _CACHE.move_to_end(key)
            return r
    r = None
    cat, mime, ext = row["category"] or "", row["mime"] or "", (row["ext"] or "").lower()
    if cat == "PDF" or mime == "application/pdf" or ext == "pdf":
        data = _native(case, row)
        if data:
            try:
                r = Rendition(data, False, "pdf", None)
                if not r.pages:
                    r = None
            except Exception:  # noqa: BLE001  (encrypted / damaged PDF -> text rendition)
                r = None
    elif cat == "Picture" or mime.startswith("image/"):
        data = _native(case, row)
        if data:
            try:
                r = Rendition(_image_pdf(data), True, "image",
                              "Derived rendition: the picture placed on a PDF page. The original is unchanged.")
            except Exception:  # noqa: BLE001
                r = None
    if r is None:
        r = Rendition(_text_pdf(case.db, row), True, "text", DERIVED_NOTE)
    with _CACHE_LOCK:
        _CACHE[key] = r
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return r


def _to_frac(page, w: float, h: float, x: float, y: float) -> tuple[float, float]:
    """PDF page coordinates -> fractions of the rendered page (handles rotation and box origin)."""
    import pypdfium2.raw as raw
    S = 100000
    dx, dy = ctypes.c_int(), ctypes.c_int()
    raw.FPDF_PageToDevice(page.raw, 0, 0, S, S, 0, ctypes.c_double(x), ctypes.c_double(y), ctypes.byref(dx), ctypes.byref(dy))
    return dx.value / S, dy.value / S


def _u16(s: str, i: int) -> int:
    return len(s[:i].encode("utf-16-le")) // 2


def find_boxes(pdf: bytes, pattern: re.Pattern, limit: int = 3000) -> list[dict]:
    """Propose redaction boxes for every match of pattern in the PDF text layer."""
    doc = _pdfium().PdfDocument(pdf)
    out = []
    try:
        for pno in range(len(doc)):
            page = doc[pno]
            w, h = page.get_size()
            tp = page.get_textpage()
            text = tp.get_text_range()
            for m in pattern.finditer(text):
                if m.end() <= m.start():
                    continue
                a, b = _u16(text, m.start()), _u16(text, m.end())
                try:
                    n = tp.count_rects(a, b - a)
                except Exception:  # noqa: BLE001
                    continue
                for k in range(n):
                    l, bt, r, t = tp.get_rect(k)
                    x0, y0 = _to_frac(page, w, h, l, t)
                    x1, y1 = _to_frac(page, w, h, r, bt)
                    x0, x1 = sorted((x0, x1))
                    y0, y1 = sorted((y0, y1))
                    px, py = 1.2 / w, 1.2 / h
                    out.append({"page": pno + 1, "x0": max(0.0, x0 - px), "y0": max(0.0, y0 - py),
                                "x1": min(1.0, x1 + px), "y1": min(1.0, y1 + py), "text": m.group(0)[:200]})
                    if len(out) >= limit:
                        return out
    finally:
        doc.close()
    return out


def page_text(pdf: bytes) -> list[str]:
    doc = _pdfium().PdfDocument(pdf)
    try:
        return [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
    finally:
        doc.close()


def render_page(pdf: bytes, page: int, width: int = 1100):
    doc = _pdfium().PdfDocument(pdf)
    try:
        if not 1 <= page <= len(doc):
            _bad("Page out of range", 404)
        p = doc[page - 1]
        w, h = p.get_size()
        scale = min(width, MAX_PAGE_PX) / w
        if h * scale > MAX_PAGE_PX * 1.6:
            scale = MAX_PAGE_PX * 1.6 / h
        return p.render(scale=scale).to_pil()
    finally:
        doc.close()


def _paint(img, boxes: list[dict], label: bool = True):
    from PIL import ImageDraw, ImageFont
    d = ImageDraw.Draw(img)
    W, H = img.size
    for b in boxes:
        x0, y0, x1, y1 = int(b["x0"] * W) - 1, int(b["y0"] * H) - 1, int(b["x1"] * W) + 1, int(b["y1"] * H) + 1
        d.rectangle([x0, y0, x1, y1], fill=(0, 0, 0))
        if label and b.get("reason") and (x1 - x0) > 150 and (y1 - y0) > 26:
            try:
                font = ImageFont.load_default(size=max(12, min(22, (y1 - y0) // 3)))
            except TypeError:
                font = ImageFont.load_default()
            d.text((x0 + 6, y0 + 4), f"REDACTED - {b['reason']}", fill=(255, 255, 255), font=font)
    return img


def _image_page(img, w: float, h: float) -> bytes:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    with _RL_LOCK:
        c = canvas.Canvas(buf, pagesize=(w, h), invariant=1)
        c.drawImage(ImageReader(img), 0, 0, w, h)
        c.showPage()
        c.save()
    return buf.getvalue()


def burn(pdf: bytes, boxes: list[dict], dpi: int = BURN_DPI, rasterise_all: bool = False) -> tuple[bytes, dict]:
    """Flattened copy of pdf with the boxes burned in. Pages carrying a box are replaced by a bitmap of the page
    with black rectangles (no text / vector / image object of the original page survives). Returns (pdf, info);
    info['verified'] is True when no text can be extracted from any redacted page of the output."""
    from pypdf import PdfReader, PdfWriter
    by_page: dict[int, list[dict]] = {}
    for b in boxes:
        by_page.setdefault(int(b["page"]), []).append(b)
    doc = _pdfium().PdfDocument(pdf)
    try:
        n = len(doc)
        reader = None
        if not rasterise_all and any(p not in by_page for p in range(1, n + 1)):
            try:
                reader = PdfReader(io.BytesIO(pdf))
                if reader.is_encrypted or len(reader.pages) != n:
                    reader = None
            except Exception:  # noqa: BLE001
                reader = None
        writer = PdfWriter()
        raster = []
        for pno in range(1, n + 1):
            if pno in by_page or reader is None:
                page = doc[pno - 1]
                w, h = page.get_size()
                img = page.render(scale=dpi / 72).to_pil().convert("RGB")
                _paint(img, by_page.get(pno, []))
                writer.add_page(PdfReader(io.BytesIO(_image_page(img, w, h))).pages[0])
                raster.append(pno)
            else:
                writer.add_page(reader.pages[pno - 1])
    finally:
        doc.close()
    writer.add_metadata({"/Producer": f"{TOOL_NAME} {TOOL_VERSION} (redacted copy)"})
    buf = io.BytesIO()
    writer.write(buf)
    out = buf.getvalue()
    texts = page_text(out)
    leaked = [p for p in by_page if 1 <= p <= len(texts) and texts[p - 1].strip()]
    return out, {"pages": n, "redacted_pages": sorted(by_page), "rasterised_pages": raster, "boxes": len(boxes),
                 "dpi": dpi, "verified": not leaked and len(texts) == n}


def redacted_text(pdf: bytes, boxes: list[dict]) -> str:
    """Text of the rendition with everything under a redaction box removed (for the production TEXT file)."""
    by_page: dict[int, list[dict]] = {}
    for b in boxes:
        by_page.setdefault(int(b["page"]), []).append(b)
    doc = _pdfium().PdfDocument(pdf)
    parts = []
    try:
        for pno in range(1, len(doc) + 1):
            page = doc[pno - 1]
            tp = page.get_textpage()
            text = tp.get_text_range()
            bx = by_page.get(pno)
            if not bx:
                parts.append(text)
                continue
            n = tp.count_chars()
            if len(text) != n:                       # cannot map characters to positions safely
                parts.append("[REDACTED PAGE]")
                continue
            w, h = page.get_size()
            out, hidden = [], False
            for i, ch in enumerate(text):
                if ch in "\r\n":
                    out.append(ch)
                    continue
                try:
                    l, bt, r, t = tp.get_charbox(i)
                    fx0, fy0 = _to_frac(page, w, h, l, t)
                    fx1, fy1 = _to_frac(page, w, h, r, bt)
                except Exception:  # noqa: BLE001
                    fx0 = fy0 = fx1 = fy1 = -1.0
                cx0, cx1 = sorted((fx0, fx1))
                cy0, cy1 = sorted((fy0, fy1))
                # any overlap hides the character (generated spaces have empty boxes: follow the previous char)
                degenerate = cx1 - cx0 <= 0 and cy1 - cy0 <= 0
                hit = hidden if degenerate else any(
                    cx0 < b["x1"] and cx1 > b["x0"] and cy0 < b["y1"] and cy1 > b["y0"] for b in bx)
                if hit:
                    if not hidden:
                        out.append("[REDACTED]")
                    hidden = True
                else:
                    hidden = False
                    out.append(ch)
            parts.append("".join(out))
    finally:
        doc.close()
    return "\f".join(parts)


# ============================================================================================ redaction API
def active_redactions(con, iid: int) -> list[dict]:
    return [{"id": r["id"], "item_id": r["item_id"], "page": r["page"], "x0": r["x0"], "y0": r["y0"], "x1": r["x1"],
             "y1": r["y1"], "reason": r["reason"], "note": r["note"], "origin": r["origin"], "term": r["term"],
             "created_at": iso(r["created_at"]), "created_by": r["created_by"]}
            for r in con.execute("SELECT * FROM review_redactions WHERE item_id=? AND deleted_at IS NULL "
                                 "ORDER BY page, y0, x0, id", (iid,))]


def _doc_row(con, iid: int):
    r = _need_item(con, iid)
    if r["is_dir"]:
        _bad("Folders have no rendition")
    return r


@router.get("/cases/{c}/review/items/{iid}/rendition")
def rendition_info(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        r = rendition(case, _doc_row(case.db, iid))
        return {"item_id": iid, "kind": r.kind, "derived": r.derived, "note": r.note,
                "pages": [{"w": round(w, 2), "h": round(h, 2)} for w, h in r.pages],
                "sha256": hashlib.sha256(r.pdf).hexdigest(), "redactions": active_redactions(case.db, iid)}


@router.get("/cases/{c}/review/items/{iid}/rendition/page/{page}")
def rendition_page(c: str, iid: int, page: int, request: Request, width: int = 1100, redacted: int = 0):
    with state_of(request).ro(c) as case:
        r = rendition(case, _doc_row(case.db, iid))
        boxes = [b for b in active_redactions(case.db, iid) if b["page"] == page] if redacted else []
    img = render_page(r.pdf, page, max(200, min(int(width), MAX_PAGE_PX)))
    if boxes:
        img = _paint(img.convert("RGB"), boxes)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/cases/{c}/review/items/{iid}/rendition.pdf")
def rendition_pdf(c: str, iid: int, request: Request, redacted: int = 0):
    st = state_of(request)
    with st.ro(c) as case:
        row = _doc_row(case.db, iid)
        r = rendition(case, row)
        boxes = active_redactions(case.db, iid) if redacted else []
        path = case.path
    data = r.pdf
    if redacted:
        data, info = burn(r.pdf, boxes)
        st.audit(path, "review.redaction.render", actor_of(request), f"item:{iid}",
                 {"boxes": len(boxes), "verified": info["verified"], "sha256": hashlib.sha256(data).hexdigest()})
    name = cm.safe_filename(os.path.splitext(row["name"])[0] + ("-REDACTED" if redacted else "-rendition") + ".pdf")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{_quote(name)}", "Cache-Control": "no-store"})


def _quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


@router.get("/cases/{c}/review/items/{iid}/redactions")
def list_redactions(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        _need_item(case.db, iid)
        return active_redactions(case.db, iid)


def _reason(v) -> str:
    if v not in REASONS:
        _bad(f"reason must be one of {', '.join(REASONS)}")
    return v


@router.post("/cases/{c}/review/items/{iid}/redactions")
def add_redactions(c: str, iid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    reason = _reason(b.get("reason"))
    note = (str(b["note"]).strip()[:2000] or None) if b.get("note") else None
    if reason == "Other" and not note:
        _bad("A note is required for the reason 'Other'")
    boxes = b.get("boxes")
    if not isinstance(boxes, list) or not boxes:
        _bad("boxes is required")
    if len(boxes) > 5000:
        _bad("Too many boxes in one request (maximum 5000)")
    origin = "search" if b.get("origin") == "search" else "manual"
    term = str(b.get("term"))[:500] if b.get("term") else None
    with state_of(request).rw(c) as case:
        r = rendition(case, _doc_row(case.db, iid))
        clean = []
        for bx in boxes:
            try:
                page = int(bx["page"])
                x0, x1 = sorted((float(bx["x0"]), float(bx["x1"])))
                y0, y1 = sorted((float(bx["y0"]), float(bx["y1"])))
            except (KeyError, TypeError, ValueError):
                _bad("Each box needs page, x0, y0, x1, y1")
            if not 1 <= page <= len(r.pages):
                _bad(f"Page {page} does not exist (the rendition has {len(r.pages)} pages)")
            x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)
            if x1 - x0 < 0.002 or y1 - y0 < 0.002:
                _bad("A redaction box is too small")
            clean.append((page, x0, y0, x1, y1))
        _begin(case)
        now, actor, ids = time.time(), actor_of(request), []
        for page, x0, y0, x1, y1 in clean:
            ids.append(case.db.execute(
                "INSERT INTO review_redactions(item_id, page, x0, y0, x1, y1, reason, note, origin, term, created_at, created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (iid, page, x0, y0, x1, y1, reason, note, origin, term, now, actor)).lastrowid)
        case.audit("review.redaction.add", actor, f"item:{iid}", {
            "redaction_ids": ids[:500], "boxes": len(ids), "pages": sorted({x[0] for x in clean}), "reason": reason,
            "note": note, "origin": origin, "term": term, "rendition": r.kind, "derived_rendition": r.derived})
        return active_redactions(case.db, iid)


@router.post("/cases/{c}/review/items/{iid}/redactions/find")
def find_redactions(c: str, iid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    term = b.get("term")
    if not isinstance(term, str) or not term.strip():
        _bad("term is required")
    flags = 0 if b.get("case_sensitive") else re.IGNORECASE
    src = term if b.get("regex") else re.escape(term.strip()).replace(r"\ ", r"\s+")
    if b.get("whole_word") and not b.get("regex"):
        src = rf"(?<!\w){src}(?!\w)"
    try:
        pat = re.compile(src, flags)
    except re.error as e:
        _bad(f"Invalid regular expression: {e}")
    with state_of(request).ro(c) as case:
        r = rendition(case, _doc_row(case.db, iid))
    boxes = find_boxes(r.pdf, pat)
    return {"term": term, "matches": len(boxes), "boxes": boxes, "has_text_layer": any(t.strip() for t in page_text(r.pdf))}


def _need_redaction(con, rid: int):
    r = con.execute("SELECT * FROM review_redactions WHERE id=? AND deleted_at IS NULL", (rid,)).fetchone()
    if not r:
        _bad("Redaction not found", 404)
    return r


@router.put("/cases/{c}/review/redactions/{rid}")
def update_redaction(c: str, rid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_redaction(case.db, rid)
        reason = _reason(b.get("reason", r["reason"]))
        note = (str(b["note"]).strip()[:2000] or None) if b.get("note") else (None if "note" in b else r["note"])
        if reason == "Other" and not note:
            _bad("A note is required for the reason 'Other'")
        case.db.execute("UPDATE review_redactions SET reason=?, note=? WHERE id=?", (reason, note, rid))
        case.audit("review.redaction.update", actor_of(request), f"item:{r['item_id']}",
                   {"redaction_id": rid, "reason": {"old": r["reason"], "new": reason}, "note": {"old": r["note"], "new": note}})
        return active_redactions(case.db, r["item_id"])


@router.delete("/cases/{c}/review/redactions/{rid}")
def delete_redaction(c: str, rid: int, request: Request):
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_redaction(case.db, rid)
        case.db.execute("UPDATE review_redactions SET deleted_at=?, deleted_by=? WHERE id=?", (time.time(), actor_of(request), rid))
        case.audit("review.redaction.delete", actor_of(request), f"item:{r['item_id']}",
                   {"redaction_id": rid, "page": r["page"], "box": [r["x0"], r["y0"], r["x1"], r["y1"]], "reason": r["reason"]})
        return active_redactions(case.db, r["item_id"])


# ============================================================================================ PDF helpers
def stamp(pdf: bytes, right: list[str], left: str = "", _retry: bool = True) -> bytes:
    """Endorse each page: control number bottom-right, confidentiality text bottom-left."""
    from pypdf import PdfReader, PdfWriter, Transformation
    from reportlab.pdfgen import canvas
    if not left and not any(right):
        return pdf
    try:
        reader = PdfReader(io.BytesIO(pdf))
        if reader.is_encrypted:
            raise ValueError("encrypted")
        writer = PdfWriter()
        for i, src in enumerate(reader.pages):
            page = writer.add_page(src)
            if page.get("/Rotate"):
                page.transfer_rotation_to_content()
            box = page.cropbox
            w, h = float(box.width), float(box.height)
            buf = io.BytesIO()
            with _RL_LOCK:
                cv = canvas.Canvas(buf, pagesize=(w, h), invariant=1)
                cv.setFont("Helvetica-Bold", 8)
                lab = right[i] if i < len(right) else ""
                if lab:
                    tw = cv.stringWidth(lab, "Helvetica-Bold", 8)
                    cv.setFillColorRGB(1, 1, 1)
                    cv.rect(w - 24 - tw - 3, 12, tw + 6, 12, stroke=0, fill=1)
                    cv.setFillColorRGB(0, 0, 0)
                    cv.drawRightString(w - 24, 15, lab)
                if left:
                    cv.setFont("Helvetica", 7.5)
                    txt = left[:160]
                    tw = cv.stringWidth(txt, "Helvetica", 7.5)
                    cv.setFillColorRGB(1, 1, 1)
                    cv.rect(21, 12, tw + 6, 12, stroke=0, fill=1)
                    cv.setFillColorRGB(0, 0, 0)
                    cv.drawString(24, 15, txt)
                cv.showPage()
                cv.save()
            ov = PdfReader(io.BytesIO(buf.getvalue())).pages[0]
            page.merge_transformed_page(ov, Transformation().translate(float(box.left), float(box.bottom)))
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:  # noqa: BLE001  (unusual PDF: flatten to images, then stamp)
        if not _retry:
            raise
        flat, _ = burn(pdf, [], rasterise_all=True)
        return stamp(flat, right, left, _retry=False)


def slip_sheet(lines: list[str]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    with _RL_LOCK:
        c = canvas.Canvas(buf, pagesize=A4, invariant=1)
        y = A4[1] / 2 + 30
        for i, ln in enumerate(lines):
            c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 15 if i == 0 else 10.5)
            c.drawCentredString(A4[0] / 2, y, ln.encode("latin-1", "replace").decode("latin-1")[:110])
            y -= 26 if i == 0 else 16
        c.showPage()
        c.save()
    return buf.getvalue()


# ============================================================================================ load files
def _dat_cell(v) -> str:
    s = "" if v is None else str(v)
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\n", DAT_NL)
    return DAT_QUOTE + s.replace(DAT_QUOTE, "") .replace(DAT_SEP, " ") + DAT_QUOTE


def write_dat(path: str, fields: list[str], rows: list[dict]) -> None:
    """Concordance DAT: UTF-8 with BOM, CRLF records, þ text qualifier, ASCII 20 (¶) field separator, ® newline."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(DAT_SEP.join(_dat_cell(x) for x in fields) + "\r\n")
        for r in rows:
            f.write(DAT_SEP.join(_dat_cell(r.get(k, "")) for k in fields) + "\r\n")


def parse_dat(path: str) -> tuple[list[str], list[dict]]:
    """Read a Concordance DAT written by write_dat (used by tests and to self-check a production)."""
    with open(path, "rb") as f:
        raw = f.read()
    if not raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("DAT file has no UTF-8 byte order mark")
    recs = [ln for ln in raw[3:].decode("utf-8").split("\r\n") if ln]
    out = []
    for ln in recs:
        cells = ln.split(DAT_SEP)
        if any(len(x) < 2 or x[0] != DAT_QUOTE or x[-1] != DAT_QUOTE for x in cells):
            raise ValueError("DAT cell is not qualified with þ")
        out.append([x[1:-1].replace(DAT_NL, "\n") for x in cells])
    head = out[0]
    if any(len(r) != len(head) for r in out):
        raise ValueError("DAT rows have differing field counts")
    return head, [dict(zip(head, r)) for r in out[1:]]


def _fmt_no(prefix: str, n: int, pad: int) -> str:
    return f"{prefix}{n:0{pad}d}"


def _dt(t) -> str:
    s = iso(t)
    return s.replace("T", " ").replace("Z", "") if s else ""


def _sha_file(path: str) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


# ============================================================================================ productions
def _settings(v: dict | None, base: dict | None = None) -> dict:
    s = dict(base or DEFAULT_SETTINGS)
    for k, x in _dict(v or {}, "settings").items():
        if k not in DEFAULT_SETTINGS:
            _bad(f"Unknown production setting: {k}")
        s[k] = x
    s["prefix"] = str(s["prefix"] or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,19}", s["prefix"]):
        _bad("prefix must be 1-20 letters, digits, '-', '_' or '.'")
    try:
        s["padding"] = int(s["padding"])
        s["start"] = None if s["start"] in (None, "") else int(s["start"])
    except (TypeError, ValueError):
        _bad("start and padding must be numbers")
    if not 1 <= s["padding"] <= 12:
        _bad("padding must be between 1 and 12")
    if s["start"] is not None and s["start"] < 0:
        _bad("start must not be negative")
    for k, opts in (("numbering", ("page", "document")), ("natives", ("none", "spreadsheets", "all")),
                    ("privileged", ("placeholder", "exclude", "produce")), ("sort", ("id", "date"))):
        if s[k] not in opts:
            _bad(f"{k} must be one of {', '.join(opts)}")
    s["confidentiality"] = str(s["confidentiality"] or "")[:160]
    s["volume"] = re.sub(r"[^A-Za-z0-9_-]", "", str(s["volume"] or "VOL001"))[:20] or "VOL001"
    wh = s.get("withhold") or {}
    s["withhold"] = {"field": str(wh.get("field") or "privilege"), "values": [str(x) for x in (wh.get("values") or ["Privileged"])]}
    if s["coding_fields"] is not None and not isinstance(s["coding_fields"], list):
        _bad("coding_fields must be a list of field keys")
    for k in ("endorse_number", "apply_redactions", "include_text"):
        s[k] = bool(s[k])
    return s


def next_number(con, prefix: str) -> int:
    r = con.execute("SELECT MAX(last_no) FROM review_productions WHERE status='locked' AND "
                    "json_extract(settings, '$.prefix') = ?", (prefix,)).fetchone()
    return (r[0] + 1) if r and r[0] is not None else 1


def plan_docs(con, source: dict, settings: dict) -> list[dict]:
    """Ordered document list for a draft: families contiguous (parent first), withheld / native / redaction flags."""
    ids = resolve_source(con, source)
    cod = coding_of(con, ids)
    wh = settings["withhold"]
    rows = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT id, COALESCE(family_id, id) AS fam, category, COALESCE(doc_time, mtime) AS dt "
                             f"FROM items WHERE id IN ({qmarks(len(part))})", part):
            rows[r["id"]] = r
    red: dict[int, list[dict]] = {}
    if settings["apply_redactions"]:
        for part in chunks(ids):
            for r in con.execute(f"SELECT id, item_id, page, x0, y0, x1, y1, reason, note FROM review_redactions WHERE "
                                 f"deleted_at IS NULL AND item_id IN ({qmarks(len(part))}) ORDER BY item_id, page, id", part):
                red.setdefault(r["item_id"], []).append({k: r[k] for k in ("id", "page", "x0", "y0", "x1", "y1", "reason", "note")})
    docs = []
    for i in ids:
        v = cod.get(i, {}).get(wh["field"])
        priv = v in wh["values"] if not isinstance(v, list) else bool(set(v) & set(wh["values"]))
        if priv and settings["privileged"] == "exclude":
            continue
        withheld = priv and settings["privileged"] == "placeholder"
        boxes = [] if withheld else red.get(i, [])
        native = (not withheld and not boxes and (settings["natives"] == "all" or (
            settings["natives"] == "spreadsheets" and rows[i]["category"] in SPREADSHEET_CATS)))
        docs.append({"item_id": i, "fam": rows[i]["fam"], "dt": rows[i]["dt"], "withheld": withheld, "native": native,
                     "redactions": boxes, "coding": cod.get(i, {})})
    famkey: dict[int, tuple] = {}
    for d in docs:
        k = ((d["dt"] if d["dt"] is not None else float("inf")), d["fam"]) if settings["sort"] == "date" else (d["fam"],)
        if d["fam"] not in famkey or d["item_id"] == d["fam"]:
            famkey[d["fam"]] = k
    docs.sort(key=lambda d: (famkey[d["fam"]], d["fam"], d["item_id"] != d["fam"], d["item_id"]))
    return docs


def _prod_out(con, r, with_docs: bool = False) -> dict:
    s = jloads(r["settings"], {}) or {}
    out = {"id": r["id"], "name": r["name"], "status": r["status"], "source": jloads(r["source"], {}), "settings": s,
           "created_at": iso(r["created_at"]), "created_by": r["created_by"], "locked_at": iso(r["locked_at"]),
           "locked_by": r["locked_by"], "result": jloads(r["result"]),
           "first": _fmt_no(s.get("prefix", ""), r["first_no"], s.get("padding", 7)) if r["first_no"] is not None else None,
           "last": _fmt_no(s.get("prefix", ""), r["last_no"], s.get("padding", 7)) if r["last_no"] is not None else None,
           "folder": f"exports/production-{r['id']}"}
    if r["status"] == "locked":
        c = con.execute("SELECT COUNT(*), SUM(withheld), SUM(native), SUM(redactions IS NOT NULL AND redactions <> '[]'), "
                        "SUM(pages) FROM review_production_docs WHERE production_id=?", (r["id"],)).fetchone()
        out["counts"] = {"documents": c[0], "withheld": c[1] or 0, "natives": c[2] or 0, "redacted": c[3] or 0, "pages": c[4] or 0}
        if with_docs:
            rows = con.execute("SELECT d.*, i.name FROM review_production_docs d JOIN items i ON i.id=d.item_id "
                               "WHERE production_id=? ORDER BY position", (r["id"],)).fetchall()
            out["documents"] = [{"item_id": d["item_id"], "name": d["name"],
                                 "begdoc": _fmt_no(s["prefix"], d["beg_no"], s["padding"]),
                                 "enddoc": _fmt_no(s["prefix"], d["end_no"], s["padding"]), "pages": d["pages"],
                                 "withheld": bool(d["withheld"]), "native": bool(d["native"]),
                                 "redacted": bool(jloads(d["redactions"], []))} for d in rows]
    else:
        try:
            docs = plan_docs(con, out["source"], _settings(s))
            out["counts"] = {"documents": len(docs), "withheld": sum(d["withheld"] for d in docs),
                             "natives": sum(d["native"] for d in docs), "redacted": sum(bool(d["redactions"]) for d in docs),
                             "pages": None}
        except HTTPException as e:
            out["counts"] = None
            out["source_error"] = e.detail
        out["next_start"] = s.get("start") if s.get("start") is not None else next_number(con, s.get("prefix", ""))
    return out


def _need_prod(con, pid: int):
    r = con.execute("SELECT * FROM review_productions WHERE id=?", (pid,)).fetchone()
    if not r:
        _bad("Production not found", 404)
    return r


@router.get("/cases/{c}/review/productions")
def list_productions(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return [_prod_out(case.db, r) for r in case.db.execute("SELECT * FROM review_productions ORDER BY id DESC")]


@router.get("/cases/{c}/review/productions/next-number")
def next_number_api(c: str, request: Request, prefix: str = "PROD"):
    with state_of(request).ro(c) as case:
        return {"prefix": prefix, "next": next_number(case.db, prefix)}


@router.post("/cases/{c}/review/productions")
def create_production(c: str, request: Request, body: dict = Body(default={})):
    b = _dict(body)
    settings = _settings(b.get("settings"))
    source = _dict(b.get("source") or DEFAULT_SOURCE, "source")
    name = str(b.get("name") or "").strip()[:160]
    with state_of(request).rw(c) as case:
        resolve_source(case.db, source)               # validates the source
        _begin(case)
        ensure_fields(case)
        n = case.db.execute("SELECT COUNT(*) FROM review_productions").fetchone()[0]
        name = name or f"Production {n + 1:03d}"
        pid = case.db.execute("INSERT INTO review_productions(name, source, settings, created_at, created_by) VALUES (?,?,?,?,?)",
                              (name, json.dumps(source), json.dumps(settings), time.time(), actor_of(request))).lastrowid
        case.audit("production.draft", actor_of(request), f"production:{pid}", {"name": name, "source": source, "settings": settings})
        case.db.commit()
        return _prod_out(case.db, _need_prod(case.db, pid))


@router.get("/cases/{c}/review/productions/{pid}")
def get_production(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        return _prod_out(case.db, _need_prod(case.db, pid), with_docs=True)


@router.put("/cases/{c}/review/productions/{pid}")
def update_production(c: str, pid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    with state_of(request).rw(c) as case:
        r = _need_prod(case.db, pid)
        if r["status"] != "draft":
            _bad("A locked production cannot be changed; create a new production instead", 409)
        settings = _settings(b.get("settings"), _settings(jloads(r["settings"], {}))) if "settings" in b else jloads(r["settings"], {})
        source = _dict(b["source"], "source") if "source" in b else jloads(r["source"], {})
        if "source" in b:
            resolve_source(case.db, source)
        name = str(b.get("name") or r["name"]).strip()[:160]
        _begin(case)
        case.db.execute("UPDATE review_productions SET name=?, source=?, settings=? WHERE id=?",
                        (name, json.dumps(source), json.dumps(settings), pid))
        case.audit("production.update", actor_of(request), f"production:{pid}", {"name": name, "source": source, "settings": settings})
        case.db.commit()
        return _prod_out(case.db, _need_prod(case.db, pid))


@router.delete("/cases/{c}/review/productions/{pid}")
def delete_production(c: str, pid: int, request: Request):
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_prod(case.db, pid)
        if r["status"] != "draft":
            _bad("A locked production cannot be deleted (its numbers have been issued)", 409)
        case.db.execute("DELETE FROM review_productions WHERE id=?", (pid,))
        case.audit("production.delete", actor_of(request), f"production:{pid}", {"name": r["name"]})
        return {"ok": True}


def _email_row(con, iid: int):
    return con.execute("SELECT * FROM emails WHERE item_id=?", (iid,)).fetchone()


def build_production(case: Case, pid: int, actor: str | None = None, progress=None) -> dict:
    """Generate (or regenerate) the production folder. First run locks the production and issues numbers."""
    con = case.db
    prod = _need_prod(con, pid)
    settings = _settings(jloads(prod["settings"], {}))
    prefix, pad = settings["prefix"], settings["padding"]
    locked = prod["status"] == "locked"
    if locked:
        docs = [{"item_id": d["item_id"], "withheld": bool(d["withheld"]), "native": bool(d["native"]),
                 "redactions": jloads(d["redactions"], []) or [], "coding": jloads(d["coding"], {}) or {},
                 "beg_no": d["beg_no"], "end_no": d["end_no"], "pages_locked": d["pages"]}
                for d in con.execute("SELECT * FROM review_production_docs WHERE production_id=? ORDER BY position", (pid,))]
    else:
        docs = plan_docs(con, jloads(prod["source"], {}), settings)
    if not docs:
        _bad("The production set is empty")
    final = os.path.join(case.path, "exports", f"production-{pid}")
    tmp = final + ".tmp"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    for d in ("PDF", "NATIVES", "TEXT", "DATA"):
        os.makedirs(os.path.join(tmp, d))
    total = len(docs)
    # ---- pass 1: un-endorsed PDF per document (page counts are needed before numbers can be issued)
    for k, d in enumerate(docs):
        if progress:
            progress("render", k, total)
        row = con.execute("SELECT * FROM items WHERE id=?", (d["item_id"],)).fetchone()
        d["row"] = row
        d["fam"] = row["family_id"] or row["id"]
        d["burn"] = None
        d["derived"] = False
        if d["withheld"]:
            pdf = None
        elif d["native"]:
            pdf = None
        else:
            r = rendition(case, row)
            d["derived"] = r.derived
            d["rendition_kind"] = r.kind
            pdf = r.pdf
            if d["redactions"]:
                pdf, info = burn(r.pdf, d["redactions"])
                if not info["verified"]:
                    raise RuntimeError(f"Redaction check failed for item {row['id']}: text is still extractable from a redacted page")
                d["burn"] = info
                d["text"] = redacted_text(r.pdf, d["redactions"])
        d["pages"] = len(page_sizes(pdf)) if pdf else 1
        if locked and d["pages"] != d["pages_locked"]:
            raise RuntimeError(f"Item {row['id']} now renders to {d['pages']} pages but was locked with "
                               f"{d['pages_locked']}; the production cannot be reproduced")
        d["tmp_pdf"] = None
        if pdf:
            d["tmp_pdf"] = os.path.join(tmp, "PDF", f"_{k}.pdf")
            with open(d["tmp_pdf"], "wb") as f:
                f.write(pdf)
    # ---- numbering (issued once, inside a short write transaction)
    if not locked:
        _begin(case)
        try:
            n = settings["start"] if settings["start"] is not None else next_number(con, prefix)
            first = n
            for d in docs:
                d["beg_no"] = n
                d["end_no"] = n + d["pages"] - 1 if settings["numbering"] == "page" else n
                n = d["end_no"] + 1
            last = n - 1
            clash = con.execute("SELECT name FROM review_productions WHERE status='locked' AND id<>? AND "
                                "json_extract(settings,'$.prefix')=? AND first_no<=? AND last_no>=?", (pid, prefix, last, first)).fetchone()
            if clash:
                _bad(f"Numbers {_fmt_no(prefix, first, pad)}-{_fmt_no(prefix, last, pad)} overlap production '{clash[0]}'", 409)
            settings["start"] = first
            con.executemany(
                "INSERT INTO review_production_docs(production_id, item_id, position, beg_no, end_no, pages, withheld, native, "
                "redactions, coding) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(pid, d["item_id"], k, d["beg_no"], d["end_no"], d["pages"], int(d["withheld"]), int(d["native"]),
                  json.dumps(d["redactions"]), json.dumps(d["coding"], ensure_ascii=False)) for k, d in enumerate(docs)])
            con.execute("UPDATE review_productions SET status='locked', locked_at=?, locked_by=?, first_no=?, last_no=?, settings=? "
                        "WHERE id=?", (time.time(), actor, first, last, json.dumps(settings), pid))
            case.audit("production.lock", actor, f"production:{pid}", {
                "name": prod["name"], "documents": len(docs), "first": _fmt_no(prefix, first, pad), "last": _fmt_no(prefix, last, pad)})
            con.commit()
        except BaseException:
            con.rollback()
            raise
    # ---- pass 2: endorse, natives, text, load files
    fields = {f["key"]: f for f in load_fields(con)}
    ckeys = settings["coding_fields"]
    if ckeys is None:
        ckeys = [k for k, f in fields.items() if f["active"] and f["kind"] != "text"]
    ckeys = [k for k in ckeys if k in fields]
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    fam_rng: dict[int, list] = {}
    for d in docs:
        g = fam_rng.setdefault(d["fam"], [d["beg_no"], d["end_no"], 0])
        g[0], g[1], g[2] = min(g[0], d["beg_no"]), max(g[1], d["end_no"]), g[2] + 1
    rows, opt, plog, mdocs = [], [], [], []
    vol = settings["volume"]
    for k, d in enumerate(docs):
        if progress:
            progress("write", k, total)
        row = d["row"]
        beg, end = _fmt_no(prefix, d["beg_no"], pad), _fmt_no(prefix, d["end_no"], pad)
        ext = (row["ext"] or "").lower()
        em = _email_row(con, row["id"])
        meta = jloads(row["meta"], {}) or {}
        files = []
        if d["withheld"]:
            pdf = slip_sheet(["DOCUMENT WITHHELD", "Withheld on the ground of privilege", f"Control number {beg}"])
        elif d["native"]:
            pdf = slip_sheet(["DOCUMENT PRODUCED IN NATIVE FORMAT", f"Control number {beg}", f"File: NATIVES/{beg}" + (f".{ext}" if ext else "")])
        else:
            with open(d["tmp_pdf"], "rb") as f:
                pdf = f.read()
            os.remove(d["tmp_pdf"])
        if settings["numbering"] == "page":
            labels = [_fmt_no(prefix, d["beg_no"] + i, pad) for i in range(d["pages"])]
        else:
            labels = [beg if d["pages"] == 1 else f"{beg}.{i + 1:04d}" for i in range(d["pages"])]
        pdf = stamp(pdf, labels if settings["endorse_number"] else [], settings["confidentiality"])
        rel_pdf = f"PDF/{beg}.pdf"
        with open(os.path.join(tmp, rel_pdf), "wb") as f:
            f.write(pdf)
        files.append(rel_pdf)
        native_rel = text_rel = ""
        if d["native"]:
            data = _native(case, row)
            if data is None:
                raise RuntimeError(f"Native content of item {row['id']} is not available in the case store")
            native_rel = f"NATIVES/{beg}" + (f".{ext}" if ext else "")
            with open(os.path.join(tmp, native_rel), "wb") as f:
                f.write(data)
            files.append(native_rel)
        if settings["include_text"] and not d["withheld"]:
            if d["redactions"]:
                text = d.get("text", "")
            else:
                t = con.execute("SELECT content FROM fts_items WHERE rowid=?", (row["id"],)).fetchone()
                text = (t[0] if t else None) or ""
            text_rel = f"TEXT/{beg}.txt"
            with open(os.path.join(tmp, text_rel), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            files.append(text_rel)
        g = fam_rng[d["fam"]]
        to = "; ".join(jloads(em["to_addrs"], []) or []) if em else ""
        cc = "; ".join(jloads(em["cc_addrs"], []) or []) if em else ""
        author = (em["from_addr"] if em else None) or meta.get("author") or meta.get("last_modified_by") or ""
        rec = {
            "BEGDOC": beg, "ENDDOC": end,
            "BEGATTACH": _fmt_no(prefix, g[0], pad) if g[2] > 1 else "", "ENDATTACH": _fmt_no(prefix, g[1], pad) if g[2] > 1 else "",
            "CUSTODIAN": cust.get(row["custodian_id"], ""), "FROM": author, "TO": to, "CC": cc,
            "SUBJECT": "" if d["withheld"] else ((em["subject"] if em else None) or meta.get("title") or ""),
            "DATESENT": _dt(em["sent_at"]) if em else "", "DOCDATE": _dt(row["doc_time"] if row["doc_time"] is not None else row["mtime"]),
            "FILENAME": "" if d["withheld"] else row["name"], "FILEEXT": ext,
            "MD5": "" if d["withheld"] else (row["md5"] or ""), "SHA256": "" if d["withheld"] else (row["sha256"] or ""),
            "PAGECOUNT": d["pages"], "NATIVEPATH": ".\\" + native_rel.replace("/", "\\") if native_rel else "",
            "TEXTPATH": ".\\" + text_rel.replace("/", "\\") if text_rel else "",
            "WITHHELD": "Y" if d["withheld"] else "", "REDACTED": "Y" if d["redactions"] else "",
        }
        for key in ckeys:
            v = d["coding"].get(key)
            rec[key.upper()] = "; ".join(v) if isinstance(v, list) else ("Y" if v is True else (v or ""))
        rows.append(rec)
        opt.append(f"{beg},{vol},.\\PDF\\{beg}.pdf,Y,,,{d['pages']}")
        if d["withheld"] or d["redactions"]:
            reasons: dict[str, int] = {}
            notes = []
            for bx in d["redactions"]:
                reasons[bx["reason"]] = reasons.get(bx["reason"], 0) + 1
                if bx.get("note") and bx["note"] not in notes:
                    notes.append(bx["note"])
            pv = d["coding"].get(settings["withhold"]["field"])
            basis = ([f"Coded {fields.get(settings['withhold']['field'], {}).get('label', 'Privilege')}: {pv}"] if pv and pv != "None" else []) + \
                    [f"{r} ({n} redaction{'s' if n != 1 else ''})" for r, n in sorted(reasons.items())] + notes
            plog.append({"CONTROL NUMBER": beg if beg == end else f"{beg} - {end}", "DATE": rec["DATESENT"] or rec["DOCDATE"],
                         "AUTHOR": author, "RECIPIENTS": "; ".join(x for x in (to, cc) if x),
                         "DOCUMENT TYPE": f"{row['category'] or 'Unknown'}" + (f" (.{ext})" if ext else ""),
                         "DESCRIPTION": (em["subject"] if em else None) or row["name"],
                         "TREATMENT": "Withheld in full" if d["withheld"] else "Produced with redactions",
                         "PRIVILEGE / REDACTION REASON": "; ".join(basis) or "Privileged"})
        mdocs.append({"begdoc": beg, "enddoc": end, "pages": d["pages"], "item_id": row["id"], "vpath": row["vpath"],
                      "source_sha256": row["sha256"], "withheld": d["withheld"], "native": d["native"],
                      "redactions": len(d["redactions"]), "redaction_verified": d["burn"]["verified"] if d["burn"] else None,
                      "derived_rendition": d["derived"], "files": files})
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", prod["name"]).strip("_") or f"production-{pid}"
    dat_fields = DAT_FIELDS + [k.upper() for k in ckeys]
    write_dat(os.path.join(tmp, "DATA", base + ".dat"), dat_fields, rows)
    with open(os.path.join(tmp, "DATA", base + ".opt"), "w", encoding="utf-8", newline="") as f:
        f.write("".join(ln + "\r\n" for ln in opt))
    with open(os.path.join(tmp, "DATA", base + ".csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=dat_fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    pcols = ["CONTROL NUMBER", "DATE", "AUTHOR", "RECIPIENTS", "DOCUMENT TYPE", "DESCRIPTION", "TREATMENT", "PRIVILEGE / REDACTION REASON"]
    with open(os.path.join(tmp, "privilege-log.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=pcols)
        w.writeheader()
        w.writerows(plog)
    _privilege_docx(os.path.join(tmp, "privilege-log.docx"), case.info().get("name", case.id), prod["name"], pcols, plog)
    for d in ("NATIVES", "TEXT"):
        if not os.listdir(os.path.join(tmp, d)):
            os.rmdir(os.path.join(tmp, d))
    listing = []
    for root, _dirs, fs in os.walk(tmp):
        for fn in fs:
            p = os.path.join(root, fn)
            sha, size = _sha_file(p)
            listing.append({"path": os.path.relpath(p, tmp).replace(os.sep, "/"), "sha256": sha, "bytes": size})
    listing.sort(key=lambda x: x["path"])
    first, last = docs[0]["beg_no"], docs[-1]["end_no"]
    manifest = {"tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": case.info().get("name", case.id),
                "production": {"id": pid, "name": prod["name"], "first": _fmt_no(prefix, first, pad),
                               "last": _fmt_no(prefix, last, pad), "settings": settings, "source": jloads(prod["source"], {})},
                "generated_at": iso(time.time()), "generated_by": actor,
                "note": "Redacted pages are bitmaps (200 dpi) with the redacted areas removed; derived renditions are typeset "
                        "from extracted text and are not facsimiles of the original files.",
                "documents": mdocs, "files": listing}
    with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    msha, _ = _sha_file(os.path.join(tmp, "manifest.json"))
    if os.path.exists(final):
        shutil.rmtree(final)
    os.replace(tmp, final)
    result = {"folder": f"exports/production-{pid}", "path": final, "documents": len(docs), "pages": sum(d["pages"] for d in docs),
              "withheld": sum(d["withheld"] for d in docs), "redacted": sum(bool(d["redactions"]) for d in docs),
              "natives": sum(d["native"] for d in docs), "files": len(listing) + 1, "bytes": sum(x["bytes"] for x in listing),
              "first": _fmt_no(prefix, first, pad), "last": _fmt_no(prefix, last, pad), "manifest_sha256": msha,
              "privilege_log_entries": len(plog), "load_file": f"DATA/{base}.dat", "generated_at": iso(time.time()),
              "rerun": locked}
    _begin(case)
    con.execute("UPDATE review_productions SET result=? WHERE id=?", (json.dumps(result), pid))
    case.audit("production.rerun" if locked else "production.create", actor, f"production:{pid}", {
        k: result[k] for k in ("folder", "documents", "pages", "withheld", "redacted", "natives", "files", "first", "last",
                               "manifest_sha256")} | {"name": prod["name"]})
    con.commit()
    return result


def _privilege_docx(path: str, case_name: str, prod_name: str, cols: list[str], rows: list[dict]) -> None:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Pt
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = sec.page_height, sec.page_width
    doc.add_heading("Privilege and redaction log", level=1)
    doc.add_paragraph(f"Case: {case_name}    Production: {prod_name}    Entries: {len(rows)}")
    if not rows:
        doc.add_paragraph("No documents were withheld or redacted in this production.")
    else:
        t = doc.add_table(rows=1, cols=len(cols))
        t.style = "Table Grid"
        for i, c in enumerate(cols):
            cell = t.rows[0].cells[i]
            cell.text = c.title()
            for p in cell.paragraphs:
                for r in p.runs:
                    r.bold = True
                    r.font.size = Pt(8)
        for row in rows:
            cells = t.add_row().cells
            for i, c in enumerate(cols):
                cells[i].text = str(row.get(c, "") or "")
                for p in cells[i].paragraphs:
                    for r in p.runs:
                        r.font.size = Pt(8)
    doc.core_properties.author = TOOL_NAME
    doc.save(path)


def run_production_job(case_path: str, job_id: int, pid: int, actor: str | None):
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="render", started_at=time.time(), pid=os.getpid(), message="Rendering documents")
        last = [0.0]

        def progress(phase, done, total):
            if time.time() - last[0] > 0.5:
                last[0] = time.time()
                case.job_update(job_id, phase=phase, done=done + (total if phase == "write" else 0), total=total * 2,
                                message=("Rendering" if phase == "render" else "Writing") + f" document {done + 1} of {total}")
        res = build_production(case, pid, actor, progress)
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), done=res["documents"] * 2,
                        total=res["documents"] * 2, message=f"Production {res['first']} - {res['last']}: {res['documents']} documents")
    except BaseException as exc:  # noqa: BLE001
        try:
            if case.db.in_transaction:
                case.db.rollback()
            detail = exc.detail if isinstance(exc, HTTPException) else f"{type(exc).__name__}: {exc}"
            case.job_update(job_id, status="failed", message=str(detail)[:2000], finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()


@router.post("/cases/{c}/review/productions/{pid}/run")
def run_production(c: str, pid: int, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    actor = actor_of(request)
    if _dict(body).get("wait"):
        with st.rw(c) as case:
            res = build_production(case, pid, actor)
            return {"result": res, "production": _prod_out(case.db, _need_prod(case.db, pid))}
    with st.rw(c) as case:
        _need_prod(case.db, pid)
        job_id = case.job_create("production", {"production_id": pid})
        path = case.path
    st.start_job_thread(path, job_id, run_production_job, path, job_id, pid, actor)
    return {"job_id": job_id}


@router.get("/cases/{c}/review/productions/{pid}/file")
def production_file(c: str, pid: int, path: str, request: Request):
    st = state_of(request)
    root = os.path.realpath(os.path.join(st.case_path(c), "exports", f"production-{pid}"))
    p = os.path.realpath(os.path.join(root, *[x for x in path.replace("\\", "/").split("/") if x not in ("", ".", "..")]))
    if not p.startswith(root + os.sep) or not os.path.isfile(p):
        _bad("File not found", 404)
    st.audit(st.case_path(c), "production.download", actor_of(request), f"production:{pid}", {"path": path})
    return FileResponse(p, filename=os.path.basename(p))


@router.get("/cases/{c}/review/productions/{pid}/files")
def production_files(c: str, pid: int, request: Request):
    st = state_of(request)
    mf = os.path.join(st.case_path(c), "exports", f"production-{pid}", "manifest.json")
    if not os.path.isfile(mf):
        return {"files": [], "documents": []}
    with open(mf, encoding="utf-8") as f:
        m = json.load(f)
    return {"files": m.get("files", []) + [{"path": "manifest.json", "sha256": _sha_file(mf)[0], "bytes": os.path.getsize(mf)}],
            "documents": m.get("documents", [])}
