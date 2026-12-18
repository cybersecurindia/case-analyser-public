"""Native views for the document families of analyser/extract/formats (all read from the stored native):

  document : DOC (own piece-table parser, headings/tables/bold/pictures), RTF (own parser incl. pictures),
             ODT/FODT/SXW, EPUB, MOBI/AZW, FB2, WordML 2003, Markdown/AsciiDoc/RST/LaTeX, Jupyter, iWork (preview
             PDF pages as images), HWP/HWPX/WPD/WRI/Works/Publisher/OneNote/... (paragraphs from the own extractors)
  slides   : PPT/PPS (own record parser), ODP/FODP/ODG/FODG/SXI, XPS/OXPS, VSDX, PPSX/POTX/POTM/Strict PPTX
  sheet    : XLS (+ decoded formulas), XLSB, SpreadsheetML 2003, DBF, Access MDB/ACCDB, Lotus/Quattro/Excel 2-4,
             FODS/SXC (via the ODS converter)
  html     : MHT/MHTML (cid/Content-Location resources inlined), Safari .webarchive
Every HTML payload is passed through the strict sanitiser.
"""
from __future__ import annotations

import base64
import io
import re
from typing import Optional

from .sanitize import sanitise_html

MIME_FMT = {
    "application/msword": "doc", "application/vnd.ms-powerpoint": "ppt", "application/rtf": "rtf", "text/rtf": "rtf",
    "application/vnd.oasis.opendocument.text": "odt", "application/vnd.oasis.opendocument.text-flat-xml": "odt",
    "application/vnd.oasis.opendocument.spreadsheet-flat-xml": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.presentation-flat-xml": "odp",
    "application/vnd.oasis.opendocument.graphics": "odp", "application/vnd.oasis.opendocument.graphics-flat-xml": "odp",
    "application/epub+zip": "epub", "application/x-mobipocket-ebook": "mobi", "application/x-fictionbook+xml": "fb2",
    "application/vnd.ms-xpsdocument": "xps", "application/vnd.ms-visio.drawing.main+xml": "vsdx",
    "application/vnd.ms-word.2003+xml": "wordml", "application/vnd.ms-excel.2003+xml": "spreadsheetml",
    "application/vnd.ms-excel.sheet.binary.macroenabled.12": "xlsb", "application/x-dbf": "dbf",
    "application/x-msaccess": "mdb", "application/vnd.lotus-1-2-3": "wk1", "application/x-quattro-pro": "wb",
    "text/markdown": "md", "text/asciidoc": "adoc", "text/x-rst": "rst", "application/x-tex": "tex",
    "application/x-ipynb+json": "ipynb", "application/x-webarchive": "webarchive", "multipart/related": "mht",
    "application/vnd.apple.pages": "iwork", "application/vnd.apple.numbers": "iwork",
    "application/vnd.apple.keynote": "iwork", "application/x-hwp": "hwp", "application/hwp+zip": "hwpx",
    "application/vnd.wordperfect": "text:wpd", "application/x-mswrite": "text:wri", "application/vnd.ms-works": "text:wps",
    "application/x-mspublisher": "text:pub", "application/vnd.visio": "text:vsd", "application/vnd.ms-project": "text:mpp",
    "application/onenote": "text:one", "image/vnd.djvu": "text:djvu", "application/vnd.mif": "text:mif",
    "application/x-framemaker": "text:fm", "application/vnd.uof": "text:uof",
    "application/vnd.adobe.indesign-idml-package": "idml", "application/vnd.oasis.opendocument.base": "text:odb",
    "application/vnd.ms-htmlhelp": "text:chm", "application/x-hwp-v3": "text:hwp3",
}
SHEET_FMTS = {"xls", "xlsb", "spreadsheetml", "dbf", "mdb", "wk1", "wb", "xl4", "ods"}
LABELS = {"wpd": "WordPerfect document", "wri": "Windows Write / early Word document", "wps": "Microsoft Works document",
          "pub": "Publisher document", "vsd": "Visio binary drawing", "mpp": "Project plan", "one": "OneNote section",
          "djvu": "DjVu document", "mif": "FrameMaker MIF", "fm": "FrameMaker document", "uof": "UOF document",
          "odb": "LibreOffice Base", "chm": "Compiled HTML Help", "hwp3": "Hangul 3.x document"}


