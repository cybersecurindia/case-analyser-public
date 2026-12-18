"""Outlook .msg / .oft parser (MS-OXMSG) on olefile (BSD). Replaces the GPL ``extract-msg`` package.

Covers: Unicode and ANSI (code-page) property streams, fixed / variable / multi-valued properties,
named properties (``__nameid_version1.0``), recipients with types, attachments by value, embedded
messages (recursive), OLE-object attachments (re-materialised as compound files; packaged native
files extracted), by-reference attachments (recorded), compressed-RTF bodies (encapsulated HTML /
text / plain RTF), HTML bodies, transport headers, and every item class (mail, appointment, meeting,
contact, distribution list, task, sticky note, journal, read receipts / reports).

``parse_msg(data)`` -> MsgMessage; ``msg_to_eml(m)`` -> RFC 822 bytes (EML equivalent of the item,
attachments embedded, embedded messages as nested .eml attachments).
"""
from __future__ import annotations

import io
import struct

from .mapi import (P_ATTACH_CONTENT_ID, P_ATTACH_FLAGS, P_ATTACH_HIDDEN, P_ATTACH_LONG_PATHNAME, P_ATTACH_METHOD,
                   P_ATTACH_MIME, P_ATTACH_PATHNAME, P_DISPLAY_NAME, P_EMAIL, P_MESSAGE_CLASS, P_MESSAGE_FLAGS,
                   P_RECIP_TYPE, P_SMTP, P_SUBJECT, P_TRANSPORT_HEADERS, PS_MAPI, PS_PUBLIC_STRINGS, T_BINARY,
                   T_STRING8, T_UNICODE, PropBag, SimpleItem, attach_name, build_item, item_kind, strip_subject)

FIXED_SIZE = {0x02: 2, 0x03: 4, 0x04: 4, 0x05: 8, 0x06: 8, 0x07: 8, 0x0A: 4, 0x0B: 2, 0x14: 8, 0x40: 8, 0x48: 16}
MAX_DEPTH = 16


class MsgError(ValueError):
    pass


class MsgAttachment:
    __slots__ = ("p", "name", "method", "data", "embedded", "mime", "cid", "hidden", "note", "index")

    def __init__(self):
        self.p = None
        self.name = ""
        self.method = 1
        self.data: bytes | None = None
        self.embedded: "MsgMessage | None" = None
        self.mime = "application/octet-stream"
        self.cid = None
        self.hidden = False
        self.note = None
        self.index = 0


class MsgMessage:
    def __init__(self):
        self.p: PropBag | None = None
        self.recips: list[tuple[int, str, str]] = []
        self.attachments: list[MsgAttachment] = []
        self.msg_class = "IPM.Note"
        self.item: SimpleItem | None = None
        self.notes: list[str] = []
        self.ansi = False

    @property
    def subject(self) -> str:
        return strip_subject(self.p.str(P_SUBJECT)) if self.p else ""


def _named_map(ole, base: list[str]) -> dict:
    out: dict = {}
    root = base + ["__nameid_version1.0"]
    try:
        guids = ole.openstream(root + ["__substg1.0_00020102"]).read()
        ents = ole.openstream(root + ["__substg1.0_00030102"]).read()
    except Exception:
        return out
    try:
        strs = ole.openstream(root + ["__substg1.0_00040102"]).read()
    except Exception:
        strs = b""
    import uuid
    for off in range(0, len(ents) - 7, 8):
        ident, kind = struct.unpack_from("<II", ents, off)
        gi = (kind >> 1) & 0x7FFF
        pidx = kind >> 16
        if gi == 1:
            g = PS_MAPI
        elif gi == 2:
            g = PS_PUBLIC_STRINGS
        else:
            p = (gi - 3) * 16
            if p < 0 or p + 16 > len(guids):
                continue
            g = str(uuid.UUID(bytes_le=guids[p:p + 16]))
        if kind & 1:
            if ident + 4 <= len(strs):
                ln = struct.unpack_from("<I", strs, ident)[0]
                nm = strs[ident + 4:ident + 4 + ln].decode("utf-16-le", "replace")
                out[(g, nm)] = 0x8000 + pidx
        else:
            out[(g, ident)] = 0x8000 + pidx
    return out


