"""TNEF (Transport Neutral Encapsulation Format, MS-OXTNEF): winmail.dat / application/ms-tnef.

Own parser (no GPL/LGPL dependency). ``parse_tnef(data)`` returns a ``msg.MsgMessage`` so the same
conversion code (EML equivalent, attachments, embedded messages) applies as for .msg files.
``build_tnef`` writes simple TNEF streams for tests.
"""
from __future__ import annotations

import datetime as _dt
import struct
import uuid

from .mapi import (P_ATTACH_CONTENT_ID, P_ATTACH_LONG_FILENAME, P_ATTACH_METHOD, P_ATTACH_MIME, P_BODY,
                   P_CLIENT_SUBMIT, P_DELIVERY, P_DISPLAY_NAME, P_EMAIL, P_MESSAGE_CLASS, P_MESSAGE_ID,
                   P_RECIP_TYPE, P_SENDER_EMAIL, P_SENDER_NAME, P_SMTP, P_SUBJECT, T_BINARY, T_OBJECT, T_STRING8,
                   T_SYSTIME, T_UNICODE, PropBag, SimpleItem, attach_name)
from .msg import MsgAttachment, MsgMessage

SIGNATURE = 0x223E9F78
LVL_MESSAGE, LVL_ATTACHMENT = 1, 2
A_FROM, A_SUBJECT, A_DATE_SENT, A_DATE_RECD, A_MESSAGE_CLASS, A_MESSAGE_ID, A_BODY = \
    0x8000, 0x8004, 0x8005, 0x8006, 0x8008, 0x8009, 0x800C
A_ATTACH_DATA, A_ATTACH_TITLE, A_ATTACH_META, A_ATTACH_CREATE, A_ATTACH_MODIFY = 0x800F, 0x8010, 0x8011, 0x8012, \
    0x8013
A_RENDDATA, A_MSGPROPS, A_RECIPTABLE, A_ATTACHMENT, A_VERSION, A_OEMCP = 0x9002, 0x9003, 0x9004, 0x9005, 0x9006, \
    0x9007
IID_IMESSAGE = uuid.UUID("00020307-0000-0000-c000-000000000046").bytes_le
FIXED = {0x02: 4, 0x0B: 4, 0x03: 4, 0x04: 4, 0x0A: 4, 0x05: 8, 0x07: 8, 0x06: 8, 0x14: 8, 0x40: 8, 0x48: 16}
MAX_DEPTH = 8


class TnefError(ValueError):
    pass


def is_tnef(data: bytes) -> bool:
    return len(data) >= 6 and struct.unpack_from("<I", data, 0)[0] == SIGNATURE


def _dtr(b: bytes) -> _dt.datetime | None:
    try:
        y, mo, d, h, mi, s = struct.unpack_from("<6H", b, 0)
        return _dt.datetime(y, mo, d, h, mi, s, tzinfo=_dt.timezone.utc)
    except Exception:
        return None


def _cstr(b: bytes, cp: str) -> str:
    return b.split(b"\x00", 1)[0].decode(cp, "replace")


class _Named:
    def __init__(self):
        self.map: dict = {}
        self.next = 0x8000

    def tag(self, key) -> int:
        if key not in self.map:
            self.map[key] = self.next
            self.next += 1
        return self.map[key]


def _mapi_props(b: bytes, named: _Named, depth: int) -> tuple[dict, list]:
    """Decode an attMsgProps / attAttachment / recipient-row property list -> ({tag: (type, raw)}, embedded)."""
    props: dict = {}
    embedded: list = []
    if len(b) < 4:
        return props, embedded
    n = struct.unpack_from("<I", b, 0)[0]
    pos = 4
    for _ in range(min(n, 100000)):
        if pos + 4 > len(b):
            break
        ptype, pid = struct.unpack_from("<HH", b, pos)
        pos += 4
        if pid >= 0x8000:
            g = str(uuid.UUID(bytes_le=b[pos:pos + 16]))
            kind = struct.unpack_from("<I", b, pos + 16)[0]
            pos += 20
            if kind == 0:
                lid = struct.unpack_from("<I", b, pos)[0]
                pos += 4
                pid = named.tag((g, lid))
            else:
                ln = struct.unpack_from("<I", b, pos)[0]
                nm = b[pos + 4:pos + 4 + ln].decode("utf-16-le", "replace").rstrip("\x00")
                pos += 4 + ln + ((-ln) % 4)
                pid = named.tag((g, nm))
        base = ptype & 0x0FFF
        mv = bool(ptype & 0x1000)
        if base in (T_STRING8, T_UNICODE, T_BINARY, T_OBJECT) or mv:
            cnt = struct.unpack_from("<I", b, pos)[0]
            pos += 4
            vals = []
            for _i in range(min(cnt, 100000)):
                if base in FIXED:
                    sz = FIXED[base]
                    vals.append(b[pos:pos + sz])
                    pos += sz
                    continue
                ln = struct.unpack_from("<I", b, pos)[0]
                vals.append(b[pos + 4:pos + 4 + ln])
                pos += 4 + ln + ((-ln) % 4)
            if base == T_OBJECT:
                for v in vals:
                    if v[:16] == IID_IMESSAGE and depth < MAX_DEPTH:
                        embedded.append(v[16:])
                props[pid] = (T_BINARY, vals[0][16:] if vals else b"")
                continue
            if mv and base == T_UNICODE:
                props[pid] = (T_UNICODE, "; ".join(v.decode("utf-16-le", "replace").rstrip("\x00")
                                                   for v in vals).encode("utf-16-le"))
            elif mv and base == T_STRING8:
                props[pid] = (T_STRING8, b"; ".join(v.rstrip(b"\x00") for v in vals))
            elif mv:
                props[pid] = (ptype, vals)
            else:
                props[pid] = (base, vals[0] if vals else b"")
        elif base in FIXED:
            sz = FIXED[base]
            props[pid] = (base, b[pos:pos + sz])
            pos += sz
        else:
            raise TnefError(f"unknown MAPI property type 0x{ptype:04x}")
    return props, embedded


