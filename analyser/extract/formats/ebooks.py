"""E-books: EPUB 2/3 (spine order, DRM detection), MOBI / AZW / AZW3 / PRC / PalmDOC (own PalmDOC LZ77 decompressor,
EXTH metadata, trailing-entry handling, embedded images; DRM and HUFF/CDIC compression -> detected/partial),
FictionBook FB2 (XML, embedded base64 images)."""
from __future__ import annotations

import base64
import html as H
import posixpath
import re
import struct
import zipfile
import io
from typing import Optional
from xml.etree import ElementTree as ET

from .common import local, result, robust_strings, safe_xml, strip_tags

# ================================================================== EPUB
DRM_ALGOS = ("http://ns.adobe.com/adept", "http://www.w3.org/2001/04/xmlenc#aes128-cbc",
             "http://www.w3.org/2001/04/xmlenc#aes256-cbc")
FONT_OBF = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")


class Epub:
    def __init__(self, data: bytes):
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.names = set(self.z.namelist())
        self.meta: dict = {}
        self.spine: list[str] = []
        self.drm: Optional[str] = None
        self.encrypted_files: set = set()
        opf = None
        try:
            c = safe_xml(self.z.read("META-INF/container.xml"))
            for el in c.iter():
                if local(el.tag) == "rootfile" and el.get("full-path"):
                    opf = el.get("full-path")
                    break
        except (KeyError, ET.ParseError):
            pass
        if not opf:
            opf = next((n for n in sorted(self.names) if n.lower().endswith(".opf")), None)
        self.base = posixpath.dirname(opf) if opf else ""
        manifest: dict[str, tuple[str, str]] = {}
        if opf and opf in self.names:
            root = safe_xml(self.z.read(opf))
            for el in root.iter():
                t = local(el.tag)
                if t in ("title", "creator", "date", "language", "publisher", "identifier", "description",
                         "subject", "contributor", "rights") and (el.text or "").strip():
                    key = {"creator": "author"}.get(t, t)
                    if key not in self.meta:
                        self.meta[key] = el.text.strip()
                elif t == "item" and el.get("href"):
                    manifest[el.get("id")] = (posixpath.normpath(posixpath.join(self.base, el.get("href"))),
                                              el.get("media-type") or "")
                elif t == "itemref" and el.get("idref") in manifest:
                    self.spine.append(manifest[el.get("idref")][0])
            # itemrefs may precede items in odd files
            if not self.spine:
                for el in root.iter():
                    if local(el.tag) == "itemref" and el.get("idref") in manifest:
                        self.spine.append(manifest[el.get("idref")][0])
        if not self.spine:
            self.spine = sorted((n for n in self.names if n.lower().endswith((".xhtml", ".html", ".htm"))),
                                key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)])
        if "META-INF/encryption.xml" in self.names:
            try:
                enc = safe_xml(self.z.read("META-INF/encryption.xml"))
                for ed in enc.iter():
                    if local(ed.tag) == "EncryptedData":
                        algo = ""
                        uri = ""
                        for x in ed.iter():
                            if local(x.tag) == "EncryptionMethod":
                                algo = x.get("Algorithm") or ""
                            elif local(x.tag) == "CipherReference":
                                uri = x.get("URI") or ""
                        if algo and not algo.startswith(FONT_OBF):
                            self.encrypted_files.add(posixpath.normpath(uri))
                            self.drm = "Adobe ADEPT" if "adobe" in algo else "XML-Encryption (" + algo.rsplit("#", 1)[-1] + ")"
            except ET.ParseError:
                pass
        if "META-INF/rights.xml" in self.names and not self.drm:
            self.drm = "Adobe ADEPT (rights.xml)"
        if any(n.startswith("META-INF/sinf") or n == "META-INF/sinf.xml" for n in self.names):
            self.drm = "Apple FairPlay"

    def chapters(self):
        for p in self.spine:
            if p in self.names and p not in self.encrypted_files:
                yield p, self.z.read(p)

    def resource(self, base_doc: str, href: str) -> Optional[bytes]:
        if not href or re.match(r"^[a-z]+:", href, re.I):
            return None
        path = posixpath.normpath(posixpath.join(posixpath.dirname(base_doc), href.split("#")[0]))
        return self.z.read(path) if path in self.names else None


