"""Native item viewer: renders each document the way it looks in its application, as a DERIVED reading aid.

  GET /api/cases/{c}/items/{id}/render?part=&page=&sheet=&offset=&limit=&dpi=&q=&table=&pretty=
    part = ''      -> typed JSON payload (below)
           'page'  -> image/png of PDF page `page` (1-based) at `dpi` (36..300, default 110)
           'image' -> image/png of a picture the browser cannot show natively (TIFF, BMP variants, ...), frame `page`
           'find'  -> PDF find-in-document {q, hits: [{page, rects, snippet}], total}
           'table' -> SQLite table rows {table, columns, types, rows, offset, limit}
           'source'-> HTML source as text lines (paged with offset/limit)

  Payload = {kind, item_id, name, ext, mime, sha256, derived: true, notice, ...}
    kind: sheet | document | slides | pdf | email | html | text | image | media | listing | sqlite | none | unavailable
    See analyser/features/viewer_render/* for each kind's fields.

Forensic rules: natives are read ONLY from the case store (never from the source path) and never modified; every
HTML-ish output is sanitised by a strict allowlist (no scripts, handlers, forms, frames or remote loads) and the UI
additionally renders it in a sandboxed iframe with a network-blocking CSP. The Text and Hex tabs remain the
authoritative views of the extracted text and the original bytes. Results are cached per item in memory (LRU).
"""
from __future__ import annotations

import atexit
import io
import re
import threading
import zipfile
from collections import OrderedDict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import state_of

router = APIRouter()

NOTICE = "Rendered view (derived, for reading) — Text/Hex tabs show the extracted text / original bytes."
MAX_RENDER = 300 * 1024 * 1024        # natives larger than this are not rendered
MAX_TEXT_BYTES = 16 * 1024 * 1024      # text views read at most this many bytes
MAX_EXTRACTED = 2_000_000

SHEET_EXT = {"xlsx", "xlsm", "xltx", "xltm", "xls", "xlt", "ods", "ots", "csv", "tsv", "tab"}
DOCX_EXT = {"docx", "docm", "dotx", "dotm"}
LEGACY_DOC_EXT = {"doc": "Legacy Word format", "dot": "Legacy Word template", "wps": "Microsoft Works document",
                  "wpd": "WordPerfect document", "pages": "Apple Pages document", "hwp": "Hangul document",
                  "odp": "OpenDocument presentation", "ppt": "Legacy PowerPoint format",
                  "pps": "Legacy PowerPoint show", "pot": "Legacy PowerPoint template", "key": "Keynote presentation",
                  "xps": "XPS document", "epub": "EPUB book"}
PPTX_EXT = {"pptx", "pptm", "ppsx", "ppsm", "potx", "potm"}
HTML_EXT = {"html", "htm", "xhtml", "shtml"}
BROWSER_IMG = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "image/svg+xml", "image/x-icon",
               "image/vnd.microsoft.icon", "image/avif"}
TEXT_EXT = {"txt", "log", "json", "xml", "md", "ini", "cfg", "conf", "yaml", "yml", "toml", "py", "js", "ts", "c",
            "h", "cpp", "java", "cs", "go", "rs", "sh", "ps1", "bat", "cmd", "sql", "php", "rb", "css", "vcf", "ics",
            "plist", "srt", "vtt", "nfo", "reg", "eml_hdr", "har", "geojson", "kml", "gpx", "rss", "atom", "lst",
            "properties", "gradle", "csv_txt"}
AUDIO_OK = {"audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave", "audio/ogg", "audio/webm",
            "audio/flac", "audio/x-flac", "audio/aac", "audio/mp4", "audio/x-m4a", "audio/opus"}
AUDIO_OK_EXT = {"mp3", "wav", "ogg", "oga", "opus", "flac", "aac", "m4a", "weba"}
VIDEO_OK = {"video/mp4", "video/webm", "video/ogg"}
VIDEO_OK_EXT = {"mp4", "m4v", "webm", "ogv"}


