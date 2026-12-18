"""PST/OST heap-on-node property context parser (MS-PST 2.3.1 HN, 2.3.2 BTH, 2.3.3 PC).

libpff does not expose the sub-node of an *embedded message* attachment (PR_ATTACH_METHOD = 5) as an
item, but ``attachment.read_buffer()`` returns the raw sub-node data, which is the embedded message's
property context. This module parses that buffer so the embedded message can still be rebuilt.
Values stored in further sub-nodes (large bodies, the recipient and attachment tables) are not
reachable that way; callers record that as a partial reconstruction.
"""
from __future__ import annotations

import struct

from .mapi import (T_APPTIME, T_BOOL, T_CURRENCY, T_DOUBLE, T_ERROR, T_FLOAT, T_INT16, T_INT32, T_INT64,
                   T_SYSTIME)

INLINE = {T_INT16, T_INT32, T_FLOAT, T_BOOL, T_ERROR}
EIGHT = {T_INT64, T_SYSTIME, T_DOUBLE, T_CURRENCY, T_APPTIME}
BLOCK_SIZES = (8176, 8180)   # Unicode / ANSI PST data block payload sizes (multi-block heaps)


class HeapError(ValueError):
    pass


def looks_like_pc(buf: bytes) -> bool:
    return len(buf) >= 12 and buf[2] == 0xEC and buf[3] == 0xBC


def _blocks(buf: bytes) -> list[bytes]:
    if len(buf) <= BLOCK_SIZES[0]:
        return [buf]
    for bs in BLOCK_SIZES:
        bl = [buf[i:i + bs] for i in range(0, len(buf), bs)]
        try:
            for b in bl[1:]:
                ib = struct.unpack_from("<H", b, 0)[0]
                if ib >= len(b) or ib < 2:
                    raise HeapError
            return bl
        except (HeapError, struct.error):
            continue
    return [buf]


def _heap(buf: bytes):
    blocks = _blocks(buf)
    maps = []
    for bi, b in enumerate(blocks):
        ib = struct.unpack_from("<H", b, 0)[0]
        if ib + 4 > len(b):
            raise HeapError("bad page map offset")
        c_alloc, _c_free = struct.unpack_from("<HH", b, ib)
        offs = struct.unpack_from(f"<{c_alloc + 1}H", b, ib + 4)
        maps.append(offs)

    def get(hid: int) -> bytes:
        if hid & 0x1F:
            raise HeapError("not a HID")
        idx = (hid >> 5) & 0x7FF
        blk = hid >> 16
        if blk >= len(blocks) or idx == 0 or idx >= len(maps[blk]):
            raise HeapError("HID out of range")
        offs = maps[blk]
        return blocks[blk][offs[idx - 1]:offs[idx]]
    return blocks[0], get


def parse_pc(buf: bytes) -> tuple[dict, list[int]]:
    """Return ({tag16: (ptype, raw)}, [tags whose value lives in an unreachable sub-node])."""
    if not looks_like_pc(buf):
        raise HeapError("not a property context heap")
    first, get = _heap(buf)
    hid_root_user = struct.unpack_from("<I", first, 4)[0]
    bth = get(hid_root_user)
    if len(bth) < 8 or bth[0] != 0xB5:
        raise HeapError("bad BTH header")
    cb_key, cb_ent, levels = bth[1], bth[2], bth[3]
    hid_root = struct.unpack_from("<I", bth, 4)[0]
    if cb_key != 2 or cb_ent != 6:
        raise HeapError("not a PC BTH")
    recs: list[bytes] = []

    def walk(hid, lvl):
        if not hid:
            return
        data = get(hid)
        if lvl > 0:
            for i in range(0, len(data) - 5, 6):
                walk(struct.unpack_from("<I", data, i + 2)[0], lvl - 1)
        else:
            for i in range(0, len(data) - 7, 8):
                recs.append(data[i:i + 8])
    walk(hid_root, levels)
    props: dict = {}
    missing: list[int] = []
    for r in recs:
        tag, ptype, val = struct.unpack("<HHI", r)
        try:
            if ptype in INLINE:
                props[tag] = (ptype, struct.pack("<I", val))
            elif val == 0:
                props[tag] = (ptype, b"")
            elif val & 0x1F == 0:
                props[tag] = (ptype, get(val))
            else:
                missing.append(tag)   # NID of a sub-node
        except HeapError:
            missing.append(tag)
    return props, missing
