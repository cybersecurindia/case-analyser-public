"""Minimal Outlook .msg writer (MS-OXMSG) for test fixtures and corpus generation.

``build_msg(props, recipients=[], attachments=[], named=None, unicode=True) -> bytes``
* props: {pid: value} or {pid: (ptype, value)}; str -> PT_UNICODE (or PT_STRING8 when unicode=False),
  bytes -> PT_BINARY, bool -> PT_BOOLEAN, int -> PT_LONG, datetime -> PT_SYSTIME.
* recipients: [{"type": 1|2|3, "name": str, "email": str, "smtp": str}]
* attachments: [{"name": str, "data": bytes, "mime": str, "cid": str, "method": 1}] or
  {"name": ..., "embedded": {"props":..., "recipients":..., "attachments":...}} or {"name":..., "ole": tree}
* named: {pid(0x8000+): (guid_str, lid_int_or_name_str)}
"""
from __future__ import annotations

import datetime as _dt
import struct
import uuid

from .cfb import write_cfb

PT_LONG, PT_BOOL, PT_SYSTIME, PT_STRING8, PT_UNICODE, PT_BINARY, PT_OBJECT = 0x03, 0x0B, 0x40, 0x1E, 0x1F, 0x102, 0x0D


def _conv(v, unicode: bool):
    if isinstance(v, tuple):
        return v
    if isinstance(v, bool):
        return PT_BOOL, v
    if isinstance(v, int):
        return PT_LONG, v
    if isinstance(v, _dt.datetime):
        return PT_SYSTIME, v
    if isinstance(v, (bytes, bytearray)):
        return PT_BINARY, bytes(v)
    return (PT_UNICODE if unicode else PT_STRING8), str(v)


def _props(props: dict, header: bytes, unicode: bool, codepage: str = "cp1252") -> dict:
    streams: dict = {}
    ent = b""
    for pid, v in sorted(props.items()):
        ptype, val = _conv(v, unicode)
        tag = (pid << 16) | ptype
        if ptype == PT_LONG:
            ent += struct.pack("<II", tag, 6) + struct.pack("<i", val) + b"\x00" * 4
        elif ptype == PT_BOOL:
            ent += struct.pack("<II", tag, 6) + struct.pack("<H", 1 if val else 0) + b"\x00" * 6
        elif ptype == PT_SYSTIME:
            d = val if val.tzinfo else val.replace(tzinfo=_dt.timezone.utc)
            ft = int((d - _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc)).total_seconds() * 10_000_000)
            ent += struct.pack("<II", tag, 6) + struct.pack("<Q", ft)
        elif ptype == 0x14:
            ent += struct.pack("<II", tag, 6) + struct.pack("<q", val)
        else:
            term = 0
            if ptype == PT_UNICODE:
                data, term = str(val).encode("utf-16-le"), 2
            elif ptype == PT_STRING8:
                data, term = (val.encode(codepage, "replace") if isinstance(val, str) else val), 1
            else:
                data = bytes(val)
            streams[f"__substg1.0_{pid:04X}{ptype:04X}"] = data
            ent += struct.pack("<II", tag, 6) + struct.pack("<II", len(data) + term, 0)
    streams["__properties_version1.0"] = header + ent
    return streams


def _message_tree(props, recipients, attachments, unicode, top: bool, codepage="cp1252") -> dict:
    recipients = recipients or []
    attachments = attachments or []
    if top:
        header = b"\x00" * 8 + struct.pack("<IIII", len(recipients), len(attachments), len(recipients),
                                           len(attachments)) + b"\x00" * 8
    else:
        header = b"\x00" * 8 + struct.pack("<IIII", len(recipients), len(attachments), len(recipients),
                                           len(attachments))
    tree = _props(props, header, unicode, codepage)
    for i, r in enumerate(recipients):
        rp = {0x0C15: r.get("type", 1), 0x3001: r.get("name", ""), 0x3002: r.get("addrtype", "SMTP"),
              0x3003: r.get("email", r.get("smtp", ""))}
        if r.get("smtp"):
            rp[0x39FE] = r["smtp"]
        tree[f"__recip_version1.0_#{i:08X}"] = _props(rp, b"\x00" * 8, unicode, codepage)
    for i, a in enumerate(attachments):
        ap = {0x3707: a.get("name", f"att{i}"), 0x3704: a.get("short", a.get("name", f"att{i}"))[:12],
              0x3705: a.get("method", 5 if "embedded" in a else (6 if "ole" in a else 1))}
        if a.get("mime"):
            ap[0x370E] = a["mime"]
        if a.get("cid"):
            ap[0x3712] = a["cid"]
        if a.get("hidden"):
            ap[0x7FFE] = True
        if "data" in a:
            ap[0x3701] = (PT_BINARY, a["data"])
        st = _props(ap, b"\x00" * 8, unicode, codepage)
        if "embedded" in a:
            e = a["embedded"]
            st["__substg1.0_3701000D"] = _message_tree(e.get("props", {}), e.get("recipients"),
                                                       e.get("attachments"), unicode, False, codepage)
        elif "ole" in a:
            st["__substg1.0_3701000D"] = a["ole"]
        tree[f"__attach_version1.0_#{i:08X}"] = st
    return tree


def build_msg(props: dict, recipients=None, attachments=None, named: dict | None = None, unicode: bool = True,
              codepage: str = "cp1252") -> bytes:
    tree = _message_tree(props, recipients, attachments, unicode, True, codepage)
    guids: list[str] = []
    ents = b""
    strs = b""
    for pid, (g, ident) in sorted((named or {}).items()):
        if g == "00020328-0000-0000-c000-000000000046":
            gi = 1
        elif g == "00020329-0000-0000-c000-000000000046":
            gi = 2
        else:
            if g not in guids:
                guids.append(g)
            gi = 3 + guids.index(g)
        if isinstance(ident, str):
            off = len(strs)
            s = ident.encode("utf-16-le")
            strs += struct.pack("<I", len(s)) + s + b"\x00" * ((-len(s)) % 4)
            ents += struct.pack("<II", off, ((pid - 0x8000) << 16) | (gi << 1) | 1)
        else:
            ents += struct.pack("<II", ident, ((pid - 0x8000) << 16) | (gi << 1))
    tree["__nameid_version1.0"] = {
        "__substg1.0_00020102": b"".join(uuid.UUID(g).bytes_le for g in guids),
        "__substg1.0_00030102": ents,
        "__substg1.0_00040102": strs,
    }
    return write_cfb(tree, uuid.UUID("00020d0b-0000-0000-c000-000000000046").bytes_le)
