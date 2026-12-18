"""Document / mail / Tally carvers (extension module loaded by carvers.py).

Same contract as the core carvers (``carve(r, off, limit, opts) -> dict | None``, results built with ``_res``).
Every carver finds the end of the file from the format's own structure (length fields, balanced groups, closing
tags, record walks) and validates what it carved; when the end cannot be established the result is ``partial`` and
the detail says why. See docs/validation/carving-documents.md for the coverage table and known limits.

Types (selectable names; the result type can be more specific, e.g. xml -> svg / xhtml / kml, pst -> ost):
  documents  rtf, html, xml, ps (PostScript, EPS, DOS-EPS binary), wpd (WordPerfect 5/6+), wri (MS Write),
             onenote, djvu, chm, lotus (Lotus 1-2-3 WK1), vcf (vCard), ics (iCalendar / vCalendar)
  mail       pst (PST / OST: ANSI, Unicode, Unicode 4k), dbx (Outlook Express 5/6), mbox (From_-separated runs),
             emlx (Apple Mail, sector-aligned only)
  financial  tally (Tally ERP 9 / TallyPrime XML exports: <ENVELOPE> data interchange), dbf (dBase / FoxPro
             tables, sector-aligned only - legacy Indian accounting packages keep their books in DBF)

``ALIGNED_SIGNATURES`` holds signatures too weak to search at every byte (emlx: a decimal byte count; dbf: one
version byte). The scanner only uses them at sector starts (alignment 512/4096); see the module docs for the
2-line scanner hook.

Helpers kept separate for review by the core owner (not wired in automatically):
  carve_eml       improved EML end detection (Content-Length, closing MIME boundary, next mail header block at a
                  sector start) - drop-in replacement for carvers.carve_email (eml only)
  zip_kind_ext    finer ZIP-family classification (XPS/OXPS, EPUB, ODF incl. graphics/base, iWork, VSDX, XLSB, HWPX,
                  IDML) using analyser.extract.formats.zip_kind
  pdf_structure   PDF xref-chain (/Prev) and linearization (/L) checks for a carved PDF
"""
from __future__ import annotations

import email.parser
import email.policy
import re
import struct
import zlib

from .carvers import (KB, MAX_SIZE, MB, VALIDATE_MAX, _MAIL_KEYS, _TEXT_BAD, _res, _text_end, _zero_sector)

MAX_SIZE.update({k: v for k, v in {
    "rtf": 128 * MB, "html": 16 * MB, "xml": 64 * MB, "ps": 256 * MB, "wpd": 32 * MB, "wri": 16 * MB,
    "onenote": 1024 * MB, "djvu": 256 * MB, "chm": 512 * MB, "lotus": 64 * MB, "vcf": 16 * MB, "ics": 16 * MB,
    "pst": 64 * 1024 * MB, "dbx": 2048 * MB, "emlx": 64 * MB, "tally": 512 * MB, "dbf": 2048 * MB,
}.items() if k not in MAX_SIZE})
MAX_SIZE.setdefault("mbox", 256 * MB)

BOM8 = b"\xef\xbb\xbf"


def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def _u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def _vmax(opts) -> int:
    return int(opts.get("validate_max", VALIDATE_MAX))


def _eol(r, pos: int, utf16: bool = False) -> int:
    """pos advanced over one line ending (CRLF / LF / CR) if present."""
    if utf16:
        t = r.read(pos, 4)
        if t == b"\r\x00\n\x00":
            return pos + 4
        return pos + 2 if t[:2] in (b"\n\x00", b"\r\x00") else pos
    t = r.read(pos, 2)
    if t == b"\r\n":
        return pos + 2
    return pos + 1 if t[:1] in (b"\n", b"\r") else pos


def _trim_tail(r, start: int, end: int) -> int:
    """Text formats end with a line break: drop a short unterminated tail (slack bytes that happen to be text)."""
    w = r.read(max(start, end - 4096), end - max(start, end - 4096))
    i = w.rfind(b"\n")
    if i < 0 or len(w) - i - 1 > 160:
        return end
    return end - (len(w) - i - 1)


def _scan_text(r, rx, start: int, limit: int, accept=None) -> tuple[int, bytes | None, int]:
    """First match of ``rx`` (searched in lower-cased bytes) inside the text run beginning at ``start``.

    Returns (absolute match offset, matched bytes, end of the text scanned so far); (-1, None, end of the text run)
    when the run ends first. Reads grow from 4 KiB so false hits are rejected cheaply. ``accept(offset, token)``
    may reject a match (e.g. a document-start token that is not at a sector start)."""
    pos = start
    n = 4 * KB
    while pos < limit:
        body = min(n, limit - pos)
        b = r.read(pos, body + 32)
        if not b:
            return -1, None, pos
        body = min(body, len(b))
        m = _TEXT_BAD.search(b, 0, body)
        stop = m.start() if m else body
        low = b[:stop + (0 if m else 32)].lower()
        k = 0
        while True:
            mm = rx.search(low, k)
            if not mm or mm.start() >= stop:
                break
            if accept is None or accept(pos + mm.start(), mm.group()):
                return pos + mm.start(), mm.group(), pos + stop
            k = mm.start() + 1
        if m:
            return -1, None, pos + m.start()
        pos += body
        n = min(n * 4, 1 << 20)
    return -1, None, limit


def _find_ci(r, needle: bytes, start: int, end: int, chunk: int = 1 << 20) -> int:
    """Case-insensitive find of an ASCII ``needle`` (lower case) in [start, end) or -1."""
    k = len(needle)
    pos = start
    while pos < end:
        b = r.read(pos, min(chunk, end - pos) + k - 1)
        if not b:
            return -1
        i = b.lower().find(needle)
        if i >= 0 and pos + i + k <= end:
            return pos + i
        pos += chunk
    return -1


def _crc_pst(b: bytes) -> int:
    """[MS-PST] 5.3 CRC (CRC-32 table, initial value 0, no final XOR)."""
    return zlib.crc32(b, 0xFFFFFFFF) ^ 0xFFFFFFFF