# ================================================================ caches
class _LRU:
    def __init__(self, max_items: int, max_bytes: int | None = None, on_evict=None):
        self.d: OrderedDict = OrderedDict()
        self.max_items, self.max_bytes, self.on_evict = max_items, max_bytes, on_evict
        self.bytes = 0
        self.lock = threading.Lock()

    def get(self, k):
        with self.lock:
            if k in self.d:
                self.d.move_to_end(k)
                return self.d[k][0]
        return None

    def put(self, k, v, size: int = 0):
        evicted = []
        with self.lock:
            if k in self.d:
                self.bytes -= self.d.pop(k)[1]
            self.d[k] = (v, size)
            self.bytes += size
            while len(self.d) > self.max_items or (self.max_bytes and self.bytes > self.max_bytes and len(self.d) > 1):
                _, (ov, osz) = self.d.popitem(last=False)
                self.bytes -= osz
                evicted.append(ov)
        for ov in evicted:
            if self.on_evict:
                try:
                    self.on_evict(ov)
                except Exception:  # noqa: BLE001
                    pass

    def clear(self):
        with self.lock:
            items = list(self.d.values())
            self.d.clear()
            self.bytes = 0
        for v, _ in items:
            if self.on_evict:
                try:
                    self.on_evict(v)
                except Exception:  # noqa: BLE001
                    pass


def _close(obj):
    if hasattr(obj, "close"):
        obj.close()


PAYLOADS = _LRU(96, 192 * 1024 * 1024)
IMAGES = _LRU(256, 128 * 1024 * 1024)
OBJECTS = _LRU(6, on_evict=_close)       # parsed workbooks, sqlite temp copies, native bytes
atexit.register(OBJECTS.clear)   # deletes temporary SQLite copies on shutdown
_KEY_LOCKS: dict = {}
_KEY_LOCKS_LOCK = threading.Lock()


def _key_lock(k) -> threading.Lock:
    with _KEY_LOCKS_LOCK:
        if len(_KEY_LOCKS) > 512:
            _KEY_LOCKS.clear()
        return _KEY_LOCKS.setdefault(k, threading.Lock())


def _cached_obj(key, build):
    v = OBJECTS.get(key)
    if v is not None:
        return v
    with _key_lock(key):
        v = OBJECTS.get(key)
        if v is None:
            v = build()
            OBJECTS.put(key, v)
        return v


# ================================================================ item access
def _row(case, iid: int):
    r = case.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Item not found: {iid}")
    return r


def _has_native(case, row) -> bool:
    sha = row["sha256"]
    return bool(row["stored"] and sha and case.cas.has(sha))


_DECRYPTED = _LRU(8, 256 * 1024 * 1024)


def _case_passwords(case, row) -> list:
    import json
    try:
        ev = case.db.execute("SELECT options FROM evidence WHERE id=?", (row["evidence_id"],)).fetchone()
        return [str(p) for p in (json.loads(ev[0] or "{}").get("passwords") or []) if p]
    except Exception:  # noqa: BLE001
        return []


def _decrypt_view(case, row):
    """Items decrypted at ingest with a case password: decrypt the stored native again (in memory only) so the
    viewer can render it. Returns a row-like dict pointing at the decrypted bytes, or None."""
    m = _meta(row)
    is_pdf = (row["mime"] or "") == "application/pdf"
    if not m.get("decrypted") and not (is_pdf and m.get("encrypted")):
        return None
    key = (case.path, row["sha256"], "dec")
    data = _DECRYPTED.get(key)
    if data is None:
        raw = case.cas.read(row["sha256"], 0, None)
        if is_pdf:
            data = _decrypt_pdf(raw, _case_passwords(case, row))
        else:
            from analyser.extract.formats.crypto import decrypt
            data = decrypt(raw, _case_passwords(case, row))[0]
        if not data:
            return None
        _DECRYPTED.put(key, data, len(data))
    from analyser.extract import sniff
    ti = sniff(data[:65536], row["name"] or "", lambda: io.BytesIO(data))
    r = dict(row)
    r.update(ext=ti.ext if not is_pdf else "pdf", mime=ti.mime, _dec_key=key)
    return r


def _decrypt_pdf(raw: bytes, passwords: list):
    from pypdf import PdfReader, PdfWriter
    try:
        rd = PdfReader(io.BytesIO(raw), strict=False)
        if not rd.is_encrypted:
            return None
        for pw in [""] + passwords:
            try:
                if rd.decrypt(pw):
                    w = PdfWriter(clone_from=rd)
                    b = io.BytesIO()
                    w.write(b)
                    return b.getvalue()
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        return None
    return None


