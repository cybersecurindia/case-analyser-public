"""Robust RFC 822 / MIME walker shared by analysis, container expansion and the viewer.

Works on raw bytes (own boundary splitter, so the exact bytes of every entity are known for signature
checks and nothing is lost to a strict parser):
* nested multipart, message/rfc822 / message/global (kept as embedded messages), broken or missing
  boundaries (guessed), missing final boundary, header-less parts;
* transfer encodings: base64 (tolerant), quoted-printable, 7bit/8bit/binary, x-uuencode; uuencode and
  yEnc blocks inside text bodies;
* charsets via ``charsets.decode`` (aliases, wrong labels, ISCII, detection for unlabelled 8-bit);
* RFC 2047 / RFC 2231 file names (also raw 8-bit names);
* TNEF (winmail.dat) expanded into its body and attachments; S/MIME (opaque / detached signed, enveloped,
  compressed) and PGP/MIME + inline PGP recorded in ``security`` with content unwrapped;
* text/calendar parts -> ``events`` (and kept as .ics attachments).
"""
from __future__ import annotations

import base64
import binascii
import email
import email.header
import email.policy
import quopri
import re
from dataclasses import dataclass, field
from email.parser import HeaderParser

from . import charsets

MAX_DEPTH = 40
MAX_PARTS = 5000
_HB = re.compile(rb"\r?\n\r?\n")


@dataclass
class Attachment:
    name: str
    data: bytes
    mime: str = "application/octet-stream"
    cid: str | None = None
    inline: bool = False
    origin: str = "mime"          # mime | tnef | uuencode | yenc | smime | pgp | calendar


@dataclass
class Parsed:
    header_bytes: bytes = b""
    headers: object = None                     # email.message.Message (headers only, compat32)
    plain: str | None = None
    html: str | None = None
    attachments: list = field(default_factory=list)
    messages: list = field(default_factory=list)   # (name, raw bytes) of embedded messages
    events: list = field(default_factory=list)
    security: list = field(default_factory=list)
    defects: list = field(default_factory=list)
    charsets: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    formats: list = field(default_factory=list)     # e.g. emlx, tnef, smime-opaque, uuencode
    body_source: str | None = None


def dec_header(v) -> str:
    if v is None:
        return ""
    s = str(v)
    try:
        parts = email.header.decode_header(s)
        out = []
        for b, cs in parts:
            if isinstance(b, bytes):
                out.append(charsets.decode(b, cs)[0] if cs else b.decode("utf-8", "replace")
                           if _is_utf8(b) else b.decode("cp1252", "replace"))
            else:
                out.append(b)
        r = "".join(out) if len(parts) > 1 else (out[0] if out else "")
        # encoded-words inside quotes (not RFC-conformant but common)
        if "=?" in r and "?=" in r:
            r = re.sub(r"=\?[^?]+\?[bBqQ]\?[^?]*\?=", lambda m: dec_header(m.group(0)) if m.group(0) != s else
                       m.group(0), r)
        return r.strip()
    except Exception:
        return s.strip()


def _is_utf8(b: bytes) -> bool:
    try:
        b.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def split_head(raw: bytes) -> tuple[bytes, bytes]:
    if raw[:1] in (b"\n",) or raw[:2] == b"\r\n":
        return b"", raw[2:] if raw[:2] == b"\r\n" else raw[1:]
    m = _HB.search(raw)
    if not m:
        # all headers (no body) or no headers at all
        first = raw.split(b"\n", 1)[0]
        if re.match(rb"^[!-9;-~]+:", first):
            return raw, b""
        return b"", raw
    head = raw[:m.start()]
    first = head.split(b"\n", 1)[0]
    if not re.match(rb"^[!-9;-~]+:", first) and not first.startswith(b"From "):
        return b"", raw      # part without headers
    return head, raw[m.end():]


def parse_headers(head: bytes):
    """Headers of an entity; raw 8-bit header bytes (non-RFC 2047 names/subjects) are decoded as UTF-8 or,
    failing that, cp1252 so no character is lost to replacement markers."""
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError:
        text = head.decode("cp1252", "replace")
    return HeaderParser(policy=email.policy.compat32).parsestr(text + "\r\n\r\n")


