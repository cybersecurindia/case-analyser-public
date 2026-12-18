"""Android Binary XML (ABX, Android 12+: packages.xml, WifiConfigStore.xml, ...) -> xml.etree Element.

Format (AOSP frameworks/base BinaryXmlSerializer / BinaryXmlPullParser, Apache-2.0; implemented from the format
description, cross-checked against the CCL Forensics reader distributed with ALEAPP, MIT): magic ``ABX\\0``, then
tokens. Each token byte = (data type << 4) | xml event. Events: 0 START_DOCUMENT, 1 END_DOCUMENT, 2 START_TAG,
3 END_TAG, 4 TEXT, 5 CDSECT, 6 ENTITY_REF, 7 IGNORABLE_WHITESPACE, 8 PROCESSING_INSTRUCTION, 9 COMMENT, 10 DOCDECL,
15 ATTRIBUTE. Types: 1 null, 2 string (u16 length + modified UTF-8), 3 interned string (u16 index, 0xFFFF = new
string follows and is appended to the table), 4 bytes-hex / 5 bytes-base64 (u16 length + bytes), 6 int / 7 int-hex
(4 bytes BE), 8 long / 9 long-hex (8 bytes BE), 10 float, 11 double, 12 true, 13 false. Attribute values are
rendered as the text XML serializer writes them (hex types as lower-case hex), so the same code reads both forms.
"""
from __future__ import annotations

import base64
import re
import struct
import xml.etree.ElementTree as ET
from typing import Optional

MAGIC = b"ABX\x00"


class AbxError(ValueError):
    pass


def _dec(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.replace(b"\xc0\x80", b"\x00").decode("utf-8", "replace")


class _R:
    def __init__(self, buf: bytes):
        self.b, self.p, self.strings = buf, 4, []

    def take(self, n: int) -> bytes:
        if self.p + n > len(self.b):
            raise AbxError("truncated")
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2))[0]

    def utf(self) -> str:
        return _dec(self.take(self.u16()))

    def interned(self) -> str:
        i = self.u16()
        if i == 0xFFFF:
            s = self.utf()
            self.strings.append(s)
            return s
        if i >= len(self.strings):
            raise AbxError("bad interned string index")
        return self.strings[i]


def _value(r: _R, t: int):
    if t == 1:
        return None
    if t == 2:
        return r.utf()
    if t == 3:
        return r.interned()
    if t in (4, 5):
        b = r.take(r.u16())
        return b.hex() if t == 4 else base64.b64encode(b).decode("ascii")
    if t == 6:
        return str(struct.unpack(">i", r.take(4))[0])
    if t == 7:
        return format(struct.unpack(">I", r.take(4))[0], "x")
    if t == 8:
        return str(struct.unpack(">q", r.take(8))[0])
    if t == 9:
        return format(struct.unpack(">Q", r.take(8))[0], "x")
    if t == 10:
        return repr(struct.unpack(">f", r.take(4))[0])
    if t == 11:
        return repr(struct.unpack(">d", r.take(8))[0])
    if t == 12:
        return "true"
    if t == 13:
        return "false"
    raise AbxError(f"unknown data type {t}")


def parse(buf: bytes) -> ET.Element:
    if not buf.startswith(MAGIC):
        raise AbxError("not ABX")
    r = _R(buf)
    stack: list[ET.Element] = []
    root = None
    while r.p < len(r.b):
        tok = r.b[r.p]
        r.p += 1
        ev, t = tok & 0x0F, tok >> 4
        if ev == 0:
            continue
        if ev == 1:
            break
        if ev == 2:
            name = r.interned()
            el = ET.Element(name) if not stack else ET.SubElement(stack[-1], name)
            if not stack and root is None:
                root = el
            stack.append(el)
        elif ev == 3:
            r.interned()
            if not stack:
                raise AbxError("END_TAG without element")
            stack.pop()
        elif ev == 15:
            name = r.interned()
            v = _value(r, t)
            if not stack:
                raise AbxError("attribute outside element")
            stack[-1].set(name, "null" if v is None else v)
        elif ev in (4, 5, 6, 7, 8, 9, 10):
            v = _value(r, t)
            if ev in (4, 5) and stack and isinstance(v, str):
                el = stack[-1]
                if len(el):
                    if v.strip():
                        last = el[-1]
                        last.tail = (last.tail or "") + v
                else:
                    el.text = (el.text or "") + v
        else:
            raise AbxError(f"unknown event {ev}")
    if root is None:
        raise AbxError("no root element")
    return root


def root_tag(head: bytes) -> Optional[str]:
    """Name of the root element of an ABX document or a text XML document (cheap; from the first bytes)."""
    if head.startswith(MAGIC):
        r = _R(head)
        try:
            while r.p < len(r.b):
                tok = r.b[r.p]
                r.p += 1
                if tok & 0x0F == 0:
                    continue
                if tok & 0x0F == 2:
                    return r.interned()
                return None
        except AbxError:
            return None
        return None
    s = head[:4096].decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
    if not s.startswith("<"):
        return None
    m = re.search(r"<([A-Za-z_][\w.\-]*)[\s>/]", re.sub(r"<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>", "", s, flags=re.S))
    return m.group(1) if m else None


def load(data: bytes) -> ET.Element:
    """ABX or text XML -> root element (text XML with stray control characters is cleaned first)."""
    if data.startswith(MAGIC):
        return parse(data)
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        s = data.decode("utf-8", "replace")
        s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
        return ET.fromstring(s)


# ------------------------------------------------------------------ writer (tests)
def write(root: ET.Element) -> bytes:
    """Encode an Element as ABX (strings interned for names; attribute values as strings, or typed when the
    attribute is given as a (type, value) tuple via el.attrib - tests only)."""
    out = bytearray(MAGIC)
    table: dict[str, int] = {}

    def interned(s: str):
        if s in table:
            out.extend(struct.pack(">H", table[s]))
        else:
            table[s] = len(table)
            b = s.encode("utf-8")
            out.extend(b"\xff\xff" + struct.pack(">H", len(b)) + b)

    def el(e: ET.Element):
        out.append((3 << 4) | 2)
        interned(e.tag)
        for k, v in e.attrib.items():
            if v in ("true", "false"):
                out.append(((12 if v == "true" else 13) << 4) | 15)
                interned(k)
            elif k in ("ft", "it", "ut") and re.fullmatch(r"[0-9a-f]+", v):
                out.append((9 << 4) | 15)
                interned(k)
                out.extend(struct.pack(">Q", int(v, 16)))
            elif re.fullmatch(r"-?\d{1,9}", v):
                out.append((6 << 4) | 15)
                interned(k)
                out.extend(struct.pack(">i", int(v)))
            else:
                out.append((2 << 4) | 15)
                interned(k)
                b = v.encode("utf-8")
                out.extend(struct.pack(">H", len(b)) + b)
        if e.text and e.text.strip():
            b = e.text.encode("utf-8")
            out.append((2 << 4) | 4)
            out.extend(struct.pack(">H", len(b)) + b)
        for c in e:
            el(c)
        out.append((3 << 4) | 3)
        interned(e.tag)

    out.append((1 << 4) | 0)
    el(root)
    out.append((1 << 4) | 1)
    return bytes(out)