def extract_epub(data: bytes, opts) -> dict:
    from ..textutil import parse_iso, tidy
    e = Epub(data)
    parts = []
    total = 0
    cap = getattr(opts, "max_text_chars", 5_000_000)
    for _p, x in e.chapters():
        t = strip_tags(x.decode("utf-8", "replace"))
        parts.append(t)
        total += len(t)
        if total > cap:
            break
    meta = dict(e.meta)
    meta["chapters"] = len(e.spine)
    if e.drm:
        meta["drm"] = e.drm
        if not parts:
            return result("\n".join(f"{k}: {v}" for k, v in e.meta.items()), "detected",
                          f"DRM-protected EPUB ({e.drm}): content is encrypted; only metadata is readable.", meta,
                          status="encrypted", status_detail=f"EPUB DRM: {e.drm}")
    level, note = "full", "EPUB: all chapters in reading (spine) order and metadata extracted."
    if e.drm:
        level, note = "partial", f"EPUB with DRM ({e.drm}): only the unencrypted parts were extracted."
    return result(tidy("\n\n".join(parts))[:cap], level, note, meta, doc_time=parse_iso(meta.get("date", "")))


def render_epub(data: bytes, max_bytes: int = 24 * 1024 * 1024) -> dict:
    from analyser.features.viewer_render.doc import _img_tag
    e = Epub(data)
    out, size, imgs = [], 0, 0
    for path, x in e.chapters():
        s = x.decode("utf-8", "replace")
        m = re.search(r"<body[^>]*>(.*)</body>", s, re.S | re.I)
        body = m.group(1) if m else s

        def img(mm, path=path):
            nonlocal imgs
            src = mm.group(2)
            b = e.resource(path, H.unescape(src))
            if b is None:
                return mm.group(0)
            ct = _ct(src)
            imgs += 1
            return f'{mm.group(1)}"{_img_tag(ct, b)}"'
        body = re.sub(r'(<img\b[^>]*?\bsrc=)"([^"]+)"', img, body, flags=re.I)
        body = re.sub(r'(<image\b[^>]*?\bxlink:href=)"([^"]+)"', img, body, flags=re.I)
        out.append(f'<section class="chapter">{body}</section><hr>')
        size += len(body)
        if size > max_bytes:
            out.append("<p><i>[… remaining chapters not shown]</i></p>")
            break
    notices = ["EPUB chapters shown in reading order as sanitised HTML; publisher stylesheets and fonts are not "
               "applied."]
    if e.drm:
        notices.append(f"DRM ({e.drm}): encrypted chapters cannot be shown.")
    meta = {k: v for k, v in e.meta.items() if k in ("title", "author", "publisher", "date", "language")}
    return {"format": "epub", "fidelity": "structural", "html": "".join(out), "notices": notices, "meta": meta}


