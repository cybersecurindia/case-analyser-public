"""Document text/metadata extraction (PDF, Office, ODF, RTF, HTML, XML, JSON, CSV)."""
from __future__ import annotations

import html as _html
import io
import json
import logging
import re
import struct
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Optional

from .textutil import decode_bytes, iso, parse_iso, parse_pdf_date, strings, tidy, to_epoch

logging.getLogger("pypdf").setLevel(logging.ERROR)
logging.getLogger("openpyxl").setLevel(logging.ERROR)

PDF_TIME_BUDGET = 90.0
SCANNED_PAGE_MIN_CHARS = 25    # fewer text-layer chars + images on the page -> OCR it


class Encrypted(Exception):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


class TextBuf:
    def __init__(self, cap: int):
        self.cap = cap
        self.parts: list[str] = []
        self.n = 0

    def add(self, s: str) -> bool:
        if not s:
            return self.n < self.cap
        if self.n >= self.cap:
            return False
        self.parts.append(s)
        self.n += len(s)
        return self.n < self.cap

    @property
    def full(self) -> bool:
        return self.n >= self.cap

    def text(self) -> str:
        return "".join(self.parts)[: self.cap]


# ------------------------------------------------------------------ PDF

def extract_pdf(f, opts) -> dict:
    from pypdf import PdfReader
    r = PdfReader(f, strict=False)
    status = None
    used_pw = None
    if r.is_encrypted:
        ok = False
        for pw in [""] + list(opts.passwords or []):
            try:
                if r.decrypt(pw):
                    ok = True
                    used_pw = pw
                    break
            except Exception as e:  # missing crypto backend etc.
                status = f"cannot decrypt: {e}"
                break
        if not ok:
            raise Encrypted(status or "PDF is password protected")
    meta: dict = {}
    try:
        info = r.metadata or {}
        for k, mk in (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"),
                      ("/Creator", "creator"), ("/Producer", "producer"), ("/Keywords", "keywords")):
            v = info.get(k)
            if v:
                meta[mk] = str(v)[:1000]
        c = parse_pdf_date(info.get("/CreationDate"))
        m = parse_pdf_date(info.get("/ModDate"))
        if c:
            meta["created"] = iso(c)
        if m:
            meta["modified"] = iso(m)
    except Exception:
        c = None
    pages = len(r.pages)
    meta["pages"] = pages
    if r.is_encrypted:
        meta["encrypted"] = True
    texts: list = []
    scanned: list = []          # 0-based pages with (almost) no text layer but images -> OCR candidates
    t0 = time.monotonic()
    total = 0
    for i, page in enumerate(r.pages):
        if total >= opts.max_text_chars or time.monotonic() - t0 > PDF_TIME_BUDGET:
            meta["text_truncated_at_page"] = i
            break
        try:
            t = page.extract_text() or ""
        except Exception:
            t = ""
        texts.append(t)
        total += len(t)
        if len(t.strip()) < SCANNED_PAGE_MIN_CHARS:
            from .ocr import pdf_page_has_images
            if pdf_page_has_images(page):
                scanned.append(i)
    if not scanned and texts and not any(t.strip() for t in texts):
        scanned = list(range(len(texts)))   # image-only document (e.g. inline images): OCR every page
    ocr_text: dict = {}
    if scanned:
        meta["scanned_pages"] = len(scanned)
        if getattr(opts, "ocr", True):
            try:
                from .ocr import ocr_pdf_pages
                ocr_text, om = ocr_pdf_pages(f, scanned, opts, used_pw)
            except Exception as e:  # noqa: BLE001 - OCR failure must not lose the text layer
                ocr_text, om = {}, False
                meta["ocr_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            if om is None:
                meta["ocr_unavailable"] = True
            elif om:
                meta["ocr"] = om
        else:
            meta["ocr_skipped"] = True
    buf = TextBuf(opts.max_text_chars)
    for i, t in enumerate(texts):
        o = ocr_text.get(i)
        if o and o.strip():
            t = (t.strip() + "\n" if t.strip() else "") + o
            marker = f"\n\n--- Page {i + 1} (OCR) ---\n" if pages > 1 else ""
        else:
            marker = f"\n\n--- Page {i + 1} ---\n" if pages > 1 else ""
        buf.add(marker)
        buf.add(t)
        if buf.full:
            break
    text = buf.text()
    if pages and not text.strip() and not ocr_text:
        alt = _pdfium_text(f, used_pw, opts)      # pypdf found nothing: second engine (PDFium) before giving up
        if alt.strip():
            text = alt
            meta["text_engine"] = "pdfium"
    if pages and not text.strip():
        meta["no_text_layer"] = True  # scanned PDF with no OCR result
    return {"text": text, "meta": meta, "doc_time": c}


def _pdfium_text(f, password, opts) -> str:
    try:
        import pypdfium2 as pdfium
        f.seek(0)
        doc = pdfium.PdfDocument(f.read(), password=password or None)
    except Exception:  # noqa: BLE001
        return ""
    buf = TextBuf(opts.max_text_chars)
    try:
        n = len(doc)
        for i in range(n):
            try:
                tp = doc[i].get_textpage()
                t = tp.get_text_range() or ""
            except Exception:  # noqa: BLE001
                t = ""
            buf.add((f"\n\n--- Page {i + 1} ---\n" if n > 1 else "") + t)
            if buf.full:
                break
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
    return buf.text()


# ------------------------------------------------------------------ OOXML

def _core_props(z: zipfile.ZipFile) -> tuple[dict, Optional[float]]:
    meta: dict = {}
    created = None
    try:
        root = ET.fromstring(z.read("docProps/core.xml"))
        for el in root:
            k = _local(el.tag)
            v = (el.text or "").strip()
            if not v:
                continue
            if k == "creator":
                meta["author"] = v
            elif k == "lastModifiedBy":
                meta["last_modified_by"] = v
            elif k in ("title", "subject", "description", "keywords", "category", "revision", "contentStatus",
                       "language", "identifier", "version"):
                meta[k] = v
            elif k == "created":
                created = parse_iso(v)
                meta["created"] = iso(created) if created else v
            elif k == "modified":
                mt = parse_iso(v)
                meta["modified"] = iso(mt) if mt else v
            elif k == "lastPrinted":
                meta["last_printed"] = v
    except Exception:
        pass
    try:
        root = ET.fromstring(z.read("docProps/app.xml"))
        for el in root:
            k = _local(el.tag)
            v = (el.text or "").strip()
            if k in ("Application", "Company", "Pages", "Words", "Slides", "TotalTime", "Manager",
                     "AppVersion", "Template", "Characters", "CharactersWithSpaces", "Lines", "Paragraphs",
                     "Notes", "HiddenSlides", "DocSecurity", "HyperlinkBase") and v:
                meta[k.lower()] = int(v) if v.isdigit() else v
                if k == "TotalTime" and v.isdigit():   # document-artifacts: explicit unit for reports
                    meta["total_edit_time_minutes"] = int(v)
    except Exception:
        pass
    return meta, created


_T_TAGS = {"t", "delText"}
_NL_TAGS = {"p", "br", "cr", "tr"}
_TAB_TAGS = {"tab", "tc"}


def _ooxml_xml_text(data: bytes, buf: TextBuf) -> None:
    try:
        for _ev, el in ET.iterparse(io.BytesIO(data), events=("end",)):
            k = _local(el.tag)
            if k in _T_TAGS:
                if el.text:
                    buf.add(el.text)
            elif k in _NL_TAGS:
                buf.add("\n")
                if k == "p":
                    el.clear()
            elif k in _TAB_TAGS:
                buf.add("\t")
            if buf.full:
                return
    except ET.ParseError:
        buf.add(_strip_tags(data.decode("utf-8", "replace")))


def _natural(name: str):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", name)]


def extract_docx(f, opts) -> dict:
    with zipfile.ZipFile(f) as z:
        names = z.namelist()
        meta, created = _core_props(z)
        buf = TextBuf(opts.max_text_chars)
        main = [n for n in names if re.fullmatch(r"word/document\d*\.xml", n)] or \
               [n for n in names if n.startswith("word/") and n.endswith(".xml") and "document" in n]
        extra = sorted(n for n in names if re.fullmatch(
            r"word/(header|footer|footnotes|endnotes|comments)\d*\.xml", n))
        for n in main + extra:
            if n in extra:
                buf.add(f"\n\n[{n.split('/')[-1].rsplit('.', 1)[0]}]\n")
            _ooxml_xml_text(z.read(n), buf)
        emb = [n.split("/")[-1] for n in names if "/embeddings/" in n]
        if emb:
            meta["embedded"] = emb[:100]
        if any(n.endswith("vbaProject.bin") for n in names):
            meta["macros"] = True
    return {"text": tidy(buf.text()), "meta": meta, "doc_time": created}


def extract_pptx(f, opts) -> dict:
    with zipfile.ZipFile(f) as z:
        names = z.namelist()
        meta, created = _core_props(z)
        buf = TextBuf(opts.max_text_chars)
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=_natural)
        notes = {re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1): n for n in names
                 if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)}
        meta["slides"] = len(slides)
        for i, n in enumerate(slides, 1):
            buf.add(f"\n--- Slide {i} ---\n")
            _ooxml_xml_text(z.read(n), buf)
            num = re.search(r"(\d+)\.xml$", n).group(1)
            if num in notes:
                buf.add("\n[Notes]\n")
                _ooxml_xml_text(z.read(notes[num]), buf)
            if buf.full:
                break
        if any(n.endswith("vbaProject.bin") for n in names):
            meta["macros"] = True
    return {"text": tidy(buf.text()), "meta": meta, "doc_time": created}