def _boundary_split(body: bytes, boundary: bytes) -> tuple[list[bytes], bool, bool]:
    """(parts, found_any_delimiter, found_close)."""
    delim = b"--" + boundary
    parts: list[bytes] = []
    cur: list[bytes] | None = None
    found = closed = False
    lines = body.split(b"\n")
    for ln in lines:
        s = ln.rstrip(b"\r")
        if s.startswith(delim):
            rest = s[len(delim):]
            if rest.startswith(b"--") and not rest[2:].strip():
                if cur is not None:
                    parts.append(b"\n".join(cur))
                cur = None
                found = closed = True
                break
            if not rest.strip():
                if cur is not None:
                    parts.append(b"\n".join(cur))
                cur = []
                found = True
                continue
        if cur is not None:
            cur.append(ln)
    if cur is not None:
        parts.append(b"\n".join(cur))
    # the line break before a delimiter belongs to the delimiter
    parts = [p[:-1] if p.endswith(b"\r") else p for p in parts]
    return parts, found, closed


def _guess_boundary(body: bytes) -> bytes | None:
    cands: dict[bytes, int] = {}
    for ln in body.split(b"\n")[:20000]:
        s = ln.rstrip(b"\r")
        if s.startswith(b"--") and 4 <= len(s) <= 200 and b" " not in s.strip():
            key = s[2:-2] if s.endswith(b"--") and len(s) > 4 else s[2:]
            cands[key] = cands.get(key, 0) + 1
    best = sorted(((n, k) for k, n in cands.items() if n >= 2 and k), reverse=True)
    return best[0][1] if best else None


