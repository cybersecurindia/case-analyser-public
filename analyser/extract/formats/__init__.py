"""Document-format families (one module per family) + the registry used by sniff() and analyse().

  KIND_TYPES        extra TypeInfo kinds: kind -> (mime, category, container, aliases)
  refine(ti, ...)   content-based refinement of a sniffed TypeInfo (zip / OLE / magic / XML flavours)
  extract(...)      dispatch to the family extractor -> dict(text, meta{support_level, support_note}, ...)
Support levels are reported per item in meta.support_level / meta.support_note (see common.py).
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
from typing import Optional

from .common import result, robust_strings

# kind -> (mime, category, container, aliases)
KIND_TYPES: dict[str, tuple[str, str, Optional[str], tuple[str, ...]]] = {
    "xlsb": ("application/vnd.ms-excel.sheet.binary.macroenabled.12", "Spreadsheet", None, ()),
    "wps": ("application/vnd.ms-works", "Word Processing", None, ("wks", "wdb", "xlr")),
    "pub": ("application/x-mspublisher", "Word Processing", None, ()),
    "vsd": ("application/vnd.visio", "Presentation", None, ("vss", "vst", "vdx", "vsw")),
    "vsdx": ("application/vnd.ms-visio.drawing.main+xml", "Presentation", None,
             ("vsdm", "vstx", "vstm", "vssx", "vssm")),
    "mpp": ("application/vnd.ms-project", "Spreadsheet", None, ("mpt", "mpx")),
    "one": ("application/onenote", "Word Processing", "office", ("onetoc2", "onepkg")),
    "wpd": ("application/vnd.wordperfect", "Word Processing", None, ("wp", "wp4", "wp5", "wp6", "wp7", "wpt", "w51",
                                                                      "w60", "w61", "frm")),
    "wri": ("application/x-mswrite", "Word Processing", None, ("doc",)),
    "xps": ("application/vnd.ms-xpsdocument", "Word Processing", None, ("oxps",)),
    "mobi": ("application/x-mobipocket-ebook", "Word Processing", None, ("azw", "azw3", "azw4", "prc", "pdb", "kf8")),
    "fb2": ("application/x-fictionbook+xml", "Word Processing", None, ()),
    "chm": ("application/vnd.ms-htmlhelp", "Web Page", "office", ("chi", "chw")),
    "djvu": ("image/vnd.djvu", "Word Processing", None, ("djv",)),
    "hwp": ("application/x-hwp", "Word Processing", None, ("hwt",)),
    "hwpx": ("application/hwp+zip", "Word Processing", None, ("hwtx",)),
    "mdb": ("application/x-msaccess", "Database", None, ("accdb", "mde", "accde", "mdw", "accdt")),
    "dbf": ("application/x-dbf", "Database", None, ()),
    "pages": ("application/vnd.apple.pages", "Word Processing", "office", ()),
    "numbers": ("application/vnd.apple.numbers", "Spreadsheet", "office", ()),
    "key": ("application/vnd.apple.keynote", "Presentation", "office", ()),
    "md": ("text/markdown", "Text", None, ("markdown", "mkd", "mdown", "mdx")),
    "adoc": ("text/asciidoc", "Text", None, ("asciidoc", "asc")),
    "rst": ("text/x-rst", "Text", None, ()),
    "tex": ("application/x-tex", "Text", None, ("latex", "ltx", "sty", "cls")),
    "fodt": ("application/vnd.oasis.opendocument.text-flat-xml", "Word Processing", None, ("xml",)),
    "fods": ("application/vnd.oasis.opendocument.spreadsheet-flat-xml", "Spreadsheet", None, ("xml",)),
    "fodp": ("application/vnd.oasis.opendocument.presentation-flat-xml", "Presentation", None, ("xml",)),
    "fodg": ("application/vnd.oasis.opendocument.graphics-flat-xml", "Picture", None, ("xml",)),
    "odb": ("application/vnd.oasis.opendocument.base", "Database", None, ()),
    "idml": ("application/vnd.adobe.indesign-idml-package", "Word Processing", None, ()),
    "mif": ("application/vnd.mif", "Word Processing", None, ()),
    "fm": ("application/x-framemaker", "Word Processing", None, ("book", "mif")),
    "wordml": ("application/vnd.ms-word.2003+xml", "Word Processing", None, ("xml", "doc")),
    "spreadsheetml": ("application/vnd.ms-excel.2003+xml", "Spreadsheet", None, ("xml", "xls")),
    "uof": ("application/vnd.uof", "Word Processing", None, ("uot", "uos", "uop", "xml")),
    "ipynb": ("application/x-ipynb+json", "Text", None, ()),
    "webarchive": ("application/x-webarchive", "Web Page", "office", ()),
    "wk1": ("application/vnd.lotus-1-2-3", "Spreadsheet", None, ("wks", "wk3", "wk4", "123", "wq1", "wq2", "wrk")),
    "wb": ("application/x-quattro-pro", "Spreadsheet", None, ("wb1", "wb2", "wb3", "qpw")),
    "xl4": ("application/vnd.ms-excel", "Spreadsheet", None, ("xls", "xlw", "xlc", "xlm")),
    "hwp3": ("application/x-hwp-v3", "Word Processing", None, ("hwp",)),
}
EXT_ALIASES = {a: k for k, (_m, _c, _ct, al) in KIND_TYPES.items() for a in (k,) + al
               if a not in ("xml", "doc", "xls", "hwp", "asc", "mif", "wks", "xlr")}
EXT_ALIASES.update({"wps": "wps", "mif": "mif", "xlr": "wps"})
ODF_EXTRA = {"odt": ("sxw", "stw", "odm", "oth", "odf", "odc", "odi", "sxg"), "ods": ("sxc", "stc"),
             "odp": ("sxi", "sti"), "odg": ("sxd", "std", "otg")}
TEXT_MARKUP = {"md": "md", "markdown": "md", "mkd": "md", "mdown": "md", "adoc": "adoc", "asciidoc": "adoc",
               "rst": "rst", "tex": "tex", "latex": "tex", "ltx": "tex"}

MOBI_TYPES = (b"BOOKMOBI", b"TEXtREAd", b"TEXtTlDc")
ONE_GUIDS = (bytes.fromhex("e4525c7b8cd8a74daeb15378d02996d3"), bytes.fromhex("a12fff43d9ef764c9ee210ea5722765f"))


# ------------------------------------------------------------------ magic for otherwise-unknown binaries
def magic_kind(head: bytes, ext: str) -> Optional[str]:
    h = head
    if h[:4] == b"\xffWPC":
        return "wpd"
    if h[:4] == b"ITSF":
        return "chm"
    if h[:8] == b"AT&TFORM" and h[12:16] in (b"DJVU", b"DJVM", b"DJVI"):
        return "djvu"
    if h[4:19] in (b"Standard Jet DB", b"Standard ACE DB"):
        return "mdb"
    if h[:16] in ONE_GUIDS:
        return "one"
    if len(h) >= 68 and h[60:68] in MOBI_TYPES:
        return "mobi"
    if h[:23] == b"HWP Document File V3.00" or h[:17] == b"HWP Document File" and h[:2] != b"\xd0\xcf":
        return "hwp3"
    if h[:2] in (b"\x31\xbe", b"\x32\xbe") and h[2:4] == b"\x00\x00":
        return "wri"
    if h[:2] in (b"\xdb\xa5", b"\x9b\xa5", b"\x9c\xa5"):
        return "wri"
    if h[:4] == b"\x00\x00\x02\x00" and len(h) >= 6:
        ver = struct.unpack_from("<H", h, 4)[0]
        if ver in (0x0404, 0x0405, 0x0406, 0x5120, 0x5121):
            return "wk1"
        if 0x1000 <= ver <= 0x1010:
            return "wb"
    if h[:4] == b"\x00\x00\x1a\x00":
        return "wk1"
    if h[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04") and h[2:4] in (b"\x04\x00", b"\x06\x00") and \
            ext in ("xls", "xlw", "xlc", "xlm", "xlt", ""):
        return "xl4"
    if h[:9] == b"<MIFFile " or h[:8] == b"<MIFFile":
        return "mif"
    if h[:10] == b"<MakerFile" or h[:10] == b"<BookFile ":
        return "fm"
    if ext == "dbf" and _dbf_ok(h):
        return "dbf"
    return None


def _dbf_ok(h: bytes) -> bool:
    if len(h) < 32 or h[0] not in (0x02, 0x03, 0x04, 0x05, 0x30, 0x31, 0x32, 0x43, 0x63, 0x83, 0x8B, 0x8E, 0xCB,
                                   0xF5, 0xFB):
        return False
    mo, dy = h[2], h[3]
    hdr = struct.unpack_from("<H", h, 8)[0]
    return 1 <= mo <= 12 and 1 <= dy <= 31 and 32 < hdr < 65536


# ------------------------------------------------------------------ zip refinement
def zip_kind(names: list[str], head: bytes, ext: str, opener=None) -> Optional[str]:
    s = set(names)
    mt = b""
    if head[30:38] == b"mimetype":
        mt = head[38:38 + 90]
    elif "mimetype" in s and opener is not None:
        try:
            with opener() as f, zipfile.ZipFile(f) as z:
                mt = z.read("mimetype")[:90]
        except Exception:  # noqa: BLE001
            mt = b""
    if not mt and "content.xml" in s and "META-INF/manifest.xml" in s and opener is not None:
        try:
            with opener() as f, zipfile.ZipFile(f) as z:
                man = z.read("META-INF/manifest.xml")[:20000]
            m = re.search(rb'media-type="([^"]+)"\s+manifest:full-path="/"|full-path="/"\s+manifest:media-type="([^"]+)"',
                          man)
            mt = (m.group(1) or m.group(2)) if m else b""
        except Exception:  # noqa: BLE001
            mt = b""
    if not mt and "content.xml" in s:
        for k, al in ODF_EXTRA.items():
            if ext in al:
                return k
    if any(n.lower().endswith((".fdseq", ".fpage")) for n in names[:5000]):
        return "xps"
    if "visio/document.xml" in s:
        return "vsdx"
    if "xl/workbook.bin" in s:
        return "xlsb"
    if b"application/hwp+zip" in mt or ("Contents/section0.xml" in s and "Contents/content.hpf" in s):
        return "hwpx"
    if b"indesign-idml" in mt or "designmap.xml" in s:
        return "idml"
    if b"opendocument.base" in mt:
        return "odb"
    if b"application/x-ibooks+zip" in mt:
        return "epub"
    if b"vnd.sun.xml.writer" in mt or b"opendocument.formula" in mt or b"opendocument.chart" in mt or \
            b"opendocument.image" in mt:
        return "odt"
    if b"vnd.sun.xml.calc" in mt:
        return "ods"
    if b"vnd.sun.xml.impress" in mt:
        return "odp"
    if b"vnd.sun.xml.draw" in mt:
        return "odg"
    iw = "Index/Document.iwa" in s or any(n.startswith("Index/") and n.endswith(".iwa") for n in names[:5000])
    old = any(n in s for n in ("index.xml", "index.apxl", "index.xml.gz", "index.apxl.gz"))
    if iw or (old and ext in ("pages", "numbers", "key")) or ("index.apxl" in s or "index.apxl.gz" in s):
        if ext in ("pages", "numbers", "key"):
            return ext
        if "index.apxl" in s or "index.apxl.gz" in s or any("Slide" in n for n in names if n.startswith("Index/")):
            return "key"
        if any(n.startswith("Index/Tables/") for n in names) or "Index/CalculationEngine.iwa" in s:
            return "numbers"
        return "pages"
    if "META-INF/container.xml" in s and any(n.lower().endswith(".opf") for n in names) and ext in (
            "epub", "ibooks", "kepub", ""):
        return "epub"
    return None


# ------------------------------------------------------------------ OLE refinement
def ole_kind(top: set, paths: list[str], ext: str) -> Optional[str]:
    if "EncryptedSummary" in top:
        return "ooxml-enc"
    if "Quill" in top:
        return "pub"
    if "VisioDocument" in top:
        return "vsd"
    if "FileHeader" in top and "BodyText" in top or ("FileHeader" in top and ext in ("hwp", "hwt")):
        return "hwp"
    if any(re.fullmatch(r" {3}\d+", t) for t in top) and ("Props" in " ".join(paths) or ext in ("mpp", "mpt")):
        return "mpp"
    if ("CONTENTS" in top or "MN0" in top) and "WordDocument" not in top and "Workbook" not in top:
        return "wps"
    return None


# ------------------------------------------------------------------ XML / JSON flavours (text sniff)
def text_kind(head: bytes, ext: str, kind: str) -> Optional[str]:
    from .xmldocs import xml_flavour
    fl = xml_flavour(head) if kind in ("xml", "html", "txt") else None
    if fl == "fodf":
        m = re.search(rb'office:mimetype="([^"]+)"', head[:8192])
        mt = m.group(1) if m else b""
        return "fods" if b"spreadsheet" in mt else "fodp" if b"presentation" in mt else \
            "fodg" if b"graphics" in mt else "fodt"
    if fl in ("wordml", "spreadsheetml", "uof", "fb2", "mif"):
        return fl
    if kind == "json" and (ext == "ipynb" or (b'"nbformat"' in head and b'"cells"' in head)):
        return "ipynb"
    if kind in ("txt", "log") and ext in TEXT_MARKUP:
        return TEXT_MARKUP[ext]
    if kind == "txt" and re.search(rb"\\documentclass|\\begin\{document\}", head[:8192]):
        return "tex"
    return None


# ------------------------------------------------------------------ extraction dispatch
def _ole(opener):
    import olefile
    f = opener()
    return olefile.OleFileIO(f), f


def _read(opener, opts) -> bytes:
    with opener() as f:
        return f.read(getattr(opts, "max_read_bytes", 256 * 1024 * 1024))


def extract(kind: str, opener, name: str, size: int, ti, opts) -> Optional[dict]:
    """Family extractor for `kind`, or None when the kind is not handled here."""
    from . import ebooks, hwp, markup, misc, odf, pagexml, rtf, xmldocs
    k = kind
    if k in ("odt", "ods", "odp", "odg", "fodt", "fods", "fodp", "fodg"):
        return odf.extract(_read(opener, opts), opts, k)
    if k == "rtf":
        return rtf.extract(_read(opener, opts), opts)
    if k == "doc" or k == "ppt" or k == "xls":
        return extract_ole_office(k, opener, opts)
    if k in ("pub", "vsd", "mpp", "wps", "hwp"):
        ole, fh = _ole(opener)
        try:
            fn = {"pub": misc.extract_publisher, "vsd": misc.extract_visio_bin, "mpp": misc.extract_mpp,
                  "wps": misc.extract_works, "hwp": hwp.extract_hwp}[k]
            return fn(ole, opts)
        finally:
            ole.close()
            fh.close()
    if k == "ole":
        ole, fh = _ole(opener)
        try:
            return misc.extract_ole_generic(ole, opts)
        finally:
            ole.close()
            fh.close()
    data_kinds = {
        "wpd": misc.extract_wpd, "one": misc.extract_onenote, "djvu": misc.extract_djvu, "dbf": misc.extract_dbf,
        "mdb": misc.extract_access, "xps": pagexml.extract_xps, "vsdx": pagexml.extract_vsdx,
        "epub": ebooks.extract_epub, "mobi": ebooks.extract_mobi, "fb2": ebooks.extract_fb2,
        "hwpx": hwp.extract_hwpx, "hwp3": hwp.extract_hwp3, "wordml": xmldocs.extract_wordml,
        "spreadsheetml": xmldocs.extract_spreadsheetml, "uof": xmldocs.extract_uof, "mif": xmldocs.extract_mif,
        "idml": xmldocs.extract_idml, "ipynb": xmldocs.extract_ipynb, "webarchive": xmldocs.extract_webarchive,
        "odb": xmldocs.extract_odb,
    }
    if k in data_kinds:
        return data_kinds[k](_read(opener, opts), opts)
    if k in ("wk1", "wb", "xl4"):
        return misc.extract_legacy_sheet(_read(opener, opts), {"wk1": "wk1", "wb": "wb", "xl4": "biff4"}[k], opts)
    if k == "wri":
        from .worddoc import extract_write
        return extract_write(_read(opener, opts), opts)
    if k in ("pages", "numbers", "key"):
        return misc.extract_iwork(_read(opener, opts), k, opts)
    if k in ("md", "adoc", "rst", "tex"):
        return markup.extract(k, _read(opener, opts), opts)
    if k == "xlsb":
        from .xlsb import extract_xlsb
        return extract_xlsb(_read(opener, opts), opts)
    if k == "chm":
        return extract_chm(_read(opener, opts), opts)
    if k == "fm":
        return result(robust_strings(_read(opener, opts)), "partial", "FrameMaker binary document: readable "
                      "strings indexed (export to MIF for full text).", {"extraction": "strings"})
    return None


def extract_chm(data: bytes, opts) -> dict:
    """CHM: topics are expanded as child HTML items (7-Zip); the item itself gets title + topic names + strings."""
    meta: dict = {"format_variant": "Microsoft Compiled HTML Help"}
    names = sorted(set(re.findall(rb"/[\w ./-]+\.html?", data)))[:2000]
    meta["topics"] = len(names)
    text = "Topics:\n" + "\n".join(n.decode("latin-1") for n in names) + "\n\n" + robust_strings(data)
    return result(text, "text", "Compiled HTML Help: every topic page is expanded as a child HTML item (needs "
                  "7-Zip); the help file itself is indexed by its readable strings.", meta)


def extract_ole_office(kind: str, opener, opts) -> dict:
    """Legacy Word / PowerPoint / Excel binary files (+ VBA macros)."""
    import olefile
    from . import vba
    from .common import ole_meta
    from .worddoc import extract_doc
    from .pptbin import extract_ppt
    data = _read(opener, opts)
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        try:
            if kind == "doc":
                r = extract_doc(ole, opts)
            elif kind == "ppt":
                r = extract_ppt(ole, opts)
            else:
                r = extract_xls(ole, data, opts)
        except Exception as e:  # noqa: BLE001 - damaged structures: keep content searchable
            from .common import ole_strings_text
            meta, created = ole_meta(ole)
            meta["extract_fallback"] = f"{type(e).__name__}: {str(e)[:160]}"
            meta["extraction"] = "strings"
            r = result(ole_strings_text(ole), "partial", f"Damaged or unusual {kind.upper()} structure "
                       f"({type(e).__name__}); readable strings of every stream indexed.", meta, doc_time=created)
        mods = vba.extract_ole(ole)
        vt, vm = vba.summarise(mods)
        if vt:
            r["meta"].update(vm)
            r["text"] = (r.get("text") or "") + "\n\n" + vt
        if any(p[0] in ("ObjectPool", "_VBA_PROJECT_CUR", "Macros") or p[0].startswith("MBD")
               for p in ole.listdir(storages=True)):
            emb = sorted({p[1] for p in ole.listdir(storages=True) if p[0] == "ObjectPool" and len(p) > 1} |
                         {p[0] for p in ole.listdir(storages=True) if p[0].startswith("MBD")})
            if emb:
                r["meta"]["embedded"] = emb[:100]
        return r
    finally:
        ole.close()


def extract_xls(ole, data: bytes, opts) -> dict:
    from ..docs import _xls_text
    from .biff import workbook_formulas
    from .common import ole_meta
    meta, created = ole_meta(ole)
    text = _xls_text(data, opts)
    try:
        formulas, names, biff = workbook_formulas(ole)
    except Exception:  # noqa: BLE001
        formulas, names, biff = {}, [], 8
    meta["biff_version"] = biff
    if formulas:
        from .biff import col_name
        n = sum(len(v) for v in formulas.values())
        meta["formulas"] = n
        lines = []
        for si, cells in sorted(formulas.items()):
            sname = names[si] if si < len(names) else str(si)
            for (r, c), f in sorted(cells.items())[:20000]:
                lines.append(f"{sname}!{col_name(c)}{r + 1}: {f}")
        text += "\n\n[Formulas]\n" + "\n".join(lines)
    try:
        import xlrd
        bk = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO())
        meta["sheets"] = bk.sheet_names()
        bk.release_resources()
    except Exception:  # noqa: BLE001
        pass
    return result(text, "full", "Excel binary workbook: cell values of every sheet and decoded formulas extracted.",
                  meta, doc_time=created)