def _cell_str(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") else v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def extract_xlsx(f, opts) -> dict:
    import openpyxl
    with zipfile.ZipFile(f) as z:
        meta, created = _core_props(z)
        macros = any(n.endswith("vbaProject.bin") for n in z.namelist())
    f.seek(0)
    wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
    buf = TextBuf(opts.max_text_chars)
    sheets = []
    try:
        for ws in wb.worksheets:
            sheets.append(ws.title)
            buf.add(f"\n=== Sheet: {ws.title} ===\n")
            rows = 0
            for row in ws.iter_rows(values_only=True):
                rows += 1
                if rows > opts.max_sheet_rows:
                    buf.add(f"[... truncated after {opts.max_sheet_rows} rows]\n")
                    break
                cells = [_cell_str(v) for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    if not buf.add("\t".join(cells) + "\n"):
                        break
            if buf.full:
                break
    finally:
        wb.close()
    meta["sheets"] = sheets
    if macros:
        meta["macros"] = True
    return {"text": buf.text().strip(), "meta": meta, "doc_time": created}


# ------------------------------------------------------------------ ODF / EPUB

def _strip_tags(x: str) -> str:
    x = re.sub(r"<!--.*?-->", " ", x, flags=re.S)
    x = re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: m.group(1).replace("<", " "), x, flags=re.S)
    x = re.sub(r"<[^>]*>", " ", x)
    return _html.unescape(x)


def extract_odf(f, opts) -> dict:
    with zipfile.ZipFile(f) as z:
        content = z.read("content.xml").decode("utf-8", "replace")
        meta: dict = {}
        created = None
        try:
            m = z.read("meta.xml").decode("utf-8", "replace")
            for tag, key in (("dc:title", "title"), ("meta:initial-creator", "author"), ("dc:creator",
                             "last_modified_by"), ("meta:creation-date", "created"), ("dc:date", "modified"),
                             ("dc:subject", "subject"), ("meta:generator", "application")):
                mm = re.search(rf"<{tag}>(.*?)</{tag}>", m, re.S)
                if mm:
                    meta[key] = _html.unescape(mm.group(1).strip())
            created = parse_iso(meta.get("created", ""))
        except KeyError:
            pass
    x = content
    x = re.sub(r"<text:tab/>|</table:table-cell>", "\t", x)
    x = re.sub(r"<text:line-break/>|</text:p>|</text:h>|</table:table-row>|</draw:page>", "\n", x)
    x = re.sub(r"<text:s(?: text:c=\"(\d+)\")?/>", lambda m: " " * int(m.group(1) or 1), x)
    text = tidy(_strip_tags(x))
    return {"text": text[: opts.max_text_chars], "meta": meta, "doc_time": created}


def extract_epub(f, opts) -> dict:
    buf = TextBuf(opts.max_text_chars)
    meta: dict = {}
    with zipfile.ZipFile(f) as z:
        for n in sorted(z.namelist(), key=_natural):
            if n.lower().endswith(".opf"):
                o = z.read(n).decode("utf-8", "replace")
                for tag, key in (("dc:title", "title"), ("dc:creator", "author"), ("dc:date", "created")):
                    mm = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", o, re.S)
                    if mm:
                        meta[key] = _html.unescape(mm.group(1).strip())
            if n.lower().endswith((".xhtml", ".html", ".htm")):
                buf.add(_strip_tags(z.read(n).decode("utf-8", "replace")) + "\n")
                if buf.full:
                    break
    return {"text": tidy(buf.text()), "meta": meta, "doc_time": parse_iso(meta.get("created", ""))}


# ------------------------------------------------------------------ legacy OLE

def _ole_meta(ole) -> tuple[dict, Optional[float]]:
    meta: dict = {}
    created = None
    try:
        m = ole.get_metadata()
        for attr, key in (("title", "title"), ("subject", "subject"), ("author", "author"),
                          ("last_saved_by", "last_modified_by"), ("company", "company"),
                          ("creating_application", "application"), ("keywords", "keywords"),
                          ("comments", "comments")):
            v = getattr(m, attr, None)
            if v:
                meta[key] = v.decode("cp1252", "replace") if isinstance(v, bytes) else str(v)
        if m.create_time:
            created = to_epoch(m.create_time)
            meta["created"] = iso(created)
        if m.last_saved_time:
            meta["modified"] = iso(to_epoch(m.last_saved_time))
        if m.num_pages:
            meta["pages"] = m.num_pages
    except Exception:
        pass
    return meta, created


def _doc_text(ole) -> str:
    wd = ole.openstream("WordDocument").read()
    flags = struct.unpack("<H", wd[0x0A:0x0C])[0]
    table_name = "1Table" if flags & 0x0200 else "0Table"
    pos = 32
    csw = struct.unpack("<H", wd[pos:pos + 2])[0]
    pos += 2 + csw * 2
    cslw = struct.unpack("<H", wd[pos:pos + 2])[0]
    pos += 2 + cslw * 4
    pos += 2  # cbRgFcLcb
    fc_clx, lcb_clx = struct.unpack("<II", wd[pos + 33 * 8: pos + 33 * 8 + 8])
    table = ole.openstream(table_name).read()
    clx = table[fc_clx: fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc
        cb = struct.unpack("<H", clx[i + 1:i + 3])[0]
        i += 3 + cb
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("no piece table")
    lcb = struct.unpack("<I", clx[i + 1:i + 5])[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack(f"<{n + 1}I", plc[: (n + 1) * 4])
    out = []
    for k in range(n):
        pcd = plc[(n + 1) * 4 + k * 8: (n + 1) * 4 + (k + 1) * 8]
        fc = struct.unpack("<I", pcd[2:6])[0]
        cnt = cps[k + 1] - cps[k]
        if fc & 0x40000000:
            off = (fc & 0x3FFFFFFF) // 2
            out.append(wd[off: off + cnt].decode("cp1252", "replace"))
        else:
            out.append(wd[fc: fc + 2 * cnt].decode("utf-16-le", "replace"))
    t = "".join(out)
    t = re.sub(r"\x13[^\x13\x14\x15]*\x14", "", t)      # drop field codes, keep results
    t = t.replace("\r", "\n").replace("\x07", "\t").replace("\x0b", "\n").replace("\x0c", "\n")
    return re.sub(r"[\x00-\x08\x0e-\x1f]", "", t)


def _ppt_text(ole) -> str:
    data = ole.openstream("PowerPoint Document").read()
    out = []
    pos, n = 0, len(data)
    while pos + 8 <= n:
        ver_inst, rtype, rlen = struct.unpack("<HHI", data[pos:pos + 8])
        if (ver_inst & 0xF) == 0xF:  # container: descend
            pos += 8
            continue
        body = data[pos + 8: pos + 8 + rlen]
        if rtype == 0x0FA0:
            out.append(body.decode("utf-16-le", "replace"))
        elif rtype == 0x0FA8:
            out.append(body.decode("cp1252", "replace"))
        pos += 8 + rlen
    return "\n".join(s.replace("\r", "\n") for s in out)


def extract_ole_doc(f, kind: str, opts) -> dict:
    import olefile
    data = f.read(opts.max_read_bytes)
    ole = olefile.OleFileIO(data)
    try:
        meta, created = _ole_meta(ole)
        text = ""
        try:
            if kind == "doc":
                text = _doc_text(ole)
            elif kind == "ppt":
                text = _ppt_text(ole)
            elif kind == "xls":
                text = _xls_text(data, opts)
        except Exception as e:
            meta["extract_fallback"] = f"{type(e).__name__}"
            parts = []
            for path in ole.listdir():
                if path[0].startswith("\x05"):
                    continue
                try:
                    parts.append(strings(ole.openstream(path).read(32 * 1024 * 1024), min_len=6))
                except Exception:
                    pass
            text = "\n".join(parts)
    finally:
        ole.close()
    return {"text": tidy(text)[: opts.max_text_chars], "meta": meta, "doc_time": created}


def _xls_text(data: bytes, opts) -> str:
    import xlrd
    book = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO())
    buf = TextBuf(opts.max_text_chars)
    try:
        for sh in book.sheets():
            buf.add(f"\n=== Sheet: {sh.name} ===\n")
            for r in range(min(sh.nrows, opts.max_sheet_rows)):
                cells = []
                for c in sh.row(r):
                    v = c.value
                    if c.ctype == xlrd.XL_CELL_DATE:
                        try:
                            v = xlrd.xldate.xldate_as_datetime(v, book.datemode).isoformat(sep=" ")
                        except Exception:
                            pass
                    cells.append(_cell_str(v))
                while cells and not cells[-1]:
                    cells.pop()
                if cells and not buf.add("\t".join(cells) + "\n"):
                    break
            if buf.full:
                break
    finally:
        book.release_resources()
    return buf.text()


# ------------------------------------------------------------------ RTF

_RTF_DEST = {"aftncn", "aftnsep", "aftnsepc", "annotation", "atnauthor", "atndate", "atnicn", "atnid",
             "atnparent", "atnref", "atntime", "atrfend", "atrfstart", "author", "background", "bkmkend",
             "bkmkstart", "blipuid", "buptim", "category", "colorschememapping", "colortbl", "comment",
             "company", "creatim", "datafield", "datastore", "defchp", "defpap", "do", "doccomm", "docvar",
             "dptxbxtext", "ebcend", "ebcstart", "factoidname", "falt", "fchars", "ffdeftext", "ffentrymcr",
             "ffexitmcr", "ffformat", "ffhelptext", "ffl", "ffname", "ffstattext", "field", "file", "filetbl",
             "fldinst", "fldtype", "fname", "fontemb", "fontfile", "fonttbl", "footer", "footerf", "footerl",
             "footerr", "footnote", "formfield", "ftncn", "ftnsep", "ftnsepc", "g", "generator", "gridtbl",
             "header", "headerf", "headerl", "headerr", "hl", "hlfr", "hlinkbase", "hlloc", "hlsrc", "hsv",
             "htmltag", "info", "keycode", "keywords", "latentstyles", "lchars", "levelnumbers", "leveltext",
             "lfolevel", "linkval", "list", "listlevel", "listname", "listoverride", "listoverridetable",
             "listpicture", "liststylename", "listtable", "listtext", "lsdlockedexcept", "macc", "maccPr",
             "mailmerge", "maln", "malnScr", "manager", "margPr", "mbar", "mbarPr", "mbaseJc", "mbegChr",
             "mborderBox", "mborderBoxPr", "mbox", "mboxPr", "mchr", "mcount", "mctrlPr", "md", "mdeg",
             "mdegHide", "mden", "mdiff", "mdPr", "me", "mendChr", "meqArr", "meqArrPr", "mf", "mfName",
             "mfPr", "mfunc", "mfuncPr", "mgroupChr", "mgroupChrPr", "mgrow", "mhideBot", "mhideLeft",
             "mhideRight", "mhideTop", "mhtmltag", "mlim", "mlimloc", "mlimlow", "mlimlowPr", "mlimupp",
             "mlimuppPr", "mm", "mmaddfieldname", "mmath", "mmathPict", "mmathPr", "mmaxdist", "mmc",
             "mmcJc", "mmconnectstr", "mmconnectstrdata", "mmcPr", "mmcs", "mmdatasource", "mmheadersource",
             "mmmailsubject", "mmodso", "mmodsofilter", "mmodsofldmpdata", "mmodsomappedname", "mmodsoname",
             "mmodsorecipdata", "mmodsosort", "mmodsosrc", "mmodsotable", "mmodsoudl", "mmodsoudldata",
             "mmodsouniquetag", "mmPr", "mmquery", "mmr", "mnary", "mnaryPr", "mnoBreak", "mnum", "mobjDist",
             "moMath", "moMathPara", "moMathParaPr", "mopEmu", "mphant", "mphantPr", "mplcHide", "mpos", "mr",
             "mrad", "mradPr", "mrPr", "msepChr", "mshow", "mshp", "msPre", "msPrePr", "msSub", "msSubPr",
             "msSubSup", "msSubSupPr", "msSup", "msSupPr", "mstrikeBLTR", "mstrikeH", "mstrikeTLBR",
             "mstrikeV", "msub", "msubHide", "msup", "msupHide", "mtransp", "mtype", "mvertJc", "mvfmf",
             "mvfml", "mvtof", "mvtol", "mzeroAsc", "mzeroDesc", "mzeroWid", "nesttableprops", "nextfile",
             "nonesttables", "objalias", "objclass", "objdata", "object", "objname", "objsect", "objtime",
             "oldcprops", "oldpprops", "oldsprops", "oldtprops", "oleclsid", "operator", "panose", "password",
             "passwordhash", "pgp", "pgptbl", "picprop", "pict", "pn", "pnseclvl", "pntext", "pntxta",
             "pntxtb", "printim", "private", "propname", "protend", "protstart", "protusertbl", "pxe",
             "result", "revtbl", "revtim", "rsidtbl", "rxe", "shp", "shpgrp", "shpinst", "shppict", "shprslt",
             "shptxt", "sn", "sp", "staticval", "stylesheet", "subject", "sv", "svb", "tc", "template",
             "themedata", "title", "txe", "ud", "upr", "userprops", "wgrffmtfilter", "windowcaption",
             "writereservation", "writereservhash", "xe", "xform", "xmlattrname", "xmlattrvalue", "xmlclose",
             "xmlname", "xmlnstbl", "xmlopen"}
_RTF_SPECIAL = {"par": "\n", "sect": "\n\n", "page": "\n\n", "line": "\n", "tab": "\t", "emdash": "\u2014",
                "endash": "\u2013", "emspace": "\u2003", "enspace": "\u2002", "qmspace": "\u2005",
                "bullet": "\u2022", "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201C",
                "rdblquote": "\u201D", "row": "\n", "cell": "\t", "nestcell": "\t"}
_RTF_TOK = re.compile(r"\\([a-z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-fA-F]{2})|\\([^a-z])|([{}])|[\r\n]+|(.)",
                      re.I | re.S)


def rtf_to_text(rtf: str) -> str:
    stack = []
    ignorable = False
    ucskip = 1
    curskip = 0
    out = []
    cp = "cp1252"
    m0 = re.search(r"\\ansicpg(\d+)", rtf[:2000])
    if m0:
        cp = "cp" + m0.group(1)
        try:
            "".encode(cp)
        except LookupError:
            cp = "cp1252"
    hexbuf = bytearray()

    def flush_hex():
        if hexbuf:
            out.append(hexbuf.decode(cp, "replace"))
            hexbuf.clear()

    for m in _RTF_TOK.finditer(rtf):
        word, arg, hexc, char, brace, tchar = m.groups()
        if hexc is None:
            flush_hex()
        if brace:
            curskip = 0
            if brace == "{":
                stack.append((ucskip, ignorable))
            elif stack:
                ucskip, ignorable = stack.pop()
        elif char:
            curskip = 0
            if char == "~":
                if not ignorable:
                    out.append("\xa0")
            elif char in "{}\\":
                if not ignorable:
                    out.append(char)
            elif char == "*":
                ignorable = True
        elif word:
            curskip = 0
            if word in _RTF_DEST:
                ignorable = True
            elif ignorable:
                pass
            elif word in _RTF_SPECIAL:
                out.append(_RTF_SPECIAL[word])
            elif word == "uc":
                ucskip = int(arg or 1)
            elif word == "u":
                c = int(arg or 0)
                if c < 0:
                    c += 0x10000
                out.append(chr(c))
                curskip = ucskip
        elif hexc:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                hexbuf.append(int(hexc, 16))
        elif tchar:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                out.append(tchar)
    flush_hex()
    return "".join(out)


# ------------------------------------------------------------------ markup / data

def extract_html(raw: bytes, opts) -> dict:
    from .mail import html_to_text
    enc = None
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.I)
    if m:
        enc = m.group(1).decode("ascii", "replace")
        try:
            "".encode(enc)
        except LookupError:
            enc = None
    text, _ = decode_bytes(raw, encoding=enc)
    body, title = html_to_text(text)
    meta: dict = {}
    if title:
        meta["title"] = title[:500]
    for name in ("author", "description", "keywords", "generator"):
        mm = re.search(rf"<meta[^>]+name=[\"']{name}[\"'][^>]+content=[\"']([^\"']*)", text[:20000], re.I)
        if mm:
            meta[name] = _html.unescape(mm.group(1))[:500]
    if title:
        body = title + "\n\n" + body
    return {"text": body, "meta": meta}


def extract_xml(raw: bytes, opts) -> dict:
    text, _ = decode_bytes(raw)
    meta: dict = {}
    m = re.search(r"<([A-Za-z_][\w:.-]*)", re.sub(r"<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>", "", text[:4096],
                                                  flags=re.S))
    if m:
        meta["root"] = m.group(1)
    return {"text": tidy(_strip_tags(text)), "meta": meta}


def _json_walk(o, path: str, buf: TextBuf, depth=0):
    if buf.full or depth > 60:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            _json_walk(v, f"{path}.{k}" if path else str(k), buf, depth + 1)
    elif isinstance(o, list):
        for v in o:
            _json_walk(v, path, buf, depth + 1)
    elif isinstance(o, str):
        if o.strip():
            buf.add(f"{path.rsplit('.', 1)[-1]}: {o}\n")
    elif isinstance(o, (int, float)) and not isinstance(o, bool):
        buf.add(f"{path.rsplit('.', 1)[-1]}: {o}\n")


def extract_json(raw: bytes, opts) -> dict:
    text, _ = decode_bytes(raw)
    meta: dict = {}
    try:
        obj = json.loads(text)
    except ValueError:
        # JSON lines?
        objs = []
        for ln in text.splitlines()[:100000]:
            ln = ln.strip()
            if ln:
                try:
                    objs.append(json.loads(ln))
                except ValueError:
                    objs = None
                    break
        if not objs:
            return {"text": text[: opts.max_text_chars], "meta": {"json_valid": False}}
        obj = objs
        meta["json_lines"] = len(objs)
    buf = TextBuf(opts.max_text_chars)
    _json_walk(obj, "", buf)
    if isinstance(obj, dict):
        meta["keys"] = list(obj)[:50]
    elif isinstance(obj, list):
        meta["items"] = len(obj)
    return {"text": buf.text(), "meta": meta, "obj": obj}


def extract_csv(raw: bytes, opts) -> dict:
    text, enc = decode_bytes(raw)
    lines = text.splitlines()
    meta: dict = {"rows": len(lines), "encoding": enc}
    if lines:
        first = lines[0]
        d = max(("\t", ",", ";", "|"), key=first.count)
        if first.count(d):
            meta["delimiter"] = d
            meta["columns"] = [c.strip().strip('"') for c in first.split(d)][:100]
    return {"text": text[: opts.max_text_chars], "meta": meta}