def decode_cte(payload: bytes, cte: str, defects: list) -> bytes:
    cte = (cte or "").strip().lower()
    if cte == "base64":
        s = re.sub(rb"[^A-Za-z0-9+/=_-]", b"", payload)
        s = s.replace(b"-", b"+").replace(b"_", b"/")
        s = s.split(b"=", 1)[0] if b"=" in s[:-3] else s.rstrip(b"=")
        try:
            return base64.b64decode(s + b"=" * ((-len(s)) % 4))
        except (binascii.Error, ValueError):
            defects.append("invalid base64")
            try:
                return base64.b64decode(s[: len(s) // 4 * 4])
            except Exception:
                return payload
    if cte in ("quoted-printable", "qp"):
        return quopri.decodestring(payload)
    if cte in ("x-uuencode", "uuencode", "x-uue", "uue"):
        d = _uudecode(payload.decode("latin-1"))
        return d[0][1] if d else payload
    if cte and cte not in ("7bit", "8bit", "binary", "none", "7-bit", "8-bit"):
        defects.append(f"unknown transfer encoding '{cte}' (content kept as-is)")
    return payload


# ----------------------------------------------------------------- uuencode / yEnc

_UU = re.compile(r"^begin(?:-base64)? +([0-7]{3,4}) +(.+?)\r?$(.*?)^end\r?$", re.M | re.S)
_YB = re.compile(r"^=ybegin (?:part=\d+ )?.*?name=(.+?)\r?$(.*?)^=yend[^\n]*$", re.M | re.S)


def _uudecode(text: str) -> list[tuple[str, bytes, tuple[int, int]]]:
    out = []
    for m in _UU.finditer(text):
        name = m.group(2).strip()
        data = bytearray()
        ok = True
        for ln in m.group(3).splitlines():
            if not ln.strip() or ln.strip() == "`":
                continue
            try:
                data += binascii.a2b_uu(ln)
            except binascii.Error:
                try:   # broken encoders: compute length from first char
                    n = ((ord(ln[0]) - 32) & 63) * 4 // 3
                    data += binascii.a2b_uu(ln[:n + 1])
                except Exception:
                    ok = False
        if data or ok:
            out.append((name, bytes(data), (m.start(), m.end())))
    return out


def _ydecode(text: str) -> list[tuple[str, bytes, tuple[int, int]]]:
    out = []
    for m in _YB.finditer(text):
        name = m.group(1).strip()
        data = bytearray()
        for ln in m.group(2).splitlines():
            if ln.startswith("=ypart"):
                continue
            b = ln.encode("latin-1", "replace")
            i = 0
            while i < len(b):
                c = b[i]
                if c == 0x3D and i + 1 < len(b):
                    i += 1
                    c = (b[i] - 64) & 0xFF
                data.append((c - 42) & 0xFF)
                i += 1
        out.append((name, bytes(data), (m.start(), m.end())))
    return out


def extract_encoded_blocks(text: str) -> tuple[str, list[Attachment], list[str]]:
    """Pull uuencoded / yEnc files out of a text body. Returns (text without blocks, attachments, formats)."""
    atts, fmts, spans = [], [], []
    if "begin " in text:
        for name, data, sp in _uudecode(text):
            atts.append(Attachment(name or "uuencoded.bin", data, origin="uuencode"))
            spans.append(sp)
            fmts.append("uuencode")
    if "=ybegin" in text:
        for name, data, sp in _ydecode(text):
            atts.append(Attachment(name or "yenc.bin", data, origin="yenc"))
            spans.append(sp)
            fmts.append("yenc")
    for a, b in sorted(spans, reverse=True):
        text = text[:a] + f"[attachment extracted: {text[a:b].splitlines()[0][:80]}]" + text[b:]
    return text, atts, sorted(set(fmts))


# ----------------------------------------------------------------- names

_EXT_FOR = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "application/pdf": "pdf",
            "text/plain": "txt", "text/html": "html", "text/calendar": "ics", "message/rfc822": "eml",
            "application/ms-tnef": "dat", "application/pkcs7-mime": "p7m", "application/x-pkcs7-mime": "p7m",
            "application/pkcs7-signature": "p7s", "application/x-pkcs7-signature": "p7s",
            "application/pgp-signature": "asc", "application/pgp-encrypted": "asc",
            "text/x-vcard": "vcf", "text/vcard": "vcf", "application/octet-stream": "bin"}


def part_filename(h) -> str | None:
    fn = None
    try:
        fn = h.get_filename()
    except Exception:
        fn = None
    if not fn:
        for k in ("Content-Disposition", "Content-Type"):
            v = str(h.get(k) or "")
            m = re.search(r'(?:file)?name\*?=\s*"?([^";\r\n]+)', v, re.I)
            if m:
                fn = m.group(1)
                break
    if not fn:
        return None
    if isinstance(fn, str):
        try:
            b = fn.encode("utf-8", "surrogateescape")
            fn = b.decode("utf-8") if _is_utf8(b) else b.decode("cp1252", "replace")
        except Exception:
            pass
    fn = dec_header(fn)
    return fn.replace("\x00", "").strip() or None


def _ctype(h) -> tuple[str, dict]:
    v = str(h.get("Content-Type") or "")
    if not v.strip():
        return "", {}
    t = v.split(";", 1)[0].strip().lower()
    params = {}
    try:
        for k, val in h.get_params(header="content-type", failobj=[])[1:]:
            if isinstance(val, tuple):
                val = email.utils.collapse_rfc2231_value(val)
            params[k.lower()] = val
    except Exception:
        pass
    if "boundary" not in params:
        m = re.search(r'boundary\s*=\s*"?([^";\r\n]+)"?', v, re.I)
        if m:
            params["boundary"] = m.group(1).strip()
    if "charset" not in params:
        m = re.search(r'charset\s*=\s*"?([^";\s]+)', v, re.I)
        if m:
            params["charset"] = m.group(1)
    if "/" not in t:
        t = {"text": "text/plain"}.get(t, "application/octet-stream")
    return t, params


# ----------------------------------------------------------------- walker

class _Walker:
    def __init__(self, res: Parsed):
        self.r = res
        self.n = 0
        self.plain: list[str] = []
        self.html: list[str] = []
        self.counter = 0

    def name_for(self, ctype: str, fn: str | None) -> str:
        if fn:
            return fn
        self.counter += 1
        import mimetypes
        ext = _EXT_FOR.get(ctype) or (mimetypes.guess_extension(ctype) or ".bin").lstrip(".")
        return f"attachment-{self.counter}.{ext}"

    def entity(self, raw: bytes, depth: int, default_type: str = "text/plain", in_alt: bool = False):
        self.n += 1
        if depth > MAX_DEPTH or self.n > MAX_PARTS:
            self.r.defects.append("MIME nesting/part limit reached; rest kept in the native item only")
            return
        head, body = split_head(raw)
        h = parse_headers(head)
        ctype, params = _ctype(h)
        if not ctype:
            ctype = default_type
        disp = str(h.get("Content-Disposition") or "").split(";", 1)[0].strip().lower()
        fn = part_filename(h)
        cte = str(h.get("Content-Transfer-Encoding") or "")
        cid = (str(h.get("Content-ID") or "").strip().strip("<>") or None)

        if ctype.startswith("multipart/"):
            b = (params.get("boundary") or "").encode("utf-8", "replace")
            parts, found, closed = _boundary_split(body, b) if b else ([], False, False)
            if not found:
                g = _guess_boundary(body)
                if g:
                    self.r.defects.append("multipart boundary missing/wrong: guessed from body")
                    parts, found, closed = _boundary_split(body, g)
            if not found:
                self.r.defects.append(f"{ctype} without usable boundary: treated as text")
                self.leaf(body, "text/plain", {}, cte, None, None, "", in_alt)
                return
            if not closed:
                self.r.defects.append("multipart closing boundary missing")
            if ctype == "multipart/signed":
                self.signed(params, parts, depth)
                return
            if ctype == "multipart/encrypted":
                self.pgp_encrypted(params, parts)
                return
            sub_default = "message/rfc822" if ctype == "multipart/digest" else "text/plain"
            alt = ctype == "multipart/alternative"
            for p in parts:
                self.entity(p, depth + 1, sub_default, alt)
            return
        if ctype in ("message/rfc822", "message/global") and disp != "attachment-text":
            data = decode_cte(body, cte, self.r.defects)
            subj = ""
            try:
                subj = dec_header(parse_headers(split_head(data)[0]).get("Subject"))
            except Exception:
                pass
            nm = fn or ((_safe(subj) or "attached message") + ".eml")
            if not nm.lower().endswith((".eml", ".msg")):
                nm += ".eml"
            self.r.messages.append((nm, data))
            return
        self.leaf(body, ctype, params, cte, fn, cid, disp, in_alt)

    def leaf(self, body: bytes, ctype: str, params: dict, cte: str, fn, cid, disp: str, in_alt: bool):
        data = decode_cte(body, cte, self.r.defects)
        low_fn = (fn or "").lower()
        # ---- TNEF
        if ctype == "application/ms-tnef" or low_fn == "winmail.dat" or (data[:4] == b"\x78\x9f\x3e\x22"):
            if self.tnef(data, fn):
                return
        # ---- S/MIME opaque
        if ctype in ("application/pkcs7-mime", "application/x-pkcs7-mime") or (
                low_fn.endswith(".p7m") and ctype in ("application/octet-stream", "")):
            if self.smime(data, fn, params):
                return
        is_attach = disp == "attachment" or (fn is not None and disp != "inline") or (
            fn is not None and not ctype.startswith("text/"))
        if ctype == "text/calendar":
            txt, cs = charsets.decode(data, params.get("charset"))
            self.calendar(txt)
            self.r.attachments.append(Attachment(fn or "invite.ics", data, ctype, cid, False, "calendar"))
            return
        if ctype in ("text/plain", "text/html", "text/enriched", "text/richtext") and not is_attach:
            if ctype == "text/plain" and (b"begin " in data or b"=ybegin" in data):
                # uuencode / yEnc are byte-oriented: extract before charset decoding
                rest, atts, fmts = extract_encoded_blocks(data.decode("latin-1"))
                if atts:
                    self.r.attachments.extend(atts)
                    self.r.formats.extend(fmts)
                    data = rest.encode("latin-1")
            txt, used = charsets.decode(data, params.get("charset"))
            if used and used not in self.r.charsets:
                self.r.charsets.append(used)
            if ctype == "text/html":
                self.html.append(txt)
            else:
                if ctype != "text/plain":
                    txt = re.sub(r"<[^>]{1,40}>", "", txt)
                txt = self.inline_text(txt)
                self.plain.append(txt)
            return
        if ctype in ("message/delivery-status", "message/disposition-notification",
                     "message/feedback-report") and not fn:
            self.plain.append(charsets.decode(data, params.get("charset"))[0])
            return
        if ctype.startswith("text/") and not fn and disp != "attachment" and not ctype.endswith(("vcard", "x-vcard")):
            txt, used = charsets.decode(data, params.get("charset"))
            self.plain.append(txt)
            return
        self.r.attachments.append(Attachment(self.name_for(ctype, fn), data, ctype or "application/octet-stream",
                                             cid, disp == "inline" or (bool(cid) and disp != "attachment")))

    # ---- inline PGP, uuencode, yEnc inside text bodies
    def inline_text(self, txt: str) -> str:
        if "-----BEGIN PGP" in txt:
            from . import pgp
            for blk in pgp.find_inline(txt):
                info = {k: v for k, v in blk.items() if k not in ("span", "text")}
                self.r.security.append(info)
                if blk.get("text") is not None and blk["type"] == "signed":
                    a, b = blk["span"]
                    txt = txt[:a] + blk["text"] + txt[b:]
                    break
            self.r.formats.append("pgp-inline")
        if "begin " in txt or "=ybegin" in txt:
            txt, atts, fmts = extract_encoded_blocks(txt)
            self.r.attachments.extend(atts)
            self.r.formats.extend(fmts)
        return txt

    def calendar(self, txt: str):
        try:
            from ..pim import parse_ics
            arts, _ = parse_ics(txt, 1000)
            m = re.search(r"^METHOD:(.+)$", txt, re.M)
            for a in arts:
                if m:
                    a.setdefault("data", {})["method"] = m.group(1).strip()
                self.r.events.append(a)
        except Exception as e:  # noqa: BLE001
            self.r.defects.append(f"calendar part not parsed: {type(e).__name__}")

    def tnef(self, data: bytes, fn) -> bool:
        from .msg import attachments_for_mime
        from .tnef import parse_tnef
        try:
            m = parse_tnef(data)
        except Exception as e:  # noqa: BLE001
            self.r.defects.append(f"TNEF ({fn or 'winmail.dat'}) unreadable: {type(e).__name__}: {str(e)[:80]}")
            return False
        self.r.formats.append("tnef")
        atts, notes = attachments_for_mime(m)
        for name, d, mime, cid in atts:
            if mime == "message/rfc822" or name.lower().endswith(".eml"):
                self.r.messages.append((name, d))
            else:
                self.r.attachments.append(Attachment(name, d, mime or "application/octet-stream", cid,
                                                     False, "tnef"))
        plain, html = m.item.bodies()
        if html:
            self.html.append(html)
            self.r.body_source = f"TNEF {m.item.body_source or 'html'}"
        elif plain and plain.strip():
            self.plain.append(plain)
        self.r.notes.append(f"{fn or 'winmail.dat'} (TNEF) expanded: {len(atts)} attachment(s)"
                            + (f", message class {m.msg_class}" if m.msg_class else ""))
        self.r.notes.extend(notes)
        return True

    def smime(self, data: bytes, fn, params) -> bool:
        from . import smime
        try:
            info = smime.parse_cms(data)
        except Exception as e:  # noqa: BLE001
            self.r.defects.append(f"S/MIME part unreadable: {type(e).__name__}: {str(e)[:80]}")
            return False
        self.r.security.append(smime.summary(info))
        content = info.get("content")
        if info["type"] in ("signed", "compressed") and content is not None:
            self.r.formats.append("smime-opaque-signed" if info["type"] == "signed" else "smime-compressed")
            self.entity(content, 1)
            return True
        if info["type"] == "encrypted":
            self.r.formats.append("smime-encrypted")
            self.r.attachments.append(Attachment(fn or "smime.p7m", data, "application/pkcs7-mime", None, False,
                                                 "smime"))
            return True
        return False

    def signed(self, params: dict, parts: list[bytes], depth: int):
        proto = (params.get("protocol") or "").lower()
        if len(parts) < 1:
            return
        content = parts[0]
        sig = parts[1] if len(parts) > 1 else b""
        self.entity(content, depth + 1)
        sh, sb = split_head(sig)
        shh = parse_headers(sh)
        sdata = decode_cte(sb, str(shh.get("Content-Transfer-Encoding") or ""), self.r.defects)
        if "pgp" in proto:
            from . import pgp
            info = pgp.parse_packets(pgp.dearmor(sdata.decode("latin-1")))
            self.r.security.append({"scheme": "OpenPGP (PGP/MIME)", "type": "signed",
                                    "key_ids": info.get("key_ids", []), "fingerprints": info.get("fingerprints"),
                                    "signature_created": info.get("signature_created"),
                                    "signature_valid": None, "verification": "OpenPGP signatures are not verified "
                                                                             "(no keyring)"})
            self.r.formats.append("pgp-mime-signed")
            return
        from . import smime
        canon = re.sub(rb"\r?\n", b"\r\n", content)
        try:
            info = smime.parse_cms(sdata, detached=canon)
            if info.get("signature_valid") is False and canon != content:
                alt = smime.parse_cms(sdata, detached=content)
                if alt.get("signature_valid"):
                    info = alt
            self.r.security.append(smime.summary(info))
            self.r.formats.append("smime-detached-signed")
        except Exception as e:  # noqa: BLE001
            self.r.defects.append(f"S/MIME signature unreadable: {type(e).__name__}: {str(e)[:80]}")

    def pgp_encrypted(self, params: dict, parts: list[bytes]):
        from . import pgp
        info = {"key_ids": [], "recipient_key_ids": []}
        blob = b""
        for p in parts:
            h, b = split_head(p)
            if b"-----BEGIN PGP" in b:
                blob = b
                info = pgp.parse_armored(b.decode("latin-1"))
        self.r.security.append({"scheme": "OpenPGP (PGP/MIME)", "type": "encrypted",
                                "recipient_key_ids": info.get("recipient_key_ids", []),
                                "symmetric": info.get("symmetric") or None})
        self.r.formats.append("pgp-mime-encrypted")
        if blob:
            self.r.attachments.append(Attachment("encrypted.asc", blob, "application/pgp-encrypted", None, False,
                                                 "pgp"))


def _safe(s: str) -> str:
    s = re.sub(r'[\x00-\x1f\\/:*?"<>|]+', " ", s or "").strip(" .")
    return s[:80].strip()


_EMLX_LEN = re.compile(rb"^\s*(\d{1,12})[ \t]*\r?\n")


def strip_emlx(data: bytes) -> tuple[bytes, bytes | None]:
    """Apple Mail .emlx: '<byte count>\\n' + RFC 822 message + XML plist. Returns (message, plist)."""
    m = _EMLX_LEN.match(data[:32])
    if not m:
        return data, None
    n = int(m.group(1))
    body = data[m.end():]
    if 0 < n <= len(body) + 2:
        return body[:n], body[n:] or None
    return body, None


def walk(raw: bytes) -> Parsed:
    res = Parsed()
    raw, plist = strip_emlx(raw)
    if plist is not None:
        res.formats.append("emlx")
        res.notes.append("Apple Mail .emlx: message length prefix and property list removed")
        _emlx_plist(plist, res)
    if raw[:1] == b"\x30" or raw.lstrip()[:3] == b"MII":
        from . import smime
        if smime.looks_like_cms(raw):
            try:
                info = smime.parse_cms(raw)
                res.security.append(smime.summary(info))
                if info.get("content") is not None:
                    raw = info["content"]
                    res.formats.append("smime-p7m-file")
            except Exception as e:  # noqa: BLE001
                res.defects.append(f"PKCS#7 unreadable: {type(e).__name__}")
    head, _ = split_head(raw)
    res.header_bytes = head
    res.headers = parse_headers(head)
    w = _Walker(res)
    w.entity(raw, 0)
    if w.plain:
        res.plain = "\n\n".join(t for t in w.plain if t is not None)
    if w.html:
        res.html = w.html[0] if len(w.html) == 1 else "\n<hr>\n".join(w.html)
    return res


def _emlx_plist(plist: bytes, res: Parsed):
    try:
        import plistlib
        d = plistlib.loads(plist.strip())
        flags = d.get("flags")
        info = {}
        if isinstance(flags, int):
            names = [(1 << 0, "read"), (1 << 1, "deleted"), (1 << 2, "answered"), (1 << 3, "encrypted"),
                     (1 << 4, "flagged"), (1 << 5, "recent"), (1 << 6, "draft"), (1 << 7, "initial"),
                     (1 << 8, "forwarded"), (1 << 9, "redirected"), (1 << 16, "signed"), (1 << 17, "is junk"),
                     (1 << 18, "not junk")]
            info["flags"] = [n for b, n in names if flags & b]
            info["attachment_count"] = (flags >> 10) & 0x3F
        for k in ("date-received", "date-last-viewed", "remote-id", "original-mailbox", "subject"):
            if k in d:
                info[k] = d[k] if not hasattr(d[k], "isoformat") else d[k].isoformat()
        res.notes.append("emlx properties: " + ", ".join(f"{k}={v}" for k, v in info.items()))
        res.formats.append("emlx-plist")
        res.__dict__.setdefault("emlx", info)
        res.emlx = info
    except Exception:
        pass
