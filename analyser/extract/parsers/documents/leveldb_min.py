"""Minimal read-only LevelDB record reader (log files + SSTable .ldb files) for document caches in browser profiles.

* ``*.log``: 32 KiB blocks of physical records (crc32c 4 | length 2 | type 1 | data); FULL / FIRST / MIDDLE / LAST
  fragments reassembled; each record is a write batch (sequence 8 | count 4 | {tag 1 (1 = put, 0 = delete) | varint
  key length | key | [varint value length | value]}).
* ``*.ldb`` / ``*.sst``: footer (48 B, magic 0xdb4775248b80fb57) -> index block -> data blocks (prefix-compressed
  entries, restart array); block trailer = compression type (0 none, 1 Snappy) + crc. Internal keys carry an 8-byte
  (sequence << 8 | type) suffix, which is stripped.
Checksums are not verified (records are evidence as stored, including stale ones); deleted keys (tombstones) are
reported as such. Snappy decoding reuses the pure-Python decoder in analyser/extract/formats/misc.py.
"""
from __future__ import annotations

import struct
from typing import Iterator

BLOCK = 32768
MAGIC = 0xdb4775248b80fb57


def _varint(b: bytes, p: int) -> tuple[int, int]:
    v, s = 0, 0
    while True:
        c = b[p]
        p += 1
        v |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return v, p


def log_records(data: bytes) -> Iterator[tuple[int, bytes, bytes | None]]:
    """(sequence, key, value or None for a delete) from a LevelDB .log file."""
    buf = bytearray()
    for bstart in range(0, len(data), BLOCK):
        p, end = bstart, min(bstart + BLOCK, len(data))
        while p + 7 <= end:
            ln, typ = struct.unpack_from("<HB", data, p + 4)
            if typ == 0 and ln == 0:
                break
            frag = data[p + 7:p + 7 + ln]
            p += 7 + ln
            if typ == 1:
                yield from _batch(bytes(frag))
                buf = bytearray()
            elif typ == 2:
                buf = bytearray(frag)
            elif typ == 3:
                buf += frag
            elif typ == 4:
                buf += frag
                yield from _batch(bytes(buf))
                buf = bytearray()


def _batch(b: bytes):
    if len(b) < 12:
        return
    seq, count = struct.unpack_from("<QI", b, 0)
    p = 12
    try:
        for i in range(count):
            tag = b[p]
            p += 1
            kl, p = _varint(b, p)
            key = b[p:p + kl]
            p += kl
            if tag == 1:
                vl, p = _varint(b, p)
                yield seq + i, key, b[p:p + vl]
                p += vl
            else:
                yield seq + i, key, None
    except IndexError:
        return


def _block(data: bytes, off: int, size: int) -> bytes:
    raw = data[off:off + size]
    ctype = data[off + size] if off + size < len(data) else 0
    if ctype == 1:
        from ...formats.misc import snappy_decompress
        return snappy_decompress(raw)
    return raw


def _entries(block: bytes) -> Iterator[tuple[bytes, bytes]]:
    if len(block) < 4:
        return
    nrest = struct.unpack_from("<I", block, len(block) - 4)[0]
    end = len(block) - 4 - 4 * nrest
    p, key = 0, b""
    while 0 <= p < end:
        shared, p = _varint(block, p)
        nonshared, p = _varint(block, p)
        vl, p = _varint(block, p)
        key = key[:shared] + block[p:p + nonshared]
        p += nonshared
        yield key, block[p:p + vl]
        p += vl


def table_records(data: bytes) -> Iterator[tuple[int, bytes, bytes | None]]:
    if len(data) < 48 or struct.unpack_from("<Q", data, len(data) - 8)[0] != MAGIC:
        return
    foot = data[len(data) - 48:]
    p = 0
    _mo, p = _varint(foot, p)
    _ms, p = _varint(foot, p)
    io_, p = _varint(foot, p)
    is_, p = _varint(foot, p)
    for _k, handle in _entries(_block(data, io_, is_)):
        q = 0
        off, q = _varint(handle, q)
        sz, q = _varint(handle, q)
        for ikey, val in _entries(_block(data, off, sz)):
            if len(ikey) < 8:
                continue
            tail = struct.unpack("<Q", ikey[-8:])[0]
            yield tail >> 8, ikey[:-8], (val if (tail & 0xFF) == 1 else None)


def records(name: str, data: bytes):
    low = name.lower()
    if low.endswith(".log"):
        return log_records(data)
    return table_records(data)
