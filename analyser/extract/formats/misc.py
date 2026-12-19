"""Remaining families, each with an honest support level:

  Works (.wps, OLE CONTENTS/MN0)            partial  UTF-16/8-bit text runs of the text streams
  Publisher (.pub, Quill/QuillSub/CONTENTS)  partial  text runs of the Quill text stream
  Visio binary (.vsd/.vss/.vst)              partial  strings of the VisioDocument stream
  Project (.mpp)                             partial  strings of all property/data streams
  OneNote (.one/.onetoc2)                    partial  RichEditText UTF-16 runs; embedded files carved as children
  WordPerfect (.wpd/.wp/.wp5/.wp6)           text     own WP 5.x/6+ packet decoder (text + hard returns + tabs)
  DjVu (.djvu/.djv)                          text/detected  IFF85 walk: INFO (pages, dpi), TXTa text layer;
                                                     BZZ-compressed TXTz/ANTz noted (not decoded)
  Apple iWork (.pages/.numbers/.key)         partial  IWA (Snappy + protobuf) strings; '09 XML; preview PDF text
  dBASE/FoxPro (.dbf)                        full     dbfread (MIT): every record, field names
  Access (.mdb/.accdb)                       full/partial  access-parser (Apache-2.0): every table; strings fallback
  Lotus 1-2-3 (.wk1/.wks/.wk3/.wk4/.123), Quattro Pro (.wq1/.wb1/.wb2/.wb3/.qpw), Excel 2-4 BIFF   text
                                                     own record walkers: labels, numbers, cached formula values
  Generic OLE compound file                  detected strings of every stream
"""
from __future__ import annotations

import io
import os
import re
import struct
import tempfile
import zipfile
from typing import Optional

from ..textutil import strings
from .common import ole_meta, ole_strings_text, result, robust_strings


def _union(a: str, b: str) -> str:
    """Robust strings plus any plain runs the de-noiser dropped (keeps Works/legacy text complete)."""
    seen = set(a.split("\n"))
    extra = [x for x in b.split("\n") if x.strip() and x not in seen and sum(ch.isalpha() for ch in x) >= 3]
    return a + ("\n" + "\n".join(extra) if extra else "")


# ================================================================== OLE families
_U16 = re.compile(rb"(?:[\x09\x0a\x0d\x20-\x7e\xa0-\xff]\x00|[\x00-\xff][\x01-\x05\x09-\x0d\x1e\x20\x30-\x9f\xac-\xd7]){3,}")


def u16_runs(b: bytes) -> str:
    """Contiguous UTF-16LE text with paragraph marks preserved (for streams known to hold document text)."""
    out = []
    for m in _U16.finditer(b):
        s = m.group().decode("utf-16-le", "ignore")
        s = "".join(ch for ch in s if ch.isprintable() or ch in "\r\n\t")
        st = s.strip()
        letters = sum(ch.isalpha() for ch in st)
        if len(st) >= 3 and letters >= max(2, len(st) * 0.5):
            out.append(s.replace("\r", "\n").strip())
    return "\n".join(x for x in out if x)