def _read_props(ole, path: list[str], header: int, cpid=None, named=None) -> PropBag:
    props: dict = {}
    try:
        raw = ole.openstream(path + ["__properties_version1.0"]).read()
    except Exception:
        raw = b""
    for off in range(header, len(raw) - 15, 16):
        tag, _flags = struct.unpack_from("<II", raw, off)
        ptype, pid = tag & 0xFFFF, tag >> 16
        val = raw[off + 8:off + 16]
        if ptype in FIXED_SIZE and FIXED_SIZE[ptype] <= 8:
            props[pid] = (ptype, val[:FIXED_SIZE[ptype]])
    # variable-length and multi-valued properties live in their own streams
    plen = len(path)
    for entry in ole.listdir(streams=True, storages=False):
        if len(entry) != plen + 1 or entry[:plen] != path:
            continue
        nm = entry[-1]
        if not nm.startswith("__substg1.0_") or len(nm) < 20:
            continue
        code = nm[12:20]
        try:
            pid, ptype = int(code[:4], 16), int(code[4:8], 16)
        except ValueError:
            continue
        if "-" in nm:
            continue  # elements of a variable multi-valued property (read with its length stream)
        try:
            data = ole.openstream(entry).read()
        except Exception:
            continue
        if ptype in (T_UNICODE, T_STRING8, T_BINARY, 0x48, 0x0D):
            props[pid] = (ptype, data)
        elif ptype & 0x1000:
            base = ptype & 0x0FFF
            vals = []
            if base in FIXED_SIZE:
                sz = FIXED_SIZE[base]
                vals = [data[i:i + sz] for i in range(0, len(data) - sz + 1, sz)]
                props[pid] = (ptype, data)
                continue
            n = len(data) // (4 if base in (T_UNICODE, T_STRING8) else 8)
            for i in range(min(n, 4096)):
                try:
                    vals.append(ole.openstream(path + [f"{nm[:20]}-{i:08X}"]).read())
                except Exception:
                    break
            if base == T_UNICODE:
                txt = "; ".join(v.decode("utf-16-le", "replace").rstrip("\x00") for v in vals)
                props[pid] = (T_UNICODE, txt.encode("utf-16-le"))
            elif base == T_STRING8:
                props[pid] = (T_STRING8, b"; ".join(v.rstrip(b"\x00") for v in vals))
            else:
                props[pid] = (ptype, vals)
    return PropBag(props, named, cpid)


def _storages(ole, path: list[str], prefix: str) -> list[list[str]]:
    plen = len(path)
    out = []
    for entry in ole.listdir(streams=False, storages=True):
        if len(entry) == plen + 1 and entry[:plen] == path and entry[-1].startswith(prefix):
            out.append(entry)
    return sorted(out, key=lambda e: e[-1])


def _ole10native(data: bytes) -> tuple[str, bytes] | None:
    """Packager 'Ole10Native' stream -> (file name, payload)."""
    try:
        f = io.BytesIO(data)
        f.read(4)
        f.read(2)

        def cstr():
            b = bytearray()
            while True:
                c = f.read(1)
                if not c or c == b"\x00":
                    return bytes(b).decode("cp1252", "replace")
                b += c
        label = cstr()
        path = cstr()
        f.read(4)
        tl = struct.unpack("<I", f.read(4))[0]
        f.read(tl)
        dl = struct.unpack("<I", f.read(4))[0]
        payload = f.read(dl)
        if len(payload) != dl:
            return None
        name = (path or label).replace("\\", "/").rsplit("/", 1)[-1] or label or "package.bin"
        return name, payload
    except Exception:
        return None


