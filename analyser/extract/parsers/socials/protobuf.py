"""Minimal protocol-buffers wire-format reader and writer (no schema, no dependency).

``fields(buf)`` -> list of (field_number, wire_type, value): varint -> int, 64-bit -> bytes(8), length-delimited ->
bytes, 32-bit -> bytes(4). Groups (wire types 3/4) are rejected. The writer exists for tests (building frames).
"""
from __future__ import annotations

import struct


class ProtoError(ValueError):
    pass


def varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if pos >= len(buf):
            raise ProtoError("truncated varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ProtoError("varint too long")


def fields(buf: bytes) -> list[tuple[int, int, object]]:
    out = []
    pos = 0
    n = len(buf)
    while pos < n:
        key, pos = varint(buf, pos)
        fn, wt = key >> 3, key & 7
        if fn == 0:
            raise ProtoError("field number 0")
        if wt == 0:
            v, pos = varint(buf, pos)
        elif wt == 1:
            v = buf[pos:pos + 8]
            pos += 8
        elif wt == 2:
            ln, pos = varint(buf, pos)
            if pos + ln > n:
                raise ProtoError("truncated length-delimited field")
            v = buf[pos:pos + ln]
            pos += ln
        elif wt == 5:
            v = buf[pos:pos + 4]
            pos += 4
        else:
            raise ProtoError(f"unsupported wire type {wt}")
        if pos > n:
            raise ProtoError("truncated field")
        out.append((fn, wt, v))
    return out


def as_dict(buf: bytes) -> dict[int, list]:
    d: dict[int, list] = {}
    for fn, _wt, v in fields(buf):
        d.setdefault(fn, []).append(v)
    return d


def double(b: bytes) -> float:
    return struct.unpack("<d", b)[0]


# ---------------------------------------------------------------- writer (tests / test vectors)
def enc_varint(v: int) -> bytes:
    out = bytearray()
    v &= (1 << 64) - 1
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def field(fn: int, v) -> bytes:
    if isinstance(v, bool):
        return enc_varint(fn << 3) + enc_varint(int(v))
    if isinstance(v, int):
        return enc_varint(fn << 3) + enc_varint(v)
    if isinstance(v, float):
        return enc_varint(fn << 3 | 1) + struct.pack("<d", v)
    if isinstance(v, str):
        v = v.encode("utf-8")
    return enc_varint(fn << 3 | 2) + enc_varint(len(v)) + bytes(v)
