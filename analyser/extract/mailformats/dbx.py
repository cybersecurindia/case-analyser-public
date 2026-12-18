"""Outlook Express 5/6 .dbx stores (own parser; format as documented by the undbx / libdbx projects).

* Message stores (``Inbox.dbx`` ...): header -> item count (0xC4) and root of the index tree (0xE4);
  tree nodes -> indexed-info objects (subject, sender, ids, dates, pointer to the message); message data
  in chained 0x200-byte blocks. Every chain head that is NOT reachable from the index is recovered as a
  deleted / orphaned message (carving by block self-pointers).
* ``Folders.dbx``: folder tree (id, parent, name, file name) for the store map.
* Outlook Express 4 ``.mbx`` (JMF6) is handled by ``stores.oe4_messages``.
"""
from __future__ import annotations

import datetime as _dt
import struct

SIG_MSG = b"\xcf\xad\x12\xfe\xc5\xfd\x74\x6f\x66\xe3\xd1\x11\x9a\x4e\x00\xc0\x4f\xa3\x09\xd4"
SIG_FOLDERS = b"\xcf\xad\x12\xfe\xc6\xfd\x74\x6f\x66\xe3\xd1\x11\x9a\x4e\x00\xc0\x4f\xa3\x09\xd4"
HEADER_SIZE = 0x24BC
OFF_COUNT = 0xC4
OFF_ROOT = 0xE4
BLOCK_DATA = 0x200
MAX_CHAIN = 1 << 20

MSG_FIELDS = {0x00: "index", 0x01: "flags", 0x02: "created", 0x03: "body_lines", 0x04: "message_offset",
              0x05: "original_subject", 0x06: "saved", 0x07: "message_id", 0x08: "subject",
              0x09: "sender", 0x0A: "in_reply_to", 0x0B: "newsgroups", 0x0C: "server", 0x0D: "sender_name",
              0x0E: "sender_address", 0x10: "priority", 0x11: "text_length", 0x12: "received",
              0x13: "receiver_name", 0x14: "receiver_address", 0x1A: "account", 0x1B: "account_key"}
FOLDER_FIELDS = {0x00: "id", 0x01: "parent", 0x02: "name", 0x03: "file", 0x06: "special", 0x0A: "count"}
STR_FIELDS = {0x05, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x13, 0x14, 0x1A, 0x1B}
TIME_FIELDS = {0x02, 0x06, 0x12}
FLAGS = [(0x01, "downloaded"), (0x08, "marked"), (0x10, "read"), (0x20, "marked for download"),
         (0x80, "read (news)"), (0x4000, "has attachment"), (0x80000, "replied"), (0x100000, "forwarded"),
         (0x800, "priority")]


class DbxError(ValueError):
    pass


def _u32(b, o) -> int:
    return struct.unpack_from("<I", b, o)[0]