def _parse(ole, path: list[str], header: int, named: dict, depth: int, cpid=None) -> MsgMessage:
    m = MsgMessage()
    names = {e[-1] for e in ole.listdir(streams=True, storages=False) if len(e) == len(path) + 1 and
             e[:len(path)] == path}
    m.ansi = not any(n.endswith("001F") for n in names) and any(n.endswith("001E") for n in names)
    m.p = _read_props(ole, path, header, cpid, named)
    m.msg_class = m.p.str(P_MESSAGE_CLASS) or "IPM.Note"
    for rp in _storages(ole, path, "__recip_version1.0_"):
        rb = _read_props(ole, rp, 8, m.p.cpid, named)
        typ = (rb.int(P_RECIP_TYPE) or 1) & 0x0F or 1
        addr = rb.str(P_SMTP)
        if not addr or "@" not in addr:
            e2 = rb.str(P_EMAIL)
            if "@" in e2 or not addr:
                addr = e2 or addr
        m.recips.append((typ, rb.str(P_DISPLAY_NAME) or rb.str(0x5FF6), addr))
    for i, ap in enumerate(_storages(ole, path, "__attach_version1.0_"), 1):
        a = MsgAttachment()
        a.index = i
        a.p = _read_props(ole, ap, 8, m.p.cpid, named)
        a.method = a.p.int(P_ATTACH_METHOD) or 1
        a.name = attach_name(a.p, i)
        a.mime = a.p.str(P_ATTACH_MIME) or "application/octet-stream"
        a.cid = (a.p.str(P_ATTACH_CONTENT_ID) or "").strip("<> ") or None
        a.hidden = bool(a.p.int(P_ATTACH_HIDDEN)) or bool((a.p.int(P_ATTACH_FLAGS) or 0) & 0x4)
        obj = ap + ["__substg1.0_3701000D"]
        if ole.exists("/".join(obj)) and ole.get_type(obj) == 1:
            if a.method == 5 or ole.exists("/".join(obj + ["__properties_version1.0"])):
                if depth >= MAX_DEPTH:
                    a.note = "embedded message nesting too deep"
                else:
                    try:
                        a.embedded = _parse(ole, obj, 24, named, depth + 1, m.p.cpid)
                        a.method = 5
                    except Exception as e:  # noqa: BLE001
                        a.note = f"embedded message unreadable: {type(e).__name__}: {str(e)[:100]}"
            else:
                from .cfb import storage_to_tree, write_cfb
                tree = storage_to_tree(ole, obj)
                native = None
                for k in ("\x01Ole10Native", "Ole10Native"):
                    if isinstance(tree.get(k), bytes):
                        native = _ole10native(tree[k])
                        break
                if native:
                    nm, a.data = native
                    a.note = f"OLE package: extracted native file '{nm}'"
                    if "." not in a.name:
                        a.name = nm
                else:
                    clsid = b""
                    try:
                        import uuid
                        c = ole.getclsid(obj)
                        clsid = uuid.UUID(c).bytes_le if c else b""
                    except Exception:
                        pass
                    a.data = write_cfb(tree, clsid)
                    a.mime = "application/x-ole-storage"
                    if "." not in a.name:
                        a.name += ".ole"
                    a.note = "OLE object attachment re-materialised as a compound file"
                a.method = 6
        else:
            b = a.p.bin(0x3701)
            if b or a.p.has(0x3701):
                a.data = b
            elif a.method in (2, 3, 4, 7):
                path_ = a.p.str(P_ATTACH_LONG_PATHNAME) or a.p.str(P_ATTACH_PATHNAME)
                a.note = f"by-reference attachment (link only){': ' + path_ if path_ else ''}"
            else:
                a.data = b""
        m.attachments.append(a)
    m.item = SimpleItem(m.p, m.recips)
    return m


def parse_msg(data) -> MsgMessage:
    import olefile
    src = io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data
    try:
        ole = olefile.OleFileIO(src)
    except Exception as e:
        raise MsgError(f"not a compound file: {e}") from e
    try:
        named = _named_map(ole, [])
        if not ole.exists("__properties_version1.0") and not any(
                e[0].startswith("__substg1.0_") for e in ole.listdir()):
            raise MsgError("compound file has no Outlook message properties")
        return _parse(ole, [], 32, named, 0)
    finally:
        ole.close()


# ----------------------------------------------------------------- conversion