def fmt_of(ext: str, mime: str, name_ext: str = "") -> Optional[str]:
    mime = (mime or "").lower()
    e = (ext or "").lower()
    if mime == "application/vnd.ms-excel" or e in ("xls", "xlt", "xlr"):
        return "xls"
    if mime == "application/vnd.oasis.opendocument.spreadsheet" and e in ("sxc", "stc", "fods"):
        return "ods"
    f = MIME_FMT.get(mime)
    if f:
        return f
    return {"doc": "doc", "dot": "doc", "ppt": "ppt", "pps": "ppt", "pot": "ppt", "fodt": "odt", "sxw": "odt",
            "stw": "odt", "fodp": "odp", "sxi": "odp", "fodg": "odp", "odg": "odp", "xps": "xps", "oxps": "xps",
            "vsdx": "vsdx", "epub": "epub", "mobi": "mobi", "azw": "mobi", "azw3": "mobi", "fb2": "fb2",
            "xlsb": "xlsb", "dbf": "dbf", "mdb": "mdb", "accdb": "mdb", "md": "md", "markdown": "md",
            "adoc": "adoc", "rst": "rst", "tex": "tex", "ipynb": "ipynb", "webarchive": "webarchive",
            "mht": "mht", "mhtml": "mht", "wk1": "wk1", "wks": "wk1", "wb2": "wb", "wb1": "wb", "wb3": "wb",
            "pages": "iwork", "numbers": "iwork", "key": "iwork", "hwp": "hwp", "hwpx": "hwpx", "idml": "idml"}.get(
        e) or ({"fodt": "odt"}.get(name_ext))


# ------------------------------------------------------------------ helpers
def _doc(fmt: str, html: str, fidelity: str, notices: list, meta: Optional[dict] = None, banner: str = "",
         headers=None, footers=None) -> dict:
    san = sanitise_html(html)
    out = {"format": fmt, "fidelity": fidelity, "html": san["html"], "blocked": san["blocked"],
           "removed": san["removed"], "headers": headers or [], "footers": footers or [], "comments": [],
           "revisions": None, "notices": notices}
    if meta:
        out["meta"] = meta
    if banner:
        out["banner"] = banner
    return out


def _paras(text: str) -> str:
    from analyser.extract.formats.common import paras_html
    return paras_html(text)