def _ft(v: int):
    if not v:
        return None
    try:
        d = _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc) + _dt.timedelta(microseconds=v // 10)
        return d if 1971 <= d.year <= 4000 else None
    except (OverflowError, ValueError):
        return None


def kind_of(buf) -> str | None:
    if bytes(buf[:20]) == SIG_MSG:
        return "messages"
    if bytes(buf[:20]) == SIG_FOLDERS:
        return "folders"
    if bytes(buf[:4]) == SIG_MSG[:4]:
        return "unknown"
    return None


def walk_tree(buf, root: int, limit: int = 10_000_000) -> list[int]:
    """In-order list of indexed-info object offsets."""
    out: list[int] = []
    seen: set[int] = set()
    n = len(buf)

    def node(off: int, depth: int):
        if off <= 0 or off + 0x18 > n or off in seen or depth > 64 or len(out) >= limit:
            return
        if _u32(buf, off) != off:
            return
        seen.add(off)
        child = _u32(buf, off + 8)
        cnt = buf[off + 0x11]
        node(child, depth + 1)
        for i in range(cnt):
            e = off + 0x18 + i * 12
            if e + 12 > n:
                break
            val, ch = _u32(buf, e), _u32(buf, e + 4)
            if val:
                out.append(val)
            node(ch, depth + 1)
    node(root, 0)
    return out


def read_info(buf, off: int, fields: dict) -> dict:
    n = len(buf)
    if off + 12 > n or _u32(buf, off) != off:
        raise DbxError(f"bad info object at {off:#x}")
    body_len = _u32(buf, off + 4)
    cnt = buf[off + 0x0A]
    ent = off + 0x0C
    data = ent + 4 * cnt
    end = min(n, off + 12 + body_len)
    d: dict = {}
    for i in range(cnt):
        e = _u32(buf, ent + 4 * i)
        idx, direct, val = e & 0x7F, bool(e & 0x80), e >> 8
        key = fields.get(idx, f"0x{idx:02x}")
        if direct:
            d[key] = val
            continue
        p = data + val
        if p >= end:
            continue
        if idx in STR_FIELDS or (fields is FOLDER_FIELDS and idx in (0x02, 0x03)):
            z = bytes(buf[p:min(end, p + 4096)]).split(b"\x00", 1)[0]
            d[key] = z.decode("cp1252", "replace")
        elif idx in TIME_FIELDS and fields is MSG_FIELDS:
            d[key] = _ft(struct.unpack_from("<Q", buf, p)[0]) if p + 8 <= end else None
        else:
            d[key] = _u32(buf, p) if p + 4 <= end else None
    return d


def read_chain(buf, off: int, used: set | None = None) -> bytes:
    out = bytearray()
    n = len(buf)
    k = 0
    while off and off + 0x10 <= n and k < MAX_CHAIN:
        if _u32(buf, off) != off:
            break
        if used is not None:
            if off in used:
                break
            used.add(off)
        size = _u32(buf, off + 4)
        ln = struct.unpack_from("<H", buf, off + 8)[0]
        if ln > max(size, BLOCK_DATA) * 4:
            break
        out += buf[off + 0x10:off + 0x10 + ln]
        off = _u32(buf, off + 0x0C)
        k += 1
    return bytes(out)


def carve_blocks(buf) -> dict[int, int]:
    """{block offset: next offset} for every message block found by its self-pointer."""
    blocks: dict[int, int] = {}
    pat = struct.pack("<I", BLOCK_DATA)
    i = buf.find(pat, HEADER_SIZE)
    n = len(buf)
    while i != -1:
        o = i - 4
        if o >= HEADER_SIZE and _u32(buf, o) == o and o + 0x10 <= n:
            ln = struct.unpack_from("<H", buf, o + 8)[0]
            if ln <= BLOCK_DATA:
                blocks[o] = _u32(buf, o + 0x0C)
        i = buf.find(pat, i + 1)
    return blocks


def parse_store(buf) -> dict:
    """{'kind', 'declared_count', 'messages': [(info, raw)], 'recovered': [raw], 'folders': [...], 'errors'}."""
    k = kind_of(buf)
    if k is None:
        raise DbxError("not a DBX file")
    res = {"kind": k, "declared_count": _u32(buf, OFF_COUNT) if len(buf) > OFF_ROOT + 4 else None,
           "messages": [], "recovered": [], "folders": [], "errors": 0}
    root = _u32(buf, OFF_ROOT) if len(buf) > OFF_ROOT + 4 else 0
    infos = walk_tree(buf, root)
    if k == "folders":
        for off in infos:
            try:
                res["folders"].append(read_info(buf, off, FOLDER_FIELDS))
            except DbxError:
                res["errors"] += 1
        return res
    used: set[int] = set()
    for off in infos:
        try:
            info = read_info(buf, off, MSG_FIELDS)
        except DbxError:
            res["errors"] += 1
            continue
        mo = info.get("message_offset")
        raw = read_chain(buf, mo, used) if mo else b""
        res["messages"].append((info, raw))
    # carving: chain heads not reached from the index
    blocks = carve_blocks(buf)
    referenced = set(blocks.values())
    for o in sorted(blocks):
        if o in used or o in referenced:
            continue
        raw = read_chain(buf, o, used)
        if raw.strip(b"\x00"):
            res["recovered"].append(raw)
    return res


def flags_text(v) -> list[str]:
    if not isinstance(v, int):
        return []
    return [n for b, n in FLAGS if v & b]


# ----------------------------------------------------------------- writer (tests / corpus)

def build_dbx(messages: list[dict], deleted: list[bytes] = (), folders: bool = False) -> bytes:
    """messages: [{'raw': bytes, 'subject': str, 'sender_name': str, 'sender_address': str, 'message_id': str,
    'received': datetime, 'flags': int}]; deleted: raw messages whose blocks are not indexed."""
    buf = bytearray(HEADER_SIZE)
    buf[:20] = SIG_FOLDERS if folders else SIG_MSG

    def alloc(n: int) -> int:
        off = len(buf)
        buf.extend(b"\x00" * n)
        return off

    def chain(raw: bytes) -> int:
        pieces = [raw[i:i + BLOCK_DATA] for i in range(0, len(raw), BLOCK_DATA)] or [b""]
        offs = [alloc(0x10 + BLOCK_DATA) for _ in pieces]
        for j, (o, p) in enumerate(zip(offs, pieces)):
            nxt = offs[j + 1] if j + 1 < len(offs) else 0
            struct.pack_into("<IIHHI", buf, o, o, BLOCK_DATA, len(p), 0, nxt)
            buf[o + 0x10:o + 0x10 + len(p)] = p
        return offs[0]

    def info(fields: list[tuple[int, bytes | int]]) -> int:
        ents, data = [], bytearray()
        for idx, v in fields:
            if isinstance(v, int) and v < (1 << 24) and idx not in (0x04,):
                ents.append(idx | 0x80 | (v << 8))
            else:
                ents.append(idx | (len(data) << 8))
                data += v if isinstance(v, bytes) else struct.pack("<I", v)
        body = struct.pack(f"<{len(ents)}I", *ents) + bytes(data)
        off = alloc(12 + len(body))
        struct.pack_into("<IIHBB", buf, off, off, len(body), len(body), len(ents), 0)
        buf[off + 12:off + 12 + len(body)] = body
        return off

    vals = []
    for i, m in enumerate(messages):
        if folders:
            vals.append(info([(0x00, m.get("id", i + 1)), (0x01, m.get("parent", 0)),
                              (0x02, m["name"].encode("cp1252") + b"\x00"),
                              (0x03, m.get("file", "").encode("cp1252") + b"\x00")]))
            continue
        mo = chain(m["raw"])
        f = [(0x00, i + 1), (0x01, m.get("flags", 0x10)), (0x04, mo)]
        for idx, key in ((0x07, "message_id"), (0x08, "subject"), (0x0D, "sender_name"), (0x0E, "sender_address")):
            if m.get(key):
                f.append((idx, m[key].encode("cp1252", "replace") + b"\x00"))
        if m.get("received"):
            ft = int((m["received"] - _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc)).total_seconds() * 10 ** 7)
            f.append((0x12, struct.pack("<Q", ft)))
        vals.append(info(f))
    for raw in deleted:
        chain(raw)
    node = alloc(0x18 + 12 * len(vals))
    struct.pack_into("<IIII", buf, node, node, 0, 0, 0)
    buf[node + 0x11] = len(vals)
    for i, v in enumerate(vals):
        struct.pack_into("<III", buf, node + 0x18 + 12 * i, v, 0, 0)
    struct.pack_into("<I", buf, OFF_COUNT, len(vals))
    struct.pack_into("<I", buf, OFF_ROOT, node)
    return bytes(buf)