def _native(case, row, limit: int | None = None) -> bytes:
    if isinstance(row, dict) and row.get("_dec_key"):
        d = _DECRYPTED.get(row["_dec_key"]) or b""
        return d[:limit] if limit else d
    sha = row["sha256"]
    size = case.cas.size(sha)
    if limit is None and size > MAX_RENDER:
        raise _TooLarge(size)
    return case.cas.read(sha, 0, min(size, limit) if limit else None)


class _TooLarge(Exception):
    pass


MAX_UNZIPPED = 1536 * 1024 * 1024


def _zip_guard(data: bytes) -> bytes:
    """Office/ODF packages are ZIPs: refuse to parse ones whose declared expanded size is excessive (zip bombs)."""
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                total = sum(i.file_size for i in z.infolist())
        except zipfile.BadZipFile:
            return data
        if total > MAX_UNZIPPED:
            raise _TooLarge(total)
    return data


def _extracted(case, iid: int) -> str:
    r = case.db.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    return ((r[0] if r else None) or "")[:MAX_EXTRACTED]


def _meta(row) -> dict:
    import json
    try:
        return json.loads(row["meta"]) if row["meta"] else {}
    except (ValueError, TypeError):
        return {}


def classify(row, head: bytes = b"") -> str:
    ext = (row["ext"] or "").lower()
    name_ext = (row["name"] or "").rsplit(".", 1)[-1].lower() if "." in (row["name"] or "") else ""
    mime = (row["mime"] or "").lower()
    cat = row["category"] or ""
    if row["is_dir"] or cat == "Folder":
        return "listing"
    if ext in ("eml", "msg") or mime in ("message/rfc822", "application/vnd.ms-outlook") or (
            cat == "Email" and ext not in ("mbox", "pst", "ost")) or ext in ("tnef", "p7m", "p7s") or \
            mime in ("application/vnd.ms-tnef", "application/pkcs7-mime", "application/pkcs7-signature"):
        return "email"
    if mime == "application/vnd.sqlite3" or head.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    from analyser.features.viewer_render.formats import SHEET_FMTS, fmt_of
    f = fmt_of(ext, mime, name_ext)
    if f:
        return "fsheet" if f in SHEET_FMTS else "fdoc"
    if ext in SHEET_EXT or (mime == "text/csv" and ext not in TEXT_EXT):
        return "sheet"
    if ext in DOCX_EXT or "wordprocessingml" in mime:
        return "docx"
    if ext in ("odt", "ott") or mime == "application/vnd.oasis.opendocument.text":
        return "odt"
    if ext == "rtf" or mime in ("application/rtf", "text/rtf"):
        return "rtf"
    if ext in PPTX_EXT or "presentationml" in mime:
        return "pptx"
    if ext in LEGACY_DOC_EXT or name_ext in LEGACY_DOC_EXT:
        return "legacy"
    if ext == "pdf" or mime == "application/pdf":
        return "pdf"
    if ext in HTML_EXT or mime in ("text/html", "application/xhtml+xml"):
        return "html"
    if cat == "Picture" or mime.startswith("image/"):
        return "image"
    if cat in ("Video", "Audio") or mime.startswith(("video/", "audio/")):
        return "media"
    if row["is_container"]:
        return "listing"
    if ext in TEXT_EXT or mime.startswith("text/") or mime in ("application/json", "application/xml") or \
            cat in ("Text", "Log", "Contacts", "Calendar"):
        return "text"
    return "other"


def _base(row, kind: str) -> dict:
    return {"kind": kind, "item_id": row["id"], "name": row["name"], "ext": row["ext"], "mime": row["mime"],
            "sha256": row["sha256"], "size": row["size"], "derived": True, "notice": NOTICE}