# ------------------------------------------------------------------ documents
def render_document(fmt: str, data: bytes, meta: dict, passwords: Optional[list] = None) -> tuple[str, dict]:
    """-> (payload kind, payload fields)"""
    from analyser.extract.formats import ebooks, markup, pagexml, xmldocs
    from analyser.extract.model import AnalyseOptions
    if fmt == "doc":
        import olefile
        from analyser.extract.formats.worddoc import WordDoc
        ole = olefile.OleFileIO(io.BytesIO(data))
        try:
            d = WordDoc(ole, 3_000_000)
            html, st = d.html()
            notes = ["Word binary document converted by the built-in parser: headings, paragraphs, lists, tables, "
                     "bold/italic/underline, alignment and inline pictures; page layout and fonts are approximated."]
            if d.fib.complex:
                notes.append("Fast-saved (complex) document: text assembled from the piece table.")
            if d.links:
                notes.append(f"{len(set(d.links))} hyperlink target(s) recorded in the metadata.")
            return "document", _doc("doc", html, "medium" if d.fib.word97 else "structural", notes,
                                    headers=d.headers, footers=d.footers)
        finally:
            ole.close()
    if fmt == "ppt":
        import olefile
        from analyser.extract.formats.pptbin import render_ppt
        ole = olefile.OleFileIO(io.BytesIO(data))
        try:
            return "slides", render_ppt(ole)
        finally:
            ole.close()
    if fmt == "rtf":
        from analyser.extract.formats import rtf
        d = rtf.parse(data, 3_000_000)
        html, notes = rtf.to_html(d)
        out = _doc("rtf", html, "medium", notes, headers=list(dict.fromkeys(d.stories["header"])),
                   footers=list(dict.fromkeys(d.stories["footer"])))
        out["banner"] = ("Rich Text converted by the built-in parser: paragraphs, headings, bold/italic/underline, "
                         "colours, tables and pictures are reproduced; fonts and page layout are approximated.")
        return "document", out
    if fmt == "odt":
        from analyser.extract.formats import odf
        from .doc import render_odt
        pkg = odf.Package(data, passwords)
        p = render_odt(data, pkg)
        if len(re.sub(r"<[^>]+>|&nbsp;|\s", "", p.get("html") or "")) < 1:   # formula / chart / empty body
            r = odf.extract(data, AnalyseOptions(passwords=passwords or []), "odt")
            p = _doc("odf", _paras(r["text"]), "structural",
                     ["OpenDocument without a text body (formula/chart/template): its content is shown as text."])
        if pkg.decrypted:
            p.setdefault("notices", []).insert(0, f"Encrypted OpenDocument ({pkg.encryption}) decrypted in memory "
                                                  "with a case password.")
        return "document", p
    if fmt == "odp":
        from analyser.extract.formats.odf import render_slides
        return "slides", render_slides(data)
    if fmt == "xps":
        return "slides", pagexml.render_xps(data)
    if fmt == "vsdx":
        return "slides", pagexml.render_vsdx(data)
    if fmt == "epub":
        p = ebooks.render_epub(data)
        return "document", _doc("epub", p["html"], p["fidelity"], p["notices"], p.get("meta"))
    if fmt == "mobi":
        p = ebooks.render_mobi(data)
        return "document", _doc("mobi", p["html"], p["fidelity"], p["notices"], p.get("meta"))
    if fmt == "fb2":
        p = ebooks.render_fb2(data)
        return "document", _doc("fb2", p["html"], p["fidelity"], p["notices"])
    if fmt == "wordml":
        return "document", _doc("wordml", xmldocs.wordml_html(data), "structural",
                                ["Word 2003 XML converted: paragraphs, headings, tables, bold/italic/underline."])
    if fmt in ("md", "adoc", "rst", "tex"):
        from analyser.extract.textutil import decode_bytes
        text, _e = decode_bytes(data[:16 * 1024 * 1024])
        _t, html = markup.convert(fmt, text)
        return "document", _doc(fmt, html, "structural", [f"{markup.LABEL[fmt]} source rendered as formatted text "
                                                         "(the Text tab shows the source)."])
    if fmt == "ipynb":
        return "document", _doc("ipynb", xmldocs.ipynb_html(data), "structural",
                                ["Jupyter notebook: markdown cells rendered, code cells and stored outputs shown; "
                                 "nothing is executed."])
    if fmt == "idml":
        st = xmldocs.idml_stories(data)
        return "document", _doc("idml", "".join("<section>" + _paras(s) + "</section><hr>" for s in st), "structural",
                                ["InDesign stories shown in document order; page layout is not reproduced."])
    if fmt == "hwp":
        import olefile
        from analyser.extract.formats.hwp import hwp5_paragraphs
        ole = olefile.OleFileIO(io.BytesIO(data))
        try:
            paras, _h = hwp5_paragraphs(ole, 3_000_000)
        finally:
            ole.close()
        return "document", _doc("hwp", "".join(f"<p>{_esc(p) or '&nbsp;'}</p>" for p in paras), "structural",
                                ["Hangul (HWP 5) paragraphs decoded by the built-in reader; fonts, tables and layout "
                                 "are simplified."])
    if fmt == "hwpx":
        from analyser.extract.formats.hwp import extract_hwpx
        r = extract_hwpx(data, AnalyseOptions())
        return "document", _doc("hwpx", "".join(f"<p>{_esc(p)}</p>" for p in r["text"].split("\n")), "structural",
                                ["HWPX paragraphs; layout simplified."])
    if fmt == "iwork":
        return "document", render_iwork(data, meta)
    if fmt in ("webarchive", "mht"):
        return "html", render_web(fmt, data)
    if fmt and fmt.startswith("text:"):
        k = fmt[5:]
        return "document", render_extracted(k, data)
    raise ValueError(f"no renderer for {fmt}")