def parse_tnef(data: bytes, depth: int = 0) -> MsgMessage:
    if not is_tnef(data):
        raise TnefError("not a TNEF stream")
    named = _Named()
    pos = 6
    cp = "cp1252"
    mprops: dict = {}
    recips: list = []
    atts: list[dict] = []
    legacy: dict = {}
    m = MsgMessage()
    while pos + 9 <= len(data):
        lvl = data[pos]
        attr, ln = struct.unpack_from("<II", data, pos + 1)
        body = data[pos + 9:pos + 9 + ln]
        pos += 9 + ln + 2
        aid = attr & 0xFFFF
        if len(body) < ln:
            m.notes.append("TNEF stream truncated")
            break
        if lvl == LVL_MESSAGE:
            if aid == A_OEMCP and len(body) >= 4:
                try:
                    import codecs
                    cp = codecs.lookup(f"cp{struct.unpack_from('<I', body)[0]}").name
                except LookupError:
                    pass
            elif aid == A_MSGPROPS:
                pr, emb = _mapi_props(body, named, depth)
                mprops.update(pr)
            elif aid == A_RECIPTABLE:
                rows = struct.unpack_from("<I", body, 0)[0] if len(body) >= 4 else 0
                p2 = 4
                for _ in range(min(rows, 10000)):
                    # each row is a property list; parse by re-using _mapi_props on the remaining bytes
                    pr, _e = _mapi_props(body[p2:], named, depth)
                    rb = PropBag(pr)
                    recips.append(((rb.int(P_RECIP_TYPE) or 1) & 0x0F or 1,
                                   rb.str(P_DISPLAY_NAME), rb.str(P_SMTP) or rb.str(P_EMAIL)))
                    p2 += _plist_len(body[p2:])
            elif aid == A_SUBJECT:
                legacy[P_SUBJECT] = (T_STRING8, body.split(b"\x00", 1)[0])
            elif aid == A_MESSAGE_CLASS:
                legacy[P_MESSAGE_CLASS] = (T_STRING8, body.split(b"\x00", 1)[0])
            elif aid == A_MESSAGE_ID:
                legacy[P_MESSAGE_ID] = (T_STRING8, body.split(b"\x00", 1)[0])
            elif aid == A_BODY:
                legacy[P_BODY] = (T_STRING8, body.split(b"\x00", 1)[0])
            elif aid in (A_DATE_SENT, A_DATE_RECD):
                d = _dtr(body)
                if d:
                    ft = int((d - _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc)).total_seconds() * 10 ** 7)
                    legacy[P_CLIENT_SUBMIT if aid == A_DATE_SENT else P_DELIVERY] = (T_SYSTIME,
                                                                                     struct.pack("<Q", ft))
            elif aid == A_FROM:
                # TRP triple: type, length, address length ... display name \0 address \0
                try:
                    _t, _l, nl, al = struct.unpack_from("<HHHH", body, 0)
                    nm = _cstr(body[8:8 + nl], cp)
                    ad = _cstr(body[8 + nl:8 + nl + al], cp)
                    legacy[P_SENDER_NAME] = (T_UNICODE, nm.encode("utf-16-le"))
                    if ":" in ad:
                        ad = ad.split(":", 1)[1]
                    legacy[P_SENDER_EMAIL] = (T_UNICODE, ad.encode("utf-16-le"))
                except struct.error:
                    pass
        else:
            if aid == A_RENDDATA or not atts:
                atts.append({"props": {}, "data": None, "title": None, "embedded": []})
            a = atts[-1]
            if aid == A_ATTACH_DATA:
                a["data"] = body
            elif aid == A_ATTACH_TITLE:
                a["title"] = _cstr(body, cp)
            elif aid == A_ATTACHMENT:
                pr, emb = _mapi_props(body, named, depth)
                a["props"].update(pr)
                a["embedded"].extend(emb)
    for k, v in legacy.items():
        mprops.setdefault(k, v)
    nm = {k: v for k, v in named.map.items()}
    m.p = PropBag(mprops, nm)
    m.msg_class = m.p.str(P_MESSAGE_CLASS) or "IPM.Note"
    m.recips = recips
    for i, a in enumerate(atts, 1):
        ma = MsgAttachment()
        ma.index = i
        ap = PropBag(a["props"], nm, m.p.cpid)
        if a["title"] and not ap.str(P_ATTACH_LONG_FILENAME):
            ap.e[0x3704] = (T_UNICODE, a["title"].encode("utf-16-le"))
        ma.p = ap
        ma.name = attach_name(ap, i)
        ma.method = ap.int(P_ATTACH_METHOD) or 1
        ma.mime = ap.str(P_ATTACH_MIME) or "application/octet-stream"
        ma.cid = (ap.str(P_ATTACH_CONTENT_ID) or "").strip("<> ") or None
        if a["embedded"]:
            try:
                ma.embedded = parse_tnef(a["embedded"][0], depth + 1)
                ma.method = 5
            except Exception as e:  # noqa: BLE001
                ma.note = f"embedded message unreadable: {type(e).__name__}"
        else:
            ma.data = a["data"] if a["data"] is not None else ap.bin(0x3701)
        m.attachments.append(ma)
    m.item = SimpleItem(m.p, m.recips)
    return m