# ============================================================================ RTF
_RTF_HEAD = re.compile(rb"\{\\rtf1[\\{\r\n]")
_RTF_TOK = re.compile(rb"\\bin(\d{1,10}) ?|\\[\x00-\xff]|[{}]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def carve_rtf(r, off, limit, opts):
    head = r.read(off, 4096)
    if not _RTF_HEAD.match(head):
        return None
    looks = re.search(rb"\\(ansi|mac|pca?|fonttbl|deff\d|ansicpg\d|uc\d|fbidis|adeflang\d)", head[:256]) is not None
    if not looks:
        return None
    method = "rtf: group balance walk ({ } with \\bin skips and escapes)"
    align = int(opts.get("alignment", 512) or 1)
    depth = 0
    nctl = 0
    pos = off
    end = None
    broken = None
    while pos < limit and end is None and broken is None:
        b = r.read(pos, min(1 << 20, limit - pos))
        if not b:
            break
        nxt = pos + len(b)
        for m in _RTF_TOK.finditer(b):
            s = m.start()
            if m.end() > len(b) - 16 and nxt < limit:      # token may be cut by the chunk border: re-read
                nxt = pos + s
                break
            t = m.group()
            c = t[0]
            if c == 0x7B:
                if depth and b[s:s + 6] == b"{\\rtf1" and (pos + s) % align == 0:
                    broken = f"another RTF document starts at +{pos + s - off}"
                    nxt = pos + s
                    break
                depth += 1
            elif c == 0x7D:
                depth -= 1
                if depth == 0:
                    end = pos + m.end()
                    break
                if depth < 0:
                    broken = f"unbalanced '}}' at +{pos + s - off}"
                    break
            elif c == 0x5C:
                nctl += 1
                if m.group(1) is not None:                 # \binN: N raw bytes follow
                    nxt = pos + m.end() + int(m.group(1))
                    if nxt > limit:
                        broken = f"\\bin data runs past the range at +{pos + s - off}"
                        nxt = limit
                    break
            else:
                broken = f"control byte 0x{c:02x} outside \\bin data at +{pos + s - off}"
                nxt = pos + s
                break
        if nxt <= pos:
            nxt = pos + len(b)
        pos = nxt
    if end is not None:
        if nctl < 3:
            return _res("rtf", "rtf", "application/rtf", end - off, "invalid", method,
                        "balanced but no RTF header control words")
        end = _eol(r, end)
        return _res("rtf", "rtf", "application/rtf", end - off, "valid", method,
                    f"groups balanced; {nctl} control words/escapes")
    stop = min(pos, limit)
    v = "partial" if nctl >= 10 else "invalid"
    return _res("rtf", "rtf", "application/rtf", max(stop - off, 6), v, method,
                f"group depth {depth} never closed: {broken or 'reached the end of the range'}")


# ============================================================================ HTML
_HTML_SIGS = (b"<!DOCTYPE html", b"<!DOCTYPE HTML", b"<!doctype html", b"<!doctype HTML", b"<!DOCTYPE Html",
              b"<html", b"<HTML", b"<Html")


def _html_check(data: bytes) -> tuple[bool, str]:
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.tags = 0
            self.seen: set = set()
            self.title = ""
            self._t = False

        def handle_starttag(self, tag, attrs):
            self.tags += 1
            if tag in ("head", "body", "title", "meta", "div", "p", "table", "frameset"):
                self.seen.add(tag)
            self._t = tag == "title"

        def handle_endtag(self, tag):
            self._t = False

        def handle_data(self, d):
            if self._t and len(self.title) < 120:
                self.title += d.strip()

    p = P()
    try:
        p.feed(data[:4 * MB].decode("utf-8", "replace"))
        p.close()
    except Exception as e:  # noqa: BLE001
        return False, f"html.parser: {type(e).__name__}"
    ok = p.tags >= 3 and bool(p.seen & {"head", "body", "title", "frameset"})
    d = f"{p.tags} tags" + (f"; title {p.title[:80]!r}" if p.title else "")
    return ok, d


_HTML_SCAN = re.compile(rb"</html|<!doctype html|<html[\s>]")


def carve_html(r, off, limit, opts):
    head = r.read(off, 4096)
    h = head[3:] if head.startswith(BOM8) else head
    low = h[:64].lower()
    if low.startswith(b"<!doctype html"):
        nxt = low[14:15]
        doctype = True
    elif low.startswith(b"<html"):
        nxt = low[5:6]
        doctype = False
    else:
        return None
    if nxt not in (b" ", b">", b"\r", b"\n", b"\t"):
        return None
    bad = _TEXT_BAD.search(head)
    if bad and bad.start() < 32:
        return None
    if not re.search(rb"<(head|body|title|meta|frameset)[\s>/]", h[:4096].lower()):
        return None
    method = "html: <!DOCTYPE html>/<html> .. </html> within the text run + html.parser"
    align = int(opts.get("alignment", 512) or 1)
    # "</html" ends the document; "<html" / "<!doctype html" at a sector start means another document begins
    c, tok, tend = _scan_text(r, _HTML_SCAN, off + 5, limit,
                              lambda a, t: t == b"</html" or (align > 1 and a % align == 0))
    if c >= 0 and tok != b"</html":            # another HTML document starts before this one closes
        c, tend = -1, c
    if c >= 0:
        tend = max(tend, min(limit, c + 4096))
        gt = r.find(b">", c, min(tend, c + 64))
        if gt >= 0:
            end = _eol(r, gt + 1)
            data = r.read(off, end - off)
            ok, d = _html_check(data)
            if not ok:
                return _res("html", "html", "text/html", end - off, "invalid", method, f"not an HTML document: {d}")
            rest = r.read(end, min(512, tend - end)).strip()
            if b"<" in rest and not rest.lower().startswith((b"<!doctype", b"<html")):
                d += "; text continues after </html> (not included)"
            return _res("html", "html", "text/html", end - off, "valid", method, f"complete document; {d}")
    n = tend - off
    data = r.read(off, min(n, 4 * MB))
    ok, d = _html_check(data)
    if doctype and ok and n >= 128:
        return _res("html", "html", "text/html", n, "partial", method,
                    f"no </html> before the text run ends (truncated or overwritten); {d}")
    return _res("html", "html", "text/html", max(n, 1), "invalid", method, "no </html> and no document structure")


# ============================================================================ XML (expat structure walk)
class _RootClosed(Exception):
    pass


_REF8 = re.compile(rb"&#(?:x([0-9A-Fa-f]{1,6})|([0-9]{1,7}));")
_REF16 = re.compile(rb"&\x00#\x00(?:x\x00((?:[0-9A-Fa-f]\x00){1,6})|((?:[0-9]\x00){1,7}));\x00")


def _xml_char_ok(cp: int) -> bool:
    return cp in (9, 10, 13) or 0x20 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD or 0x10000 <= cp <= 0x10FFFF


def sanitize_xml_refs(b: bytes, utf16: bool = False) -> bytes:
    """Blank (same length, spaces) numeric character references that XML 1.0 forbids, e.g. ``&#4;`` which Tally
    writes into reserved names. Offsets are preserved so structure positions stay exact."""
    rx = _REF16 if utf16 else _REF8

    def rep(m):
        hx, dec = m.group(1), m.group(2)
        try:
            if hx is not None:
                cp = int(hx.replace(b"\x00", b""), 16)
            else:
                cp = int(dec.replace(b"\x00", b""))
        except ValueError:
            return m.group()
        if _xml_char_ok(cp):
            return m.group()
        return (b" \x00" if utf16 else b" ") * (len(m.group()) // (2 if utf16 else 1))
    return rx.sub(rep, b)


def xml_walk(r, off: int, limit: int, encoding: str | None = None, max_names: int = 400) -> dict:
    """Feed [off, limit) to expat until the root element closes.

    Returns {"status": "complete"|"broken"|"truncated", "end": absolute end (after the root's closing '>') or the
    error position, "root", "root_attrs", "elements", "names" (set of element names seen, bounded), "error"}."""
    import pyexpat
    p = pyexpat.ParserCreate(encoding)
    st = {"depth": 0, "root": None, "root_attrs": {}, "elements": 0, "names": set(), "close_at": None}
    utf16 = encoding in ("UTF-16LE", "UTF-16") or r.read(off, 2) == b"\xff\xfe"

    def start(name, attrs):
        if st["root"] is None:
            st["root"] = name
            st["root_attrs"] = dict(list(attrs.items())[:20]) if isinstance(attrs, dict) else {}
        st["depth"] += 1
        st["elements"] += 1
        if len(st["names"]) < max_names:
            st["names"].add(name)

    def end(name):
        st["depth"] -= 1
        if st["depth"] == 0:
            st["close_at"] = p.CurrentByteIndex
            raise _RootClosed()

    p.StartElementHandler = start
    p.EndElementHandler = end
    try:
        p.SetParamEntityParsing(pyexpat.XML_PARAM_ENTITY_PARSING_NEVER)
    except Exception:  # noqa: BLE001
        pass
    out = {"status": "truncated", "end": limit, "error": ""}
    pos = off
    carry = b""
    tail = 32
    try:
        step = 16 * KB
        while pos < limit:
            b = r.read(pos, min(step, limit - pos))
            step = min(step * 2, 1 << 20)
            if not b:
                break
            pos += len(b)
            buf = sanitize_xml_refs(carry + b, utf16)
            final = pos >= limit
            if final:
                p.Parse(buf, False)
                carry = b""
            else:
                p.Parse(buf[:-tail], False)
                carry = buf[-tail:]
        if carry:
            p.Parse(carry, False)
    except _RootClosed:
        ca = off + st["close_at"]
        gt = r.find(b">\x00" if utf16 else b">", ca, min(limit, ca + 4096))
        if gt >= 0:
            out = {"status": "complete", "end": gt + (2 if utf16 else 1), "error": ""}
        else:
            out = {"status": "broken", "end": ca, "error": "closing tag not terminated"}
    except pyexpat.ExpatError as e:
        out = {"status": "broken", "end": off + max(0, p.ErrorByteIndex), "error": str(e)[:120]}
    except Exception as e:  # noqa: BLE001
        out = {"status": "broken", "end": off + max(0, p.CurrentByteIndex), "error": f"{type(e).__name__}"}
    out.update({k: st[k] for k in ("root", "root_attrs", "elements", "names")})
    out["utf16"] = utf16
    return out


_TALLY_MARKERS = {"TALLYMESSAGE", "TALLYREQUEST", "IMPORTDATA", "REQUESTDESC", "REQUESTDATA", "VOUCHER", "LEDGER"}


def is_tally_names(root: str | None, names: set) -> bool:
    if (root or "").split(":")[-1] != "ENVELOPE":
        return False
    return bool(names & _TALLY_MARKERS) or sum(1 for n in names if n.startswith("DSP")) >= 3


def _xml_kind(w: dict) -> tuple[str, str, str]:
    root = w.get("root") or ""
    local = root.split(":")[-1]
    names = w.get("names") or set()
    attrs = w.get("root_attrs") or {}
    xmlns = " ".join(str(v) for k, v in attrs.items() if k.startswith("xmlns"))
    if is_tally_names(root, names):
        return "tally", "xml", "application/xml"
    if local == "html":
        return "xhtml", "xhtml", "application/xhtml+xml"
    if local == "svg":
        return "svg", "svg", "image/svg+xml"
    if local == "plist":
        return "plist", "plist", "application/x-plist"
    if local == "kml":
        return "kml", "kml", "application/vnd.google-earth.kml+xml"
    if local == "gpx":
        return "gpx", "gpx", "application/gpx+xml"
    if local == "FictionBook":
        return "fb2", "fb2", "application/x-fictionbook+xml"
    if root == "office:document":
        mt = str(attrs.get("office:mimetype", ""))
        for tag, ext in (("text", "fodt"), ("spreadsheet", "fods"), ("presentation", "fodp"), ("graphics", "fodg")):
            if f"opendocument.{tag}" in mt:
                return ext, ext, mt
    if local == "wordDocument" and "wordml" in xmlns:
        return "wordml", "xml", "application/vnd.ms-word.2003+xml"
    if local == "Workbook" and "office:spreadsheet" in xmlns:
        return "spreadsheetml", "xml", "application/vnd.ms-excel.2003+xml"
    if local in ("rss", "feed"):
        return "xml", "xml", "application/rss+xml" if local == "rss" else "application/atom+xml"
    return "xml", "xml", "application/xml"


def _carve_xml_common(r, off, limit, opts, encoding, kind_hint):
    method = "xml: expat walk to the close of the root element (well-formedness check)"
    w = xml_walk(r, off, limit, encoding)
    typ, ext, mime = _xml_kind(w)
    if kind_hint == "tally" and typ != "tally":
        if w["status"] == "complete":
            return _res("tally", "xml", "application/xml", w["end"] - off, "invalid", method,
                        f"<{w.get('root')}> without Tally markers")
    if w["status"] == "complete":
        end = _eol(r, w["end"], w["utf16"])
        d = f"well-formed; root <{w['root']}>, {w['elements']} elements" + ("; UTF-16" if w["utf16"] else "")
        if typ == "tally":
            d += "; Tally XML export (ENVELOPE)"
        return _res(typ, ext, mime, end - off, "valid", method, d)
    n = max(0, w["end"] - off)
    if w.get("root") and w["elements"] >= 3 and n >= 256:
        why = w["error"] or "reached the end of the range"
        return _res(typ, ext, mime, n, "partial", method,
                    f"root <{w['root']}> not closed ({why}); {w['elements']} elements before the break")
    return _res(typ if kind_hint != "tally" else "tally", ext, mime, max(n, 1), "invalid", method,
                f"not well-formed: {w['error'] or 'no root element'}")


_XML_DECL = re.compile(r"""<\?xml\s+version\s*=\s*["']1\.[01]["'][^<>]{0,200}\?>""")


def carve_xml(r, off, limit, opts):
    h = r.read(off, 512)
    if h.startswith((b"<?xml ", BOM8 + b"<?xml ")):
        enc, txt = None, h.lstrip(BOM8).decode("latin-1")
    elif h.startswith(b"\xff\xfe<\x00?\x00x\x00m\x00l\x00"):
        enc, txt = None, h[2:len(h) & ~1].decode("utf-16-le", "replace")
    elif h.startswith(b"<\x00?\x00x\x00m\x00l\x00 \x00"):
        enc, txt = "UTF-16LE", h[:len(h) & ~1].decode("utf-16-le", "replace")
    else:
        return None
    if not _XML_DECL.match(txt):              # a real XML declaration (cheap rejection of "<?xml" in text)
        return None
    return _carve_xml_common(r, off, limit, opts, enc, None)


_ENV16 = "<ENVELOPE>".encode("utf-16-le")


def carve_tally(r, off, limit, opts):
    """Tally XML export written without an XML declaration (``<ENVELOPE>`` first; ASCII/UTF-8 or UTF-16LE)."""
    h = r.read(off, 24)
    if h.startswith((b"<ENVELOPE>", BOM8 + b"<ENVELOPE>", b"\xff\xfe" + _ENV16)):
        enc = None
    elif h.startswith(_ENV16):
        enc = "UTF-16LE"
    else:
        return None
    return _carve_xml_common(r, off, limit, opts, enc, "tally")


# ============================================================================ PostScript / EPS
_PS_DSC = re.compile(rb"(?m)^(?:%%(EOF|BeginDocument|EndDocument|BeginBinary:[ \t]*(\d+)|"
                     rb"BeginData:[ \t]*(\d+)(?:[ \t]+\w+)?(?:[ \t]+(Bytes|Lines))?)|(%!PS-Adobe-))")


def carve_ps(r, off, limit, opts):
    h = r.read(off, 30)
    if h[:4] == b"\xc5\xd0\xd3\xc6":
        return _carve_dos_eps(r, off, limit, h)
    if not re.match(rb"%!PS-Adobe-\d\.\d", h):
        return None
    first = r.read(off, 256).split(b"\n", 1)[0]
    eps = b"EPSF-" in first
    typ, ext = ("eps", "eps") if eps else ("ps", "ps")
    method = "postscript: DSC walk to %%EOF (nested %%BeginDocument / binary sections skipped)"
    stop = _zero_sector(r, off, limit)
    eofs: list[int] = []
    depth = 0
    pos = off + 4
    look_end = stop
    while pos < look_end:
        b = r.read(pos, min(1 << 20, look_end - pos))
        if not b:
            break
        nxt = pos + len(b)
        for m in _PS_DSC.finditer(b):
            a = pos + m.start()
            if m.end() > len(b) - 64 and nxt < look_end:
                nxt = a
                break
            tok = m.group(1) or m.group(5)
            if tok == b"EOF":
                if depth == 0:                               # %%EOF of an embedded document is ignored
                    eofs.append(a)
                    look_end = min(stop, a + 64 * KB)        # misplaced / repeated %%EOF lookahead
            elif tok == b"BeginDocument":
                depth += 1
            elif tok == b"EndDocument":
                depth = max(0, depth - 1)
            elif tok.startswith(b"BeginBinary") or (tok.startswith(b"BeginData") and m.group(4) != b"Lines"):
                cnt = int(m.group(2) or m.group(3) or 0)
                le = b.find(b"\n", m.end())
                nxt = (pos + le + 1 if le >= 0 else pos + m.end()) + cnt
                break
            elif tok == b"%!PS-Adobe-" and depth == 0 and a % max(1, opts.get("alignment", 512)) == 0:
                look_end = min(look_end, a)                    # another PostScript file starts here
                break
        if nxt <= pos:
            nxt = pos + len(b)
        pos = min(nxt, look_end)
    head = r.read(off, 64 * KB)
    dsc = sum(1 for k in (b"%%BoundingBox", b"%%Pages", b"%%Creator", b"%%Title", b"showpage", b"%%Page:")
              if k in head)
    if eofs:
        end = _eol(r, eofs[-1] + 5)
        v = "valid" if dsc >= 1 else "partial"
        return _res(typ, ext, "application/postscript", end - off, v, method,
                    f"{len(eofs)} top-level %%EOF; {dsc} DSC markers" + ("" if v == "valid" else
                                                                         "; no DSC structure comments"))
    tend = _text_end(r, off, stop)
    if dsc >= 2 and tend - off >= 128:
        return _res(typ, ext, "application/postscript", tend - off, "partial", method,
                    "no %%EOF (truncated or overwritten); carved to the end of the text run")
    return _res(typ, ext, "application/postscript", max(1, tend - off), "invalid", method, "no %%EOF / DSC")


def _carve_dos_eps(r, off, limit, h):
    method = "dos-eps: binary header section table (PostScript + WMF/TIFF preview)"
    if len(h) < 30:
        return None
    ps_o, ps_n, wmf_o, wmf_n, tif_o, tif_n = struct.unpack_from("<6I", h, 4)
    secs = [(o, n) for o, n in ((ps_o, ps_n), (wmf_o, wmf_n), (tif_o, tif_n)) if n]
    if ps_o < 30 or ps_n < 16 or any(o < 30 for o, _ in secs):
        return None
    length = max(o + n for o, n in secs)
    if r.read(off + ps_o, 11) != b"%!PS-Adobe-":
        return _res("eps", "eps", "application/postscript", 30, "invalid", method,
                    "PostScript section does not start with %!PS-Adobe-")
    if off + length > limit:
        return _res("eps", "eps", "application/postscript", limit - off, "partial", method,
                    f"needs {length} bytes; the range ends after {limit - off}")
    ps_tail = r.read(off + ps_o + max(0, ps_n - 4096), min(ps_n, 4096))
    v = "valid" if b"%%EOF" in ps_tail or b"showpage" in ps_tail else "partial"
    return _res("eps", "eps", "application/postscript", length, v, method,
                f"{len(secs)} sections" + ("" if v == "valid" else "; PostScript section has no %%EOF"))


# ============================================================================ WordPerfect
def carve_wpd(r, off, limit, opts):
    h = r.read(off, 16)
    if len(h) < 16 or h[:4] != b"\xffWPC":
        return None
    doc = _u32(h, 4)
    product, ftype, major = h[8], h[9], h[10]
    if product != 1 or ftype != 0x0A or major not in (0, 2) or not 16 <= doc <= 16 * MB:
        return None
    method = "wordperfect: prefix header (product 1, document) + end estimate"
    cap = limit
    if off + doc > cap:
        return _res("wpd", "wpd", "application/vnd.wordperfect", cap - off, "partial", method,
                    "document area starts beyond the range")
    z = _zero_sector(r, off + doc, cap)
    length = max(doc, z - off)
    ver = "6+" if major == 2 else "5.x"
    enc = " (password-protected)" if _u16(h, 12) else ""
    return _res("wpd", "wpd", "application/vnd.wordperfect", length, "partial", method,
                f"WordPerfect {ver}{enc}; the format stores no total length: end estimated at the first all-zero "
                f"sector / next carved file")


# ============================================================================ MS Write (.wri)
def carve_wri(r, off, limit, opts):
    h = r.read(off, 128)
    if len(h) < 128 or h[:2] not in (b"\x31\xbe", b"\x32\xbe") or h[2:6] != b"\x00\x00\x00\xab":
        return None
    fc_mac = _u32(h, 14)
    pn = struct.unpack_from("<6H", h, 18)        # pnPara pnFntb pnSep pnSetb pnPgtb pnFfntb
    pn_mac = _u16(h, 0x60)
    method = "ms-write: 128-byte page header (fcMac, pn* table pointers, pnMac / font table walk)"
    if fc_mac < 128 or pn[0] * 128 < fc_mac or list(pn) != sorted(pn) or pn[5] > (1 << 16) - 2:
        return None
    if pn_mac and pn_mac >= pn[5]:
        pages = pn_mac
        how = "pnMac"
    else:
        # pnMac not set (written by Word): the font name table at pnFfntb is the last structure, if present
        pages = pn[5]
        how = "pnFfntb (no font table)"
        ft = r.read(off + pn[5] * 128, 16 * 128)
        if len(ft) >= 4:
            cffn = _u16(ft, 0)
            p = 2
            ok = 0 < cffn < 512
            n = 0
            while ok and n < cffn and p + 2 <= len(ft):
                cb = _u16(ft, p)
                if cb == 0xFFFF:                      # continued on the next page
                    p = (p // 128 + 1) * 128
                    continue
                if cb == 0:
                    break
                nm = ft[p + 3:p + 2 + cb].split(b"\x00", 1)[0]
                if not nm or not all(32 <= c < 127 for c in nm):
                    ok = False
                    break
                p += 2 + cb
                n += 1
            if ok and n:
                pages = pn[5] + (p + 127) // 128
                how = f"font table ({n} fonts)"
    length = pages * 128
    if off + length > limit:
        return _res("wri", "wri", "application/x-mswrite", limit - off, "partial", method,
                    f"needs {length} bytes; the range ends after {limit - off}")
    txt = r.read(off + 128, min(fc_mac - 128, 64 * KB))
    printable = sum(1 for c in txt if 32 <= c < 127 or c in (9, 10, 13) or c >= 0xA0)
    v = "valid" if not txt or printable >= 0.8 * len(txt) else "partial"
    return _res("wri", "wri", "application/x-mswrite", length, v, method,
                f"{pages} pages (end from {how}); {fc_mac - 128} text bytes" +
                ("" if v == "valid" else "; text area is not text"))


# ============================================================================ OneNote
ONE_GUIDS = {bytes.fromhex("e4525c7b8cd8a74daeb15378d02996d3"): ("onenote", "one"),
             bytes.fromhex("a12fff43d9ef764c9ee210ea5722765f"): ("onenote", "onetoc2")}
ONE_FORMAT = bytes.fromhex("3fdd9a101b91f549a5d01791edc8aed8")
_FNL_MAGIC = 0xA4567AB1F5F7F4C4
_FNL_FOOTER = 0x8BC215C38233BA4B


def carve_onenote(r, off, limit, opts):
    h = r.read(off, 1024)
    if len(h) < 1024 or h[:16] not in ONE_GUIDS or h[48:64] != ONE_FORMAT:
        return None
    typ, ext = ONE_GUIDS[h[:16]]
    method = "onenote: [MS-ONESTORE] header cbExpectedFileLength + root file node list magic"
    length = _u64(h, 196) or _u32(h, 100)
    if length < 1024 or length > 1 << 40:
        return _res(typ, ext, "application/onenote", 1024, "invalid", method, "no expected file length")
    if off + length > limit:
        return _res(typ, ext, "application/onenote", limit - off, "partial", method,
                    f"needs {length} bytes; the range ends after {limit - off}")
    stp, cb = _u64(h, 172), _u32(h, 180)
    v, d = "valid", f"{length} bytes from the header"
    if not (1024 <= stp and stp + cb <= length and cb >= 24):
        v, d = "partial", d + "; root file node list reference out of range"
    else:
        a = r.read(off + stp, 8)
        z = r.read(off + stp + cb - 8, 8)
        if len(a) < 8 or _u64(a, 0) != _FNL_MAGIC or len(z) < 8 or _u64(z, 0) != _FNL_FOOTER:
            v, d = "partial", d + "; root file node list fragment magic missing (overwritten?)"
        else:
            d += "; root file node list header/footer magic ok"
    return _res(typ, ext, "application/onenote", length, v, method, d)


# ============================================================================ DjVu
def carve_djvu(r, off, limit, opts):
    h = r.read(off, 16)
    if len(h) < 16 or h[:8] != b"AT&TFORM" or h[12:16] not in (b"DJVU", b"DJVM", b"DJVI", b"THUM"):
        return None
    size = struct.unpack_from(">I", h, 8)[0]
    length = 12 + size
    method = "djvu: IFF FORM length + top-level chunk walk"
    if size < 4:
        return None
    if off + length > limit:
        return _res("djvu", "djvu", "image/vnd.djvu", limit - off, "partial", method,
                    f"needs {length} bytes; the range ends after {limit - off}")
    pos, end, n = off + 16, off + length, 0
    while pos + 8 <= end:
        c = r.read(pos, 8)
        cid, cl = c[:4], struct.unpack(">I", c[4:8])[0]
        if not all(32 <= x < 127 for x in cid) or pos + 8 + cl > end:
            return _res("djvu", "djvu", "image/vnd.djvu", length, "partial", method,
                        f"chunk walk broken at +{pos - off} (overwritten?)")
        pos += 8 + cl + (cl & 1)
        n += 1
    return _res("djvu", "djvu", "image/vnd.djvu", length, "valid", method,
                f"{h[12:16].decode()} form, {n} chunks")


# ============================================================================ CHM
def carve_chm(r, off, limit, opts):
    h = r.read(off, 0x60)
    if len(h) < 0x58 or h[:4] != b"ITSF":
        return None
    ver, hlen = _u32(h, 4), _u32(h, 8)
    if ver not in (2, 3) or hlen not in (0x58, 0x60):
        return None
    s0, l0, s1, l1 = struct.unpack_from("<4Q", h, 0x38)
    method = "chm: ITSF header -> header section 0 file size + ITSP directory check"
    if not (hlen <= s0 < 1 << 20 and l0 >= 24 and s1 >= hlen and l1 >= 0x54):
        return None
    hs0 = r.read(off + s0, 16)
    if len(hs0) < 16 or _u32(hs0, 0) != 0x1FE:
        return _res("chm", "chm", "application/vnd.ms-htmlhelp", s0 + 16, "invalid", method,
                    "header section 0 missing")
    length = _u64(hs0, 8)
    if length < s1 + l1 or length > 1 << 36:
        return _res("chm", "chm", "application/vnd.ms-htmlhelp", s1, "invalid", method, "implausible file size")
    if off + length > limit:
        return _res("chm", "chm", "application/vnd.ms-htmlhelp", limit - off, "partial", method,
                    f"needs {length} bytes; the range ends after {limit - off}")
    if r.read(off + s1, 4) != b"ITSP":
        return _res("chm", "chm", "application/vnd.ms-htmlhelp", length, "partial", method,
                    "ITSP directory header missing (overwritten?)")
    return _res("chm", "chm", "application/vnd.ms-htmlhelp", length, "valid", method,
                f"version {ver}; directory at +{s1}")


# ============================================================================ Lotus 1-2-3 (WK1 / WKS)
def carve_lotus(r, off, limit, opts):
    h = r.read(off, 6)
    if len(h) < 6 or h[:4] != b"\x00\x00\x02\x00" or _u16(h, 4) not in (0x0404, 0x0405, 0x0406):
        return None
    method = "lotus: record walk BOF .. EOF record"
    pos = off
    n = 0
    while pos + 4 <= limit:
        b = r.read(pos, 4)
        if len(b) < 4:
            break
        t, ln = struct.unpack("<HH", b)
        if t == 1 and ln == 0:
            end = pos + 4
            v = "valid" if n >= 2 else "partial"
            return _res("lotus", "wk1", "application/vnd.lotus-1-2-3", end - off, v, method, f"{n + 1} records")
        if t > 0x00FF or ln > 8192:
            return _res("lotus", "wk1", "application/vnd.lotus-1-2-3", pos - off, "partial" if n >= 4 else
                        "invalid", method, f"invalid record (type 0x{t:x}, length {ln}) at +{pos - off}")
        pos += 4 + ln
        n += 1
    return _res("lotus", "wk1", "application/vnd.lotus-1-2-3", min(pos, limit) - off,
                "partial" if n >= 4 else "invalid", method, "no EOF record (truncated)")


# ============================================================================ vCard / iCalendar
_VC_BEGIN = re.compile(rb"BEGIN:VCARD\r?\n", re.I)


_VC_SCAN = re.compile(rb"end:vcard|begin:vcard")


def carve_vcf(r, off, limit, opts):
    if not _VC_BEGIN.match(r.read(off, 16)):
        return None
    method = "vcard: BEGIN:VCARD .. END:VCARD runs"
    pos, n, bad = off, 0, 0
    end = None
    stop_at = off
    why = "no END:VCARD (truncated)"
    while True:
        e, tok, tend = _scan_text(r, _VC_SCAN, pos + 11, limit)
        if e < 0 or tok != b"end:vcard":
            why = "no END:VCARD (truncated)" if e < 0 else "BEGIN:VCARD inside a card (overwritten?)"
            stop_at = e if e >= 0 else tend
            if end is not None:                 # a later card is cut: keep it, flag the file
                return _res("vcf", "vcf", "text/vcard", _trim_tail(r, pos, stop_at) - off, "partial", method,
                            f"{n} complete vCard(s); the next one is cut: {why}")
            break
        card = r.read(pos, e - pos).upper()
        if b"\nVERSION:" not in card or not (b"\nFN" in card or b"\nN:" in card or b"\nN;" in card):
            bad += 1
        n += 1
        end = _eol(r, e + 9)
        q = end
        w = r.read(q, 64)
        k = len(w) - len(w.lstrip(b"\r\n \t"))
        if not _VC_BEGIN.match(w, k):
            break
        pos = q + k
    if end is None:
        head = r.read(off, 4096).upper()
        v = "partial" if stop_at - off >= 64 and b"VERSION:" in head else "invalid"
        return _res("vcf", "vcf", "text/vcard", max(1, stop_at - off), v, method, why)
    v = "valid" if bad == 0 else ("partial" if bad < n else "invalid")
    return _res("vcf", "vcf", "text/vcard", end - off, v, method,
                f"{n} vCard(s)" + (f"; {bad} without VERSION/FN" if bad else ""))


_ICS_LINE = re.compile(rb"(?im)^(BEGIN|END):([A-Z-]+)(?![A-Z-])[ \t]*\r?\n?")


_ICS_SCAN = re.compile(rb"end:vcalendar|begin:vcalendar")


def carve_ics(r, off, limit, opts):
    if not re.match(rb"BEGIN:VCALENDAR\r?\n", r.read(off, 18), re.I):
        return None
    method = "icalendar: balanced BEGIN/END components to END:VCALENDAR"
    e, tok, tend = _scan_text(r, _ICS_SCAN, off + 15, limit)
    if e >= 0:
        tend = e + (len(tok) + 4 if tok == b"end:vcalendar" else 0)
    data = r.read(off, min(tend, limit) - off)
    stack: list[bytes] = []
    comps = 0
    for m in _ICS_LINE.finditer(data):
        kind, name = m.group(1).upper(), m.group(2).upper()
        if kind == b"BEGIN":
            stack.append(name)
            if name in (b"VEVENT", b"VTODO", b"VJOURNAL", b"VFREEBUSY"):
                comps += 1
        else:
            if not stack or stack[-1] != name:
                return _res("ics", "ics", "text/calendar", m.start(), "partial", method,
                            f"END:{name.decode()} does not match the open component at +{m.start()}")
            stack.pop()
            if not stack:
                end = m.end()
                head = data[:end].upper()
                ver = b"VERSION:1.0" in head
                v = "valid" if b"VERSION:" in head else "partial"
                return _res("ics", "vcs" if ver else "ics", "text/calendar", end, v, method,
                            f"{comps} components" + ("; vCalendar 1.0" if ver else ""))
    v = "partial" if comps else "invalid"
    return _res("ics", "ics", "text/calendar", max(1, tend - off), v, method,
                "no END:VCALENDAR (truncated or overwritten)")


# ============================================================================ Outlook PST / OST
def _pst_page_ok(r, ib: int, fmt: str, ptype: int) -> tuple[bool, str]:
    if fmt == "ansi":
        p = r.read(ib, 512)
        if len(p) < 512:
            return False, "page beyond the data"
        if p[500] != ptype or p[501] != ptype:
            return False, f"page type 0x{p[500]:02x} (expected 0x{ptype:02x})"
        c = _u32(p, 508)
        return c in (_crc_pst(p[:500]), _crc_pst(p[:496]), _crc_pst(p[4:500])), "CRC mismatch"
    if fmt == "unicode":
        p = r.read(ib, 512)
        if len(p) < 512:
            return False, "page beyond the data"
        if p[496] != ptype or p[497] != ptype:
            return False, f"page type 0x{p[496]:02x} (expected 0x{ptype:02x})"
        return _u32(p, 500) == _crc_pst(p[:496]), "CRC mismatch"
    p = r.read(ib, 4096)
    if len(p) < 4096:
        return False, "page beyond the data"
    if p[4072] != ptype or p[4073] != ptype:
        return False, f"page type 0x{p[4072]:02x} (expected 0x{ptype:02x})"
    return _u32(p, 4076) == _crc_pst(p[:4072]), "CRC mismatch"


def carve_pst(r, off, limit, opts):
    h = r.read(off, 564)
    if len(h) < 512 or h[:4] != b"!BDN" or h[8:10] not in (b"SM", b"SO"):
        return None
    ver = _u16(h, 10)
    ost = h[8:10] == b"SO"
    typ, ext = ("ost", "ost") if ost else ("pst", "pst")
    mime = "application/vnd.ms-outlook-pst"
    method = "pst: [MS-PST] header (CRC) -> ROOT.ibFileEof + BBT/NBT root and AMap page checks"
    if ver in (14, 15):
        fmt, ps = "ansi", 512
        eof, amap_last = _u32(h, 168), _u32(h, 172)
        nbt, bbt = _u32(h, 188), _u32(h, 196)
        sentinel = h[460]
    elif ver >= 23:
        fmt = "unicode4k" if ver >= 36 else "unicode"
        ps = 4096 if ver >= 36 else 512
        eof, amap_last = _u64(h, 184), _u64(h, 192)
        nbt, bbt = _u64(h, 224), _u64(h, 240)
        sentinel = h[512] if len(h) > 512 else 0
    else:
        return None
    if _u32(h, 4) != _crc_pst(h[8:8 + 471]):
        return _res(typ, ext, mime, 512, "invalid", method, "header CRC (dwCRCPartial) mismatch")
    if fmt != "ansi" and len(h) >= 528 and _u32(h, 524) != _crc_pst(h[8:8 + 516]):
        return _res(typ, ext, mime, 512, "invalid", method, "header CRC (dwCRCFull) mismatch")
    first_amap = 0x22000 if ps == 4096 else 0x4400
    if sentinel != 0x80 or eof < first_amap + ps or eof > 1 << 42 or max(nbt, bbt) + ps > eof:
        return _res(typ, ext, mime, 512, "invalid", method, "ROOT structure implausible")
    fname = {"ansi": "ANSI", "unicode": "Unicode", "unicode4k": "Unicode 4k-page"}[fmt]
    if off + eof > limit:
        return _res(typ, ext, mime, limit - off, "partial", method,
                    f"{fname} {typ.upper()}: header says {eof} bytes; the range ends after {limit - off}")
    checks = [("BBT root", off + bbt, 0x80), ("NBT root", off + nbt, 0x81), ("first AMap", off + first_amap, 0x84)]
    if amap_last and first_amap <= amap_last < eof:
        checks.append(("last AMap", off + amap_last, 0x84))
    if ps == 512 and amap_last > first_amap:
        step = 496 * 8 * 64
        count = (amap_last - first_amap) // step
        stride = max(1, count // 64)
        for k in range(stride, count, stride):
            checks.append((f"AMap {k}", off + first_amap + k * step, 0x84))
    for name, ib, pt in checks:
        ok, why = _pst_page_ok(r, ib, "ansi" if fmt == "ansi" else ("unicode" if ps == 512 else "u4k"), pt)
        if not ok:
            return _res(typ, ext, mime, eof, "partial", method,
                        f"{fname} {typ.upper()}, {eof} bytes; {name} page at +{ib - off}: {why} "
                        "(file not contiguous from the header or overwritten)")
    return _res(typ, ext, mime, eof, "valid", method,
                f"{fname} {typ.upper()}, {eof} bytes; header CRC ok; {len(checks)} B-tree/AMap pages "
                "checked (type + CRC)")


# ============================================================================ Outlook Express DBX
def carve_dbx(r, off, limit, opts):
    from analyser.extract.mailformats import dbx as D
    h = r.read(off, D.HEADER_SIZE)
    if len(h) < D.HEADER_SIZE or h[:20] not in (D.SIG_MSG, D.SIG_FOLDERS):
        return None
    folders = h[:20] == D.SIG_FOLDERS
    method = "dbx: header file size (0x7C) + index tree walk (item count 0xC4)"
    size, count, root = _u32(h, 0x7C), _u32(h, D.OFF_COUNT), _u32(h, D.OFF_ROOT)
    mime = "application/vnd.ms-outlook-dbx"
    if size < D.HEADER_SIZE or (root and root >= size):
        # size field not usable: structural extent of the index tree and message chains
        cap = min(limit, off + 64 * MB)
        buf = r.read(off, cap - off)
        try:
            infos = D.walk_tree(buf, root)
        except Exception:  # noqa: BLE001
            infos = []
        if not infos:
            return _res("dbx", "dbx", mime, D.HEADER_SIZE, "invalid", method, "no file size and no index tree")
        ext_end = max(infos) + 12 + max(_u32(buf, i + 4) for i in infos)
        return _res("dbx", "dbx", mime, min(cap - off, ext_end), "partial", method,
                    f"header file size missing; carved to the end of the {len(infos)} indexed objects")
    if off + size > limit:
        return _res("dbx", "dbx", mime, limit - off, "partial", method,
                    f"needs {size} bytes; the range ends after {limit - off}")
    if size > _vmax(opts):
        return _res("dbx", "dbx", mime, size, "valid", method, f"{count} items declared; structure only (large)")
    try:
        res = D.parse_store(r.read(off, size))
    except Exception as e:  # noqa: BLE001
        return _res("dbx", "dbx", mime, size, "partial", method, f"index unreadable: {type(e).__name__}")
    n = len(res["folders"] if folders else res["messages"])
    d = f"{'folders' if folders else 'messages'} store; {n} of {count} indexed items read"
    if not folders and res.get("recovered"):
        d += f"; {len(res['recovered'])} unindexed (deleted) message chains"
    v = "valid" if n == count and not res.get("errors") else "partial"
    return _res("dbx", "dbx", mime, size, v, method, d)


# ============================================================================ mbox / e-mail
_FROM_LINE = re.compile(rb"From \S{1,256} +(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),? [^\r\n]{0,80}?(?:19|20)\d\d")
_HDR_KEY = re.compile(rb"^([A-Za-z][A-Za-z0-9-]{1,40}):", re.M)


def _headers(block: bytes):
    """(keys set, Message) of an RFC 5322 header block, or (set(), None)."""
    try:
        msg = email.parser.BytesParser(policy=email.policy.compat32).parsebytes(block, headersonly=True)
    except Exception:  # noqa: BLE001
        return set(), None
    return {k.lower() for k in msg.keys()}, msg


def _mail_ok(keys: set) -> bool:
    return "from" in keys and len(keys & _MAIL_KEYS) >= 3


def _hdr_end(data: bytes, start: int = 0) -> int:
    """End of the header block starting at ``start`` (offset after the blank line) or -1."""
    a, b = data.find(b"\n\n", start), data.find(b"\r\n\r\n", start)
    c = [x + 2 for x in (a,) if x >= 0] + [x + 4 for x in (b,) if x >= 0]
    return min(c) if c else -1


def _boundary(msg) -> bytes | None:
    if msg is None:
        return None
    ct = msg.get("Content-Type", "") or ""
    m = re.search(r'boundary\s*=\s*"?([^";\s]+)"?', ct, re.I)
    return m.group(1).encode("latin-1", "replace") if m else None


_FIRST_HDRS = {b"return-path", b"received", b"from", b"delivered-to", b"message-id", b"mime-version", b"date",
               b"subject", b"to", b"reply-to", b"x-mozilla-status", b"authentication-results", b"dkim-signature",
               b"arc-seal", b"x-gmail-labels", b"x-gm-thrid", b"sender", b"cc"}


def _mail_block_at(r, p: int) -> bool:
    """Does an RFC 5322 header block (>= 3 mail headers incl. From) or an mbox From_ line start at p?"""
    b = r.read(p, 8192)
    if _FROM_LINE.match(b):
        return True
    m = re.match(rb"([A-Za-z][A-Za-z0-9-]{1,40}):[ \t]", b)
    if not m or not (m.group(1).lower() in _FIRST_HDRS or m.group(1)[:2] in (b"X-", b"x-")):
        return False
    he = _hdr_end(b)
    if he < 0:
        return False
    keys, _ = _headers(b[:he])
    return _mail_ok(keys)


def _next_mail_block(r, start: int, end: int, align: int) -> int:
    """First sector-aligned offset in [start, end) where another mail message starts, or end."""
    if align <= 1:
        return end
    p = start + (-start % align)
    while p < end:
        c = r.read(p, 1)
        if c and c in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" and _mail_block_at(r, p):
            return p
        p += align
    return end


def carve_eml(r, off, limit, opts):
    """Improved EML carver (drop-in for carvers.carve_email, eml only; mbox goes to carve_mbox).

    End of message, in order: Content-Length header (exact), closing boundary of the top-level multipart,
    otherwise the end of the text run cut at the next sector-aligned mail header block / From_ line."""
    head = r.read(off, 8192)
    if not re.match(rb"[A-Za-z][A-Za-z0-9-]{1,40}:[ \t]", head):
        return None
    bad = _TEXT_BAD.search(head)
    if bad and bad.start() < 64:
        return None
    he = _hdr_end(head)
    if he < 0:
        return None
    keys, msg = _headers(head[:he])
    if not _mail_ok(keys):
        return None
    method = "e-mail: RFC 5322 headers -> Content-Length / closing MIME boundary / next mail block"
    tend = _text_end(r, off, limit)
    align = int(opts.get("alignment", 512) or 1)
    d = f"{len(keys & _MAIL_KEYS)} mail headers"
    cl = msg.get("Content-Length") if msg is not None else None
    if cl and str(cl).strip().isdigit():
        e = off + he + int(str(cl).strip())
        if e <= tend:
            return _res("eml", "eml", "message/rfc822", e - off, "valid", method, d + "; end from Content-Length")
    bnd = _boundary(msg)
    if bnd:
        closing = b"--" + bnd + b"--"
        c = r.find(closing, off + he, tend)
        if c < 0:
            nb = _next_mail_block(r, off + he, tend, align)
            return _res("eml", "eml", "message/rfc822", nb - off, "partial", method,
                        d + "; multipart without closing boundary (truncated or overwritten)")
        e = _eol(r, c + len(closing))
        return _res("eml", "eml", "message/rfc822", e - off, "valid", method, d + "; closing MIME boundary")
    nb = _next_mail_block(r, off + he, tend, align)
    if nb < tend:
        d += f"; next message starts at +{nb - off}"
    else:
        nb = _trim_tail(r, off + he, nb)
        if tend >= limit:
            d += "; text continues to the end of the range"
    return _res("eml", "eml", "message/rfc822", nb - off, "valid", method, d)


def carve_mbox(r, off, limit, opts):
    head = r.read(off, 8192)
    m = _FROM_LINE.match(head)
    if not m:
        return None
    nl = head.find(b"\n", m.end())
    if nl < 0:
        return None
    he = _hdr_end(head, nl + 1)
    if he < 0:
        return None
    keys, msg = _headers(head[nl + 1:he])
    if not _mail_ok(keys):
        return None
    method = "mbox: From_ separator lines + RFC 5322 header blocks (last message: MIME boundary / next block)"
    tend = _text_end(r, off, limit)
    align = int(opts.get("alignment", 512) or 1)
    starts = [off]
    last_msg = msg
    last_he = off + he
    bad = 0
    cut_msg = -1
    last_seen = off
    pos = off + nl
    while pos < tend:
        b = r.read(pos, min(1 << 20, tend - pos) + 6)
        i = b.find(b"\nFrom ")
        while i >= 0 and pos + i + 1 < tend:
            p = pos + i + 1
            if p <= starts[-1] or p <= last_seen:
                i = b.find(b"\nFrom ", i + 1)
                continue
            last_seen = p
            blk = r.read(p, 8192)
            fm = _FROM_LINE.match(blk)
            if fm:
                n2 = blk.find(b"\n", fm.end())
                h2 = _hdr_end(blk, n2 + 1) if n2 >= 0 else -1
                k2, m2 = _headers(blk[n2 + 1:h2]) if h2 > 0 else (set(), None)
                if _mail_ok(k2):
                    starts.append(p)
                    last_msg, last_he = m2, p + h2
                elif h2 > 0:
                    bad += 1
                elif n2 >= 0 and p + len(blk) >= tend and _HDR_KEY.match(blk, n2 + 1):
                    cut_msg = p                   # From_ line + headers running into the end of the text

            i = b.find(b"\nFrom ", i + 1)
        pos += max(1, len(b) - 6)
    # end of the last message
    bnd = _boundary(last_msg)
    v = "valid"
    d = f"{len(starts)} messages"
    if bnd:
        closing = b"--" + bnd + b"--"
        c = r.find(closing, last_he, tend)
        if c >= 0:
            end = _eol(r, c + len(closing))
            end = _eol(r, end) if r.read(end, 1) in (b"\n", b"\r") else end
        else:
            end = _next_mail_block(r, last_he, tend, align)
            v, d = "partial", d + "; last message multipart without closing boundary (truncated or overwritten)"
    else:
        end = _next_mail_block(r, last_he, tend, align)
        # a From_ line whose header block did not validate is body text, not a new message
        if end < tend and r.read(end, 5) == b"From ":
            end = tend
        if end >= tend:
            end = _trim_tail(r, last_he, end)
    if cut_msg > starts[-1]:
        end = _trim_tail(r, cut_msg, tend)
        v, d = "partial", f"{len(starts) + 1} messages; the last one is cut inside its headers (truncated)"
    if bad:
        d += f"; {bad} From_ lines without a valid header block (kept as body text)"
    return _res("mbox", "mbox", "application/mbox", end - off, v, method, d)


_EMLX_FIRST = re.compile(rb"([1-9]\d{0,9})[ \t]*\n")


def carve_emlx(r, off, limit, opts):
    h = r.read(off, 8192 + 16)
    m = _EMLX_FIRST.match(h)
    if not m:
        return None
    n = int(m.group(1))
    start = m.end()
    he = _hdr_end(h, start)
    if n < 32 or he < 0 or he - start > n + 2:
        return None
    keys, _ = _headers(h[start:he])
    if not _mail_ok(keys):
        return None
    method = "emlx: byte-count line + RFC 5322 message + Apple property-list trailer"
    mend = off + start + n
    if mend > limit:
        return _res("emlx", "emlx", "message/rfc822", limit - off, "partial", method,
                    f"message needs {n} bytes; the range ends earlier")
    tail = r.read(mend, 64 * KB)
    p = tail.lstrip(b"\r\n")
    if p.startswith((b"<?xml", b"<!DOCTYPE plist", b"<plist")):
        e = tail.find(b"</plist>")
        if e >= 0:
            end = _eol(r, mend + e + 8)
            return _res("emlx", "emlx", "message/rfc822", end - off, "valid", method,
                        f"{n}-byte message + plist trailer")
    return _res("emlx", "emlx", "message/rfc822", mend - off, "partial", method,
                f"{n}-byte message; property-list trailer missing")


# ============================================================================ dBase / FoxPro tables
_DBF_VERSIONS = (0x03, 0x83, 0x8B, 0xF5, 0x30, 0x31, 0x32, 0x04)
_DBF_TYPES = set(b"CNLDFMBGPYTIV@O+0W")


def carve_dbf(r, off, limit, opts):
    h = r.read(off, 32)
    if len(h) < 32 or h[0] not in _DBF_VERSIONS or not (1 <= h[2] <= 12 and 1 <= h[3] <= 31):
        return None
    nrec, hlen, rlen = _u32(h, 4), _u16(h, 8), _u16(h, 10)
    if hlen < 65 or rlen < 2 or nrec > 1 << 28:
        return None
    hdr = r.read(off, hlen)
    if len(hdr) < hlen:
        return None
    term = hdr.find(b"\x0d", 32)
    if term < 64 or (term - 32) % 32:
        return None
    nf = (term - 32) // 32
    total = 1
    names = []
    for i in range(nf):
        fd = hdr[32 + 32 * i:64 + 32 * i]
        nm = fd[:11].split(b"\x00", 1)[0]
        if not nm or not all(c == 0x5F or 0x30 <= c <= 0x39 or 0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A for c in nm) \
                or fd[11] not in _DBF_TYPES or fd[16] == 0:
            return None
        names.append(nm.decode("ascii"))
        total += fd[16]
    vfp = h[0] in (0x30, 0x31, 0x32)
    if total != rlen or (hlen not in (term + 1, term + 1 + 263, term + 2) and not (vfp and hlen >= term + 1)):
        return None
    method = "dbf: header (record count x record length + header length) + field descriptor check"
    length = hlen + nrec * rlen
    if off + length > limit:
        return _res("dbf", "dbf", "application/x-dbf", limit - off, "partial", method,
                    f"{nrec} records declared; the range ends earlier")
    flags = r.read(off + hlen, min(nrec, 50) * rlen)[::rlen]
    if any(c not in (0x20, 0x2A) for c in flags):
        return _res("dbf", "dbf", "application/x-dbf", length, "partial", method,
                    f"{nf} fields; record deletion flags invalid (overwritten?)")
    if r.read(off + length, 1) == b"\x1a":
        length += 1
    return _res("dbf", "dbf", "application/x-dbf", length, "valid", method,
                f"{nf} fields ({', '.join(names[:6])}{'...' if nf > 6 else ''}), {nrec} records of {rlen} bytes")


# ============================================================================ helpers for the core owner
def zip_kind_ext(names: list[str], mimetype: bytes | None, head: bytes = b"") -> tuple[str, str, str] | None:
    """Finer ZIP-family kind (type, ext, mime) for a carved archive, or None to keep the core answer."""
    try:
        from analyser.extract import formats as F
    except Exception:  # noqa: BLE001
        return None
    h = head
    if mimetype and not h[30:38] == b"mimetype":
        h = b"\x00" * 30 + b"mimetype" + mimetype[:90]
    k = F.zip_kind(names, h, "", None)
    if not k and mimetype and b"opendocument.graphics" in mimetype:
        k = "odg"
    if not k:
        return None
    mime = F.KIND_TYPES.get(k, (None,))[0] or {"odg": "application/vnd.oasis.opendocument.graphics",
                                                "odt": "application/vnd.oasis.opendocument.text",
                                                "ods": "application/vnd.oasis.opendocument.spreadsheet",
                                                "odp": "application/vnd.oasis.opendocument.presentation",
                                                "epub": "application/epub+zip"}.get(k, "application/zip")
    return k, k, mime


_PDF_PREV = re.compile(rb"/Prev\s+(\d+)")
_PDF_LIN = re.compile(rb"/Linearized\s+[\d.]+.{0,200}?/L\s+(\d+)", re.S)


def pdf_structure(data: bytes) -> tuple[bool, str]:
    """Check a carved PDF's xref chain (startxref -> xref/xref-stream -> /Prev ...) and linearization length."""
    notes = []
    ok = True
    lin = _PDF_LIN.search(data[:4096])
    if lin:
        L = int(lin.group(1))
        if L == len(data):
            notes.append("linearized; /L equals the carved length")
        elif L > len(data):
            ok = False
            notes.append(f"linearized /L {L} > carved {len(data)} (truncated)")
        else:
            notes.append(f"linearized /L {L} < carved {len(data)} (incremental updates appended)")
    m = list(re.finditer(rb"startxref\s+(\d+)", data[-2048:]))
    if not m:
        return False, "no startxref"
    x = int(m[-1].group(1))
    seen = set()
    hops = 0
    while x and x not in seen and hops < 64:
        seen.add(x)
        t = data[x:x + 32]
        if not (t.startswith(b"xref") or re.match(rb"\s*\d+\s+\d+\s+obj", t)):
            ok = False
            notes.append(f"xref section {hops + 1} at {x} is not a cross-reference")
            break
        seg = data[x:x + 65536]
        tr = seg.find(b"trailer") if t.startswith(b"xref") else 0
        pm = _PDF_PREV.search(seg[tr:tr + 4096] if tr >= 0 else seg[:4096])
        hops += 1
        x = int(pm.group(1)) if pm else 0
    notes.append(f"{hops} cross-reference section(s) in the /Prev chain")
    return ok, "; ".join(notes)


# ============================================================================ registry
SIGNATURES = (
    [("rtf", b"{\\rtf", carve_rtf)]
    + [("html", s, carve_html) for s in _HTML_SIGS]
    + [("html", BOM8 + s, carve_html) for s in (b"<!DOCTYPE html", b"<!doctype html", b"<html")]
    + [("xml", s, carve_xml) for s in (b"<?xml ", BOM8 + b"<?xml ", b"\xff\xfe<\x00?\x00x\x00m\x00l\x00",
                                       b"<\x00?\x00x\x00m\x00l\x00 \x00")]
    + [("tally", s, carve_tally) for s in (b"<ENVELOPE>", BOM8 + b"<ENVELOPE>", b"\xff\xfe" + _ENV16, _ENV16)]
    + [("ps", b"%!PS-Adobe-", carve_ps), ("ps", b"\xc5\xd0\xd3\xc6", carve_ps)]
    + [("wpd", b"\xffWPC", carve_wpd)]
    + [("wri", b"\x31\xbe\x00\x00\x00\xab", carve_wri), ("wri", b"\x32\xbe\x00\x00\x00\xab", carve_wri)]
    + [("onenote", g, carve_onenote) for g in ONE_GUIDS]
    + [("djvu", b"AT&TFORM", carve_djvu), ("chm", b"ITSF", carve_chm)]
    + [("lotus", b"\x00\x00\x02\x00" + v, carve_lotus) for v in (b"\x04\x04", b"\x05\x04", b"\x06\x04")]
    + [("vcf", s, carve_vcf) for s in (b"BEGIN:VCARD", b"begin:vcard")]
    + [("ics", s, carve_ics) for s in (b"BEGIN:VCALENDAR", b"begin:vcalendar")]
    + [("pst", b"!BDN", carve_pst)]
    + [("dbx", b"\xcf\xad\x12\xfe\xc5\xfd\x74\x6f", carve_dbx), ("dbx", b"\xcf\xad\x12\xfe\xc6\xfd\x74\x6f", carve_dbx)]
    + [("mbox", b"From ", carve_mbox)]
)
#: signatures used only at sector starts (alignment 512 / 4096): too weak to search at every byte offset
ALIGNED_SIGNATURES = (
    [("emlx", str(d).encode(), carve_emlx) for d in range(1, 10)]
    + [("dbf", bytes([v]), carve_dbf) for v in _DBF_VERSIONS]
)
ALL_TYPES = ("rtf", "html", "xml", "tally", "ps", "wpd", "wri", "onenote", "djvu", "chm", "lotus", "vcf", "ics",
             "pst", "dbx", "mbox", "emlx", "dbf")
DEFAULT_TYPES = ("rtf", "html", "xml", "tally", "ps", "wpd", "wri", "onenote", "djvu", "chm", "lotus", "vcf", "ics",
                 "pst", "dbx", "mbox")
#: labels / groups for the carving type picker (GET /api/carve/types)
TYPE_INFO = {
    "rtf": {"label": "Rich Text (RTF)", "group": "Documents"},
    "html": {"label": "HTML page", "group": "Documents"},
    "xml": {"label": "XML (XHTML, SVG, plist, KML/GPX, Office 2003 XML, flat ODF, FB2)", "group": "Documents"},
    "ps": {"label": "PostScript / EPS", "group": "Documents"},
    "wpd": {"label": "WordPerfect", "group": "Documents"},
    "wri": {"label": "MS Write (WRI)", "group": "Documents"},
    "onenote": {"label": "OneNote section / TOC", "group": "Documents"},
    "djvu": {"label": "DjVu (scanned document)", "group": "Documents"},
    "chm": {"label": "Compiled HTML help (CHM)", "group": "Documents"},
    "lotus": {"label": "Lotus 1-2-3 (WK1/WKS)", "group": "Documents"},
    "vcf": {"label": "vCard contacts", "group": "Mail"},
    "ics": {"label": "iCalendar / vCalendar", "group": "Mail"},
    "pst": {"label": "Outlook PST / OST", "group": "Mail"},
    "dbx": {"label": "Outlook Express DBX", "group": "Mail"},
    "mbox": {"label": "mbox mailbox (From_ runs)", "group": "Mail"},
    "emlx": {"label": "Apple Mail EMLX (sector starts)", "group": "Mail"},
    "tally": {"label": "Tally XML export (ERP 9 / TallyPrime)", "group": "Financial"},
    "dbf": {"label": "dBase / FoxPro table (sector starts)", "group": "Financial"},
}