def _esc(s: str) -> str:
    import html as H
    return H.escape(s).replace("\n", "<br>").replace("\t", "&emsp;")


def render_extracted(kind: str, data: bytes) -> dict:
    """Formats with a text-level extractor: paragraphs/tables from the own extractor, clearly marked."""
    from analyser.extract import AnalyseOptions, sniff
    from analyser.extract import formats
    ti = sniff(data[:65536], "x." + kind, lambda: io.BytesIO(data))
    k = ti.ext if ti.ext else kind
    r = formats.extract(k, lambda: io.BytesIO(data), "x." + kind, len(data), ti, AnalyseOptions(ocr=False)) or {}
    m = r.get("meta") or {}
    level = m.get("support_level", "partial")
    label = LABELS.get(kind, kind.upper())
    return _doc(kind, _paras(r.get("text") or "") or "<p><i>No text could be extracted.</i></p>",
                "approximate", [m.get("support_note") or ""],
                banner=f"{label}: shown as the text recovered by the built-in decoder (support level: {level}); "
                       "original layout and formatting are not reproduced.")


def render_iwork(data: bytes, meta: dict, max_pages: int = 40) -> dict:
    import zipfile
    from analyser.extract.formats.misc import iwork_preview
    z = zipfile.ZipFile(io.BytesIO(data))
    pv = iwork_preview(z)
    notes = []
    html = []
    if pv:
        from . import pdf
        try:
            info = pdf.info(pv)
            n = info.get("pages", 0)
            for i in range(1, min(n, max_pages) + 1):
                png = pdf.page_png(pv, i, 96)
                html.append(f'<p><img alt="Page {i}" src="data:image/png;base64,{base64.b64encode(png).decode()}"></p>')
            notes.append(f"Pages drawn from the preview PDF that the iWork application stored when the file was last "
                         f"saved ({n} page(s)" + (f", first {max_pages} shown" if n > max_pages else "") + ").")
        except Exception as e:  # noqa: BLE001
            notes.append(f"Preview PDF could not be drawn ({type(e).__name__}).")
    if not html:
        names = set(z.namelist())
        for t in ("QuickLook/Thumbnail.jpg", "preview.jpg", "preview-web.jpg"):
            if t in names:
                html.append(f'<p><img alt="Preview" src="data:image/jpeg;base64,'
                            f'{base64.b64encode(z.read(t)).decode()}"></p>')
                notes.append("Only the stored preview image is available; the text tab shows the recovered text.")
                break
    from analyser.extract import AnalyseOptions
    from analyser.extract.formats.misc import extract_iwork
    r = extract_iwork(data, "pages", AnalyseOptions(ocr=False))
    html.append("<hr><h4>Recovered text</h4>" + _paras(r["text"][:500_000]))
    return _doc("iwork", "".join(html), "medium" if pv else "approximate", notes)


def render_web(fmt: str, data: bytes) -> dict:
    if fmt == "webarchive":
        from analyser.extract.formats.xmldocs import webarchive_html
        html, _m = webarchive_html(data)
        res = {}
    else:
        html, res = mht_parts(data)
    san = sanitise_html(html, resolve_cid=lambda cid: res.get(cid))
    return {"format": fmt, "html": san["html"], "blocked": san["blocked"], "blocked_count": san["blocked_count"],
            "removed": san["removed"], "links": san["links"], "truncated": False}