def _plist_len(b: bytes) -> int:
    """Byte length of one property list (used to step over recipient rows)."""
    n = struct.unpack_from("<I", b, 0)[0]
    pos = 4
    for _ in range(n):
        ptype, pid = struct.unpack_from("<HH", b, pos)
        pos += 4
        if pid >= 0x8000:
            kind = struct.unpack_from("<I", b, pos + 16)[0]
            pos += 20
            if kind == 0:
                pos += 4
            else:
                ln = struct.unpack_from("<I", b, pos)[0]
                pos += 4 + ln + ((-ln) % 4)
        base = ptype & 0x0FFF
        if base in (T_STRING8, T_UNICODE, T_BINARY, T_OBJECT) or ptype & 0x1000:
            cnt = struct.unpack_from("<I", b, pos)[0]
            pos += 4
            for _i in range(cnt):
                if base in FIXED:
                    pos += FIXED[base]
                else:
                    ln = struct.unpack_from("<I", b, pos)[0]
                    pos += 4 + ln + ((-ln) % 4)
        else:
            pos += FIXED.get(base, 4)
    return pos


# ----------------------------------------------------------------- writer (tests)

def _attr(level: int, aid: int, atype: int, data: bytes) -> bytes:
    return struct.pack("<BII", level, (atype << 16) | aid, len(data)) + data + struct.pack("<H", sum(data) & 0xFFFF)


def _plist(props: list[tuple[int, int, bytes]]) -> bytes:
    out = struct.pack("<I", len(props))
    for pid, ptype, val in props:
        out += struct.pack("<HH", ptype, pid)
        if ptype in (T_STRING8, T_UNICODE, T_BINARY, T_OBJECT):
            out += struct.pack("<II", 1, len(val)) + val + b"\x00" * ((-len(val)) % 4)
        else:
            out += val.ljust(FIXED.get(ptype, 4), b"\x00")
    return out


def build_tnef(subject: str, body_props: list[tuple[int, int, bytes]] | None = None,
               attachments: list[tuple[str, bytes]] | None = None, msg_class: str = "IPM.Microsoft Mail.Note",
               embedded: bytes | None = None) -> bytes:
    out = struct.pack("<IH", SIGNATURE, 0x0001)
    out += _attr(1, A_VERSION, 0x0008, struct.pack("<I", 0x00010000))
    out += _attr(1, A_OEMCP, 0x0006, struct.pack("<II", 1252, 0))
    out += _attr(1, A_MESSAGE_CLASS, 0x0007, msg_class.encode() + b"\x00")
    out += _attr(1, A_SUBJECT, 0x0001, subject.encode("cp1252", "replace") + b"\x00")
    if body_props:
        out += _attr(1, A_MSGPROPS, 0x0006, _plist(body_props))
    for name, data in attachments or ():
        out += _attr(2, A_RENDDATA, 0x0006, b"\x01\x00" + b"\xff" * 4 + b"\x00" * 8)
        out += _attr(2, A_ATTACH_TITLE, 0x0001, name.encode("cp1252", "replace") + b"\x00")
        out += _attr(2, A_ATTACH_DATA, 0x0006, data)
        out += _attr(2, A_ATTACHMENT, 0x0006, _plist([(P_ATTACH_LONG_FILENAME, T_UNICODE,
                                                         name.encode("utf-16-le") + b"\x00\x00"),
                                                        (P_ATTACH_METHOD, 0x03, struct.pack("<I", 1))]))
    if embedded is not None:
        out += _attr(2, A_RENDDATA, 0x0006, b"\x01\x00" + b"\xff" * 4 + b"\x00" * 8)
        out += _attr(2, A_ATTACHMENT, 0x0006, _plist([(P_ATTACH_METHOD, 0x03, struct.pack("<I", 5)),
                                                       (P_DISPLAY_NAME, T_UNICODE, "Embedded".encode("utf-16-le")),
                                                       (0x3701, T_OBJECT, IID_IMESSAGE + embedded)]))
    return out