def _ct(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower().split("?")[0]
    return {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "bmp": "image/bmp",
            "webp": "image/webp", "svg": "image/svg+xml"}.get(ext, "application/octet-stream")


# ================================================================== MOBI / PalmDOC
def palmdoc_decompress(data: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0 or 0x09 <= c <= 0x7F:
            out.append(c)
        elif 0x01 <= c <= 0x08:
            out += data[i:i + c]
            i += c
        elif 0x80 <= c <= 0xBF:
            if i >= n:
                break
            c2 = data[i]
            i += 1
            v = (c << 8) | c2
            dist = (v >> 3) & 0x07FF
            ln = (v & 7) + 3
            if dist == 0 or dist > len(out):
                continue
            s = len(out) - dist
            for k in range(ln):
                out.append(out[s + k])
        else:
            out.append(0x20)
            out.append(c ^ 0x80)
    return bytes(out)


def _backward_varint(b: bytes) -> int:
    v, shift = 0, 0
    for k in range(1, min(5, len(b) + 1)):
        x = b[-k]
        v |= (x & 0x7F) << shift
        shift += 7
        if x & 0x80:
            break
    return v


def _trailing(rec: bytes, flags: int) -> int:
    size = 0
    f = flags >> 1
    while f:
        if f & 1:
            size += _backward_varint(rec[: len(rec) - size]) if len(rec) > size else 0
        f >>= 1
    if flags & 1 and len(rec) > size:
        size += (rec[len(rec) - size - 1] & 0x3) + 1
    return size


class Mobi:
    def __init__(self, data: bytes):
        if len(data) < 86:
            raise ValueError("PDB too short")
        self.d = data
        self.name = data[:32].split(b"\x00", 1)[0].decode("latin-1", "replace")
        self.kind = data[60:68]
        n = struct.unpack_from(">H", data, 76)[0]
        self.offsets = [struct.unpack_from(">I", data, 78 + 8 * i)[0] for i in range(n)]
        self.offsets.append(len(data))
        r0 = self.rec(0)
        self.compression, _u, self.text_len, self.nrec, self.rec_size = struct.unpack_from(">HHIHH", r0, 0)
        self.encryption = struct.unpack_from(">H", r0, 12)[0] if len(r0) >= 14 else 0
        self.meta: dict = {}
        self.encoding = "cp1252"
        self.first_image = None
        self.extra_flags = 0
        self.version = None
        if r0[16:20] == b"MOBI":
            hl = struct.unpack_from(">I", r0, 20)[0]
            enc = struct.unpack_from(">I", r0, 28)[0]
            self.encoding = "utf-8" if enc == 65001 else "cp1252"
            self.version = struct.unpack_from(">I", r0, 36)[0] if len(r0) >= 40 else None
            fno, fnl = struct.unpack_from(">II", r0, 84)
            if fnl and fno + fnl <= len(r0):
                self.meta["title"] = r0[fno:fno + fnl].decode(self.encoding, "replace")
            if len(r0) >= 112:
                fi = struct.unpack_from(">I", r0, 108)[0]
                self.first_image = fi if 0 < fi < len(self.offsets) - 1 else None
            if hl >= 0xE4 and len(r0) >= 16 + 0xE4:
                self.extra_flags = struct.unpack_from(">H", r0, 16 + 0xE2)[0]
            exth_flag = struct.unpack_from(">I", r0, 128)[0] if len(r0) >= 132 else 0
            if exth_flag & 0x40:
                self._exth(r0[16 + hl:])
        if "title" not in self.meta and self.name:
            self.meta["title"] = self.name

    def _exth(self, b: bytes):
        if b[:4] != b"EXTH":
            return
        cnt = struct.unpack_from(">I", b, 8)[0]
        p = 12
        names = {100: "author", 101: "publisher", 103: "description", 104: "isbn", 105: "subject",
                 106: "date", 108: "contributor", 109: "rights", 503: "title", 524: "language", 501: "cdetype",
                 113: "asin"}
        for _ in range(min(cnt, 1000)):
            if p + 8 > len(b):
                break
            t, ln = struct.unpack_from(">II", b, p)
            v = b[p + 8:p + ln]
            p += max(ln, 8)
            if t in names:
                self.meta[names[t]] = v.decode(self.encoding, "replace")
            elif t == 401 and len(v) == 1:
                pass

    def rec(self, i: int) -> bytes:
        return self.d[self.offsets[i]:self.offsets[i + 1]]

    def html(self, cap: int = 50_000_000) -> bytes:
        out = bytearray()
        for i in range(1, min(self.nrec, len(self.offsets) - 2) + 1):
            r = self.rec(i)
            if self.extra_flags:
                t = _trailing(r, self.extra_flags)
                if t:
                    r = r[: len(r) - t]
            out += palmdoc_decompress(r) if self.compression == 2 else r
            if len(out) > cap:
                break
        return bytes(out[: self.text_len or len(out)])

    def image(self, recindex: int) -> Optional[bytes]:
        if self.first_image is None:
            return None
        i = self.first_image + recindex - 1
        if 0 <= i < len(self.offsets) - 1:
            return self.rec(i)
        return None


def extract_mobi(data: bytes, opts) -> dict:
    from ..textutil import parse_iso, tidy
    m = Mobi(data)
    meta = dict(m.meta)
    fmt = "Mobipocket/Kindle" if m.kind == b"BOOKMOBI" else "PalmDOC"
    meta["format_variant"] = fmt + (f" v{m.version}" if m.version else "")
    if m.encryption:
        meta["drm"] = "Mobipocket DRM" if m.encryption == 2 else "Mobipocket (old) encryption"
        return result("\n".join(f"{k}: {v}" for k, v in meta.items()), "detected",
                      f"DRM-protected {fmt} book: content is encrypted; only metadata is readable.", meta,
                      status="encrypted", status_detail=meta["drm"])
    if m.compression not in (1, 2):
        meta["compression"] = "HUFF/CDIC" if m.compression == 17480 else str(m.compression)
        return result(robust_strings(data), "partial",
                      f"{fmt} book with HUFF/CDIC compression: not decompressed; metadata and readable strings "
                      "indexed.", meta)
    raw = m.html()
    txt = raw.decode(m.encoding, "replace")
    text = tidy(strip_tags(txt)) if "<" in txt[:4000] else tidy(txt)
    return result(text[: getattr(opts, "max_text_chars", 5_000_000)], "full",
                  f"{fmt} book: full text and metadata extracted.", meta, doc_time=parse_iso(meta.get("date", "")))


def render_mobi(data: bytes) -> dict:
    from analyser.features.viewer_render.doc import _img_tag
    m = Mobi(data)
    if m.encryption or m.compression not in (1, 2):
        raise ValueError("encrypted or HUFF/CDIC-compressed book")
    txt = m.html(24 * 1024 * 1024).decode(m.encoding, "replace")
    if "<" not in txt[:4000]:
        body = "".join(f"<p>{H.escape(p)}</p>" for p in txt.split("\n") if p.strip())
    else:
        body = re.sub(r"<mbp:pagebreak\s*/?>", "<hr>", txt, flags=re.I)

        def img(mm):
            b = m.image(int(mm.group(1)))
            if not b:
                return "<img alt=\"\">"
            ct = "image/jpeg" if b[:3] == b"\xff\xd8\xff" else "image/png" if b[:4] == b"\x89PNG" else \
                "image/gif" if b[:3] == b"GIF" else "image/bmp" if b[:2] == b"BM" else "application/octet-stream"
            return f'<img alt="" src="{_img_tag(ct, b)}">'
        body = re.sub(r'<img\b[^>]*?recindex="?0*(\d+)"?[^>]*>', img, body, flags=re.I)
    meta = {k: v for k, v in m.meta.items() if k in ("title", "author", "publisher", "date", "language")}
    return {"format": "mobi", "fidelity": "structural", "html": body, "meta": meta,
            "notices": ["Kindle/Mobipocket book shown as sanitised HTML; Kindle layout and fonts are not applied."]}


# ================================================================== FB2
def _fb2_root(data: bytes) -> ET.Element:
    return safe_xml(data)


def extract_fb2(data: bytes, opts) -> dict:
    from ..textutil import parse_iso, tidy
    root = _fb2_root(data)
    meta: dict = {}
    for el in root.iter():
        t = local(el.tag)
        if t == "title-info":
            for x in el:
                lt = local(x.tag)
                if lt == "book-title" and x.text:
                    meta["title"] = x.text.strip()
                elif lt == "author":
                    nm = " ".join((y.text or "").strip() for y in x if local(y.tag) in ("first-name", "middle-name",
                                                                                         "last-name", "nickname"))
                    if nm.strip():
                        meta.setdefault("author", nm.strip())
                elif lt == "date":
                    meta["date"] = (x.get("value") or x.text or "").strip()
                elif lt == "lang" and x.text:
                    meta["language"] = x.text.strip()
            break
    parts = []
    for body in root:
        if local(body.tag) != "body":
            continue
        for el in body.iter():
            if local(el.tag) in ("p", "v", "subtitle", "text-author") or (local(el.tag) == "title"):
                parts.append("".join(el.itertext()).strip())
    return result(tidy("\n".join(parts))[: getattr(opts, "max_text_chars", 5_000_000)], "full",
                  "FictionBook: full text and metadata extracted.", meta, doc_time=parse_iso(meta.get("date", "")))


def render_fb2(data: bytes) -> dict:
    from analyser.features.viewer_render.doc import _img_tag
    root = _fb2_root(data)
    bins = {}
    for el in root:
        if local(el.tag) == "binary" and el.get("id"):
            try:
                bins[el.get("id")] = (el.get("content-type") or "image/jpeg",
                                      base64.b64decode(re.sub(r"\s+", "", el.text or "")))
            except ValueError:
                pass

    def conv(el, depth=0) -> str:
        t = local(el.tag)
        inner = H.escape(el.text or "") + "".join(conv(c, depth + 1) + H.escape(c.tail or "") for c in el)
        if t == "section":
            return f"<section>{inner}</section>"
        if t == "title":
            return f"<h{min(6, 1 + depth // 2)}>{inner}</h{min(6, 1 + depth // 2)}>"
        if t in ("p", "v", "subtitle", "text-author"):
            return f"<p>{inner}</p>"
        if t == "emphasis":
            return f"<em>{inner}</em>"
        if t == "strong":
            return f"<strong>{inner}</strong>"
        if t in ("epigraph", "cite", "poem"):
            return f"<blockquote>{inner}</blockquote>"
        if t == "empty-line":
            return "<br>"
        if t == "image":
            href = next((v for k, v in el.attrib.items() if k.endswith("href")), "").lstrip("#")
            if href in bins:
                return f'<img alt="" src="{_img_tag(*bins[href])}">'
            return ""
        if t == "a":
            return f"<a>{inner}</a>"
        return inner
    html = "".join(conv(b) for b in root if local(b.tag) == "body")
    return {"format": "fb2", "fidelity": "structural", "html": html,
            "notices": ["FictionBook shown as sanitised HTML (sections, titles, emphasis, images)."]}