# ================================================================ renderers
def _render(case, row, params: dict) -> dict:
    from analyser.features.viewer_render import doc, mail, pdf, sheet, slides, textview
    if _has_native(case, row):
        try:
            dec = _decrypt_view(case, row)
        except Exception:  # noqa: BLE001
            dec = None
        if dec is not None:
            p = _render(case, dec, params) if not isinstance(row, dict) else None
            if p is not None:
                p.setdefault("notices", [])
                if isinstance(p.get("notices"), list):
                    p["notices"].insert(0, "Decrypted in memory with a password from the case password list; the "
                                           "stored native remains the encrypted original.")
                return p
    head = (_native(case, row, 64) if isinstance(row, dict) and row.get("_dec_key") else
            case.cas.read(row["sha256"], 0, 64) if _has_native(case, row) else b"")
    kind = classify(row, head)
    key_base = (case.path, row["sha256"])
    if kind == "listing":
        return _listing(case, row, params)
    if row["status"] == "encrypted" and kind not in ("image", "media", "email"):
        return {**_base(row, "unavailable"), "reason": "encrypted",
                "message": row["status_detail"] or "This item is encrypted and cannot be rendered."}
    if not _has_native(case, row):
        txt = _extracted(case, row["id"])
        p = doc.render_text_approx(txt, kind, "Native not stored in the case", _meta(row))
        p["banner"] = ("The original bytes of this item are not in the case store (index-only ingest), so it cannot "
                       "be rendered natively. Showing the extracted text.")
        return {**_base(row, "document"), **p, "fallback": True}
    try:
        if kind == "sheet":
            book = _cached_obj(key_base + ("book",), lambda: sheet.open_book(_zip_guard(_native(case, row)), row["ext"]))
            off, lim = params["offset"], params["limit"] or 200
            return {**_base(row, "sheet"), **sheet.render(book, params["sheet"], off, min(lim, 2000))}
        if kind == "fsheet":
            from analyser.features.viewer_render import formats as vf
            f = vf.fmt_of(row["ext"], row["mime"])
            book = _cached_obj(key_base + ("book",), lambda: vf.open_sheet_book(f, _zip_guard(_native(case, row))))
            off, lim = params["offset"], params["limit"] or 200
            return {**_base(row, "sheet"), **sheet.render(book, params["sheet"], off, min(lim, 2000))}
        if kind == "fdoc":
            return _render_format(case, row)
        if kind == "docx":
            return {**_base(row, "document"), **doc.render_docx(_zip_guard(_native(case, row)))}
        if kind == "odt":
            return {**_base(row, "document"), **doc.render_odt(_zip_guard(_native(case, row)))}
        if kind == "rtf":
            return {**_base(row, "document"), **doc.render_rtf(_native(case, row))}
        if kind == "pptx":
            return {**_base(row, "slides"), **slides.render_pptx(_zip_guard(_native(case, row)))}
        if kind == "legacy":
            ext = (row["ext"] or (row["name"] or "").rsplit(".", 1)[-1]).lower()
            label = LEGACY_DOC_EXT.get(ext, "Legacy format")
            p = doc.render_text_approx(_extracted(case, row["id"]), ext, label, _meta(row))
            if ext in ("ppt", "pps", "pot", "odp", "key"):
                p["presentation"] = True
            return {**_base(row, "document"), **p}
        if kind == "pdf":
            info = pdf.info(_native(case, row))
            return {**_base(row, "pdf"), **info}
        if kind == "email":
            data = _native(case, row)
            if (row["ext"] or "").lower() == "msg" or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                p = mail.render_msg(data)
            else:
                p = mail.render_eml(data)
            _link_attachments(case, row, p)
            return {**_base(row, "email"), **p}
        if kind == "html":
            from analyser.features.viewer_render.sanitize import sanitise_html
            text = textview.decode_html(_native(case, row, MAX_TEXT_BYTES))
            san = sanitise_html(text)
            return {**_base(row, "html"), "format": "html", "html": san["html"], "blocked": san["blocked"],
                    "blocked_count": san["blocked_count"], "removed": san["removed"], "links": san["links"],
                    "truncated": (row["size"] or 0) > MAX_TEXT_BYTES}
        if kind == "sqlite":
            view = _cached_obj(key_base + ("sqlite",), lambda: _sqlite(case, row))
            return {**_base(row, "sqlite"), "format": "sqlite", "tables": view.tables(),
                    "notes": ["Opened read-only from a temporary copy of the stored native; the case copy is not "
                              "touched. Write-ahead-log (-wal) content is not included."]}
        if kind == "image":
            return {**_base(row, "image"), **_image_info(case, row)}
        if kind == "media":
            return {**_base(row, "media"), **_media_info(row)}
        if kind == "text":
            data = _native(case, row, MAX_TEXT_BYTES)
            p = textview.render_text(data, row["ext"], row["mime"] or "", params["offset"], params["limit"] or 2000,
                                     params["pretty"])
            p["truncated"] = (row["size"] or 0) > MAX_TEXT_BYTES
            return {**_base(row, "text"), **p}
    except _TooLarge as e:
        return {**_base(row, "unavailable"), "reason": "too_large",
                "message": f"This item is too large to render in the viewer ({e.args[0]:,} bytes). Use the Text/Hex "
                           "tabs or Open native."}
    except Exception as e:  # noqa: BLE001 — a damaged file must never break the viewer
        txt = _extracted(case, row["id"])
        p = doc.render_text_approx(txt, kind, "Could not render", _meta(row))
        p["banner"] = (f"This {kind.upper() if kind != 'legacy' else ''} file could not be rendered natively "
                       f"({type(e).__name__}: {str(e)[:160]}). Showing the extracted text.").replace("  ", " ")
        return {**_base(row, "document"), **p, "fallback": True, "error": f"{type(e).__name__}: {str(e)[:300]}"}
    # other: plain text if the bytes look like text, else the extracted text if any
    from analyser.features.viewer_render import textview as _tv
    head = case.cas.read(row["sha256"], 0, 8192)
    if head and b"\x00" not in head:
        try:
            head.decode("utf-8")
            looks_text = True
        except UnicodeDecodeError as e:
            looks_text = e.start >= len(head) - 4   # cut inside a multi-byte sequence at the end
        if looks_text:
            p = _tv.render_text(_native(case, row, MAX_TEXT_BYTES), row["ext"], row["mime"] or "", params["offset"],
                                params["limit"] or 2000, params["pretty"])
            p["truncated"] = (row["size"] or 0) > MAX_TEXT_BYTES
            return {**_base(row, "text"), **p}
    txt = _extracted(case, row["id"])
    if txt.strip():
        p = doc.render_text_approx(txt, row["ext"] or "", "No native renderer for this file type", _meta(row))
        p["banner"] = "No native renderer for this file type — showing the extracted text."
        return {**_base(row, "document"), **p, "fallback": True}
    return {**_base(row, "none"), "message": "No rendered view for this file type. Use the Hex tab to inspect the "
                                             "raw bytes, or Open native."}