def mht_parts(data: bytes) -> tuple[str, dict]:
    """MHT/MHTML: first text/html part + resources (by cid and Content-Location) as data URIs."""
    import email
    from email import policy
    msg = email.message_from_bytes(data, policy=policy.compat32)
    html, res = "", {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        ct = part.get_content_type()
        payload = part.get_payload(decode=True) or b""
        if ct == "text/html" and not html:
            cs = part.get_content_charset() or "utf-8"
            try:
                html = payload.decode(cs, "replace")
            except LookupError:
                html = payload.decode("utf-8", "replace")
            continue
        if ct.startswith("image/") and len(payload) < 8 * 1024 * 1024:
            uri = f"data:{ct};base64,{base64.b64encode(payload).decode()}"
            cid = (part.get("Content-ID") or "").strip("<> ")
            loc = (part.get("Content-Location") or "").strip()
            if cid:
                res[cid] = uri
            if loc:
                res[loc] = uri
    for loc, uri in res.items():
        if "://" in loc or loc.startswith("file:"):
            html = html.replace(f'"{loc}"', f'"{uri}"').replace(f"'{loc}'", f"'{uri}'")
    return html, res


# ------------------------------------------------------------------ spreadsheets
class GridBook:
    """Generic sheet book over [(name, rows[[str]])] for formats without styles."""

    def __init__(self, fmt: str, sheets: list, notes: list[str]):
        from .sheet import MAX_COLS
        self.format = fmt
        self._sheets = [(n, rows) for n, rows in sheets]
        self.notes = notes
        self.max_cols = MAX_COLS

    def sheets(self) -> list[dict]:
        from .sheet import col_letter
        out = []
        for i, (n, rows) in enumerate(self._sheets):
            nc = min(self.max_cols, max((len(r) for r in rows), default=0))
            out.append({"name": n, "index": i, "state": "visible", "rows": len(rows), "cols": nc,
                        "dims": f"A1:{col_letter(nc)}{len(rows)}" if rows and nc else ""})
        return out

    def page(self, index: int, offset: int, limit: int) -> dict:
        n, rows = self._sheets[index]
        nc = min(self.max_cols, max((len(r) for r in rows), default=0))
        num = re.compile(r"^-?[\d,]*\.?\d+(e[+-]?\d+)?$", re.I)
        data = []
        for ri in range(offset, min(len(rows), offset + limit)):
            r = rows[ri][:nc]
            cells = []
            for ci, v in enumerate(r):
                if v is None or v == "":
                    continue
                s = v if isinstance(v, str) else (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v))
                cells.append([ci + 1, s, "n" if num.match(s.strip() or "x") else "s", -1])
            data.append({"r": ri + 1, "c": cells})
        widths = []
        for ci in range(nc):
            mx = max((len(str(r[ci])) for r in rows[:300] if ci < len(r) and r[ci] is not None), default=4)
            widths.append(max(48, min(360, mx * 7 + 14)))
        return {"rows": len(rows), "cols": nc, "col_widths": widths, "col_hidden": [False] * nc, "frozen": None,
                "styles": [], "merges": [], "data": data, "truncated_cols": 0, "gridlines": True}


def open_sheet_book(fmt: str, data: bytes):
    from analyser.extract.formats import misc, xlsb, xmldocs
    if fmt == "xlsb":
        return GridBook("xlsb", xlsb.read_sheets(data), ["Excel binary workbook read by the built-in BIFF12 reader: "
                                                         "values shown (formula results), formatting not applied."])
    if fmt == "spreadsheetml":
        return GridBook("spreadsheetml", xmldocs.spreadsheetml_sheets(data), ["Excel 2003 XML workbook: values shown."])
    if fmt == "dbf":
        t = misc.dbf_tables(data, 200_000)[0]
        return GridBook("dbf", [("DBF", [t.columns] + [list(r) for r in t.rows])],
                        ["dBASE table: first row shows the field names."])
    if fmt == "mdb":
        ts = misc.access_tables(data, 100_000)
        return GridBook("mdb", [(t.name, [t.columns] + [list(r) for r in t.rows]) for t in ts],
                        ["Access database: one sheet per user table; first row shows the column names. Opened by the "
                         "built-in reader (read-only), queries/forms are not shown."])
    if fmt in ("wk1", "wb", "xl4"):
        grid = misc.legacy_sheet_grid(data, {"wk1": "wk1", "wb": "wb", "xl4": "biff4"}[fmt])
        return GridBook(fmt, [("Sheet1", grid)], ["Legacy spreadsheet: labels, numbers and cached formula values; "
                                                  "formats not applied."])
    if fmt == "ods":
        from .sheet import OdsBook
        return OdsBook(data)
    if fmt == "xls":
        from .sheet import XlsBook
        try:
            return XlsBook(data)
        except Exception:  # noqa: BLE001 - Excel 2-4 worksheets xlrd cannot open
            if data[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04"):
                return open_sheet_book("xl4", data)
            raise
    raise ValueError(fmt)