def extract_works(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    parts = []
    for p in ole.listdir():
        if p[-1] in ("CONTENTS", "MN0", "TEXT"):
            data = ole.openstream(p).read()
            t = _union(robust_strings(data), strings(data, min_len=4))
            if t:
                parts.append(t)
    text = "\n".join(parts) or ole_strings_text(ole)
    meta["format_variant"] = "Microsoft Works"
    return result(text, "text", "Microsoft Works document: text runs recovered from the CONTENTS/MN0 text stream "
                  "(formatting and layout not decoded).", meta, doc_time=created)


def extract_publisher(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    parts = []
    for p in ole.listdir():
        if p[0] == "Quill" and p[-1] == "CONTENTS":
            parts.append(robust_strings(ole.openstream(p).read()))
    text = "\n".join(x for x in parts if x) or ole_strings_text(ole)
    meta["extraction"] = "strings"
    return result(text, "partial", "Microsoft Publisher: story text recovered from the Quill text stream (page "
                  "layout not decoded).", meta, doc_time=created)


def extract_visio_bin(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    meta["extraction"] = "strings"
    return result(ole_strings_text(ole), "partial", "Visio binary drawing: shape text recovered as strings (drawing "
                  "not decoded; compressed text chunks may be missing).", meta, doc_time=created)


def extract_mpp(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    meta["extraction"] = "strings"
    return result(ole_strings_text(ole), "partial", "Microsoft Project plan: task/resource names and notes recovered "
                  "as strings (schedule tables not decoded).", meta, doc_time=created)


def extract_ole_generic(ole, opts, label: str = "OLE compound file") -> dict:
    meta, created = ole_meta(ole)
    meta["streams"] = ["/".join(p) for p in ole.listdir()][:200]
    meta["extraction"] = "strings"
    from . import vba
    vt, vm = vba.summarise(vba.extract_ole(ole))
    meta.update(vm)
    text = ole_strings_text(ole)
    if vt:
        text = vt + "\n\n" + text
    return result(text, "detected", f"{label}: structure listed and readable strings of every stream indexed.",
                  meta, doc_time=created)


# ================================================================== OneNote
ONE_FILEDATA = bytes.fromhex("e716e3bd65261145a4c48d4d0b7a9eac")


def onenote_files(data: bytes, limit: int = 1000) -> list[tuple[int, bytes]]:
    out = []
    i = data.find(ONE_FILEDATA)
    while i >= 0 and len(out) < limit:
        if i + 36 <= len(data):
            ln = struct.unpack_from("<Q", data, i + 16)[0]
            if 0 < ln <= len(data) - (i + 36):
                out.append((i, data[i + 36:i + 36 + ln]))
        i = data.find(ONE_FILEDATA, i + 16)
    return out


def extract_onenote(data: bytes, opts) -> dict:
    text = robust_strings(data)
    files = onenote_files(data)
    meta: dict = {"extraction": "strings"}
    if files:
        meta["embedded_files"] = len(files)
    return result(text or robust_strings(data), "partial", "OneNote section: note text recovered from UTF-16 text "
                  "properties (page structure not decoded); embedded files are expanded as child items.", meta)


# ================================================================== WordPerfect
WP6_FIXED = {0xF0: 4, 0xF1: 5, 0xF2: 7, 0xF3: 9, 0xF4: 11, 0xF5: 3, 0xF6: 5, 0xF7: 3, 0xF8: 3, 0xF9: 3, 0xFA: 3,
             0xFB: 3, 0xFC: 3, 0xFD: 3, 0xFE: 3}
WP5_FIXED = {0xC0: 4, 0xC1: 9, 0xC2: 11, 0xC3: 3, 0xC4: 3, 0xC5: 5, 0xC6: 6, 0xC7: 7, 0xC8: 4, 0xC9: 5, 0xCA: 4,
             0xCB: 4, 0xCC: 4, 0xCD: 4, 0xCE: 4, 0xCF: 4}


def _wp_ext(charset: int, ch: int) -> str:
    if charset == 1:
        return {0x17: "Ç", 0x18: "ç", 0x1A: "É", 0x1B: "é", 0x22: "Ñ", 0x23: "ñ", 0x26: "Ö", 0x27: "ö",
                0x2E: "Ü", 0x2F: "ü", 0x1C: "Ê", 0x1D: "ê", 0x24: "Ó", 0x25: "ó", 0x20: "Í", 0x21: "í",
                0x2A: "Ú", 0x2B: "ú", 0x1E: "È", 0x1F: "è", 0x0C: "Á", 0x0D: "á", 0x0E: "Â", 0x0F: "â",
                0x10: "Ä", 0x11: "ä", 0x12: "À", 0x13: "à", 0x14: "Å", 0x15: "å", 0x16: "Æ", 0x19: "æ"}.get(ch, "")
    if charset == 4:
        return {0x1C: "\u201c", 0x1D: "\u201d", 0x1F: "\u2014", 0x21: "\u2013", 0x00: "\u2022", 0x1A: "\u2018",
                0x1B: "\u2019", 0x17: "\u00a7"}.get(ch, "")
    return ""


def extract_wpd(data: bytes, opts) -> dict:
    if data[:4] != b"\xffWPC":
        return result(robust_strings(data), "partial", "WordPerfect 4.x or unknown variant: readable strings indexed.",
                      {"format_variant": "WordPerfect (pre-5.0)", "extraction": "strings"})
    doc_off = struct.unpack_from("<I", data, 4)[0]
    ftype, major = data[9], data[10]
    encrypted = struct.unpack_from("<H", data, 12)[0] if len(data) > 14 else 0
    meta = {"format_variant": f"WordPerfect {'6+' if major >= 2 else '5.x'}", "wp_file_type": ftype}
    if encrypted:
        meta["encryption"] = "WordPerfect password"
        return result("", "detected", "Password-protected WordPerfect document.", meta, status="encrypted",
                      status_detail="password-protected WordPerfect document")
    body = data[doc_off:] if 0 < doc_off < len(data) else data[16:]
    out: list[str] = []
    i, n = 0, len(body)
    wp6 = major >= 2
    while i < n:
        c = body[i]
        if wp6:
            if 0x20 <= c <= 0x7F:
                out.append(chr(c))
                i += 1
            elif c < 0x20:
                i += 1
            elif 0x80 <= c <= 0xCF:
                if c in (0x80, 0x81):
                    out.append(" ")
                elif c in (0x83, 0x84):
                    out.append("-")
                elif 0xCC <= c <= 0xCF or c in (0xC7, 0xC8, 0xC9, 0xCA, 0xCB):
                    out.append("\n")
                i += 1
            elif 0xD0 <= c <= 0xEF:
                if i + 4 > n:
                    break
                size = struct.unpack_from("<H", body, i + 2)[0]
                if c == 0xD0 and body[i + 1] <= 0x0A:
                    out.append("\n")
                elif c == 0xE0:
                    out.append("\t")
                i += max(size, 4)
            elif c in WP6_FIXED:
                if c == 0xF0 and i + 3 < n:
                    ch, cs = body[i + 1], body[i + 2]
                    out.append(chr(ch) if cs == 0 and 0x20 <= ch < 0x7F else _wp_ext(cs, ch))
                i += WP6_FIXED[c]
            else:
                i += 1
        else:
            if 0x20 <= c <= 0x7E:
                out.append(chr(c))
                i += 1
            elif c in (0x0A, 0x0D):
                out.append("\n")
                i += 1
            elif c == 0x09:
                out.append("\t")
                i += 1
            elif 0x80 <= c <= 0xBF:
                if c in (0x8C, 0x8D):
                    out.append("\n")
                elif c == 0xA9:
                    out.append("-")
                i += 1
            elif c in WP5_FIXED:
                if c == 0xC0 and i + 3 < n:
                    out.append(_wp_ext(body[i + 2], body[i + 1]))
                i += WP5_FIXED[c]
            elif 0xD0 <= c <= 0xFF:
                if i + 4 > n:
                    break
                size = struct.unpack_from("<H", body, i + 2)[0]
                i += 4 + size
            else:
                i += 1
    text = re.sub(r"[ \t]+\n", "\n", "".join(out))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 10:
        meta["extraction"] = "strings"
        return result(robust_strings(data), "partial", "WordPerfect document: packet stream not decodable; strings "
                      "indexed.", meta)
    return result(text, "text", "WordPerfect document: text with paragraph breaks decoded from the packet stream "
                  "(formatting codes dropped).", meta)


# ================================================================== DjVu
def _iff(data: bytes, p: int, end: int):
    while p + 8 <= end:
        cid = data[p:p + 4]
        size = struct.unpack_from(">I", data, p + 4)[0]
        body = p + 8
        yield cid, body, min(end, body + size)
        p = body + size + (size & 1)


def extract_djvu(data: bytes, opts) -> dict:
    meta: dict = {}
    texts: list[str] = []
    st = {"pages": 0, "z": 0}

    def form(p, end, depth=0):
        for cid, b, e in _iff(data, p, end):
            if cid == b"FORM" and depth < 8:
                if data[b:b + 4] == b"DJVU":
                    st["pages"] += 1
                form(b + 4, e, depth + 1)
            elif cid == b"INFO" and e - b >= 10 and "width" not in meta:
                w, h = struct.unpack_from(">HH", data, b)
                meta.update(width=w, height=h, dpi=struct.unpack_from("<H", data, b + 6)[0])
            elif cid == b"TXTa" and e - b >= 3:
                ln = int.from_bytes(data[b:b + 3], "big")
                texts.append(data[b + 3:b + 3 + ln].decode("utf-8", "replace"))
            elif cid in (b"TXTz", b"ANTz", b"NAVM"):
                st["z"] += 1
            elif cid == b"ANTa":
                texts.append(data[b:e].decode("utf-8", "replace"))
    form(16, len(data))
    meta["pages"] = max(1, st["pages"])
    meta["format_variant"] = "DjVu multi-page (DJVM)" if data[12:16] == b"DJVM" else "DjVu single page"
    if texts:
        return result("\n\n".join(texts), "text", "DjVu: uncompressed text layer (TXTa) extracted; page images "
                      "are not rendered.", meta)
    if st["z"]:
        meta["compressed_text_chunks"] = st["z"]
        meta["extraction"] = "strings"
        return result(robust_strings(data) or strings(data, min_len=4), "partial", "DjVu: text layer is BZZ-compressed (TXTz), which is not decoded; page count "
                      "and dimensions recorded.", meta)
    meta["extraction"] = "strings"
    return result(robust_strings(data) or strings(data, min_len=4), "partial",
                  "DjVu: no text layer found; page metadata and readable strings indexed.", meta)


# ================================================================== iWork
def snappy_decompress(b: bytes) -> bytes:
    n, shift, p = 0, 0, 0
    while p < len(b):
        c = b[p]
        p += 1
        n |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            break
    out = bytearray()
    while p < len(b) and len(out) < n:
        tag = b[p]
        p += 1
        t = tag & 3
        if t == 0:
            ln = tag >> 2
            if ln >= 60:
                k = ln - 59
                ln = int.from_bytes(b[p:p + k], "little")
                p += k
            ln += 1
            out += b[p:p + ln]
            p += ln
            continue
        if t == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | b[p]
            p += 1
        elif t == 2:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[p:p + 2], "little")
            p += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[p:p + 4], "little")
            p += 4
        if off == 0 or off > len(out):
            break
        s = len(out) - off
        for k in range(ln):
            out.append(out[s + k])
    return bytes(out)


def iwa_decompress(data: bytes) -> bytes:
    out = bytearray()
    p = 0
    while p + 4 <= len(data):
        typ = data[p]
        ln = int.from_bytes(data[p + 1:p + 4], "little")
        chunk = data[p + 4:p + 4 + ln]
        p += 4 + ln
        out += snappy_decompress(chunk) if typ == 0 else chunk
    return bytes(out)


def _varint(b: bytes, p: int) -> tuple[int, int]:
    v, shift = 0, 0
    while p < len(b):
        c = b[p]
        p += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            break
    return v, p


def _pb_fields(b: bytes):
    p, n = 0, len(b)
    while p < n:
        key, p = _varint(b, p)
        f, wt = key >> 3, key & 7
        if f == 0:
            raise ValueError
        if wt == 0:
            v, p = _varint(b, p)
            yield f, wt, v
        elif wt == 1:
            p += 8
            yield f, wt, None
        elif wt == 5:
            p += 4
            yield f, wt, None
        elif wt == 2:
            ln, p = _varint(b, p)
            if p + ln > n:
                raise ValueError
            yield f, wt, b[p:p + ln]
            p += ln
        else:
            raise ValueError
    if p != n:
        raise ValueError


def _pb_strings(b: bytes, out: list, depth: int = 0) -> None:
    try:
        fields = list(_pb_fields(b))
    except (ValueError, IndexError):
        return
    for _f, wt, v in fields:
        if wt != 2 or not v:
            continue
        try:
            s = v.decode("utf-8")
            if len(s) >= 2 and sum(ch.isalpha() for ch in s) >= max(1, len(s) * 0.3) and \
                    all(ch.isprintable() or ch in "\n\t\u2028\u2029\ufffc" for ch in s):
                out.append(s.replace("\ufffc", "").replace("\u2029", "\n").replace("\u2028", "\n"))
                continue
        except UnicodeDecodeError:
            pass
        if depth < 24:
            _pb_strings(v, out, depth + 1)


IWA_TEXT_STORAGE = {2001}     # TSWP.StorageArchive: field 3 = the text of a body / shape / cell storage
IWA_TABLE_DATALIST = {6005}   # TST.TableDataList: field 3 ListEntry { 3: string } = Numbers / table cell strings


def _iwa_precise(typ: int, msg: bytes, out: list) -> None:
    """Text from the archive types whose schema is known (protobuf definitions published by the obriensp/iWorkFileFormat
    and SheetJS projects): kept verbatim, including short strings and numbers the heuristic would drop."""
    try:
        if typ in IWA_TEXT_STORAGE:
            for f, wt, v in _pb_fields(msg):
                if f == 3 and wt == 2:
                    t = v.decode("utf-8", "replace").replace("\ufffc", "").replace("\u2029", "\n")
                    out.append(t.replace("\u2028", "\n"))
        elif typ in IWA_TABLE_DATALIST:
            for f, wt, v in _pb_fields(msg):
                if f == 3 and wt == 2:
                    for f2, wt2, v2 in _pb_fields(v):
                        if f2 == 3 and wt2 == 2:
                            out.append(v2.decode("utf-8", "replace"))
    except (ValueError, IndexError):
        return


def _iwa_text(data: bytes, precise: list | None = None) -> list[str]:
    raw = iwa_decompress(data)
    out: list[str] = []
    p = 0
    while p < len(raw):
        ln, q = _varint(raw, p)
        if ln <= 0 or q + ln > len(raw):
            break
        info = raw[q:q + ln]
        p = q + ln
        infos = []
        try:
            for f, wt, v in _pb_fields(info):
                if f == 2 and wt == 2:
                    typ, mlen = 0, None
                    for f2, wt2, v2 in _pb_fields(v):
                        if f2 == 1 and wt2 == 0:
                            typ = v2
                        elif f2 == 3 and wt2 == 0:
                            mlen = v2
                    if mlen is not None:
                        infos.append((typ, mlen))
        except (ValueError, IndexError):
            break
        if not infos:
            break
        for typ, ml in infos:
            msg = raw[p:p + ml]
            if precise is not None and typ in IWA_TEXT_STORAGE | IWA_TABLE_DATALIST:
                _iwa_precise(typ, msg, precise)
            else:
                _pb_strings(msg, out)
            p += ml
    return out


IWORK_PREVIEWS = ("QuickLook/Preview.pdf", "preview.pdf", "Preview.pdf")


def iwork_preview(z: zipfile.ZipFile) -> Optional[bytes]:
    names = set(z.namelist())
    for n in IWORK_PREVIEWS:
        if n in names:
            return z.read(n)
    return None


def extract_iwork(data: bytes, kind: str, opts) -> dict:
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    label = {"pages": "Apple Pages", "numbers": "Apple Numbers", "key": "Apple Keynote"}.get(kind, "Apple iWork")
    meta: dict = {"format_variant": label}
    parts: list[str] = []
    level = "partial"
    note = f"{label}: text recovered from the IWA object archives (Snappy/protobuf, best effort)."
    iwa = [n for n in names if n.endswith(".iwa")]
    order = sorted(iwa, key=lambda n: (0 if n.endswith("Document.iwa") else 1, n))
    seen = set()
    precise: list[str] = []
    for n in order[:400]:
        try:
            for s in _iwa_text(z.read(n), precise):
                s = s.strip()
                if s and s not in seen and not re.fullmatch(r"[\w .()-]+\.(?:iwa|png|jpe?g|pdf|tiff?|mov|m4a)", s) \
                        and not re.fullmatch(r"[A-Za-z0-9_-]{20,}", s) \
                        and not re.fullmatch(r"[a-z]+(?:[A-Z][a-z0-9]*)+(?:ID|Id)?|[a-z]{2}(?:_[A-Z]{2})?|"
                                             r"iso-a\d|[A-Z][A-Za-z]+(?:Style|Stylesheet|Theme)\w*", s):
                    seen.add(s)
                    parts.append(s)
        except Exception:  # noqa: BLE001
            continue
    body = [t for t in (x.strip() for x in precise) if t]
    if body:
        parts = body + [x for x in parts if x not in set(body)]
        meta["iwa_text_storages"] = len(body)
        level = "text"
        note = (f"{label}: body / table text decoded from the IWA archives (TSWP storages, table string lists); "
                "other strings recovered best effort.")
    xml_idx = next((n for n in names if n in ("index.xml", "index.apxl", "index.xml.gz", "index.apxl.gz")), None)
    if xml_idx:
        raw = z.read(xml_idx)
        if xml_idx.endswith(".gz"):
            import gzip
            raw = gzip.decompress(raw)
        from .common import strip_tags
        x = raw.decode("utf-8", "replace")
        x = re.sub(r"<sf:(?:p|br|lnbr|tab|cell|tabular-model)\b[^>]*/?>", "\n", x)
        parts.append(re.sub(r"[ \t]*\n\s*", "\n", strip_tags(x)).strip())
        level, note = "text", f"{label} ('09 XML format): text extracted from the index XML."
    pv = iwork_preview(z)
    if pv:
        meta["preview_pdf"] = True
        try:
            from ..docs import extract_pdf
            r = extract_pdf(io.BytesIO(pv), opts)
            if r.get("text", "").strip():
                parts.append("--- Preview (as last saved) ---\n" + r["text"])
        except Exception:  # noqa: BLE001
            pass
    if any(n.startswith("Data/") for n in names):
        meta["embedded_media"] = sum(1 for n in names if n.startswith("Data/"))
    return result("\n".join(parts)[: getattr(opts, "max_text_chars", 5_000_000)], level, note, meta)


# ================================================================== databases
def _tmp(data: bytes, suffix: str) -> str:
    fd, path = tempfile.mkstemp(prefix="ca_", suffix=suffix)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


class Table:
    def __init__(self, name: str, columns: list[str], rows: list[list]):
        self.name, self.columns, self.rows = name, columns, rows


def dbf_tables(data: bytes, max_rows: int = 1_000_000) -> list[Table]:
    import dbfread
    path = _tmp(data, ".dbf")
    try:
        t = dbfread.DBF(path, load=False, ignore_missing_memofile=True, char_decode_errors="replace")
        cols = list(t.field_names)
        rows = []
        for i, rec in enumerate(t):
            if i >= max_rows:
                break
            rows.append([rec.get(c) for c in cols])
        return [Table("DBF", cols, rows)]
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def access_tables(data: bytes, max_rows: int = 200_000) -> list[Table]:
    import logging
    logging.getLogger("access_parser").setLevel(logging.CRITICAL)
    logging.getLogger("access_parser.access_parser").setLevel(logging.CRITICAL)
    from access_parser import AccessParser
    path = _tmp(data, ".mdb")
    try:
        db = AccessParser(path)
        out = []
        for name in sorted(db.catalog):
            if name.startswith(("MSys", "f_", "~")):
                continue
            try:
                t = db.parse_table(name)
            except Exception:  # noqa: BLE001
                continue
            cols = list(t.keys())
            n = max((len(v) for v in t.values()), default=0)
            rows = [[t[c][i] if i < len(t[c]) else None for c in cols] for i in range(min(n, max_rows))]
            out.append(Table(name, cols, rows))
        return out
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def tables_text(tables: list[Table], cap: int) -> str:
    buf, n = [], 0
    for t in tables:
        buf.append(f"\n=== Table: {t.name} ({len(t.rows)} rows) ===\n" + "\t".join(map(str, t.columns)))
        for r in t.rows:
            line = "\t".join("" if v is None or isinstance(v, (bytes, bytearray)) else str(v) for v in r).rstrip("\t")
            if line:
                buf.append(line)
                n += len(line)
            if n > cap:
                return "\n".join(buf)
    return "\n".join(buf)


def extract_dbf(data: bytes, opts) -> dict:
    tables = dbf_tables(data)
    meta = {"records": len(tables[0].rows) if tables else 0, "columns": tables[0].columns[:200] if tables else []}
    return result(tables_text(tables, getattr(opts, "max_text_chars", 5_000_000)), "full",
                  "dBASE/FoxPro table: every record extracted.", meta)


def extract_access(data: bytes, opts) -> dict:
    ver = "Access 2007+ (ACCDB)" if b"Standard ACE DB" in data[:32] else "Access 97-2003 (MDB / Jet)"
    meta: dict = {"format_variant": ver}
    try:
        tables = access_tables(data)
    except Exception as e:  # noqa: BLE001
        meta["parse_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        tables = []
    if tables:
        meta["tables"] = {t.name: len(t.rows) for t in tables}
        return result(tables_text(tables, getattr(opts, "max_text_chars", 5_000_000)), "full",
                      f"{ver}: every user table extracted.", meta)
    meta["extraction"] = "strings"
    return result(robust_strings(data), "partial", f"{ver}: tables could not be parsed (encrypted or unsupported "
                  "page layout); readable strings indexed.", meta)


# ================================================================== Lotus / Quattro / early Excel
def _cells_text(cells: dict) -> str:
    rows: dict[int, dict[int, str]] = {}
    for (r, c), v in cells.items():
        rows.setdefault(r, {})[c] = v
    out = []
    for r in sorted(rows):
        cols = rows[r]
        out.append("\t".join(cols.get(c, "") for c in range(max(cols) + 1)).rstrip("\t"))
    return "\n".join(out)


def _num(v: float) -> str:
    return str(int(v)) if v == v and abs(v) < 1e15 and float(v).is_integer() else repr(v)


def lotus_cells(data: bytes) -> tuple[dict, str]:
    """WK1/WKS/WQ1 (Lotus 1-2-3 r1-2 records) and WK3/WK4/123 (r3+) -> {(row, col): text}."""
    cells: dict = {}
    p, n = 0, len(data)
    if data[:4] == b"\x00\x00\x1a\x00" or data[:6] == b"\x00\x00\x1a\x00\x00\x10":
        variant = "Lotus 1-2-3 r3+ (WK3/WK4/123)"
        while p + 4 <= n:
            typ, ln = struct.unpack_from("<HH", data, p)
            b = data[p + 4:p + 4 + ln]
            p += 4 + ln
            if typ in (0x16,) and len(b) >= 5:             # LABEL: row u16, sheet u8, col u8, text
                row, _sh, col = struct.unpack_from("<HBB", b, 0)
                cells[(row, col)] = b[5:].split(b"\x00")[0].decode("cp1252", "replace")
            elif typ in (0x17, 0x18, 0x19, 0x25, 0x26, 0x27) and len(b) >= 4:
                row, _sh, col = struct.unpack_from("<HBB", b, 0)
                v = b[4:]
                if typ == 0x18 and len(v) >= 2:
                    cells[(row, col)] = str(struct.unpack_from("<h", v, 0)[0])
                elif typ in (0x17, 0x19) and len(v) >= 10:     # 10-byte long double (approx via float)
                    cells[(row, col)] = _ld(v[:10])
                elif typ in (0x25, 0x27) and len(v) >= 8:
                    cells[(row, col)] = _num(struct.unpack_from("<d", v, 0)[0])
            if typ == 0x01 and ln == 0:
                break
        return cells, variant
    variant = "Lotus 1-2-3 / Quattro (WK1/WKS/WQ1)"
    while p + 4 <= n:
        typ, ln = struct.unpack_from("<HH", data, p)
        b = data[p + 4:p + 4 + ln]
        p += 4 + ln
        if typ == 0x0F and len(b) >= 6:          # LABEL: fmt u8, col u16, row u16, prefix+text
            col, row = struct.unpack_from("<HH", b, 1)
            cells[(row, col)] = b[6:].split(b"\x00")[0].decode("cp437", "replace")
        elif typ == 0x0D and len(b) >= 7:        # INTEGER
            col, row, v = struct.unpack_from("<HHh", b, 1)
            cells[(row, col)] = str(v)
        elif typ == 0x0E and len(b) >= 13:       # NUMBER
            col, row = struct.unpack_from("<HH", b, 1)
            cells[(row, col)] = _num(struct.unpack_from("<d", b, 5)[0])
        elif typ == 0x10 and len(b) >= 13:       # FORMULA: cached value
            col, row = struct.unpack_from("<HH", b, 1)
            cells[(row, col)] = _num(struct.unpack_from("<d", b, 5)[0])
        elif typ == 0x33 and len(b) >= 6:        # STRING (formula string value)
            col, row = struct.unpack_from("<HH", b, 1)
            cells[(row, col)] = b[5:].split(b"\x00")[0].decode("cp437", "replace")
        elif typ == 0x01:
            break
    return cells, variant


def _ld(b: bytes) -> str:
    mant = int.from_bytes(b[:8], "little")
    se = int.from_bytes(b[8:10], "little")
    sign = -1 if se & 0x8000 else 1
    exp = (se & 0x7FFF) - 16383
    if mant == 0:
        return "0"
    try:
        return _num(sign * mant / (1 << 63) * 2.0 ** exp)
    except OverflowError:
        return "?"


def quattro_cells(data: bytes) -> tuple[dict, str]:
    """Quattro Pro for Windows WB1/WB2/WB3 (non-OLE, Lotus-like 16-bit records)."""
    cells: dict = {}
    p, n = 0, len(data)
    while p + 4 <= n:
        typ, ln = struct.unpack_from("<HH", data, p)
        b = data[p + 4:p + 4 + ln]
        p += 4 + ln
        if typ == 0x0F and len(b) >= 7:           # LABEL: col u8, page u8, row u16, attr u16, prefix + text
            col, _pg, row = struct.unpack_from("<BBH", b, 0)
            cells[(row, col)] = b[7:].split(b"\x00")[0].decode("cp1252", "replace")
        elif typ == 0x0D and len(b) >= 8:
            col, _pg, row = struct.unpack_from("<BBH", b, 0)
            cells[(row, col)] = str(struct.unpack_from("<h", b, 6)[0])
        elif typ in (0x0E, 0x10) and len(b) >= 14:
            col, _pg, row = struct.unpack_from("<BBH", b, 0)
            cells[(row, col)] = _num(struct.unpack_from("<d", b, 6)[0])
        elif typ == 0x01:
            break
    return cells, "Quattro Pro for Windows (WB1/WB2/WB3)"


def biff_early_cells(data: bytes) -> tuple[dict, str]:
    """Excel 2.x / 3.0 / 4.0 worksheets (BIFF2-4, not OLE): LABEL, NUMBER, RK, INTEGER, FORMULA cached values."""
    cells: dict = {}
    p, n = 0, len(data)
    ver = {0x0009: "BIFF2 (Excel 2.x)", 0x0209: "BIFF3 (Excel 3.0)", 0x0409: "BIFF4 (Excel 4.0)"}.get(
        struct.unpack_from("<H", data, 0)[0], "BIFF2-4")
    while p + 4 <= n:
        typ, ln = struct.unpack_from("<HH", data, p)
        b = data[p + 4:p + 4 + ln]
        p += 4 + ln
        try:
            if typ in (0x0004,) and len(b) >= 8:                      # BIFF2 LABEL
                row, col = struct.unpack_from("<HH", b, 0)
                cells[(row, col)] = b[8:8 + b[7]].decode("cp1252", "replace")
            elif typ == 0x0204 and len(b) >= 8:                       # BIFF3/4 LABEL
                row, col, _xf, cch = struct.unpack_from("<HHHH", b, 0)
                cells[(row, col)] = b[8:8 + cch].decode("cp1252", "replace")
            elif typ == 0x0003 and len(b) >= 15:                      # BIFF2 NUMBER
                row, col = struct.unpack_from("<HH", b, 0)
                cells[(row, col)] = _num(struct.unpack_from("<d", b, 7)[0])
            elif typ == 0x0203 and len(b) >= 14:                      # NUMBER
                row, col = struct.unpack_from("<HH", b, 0)
                cells[(row, col)] = _num(struct.unpack_from("<d", b, 6)[0])
            elif typ == 0x0002 and len(b) >= 9:                       # BIFF2 INTEGER
                row, col = struct.unpack_from("<HH", b, 0)
                cells[(row, col)] = str(struct.unpack_from("<H", b, 7)[0])
            elif typ == 0x027E and len(b) >= 10:                      # RK
                row, col, _xf, rk = struct.unpack_from("<HHHI", b, 0)
                cells[(row, col)] = _num(_rk(rk))
            elif typ in (0x0006, 0x0206, 0x0406) and len(b) >= 14:    # FORMULA cached result
                row, col = struct.unpack_from("<HH", b, 0)
                off = 7 if typ == 0x0006 else 6
                raw = b[off:off + 8]
                if raw[6:8] != b"\xff\xff":
                    cells[(row, col)] = _num(struct.unpack("<d", raw)[0])
            elif typ in (0x0007, 0x0207) and len(b) >= 2:             # STRING (formula result)
                pass
        except struct.error:
            continue
        if typ == 0x000A:
            break
    return cells, ver


def _rk(v: int) -> float:
    if v & 2:
        x = float(v >> 2) if not (v & 0x80000000) else float((v >> 2) - (1 << 30))
    else:
        x = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    return x / 100 if v & 1 else x


def extract_legacy_sheet(data: bytes, kind: str, opts) -> dict:
    fn = {"wk1": lotus_cells, "wb": quattro_cells, "biff4": biff_early_cells}[kind]
    cells, variant = fn(data)
    meta = {"format_variant": variant, "cells": len(cells)}
    if not cells:
        meta["extraction"] = "strings"
        return result(robust_strings(data), "partial", f"{variant}: no cell records decoded; strings indexed.", meta)
    return result(_cells_text(cells), "text", f"{variant}: cell labels, numbers and cached formula values "
                  "extracted (formats and formulas not decoded).", meta)


def legacy_sheet_grid(data: bytes, kind: str) -> list[list[str]]:
    fn = {"wk1": lotus_cells, "wb": quattro_cells, "biff4": biff_early_cells}[kind]
    cells, _v = fn(data)
    if not cells:
        return []
    nr = max(r for r, _c in cells) + 1
    nc = min(256, max(c for _r, c in cells) + 1)
    grid = [[""] * nc for _ in range(min(nr, 100_000))]
    for (r, c), v in cells.items():
        if r < len(grid) and c < nc:
            grid[r][c] = v
    return grid