def _render_format(case, row) -> dict:
    """Families of analyser/extract/formats; on failure the extracted-text approximation (never an error page)."""
    from analyser.features.viewer_render import doc
    from analyser.features.viewer_render import formats as vf
    f = vf.fmt_of(row["ext"], row["mime"])
    try:
        pk, p = vf.render_document(f, _zip_guard(_native(case, row)), _meta(row), _case_passwords(case, row))
        if pk == "document" and len(re.sub(r"<[^>]+>|&nbsp;|\s", "", p.get("html") or "")) < 1:
            txt = _extracted(case, row["id"])
            if txt.strip():
                raise ValueError("empty conversion")
        return {**_base(row, pk), **p}
    except _TooLarge:
        raise
    except Exception as e:  # noqa: BLE001
        ext = (row["ext"] or (row["name"] or "").rsplit(".", 1)[-1]).lower()
        label = LEGACY_DOC_EXT.get(ext) or vf.LABELS.get((f or "").split(":")[-1]) or "Document"
        p = doc.render_text_approx(_extracted(case, row["id"]), ext, label, _meta(row))
        if ext in ("ppt", "pps", "pot", "odp", "key"):
            p["presentation"] = True
        p["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return {**_base(row, "document"), **p}


def _sqlite(case, row):
    from analyser.features.viewer_render.sqlitedb import SqliteView
    return SqliteView(_native(case, row))


def _image_info(case, row) -> dict:
    from PIL import Image
    mime = (row["mime"] or "").lower()
    out = {"format": "image", "browser_native": mime in BROWSER_IMG, "frames": 1, "width": None, "height": None}
    try:
        data = _native(case, row)
        with Image.open(io.BytesIO(data)) as im:
            out["width"], out["height"] = im.size
            out["frames"] = getattr(im, "n_frames", 1) or 1
            out["mode"] = im.mode
            out["image_format"] = im.format
            if im.format in ("JPEG", "PNG", "GIF", "WEBP", "BMP", "ICO") and out["frames"] == 1:
                out["browser_native"] = True
            elif im.format in ("TIFF", "PCX", "PPM", "TGA", "SGI", "DDS", "PSD", "EPS") or out["frames"] > 1 \
                    and im.format == "TIFF":
                out["browser_native"] = False
    except _TooLarge:
        raise
    except Exception as e:  # noqa: BLE001
        out["decode_error"] = f"{type(e).__name__}: {str(e)[:160]}"
    return out


def _media_info(row) -> dict:
    mime = (row["mime"] or "").lower()
    ext = (row["ext"] or "").lower()
    is_video = (row["category"] == "Video") or mime.startswith("video/")
    playable = (mime in VIDEO_OK or ext in VIDEO_OK_EXT) if is_video else (mime in AUDIO_OK or ext in AUDIO_OK_EXT)
    return {"format": "media", "media": "video" if is_video else "audio", "playable": playable,
            "meta": {k: v for k, v in _meta(row).items() if isinstance(v, (str, int, float))}}


def _listing(case, row, params: dict) -> dict:
    off, lim = params["offset"], min(params["limit"] or 200, 1000)
    total = case.db.execute("SELECT COUNT(*) FROM items WHERE parent_id=?", (row["id"],)).fetchone()[0]
    rows = case.db.execute(
        "SELECT id, name, ext, size, mtime, category, is_dir, is_container, status, "
        "(SELECT COUNT(*) FROM items c WHERE c.parent_id=items.id) AS children "
        "FROM items WHERE parent_id=? ORDER BY is_dir DESC, name COLLATE NOCASE LIMIT ? OFFSET ?",
        (row["id"], lim, off)).fetchall()
    kids = [{"id": r["id"], "name": r["name"], "ext": r["ext"], "size": r["size"], "mtime": r["mtime"],
             "category": r["category"], "is_dir": bool(r["is_dir"]), "is_container": bool(r["is_container"]),
             "status": r["status"], "children": r["children"]} for r in rows]
    return {**_base(row, "listing"), "format": "listing", "container": row["category"], "total": total,
            "offset": off, "limit": lim, "children": kids, "status": row["status"],
            "status_detail": row["status_detail"]}


def _link_attachments(case, row, p: dict) -> None:
    kids = case.db.execute("SELECT id, name, size, category FROM items WHERE parent_id=? ORDER BY id",
                           (row["id"],)).fetchall()
    by_name: dict[str, list] = {}
    for k in kids:
        by_name.setdefault(k["name"], []).append(k)
    used = set()
    for a in p.get("attachments", []):
        cands = [k for k in by_name.get(a["name"], []) if k["id"] not in used]
        if not cands:   # unnamed parts get generated names at ingest: fall back to an unclaimed child of equal size
            cands = [k for k in kids if k["id"] not in used and k["size"] == a.get("size")
                     and not any(x.get("name") == k["name"] for x in p.get("attachments", []))]
        if cands:
            a["item_id"] = cands[0]["id"]
            a["category"] = cands[0]["category"]
            used.add(cands[0]["id"])
    for k in kids:
        if k["id"] not in used:
            p.setdefault("attachments", []).append({"name": k["name"], "size": k["size"], "item_id": k["id"],
                                                    "category": k["category"], "mime": None, "cid": None,
                                                    "inline": False})


# ================================================================ endpoint
def _int(v, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


@router.get("/cases/{c}/items/{iid}/render")
def render(c: str, iid: int, request: Request, part: str = "", page: int = 1, sheet: int = 0, offset: int = 0,
           limit: int = 0, dpi: float = 110, q: str = "", table: str = "", pretty: int = 0):
    st = state_of(request)
    offset = max(0, offset)
    limit = max(0, min(limit, 5000))
    with st.ro(c) as case:
        row = _row(case, iid)
        sha = row["sha256"]
        if part in ("page", "image"):
            dpi = max(36.0, min(300.0, float(dpi or 110)))
            key = (case.path, iid, sha, part, page, round(dpi))
            png = IMAGES.get(key)
            if png is None:
                if not _has_native(case, row):
                    raise HTTPException(404, "Native content is not in the case store")
                try:
                    try:
                        dec = _decrypt_view(case, row)
                    except Exception:  # noqa: BLE001
                        dec = None
                    data = _native(case, dec or row)
                except _TooLarge:
                    raise HTTPException(413, "Item too large to render")
                try:
                    png = _pdf_page(data, page, dpi) if part == "page" else _image_png(data, page)
                except IndexError as e:
                    raise HTTPException(404, f"No such page: {e}")
                except Exception as e:  # noqa: BLE001
                    raise HTTPException(422, f"Could not render: {type(e).__name__}: {str(e)[:200]}")
                IMAGES.put(key, png, len(png))
            return Response(png, media_type="image/png",
                            headers={"Cache-Control": "private, max-age=3600", "X-Derived": "rendered-view"})
        if part == "find":
            from analyser.features.viewer_render import pdf
            key = (case.path, iid, sha, "find", q)
            res = PAYLOADS.get(key)
            if res is None:
                if not _has_native(case, row):
                    raise HTTPException(404, "Native content is not in the case store")
                try:
                    dec = _decrypt_view(case, row)
                except Exception:  # noqa: BLE001
                    dec = None
                res = pdf.find(_native(case, dec or row), q[:200])
                PAYLOADS.put(key, res, 64 * len(res["hits"]))
            return res
        if part == "table":
            if not _has_native(case, row):
                raise HTTPException(404, "Native content is not in the case store")
            view = _cached_obj((case.path, sha, "sqlite"), lambda: _sqlite(case, row))
            try:
                return view.rows(table, offset, min(limit or 200, 1000))
            except KeyError:
                raise HTTPException(404, f"No such table: {table}")
        if part == "source":
            from analyser.features.viewer_render import textview
            if not _has_native(case, row):
                raise HTTPException(404, "Native content is not in the case store")
            data = _native(case, row, MAX_TEXT_BYTES)
            text = textview.decode_html(data)
            return textview.lines_payload(text, "detected", offset, limit or 2000, "html", False, False)
        if part:
            raise HTTPException(400, f"Unknown part: {part}")
        params = {"sheet": max(0, sheet), "offset": offset, "limit": limit, "pretty": bool(pretty)}
        key = (case.path, iid, sha, row["stored"], tuple(sorted(params.items())))
        res = PAYLOADS.get(key)
        if res is None:
            res = _render(case, row, params)
            PAYLOADS.put(key, res, _approx_size(res))
        return res


def _approx_size(p: dict) -> int:
    n = 0
    for k in ("html", "text"):
        v = p.get(k)
        if isinstance(v, str):
            n += len(v)
    if p.get("kind") == "slides":
        n += sum(len(s.get("src", "")) for sl in p.get("slides", []) for s in sl["shapes"])
    if p.get("kind") == "sheet":
        n += 64 * sum(len(r["c"]) for r in p.get("data", []))
    if p.get("kind") == "text":
        n += sum(len(x) for x in p.get("lines", []))
    return n + 1024


def _pdf_page(data: bytes, page: int, dpi: float) -> bytes:
    from analyser.features.viewer_render import pdf
    return pdf.page_png(data, page, dpi)


def _image_png(data: bytes, frame: int) -> bytes:
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as im:
        n = getattr(im, "n_frames", 1) or 1
        if not 1 <= frame <= n:
            raise IndexError(f"frame {frame} of {n}")
        im.seek(frame - 1)
        out = ImageOps.exif_transpose(im) if frame == 1 else im.copy()
        if out.mode not in ("RGB", "RGBA", "L", "LA"):
            out = out.convert("RGBA" if "A" in out.mode or out.mode == "P" else "RGB")
        out.thumbnail((4096, 4096))
        buf = io.BytesIO()
        out.save(buf, "PNG", compress_level=3)
        return buf.getvalue()