def attachments_for_mime(m: MsgMessage, depth: int = 0) -> tuple[list, list[str]]:
    """[(name, bytes, mime, cid)] (embedded messages as nested EML) + notes."""
    out, notes = [], []
    for a in m.attachments:
        if a.embedded is not None:
            try:
                kind, data = item_bytes(a.embedded, depth + 1)
                subj = a.embedded.subject or a.name or f"embedded-{a.index}"
                out.append((_safe(subj) + "." + kind, data,
                            "message/rfc822" if kind == "eml" else "application/octet-stream", None))
            except Exception as e:  # noqa: BLE001
                notes.append(f"attachment {a.index} '{a.name}' (embedded item) not converted: {type(e).__name__}")
            continue
        if a.note:
            notes.append(f"attachment {a.index} '{a.name}': {a.note}")
        if a.data is None:
            continue
        out.append((a.name, a.data, a.mime, a.cid))
    return out, notes


def _safe(s: str) -> str:
    import re
    s = re.sub(r'[\x00-\x1f\\/:*?"<>|]+', " ", s or "").strip(" .")
    return (s[:80].strip() or "embedded item")


def item_bytes(m: MsgMessage, depth: int = 0) -> tuple[str, bytes]:
    """(kind, bytes): eml / ics / vcf / txt equivalent of the item (attachments embedded in eml)."""
    kind = item_kind(m.msg_class)
    if kind == "eml":
        return "eml", msg_to_eml(m, depth)
    atts, notes = attachments_for_mime(m, depth)
    k, data = build_item(m.p, m.item, m.msg_class, atts, m.notes + notes, "", "MSG")
    return k, data


def msg_to_eml(m: MsgMessage, depth: int = 0) -> bytes:
    atts, notes = attachments_for_mime(m, depth)
    notes = m.notes + notes
    cls = m.msg_class.lower()
    # Clear-signed S/MIME in MSG: the only attachment is the complete multipart/signed MIME entity
    if "smime.multipartsigned" in cls and len(m.attachments) == 1 and m.attachments[0].data:
        from .mapi import build_eml
        head = build_eml(m.p, m.item, [], notes, "", m.msg_class, "MSG")
        hdr = head.split(b"\r\n\r\n", 1)[0]
        hdr = b"\r\n".join(ln for ln in hdr.split(b"\r\n")
                            if not ln.lower().startswith((b"content-", b"mime-version")))
        return hdr + b"\r\nMIME-Version: 1.0\r\n" + m.attachments[0].data.lstrip(b"\r\n")
    from .mapi import build_eml
    return build_eml(m.p, m.item, atts, notes, "", m.msg_class, "MSG")


def summary(m: MsgMessage) -> dict:
    """MSG-specific metadata (JSON-able)."""
    from .mapi import event_info, item_type_label
    d = {"message_class": m.msg_class, "item_type": item_type_label(m.msg_class),
         "property_encoding": "ANSI (code page)" if m.ansi else "Unicode",
         "recipients": [{"type": {1: "To", 2: "Cc", 3: "Bcc"}.get(t, str(t)), "name": n, "address": a}
                        for t, n, a in m.recips][:500],
         "attachments_detail": [{"name": a.name, "method": a.method, "size": len(a.data or b""),
                                 "embedded_item": a.embedded is not None, "hidden": a.hidden or None,
                                 "content_id": a.cid, "note": a.note} for a in m.attachments][:500],
         "has_transport_headers": bool(m.p.str(P_TRANSPORT_HEADERS).strip())}
    if m.p.int(P_MESSAGE_FLAGS) is not None:
        fl = m.p.int(P_MESSAGE_FLAGS) or 0
        d["flags"] = [n for b, n in ((1, "read"), (2, "unmodified"), (4, "submitted"), (8, "unsent/draft"),
                                     (16, "has attachments"), (32, "from me"), (64, "associated"),
                                     (128, "resend")) if fl & b]
    if item_kind(m.msg_class) == "ics" or m.msg_class.lower().startswith("ipm.schedule"):
        d["event"] = event_info(m.p, m.item, m.msg_class)
    m.item.bodies()
    if m.item.body_source:
        d["body_source"] = m.item.body_source
    return d
