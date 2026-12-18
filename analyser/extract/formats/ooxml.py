"""OOXML helpers: ISO/IEC 29500 Strict -> Transitional namespace conversion (so openpyxl / python-docx / mammoth /
python-pptx can read Strict files), show/template/macro content-type normalisation for python-pptx, and VBA macro
extraction from vbaProject.bin."""
from __future__ import annotations

import io
import zipfile

STRICT_MAP = [
    (b"http://purl.oclc.org/ooxml/wordprocessingml/main", b"http://schemas.openxmlformats.org/wordprocessingml/2006/main"),
    (b"http://purl.oclc.org/ooxml/spreadsheetml/main", b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"),
    (b"http://purl.oclc.org/ooxml/presentationml/main", b"http://schemas.openxmlformats.org/presentationml/2006/main"),
    (b"http://purl.oclc.org/ooxml/drawingml/main", b"http://schemas.openxmlformats.org/drawingml/2006/main"),
    (b"http://purl.oclc.org/ooxml/drawingml/chart", b"http://schemas.openxmlformats.org/drawingml/2006/chart"),
    (b"http://purl.oclc.org/ooxml/drawingml/picture", b"http://schemas.openxmlformats.org/drawingml/2006/picture"),
    (b"http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing",
     b"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"),
    (b"http://purl.oclc.org/ooxml/drawingml/spreadsheetDrawing",
     b"http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"),
    (b"http://purl.oclc.org/ooxml/officeDocument/relationships/",
     b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/"),
    (b"http://purl.oclc.org/ooxml/officeDocument/relationships",
     b"http://schemas.openxmlformats.org/officeDocument/2006/relationships"),
    (b"http://purl.oclc.org/ooxml/officeDocument/sharedTypes",
     b"http://schemas.openxmlformats.org/officeDocument/2006/sharedTypes"),
    (b"http://purl.oclc.org/ooxml/officeDocument/extendedProperties",
     b"http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"),
    (b"http://purl.oclc.org/ooxml/officeDocument/customProperties",
     b"http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"),
    (b"http://purl.oclc.org/ooxml/officeDocument/math", b"http://schemas.openxmlformats.org/officeDocument/2006/math"),
    (b"http://purl.oclc.org/ooxml/officeDocument/bibliography",
     b"http://schemas.openxmlformats.org/officeDocument/2006/bibliography"),
    (b"http://purl.oclc.org/ooxml/schemaLibrary/main", b"http://schemas.openxmlformats.org/schemaLibrary/2006/main"),
]


def is_strict(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in ("word/document.xml", "xl/workbook.xml", "ppt/presentation.xml", "_rels/.rels"):
                if n in z.namelist() and b"purl.oclc.org/ooxml" in z.read(n)[:4096]:
                    return True
    except zipfile.BadZipFile:
        return False
    return False


def _rewrite(data: bytes, fn) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            b = src.read(info.filename)
            b = fn(info.filename, b)
            dst.writestr(info.filename, b)
    return out.getvalue()


def strict_to_transitional(data: bytes) -> bytes:
    def fix(name: str, b: bytes) -> bytes:
        if name.endswith((".xml", ".rels")) and b"purl.oclc.org/ooxml" in b:
            for a, t in STRICT_MAP:
                b = b.replace(a, t)
            # Strict stores dates as ISO strings and booleans as true/false: openpyxl copes with both
        return b
    return _rewrite(data, fix)


_PPT_CT = [b"application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml",
           b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
           b"application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml",
           b"application/vnd.ms-powerpoint.template.macroEnabled.main+xml",
           b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
           b"application/vnd.ms-powerpoint.addin.macroEnabled.main+xml"]
_PPT_MAIN = b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"


def normalise_pptx(data: bytes) -> bytes:
    """python-pptx only opens .pptx content types: map show/template/macro variants to the presentation type."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        ct = z.read("[Content_Types].xml")
    if not any(c in ct for c in _PPT_CT) and not is_strict(data):
        return data

    def fix(name: str, b: bytes) -> bytes:
        if name == "[Content_Types].xml":
            for c in _PPT_CT:
                b = b.replace(c, _PPT_MAIN)
        if name.endswith((".xml", ".rels")) and b"purl.oclc.org/ooxml" in b:
            for a, t in STRICT_MAP:
                b = b.replace(a, t)
        return b
    return _rewrite(data, fix)


def vba_from_package(data: bytes) -> tuple[str, dict]:
    from . import vba
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            bins = [n for n in z.namelist() if n.lower().endswith("vbaproject.bin")]
            mods = []
            for n in bins:
                mods.extend(vba.extract_bytes(z.read(n)))
    except zipfile.BadZipFile:
        return "", {}
    if not bins:
        return "", {}
    t, m = vba.summarise(mods)
    m.setdefault("macros", True)
    m.setdefault("contains_macros", True)
    return t, m
