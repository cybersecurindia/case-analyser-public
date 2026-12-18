"""Synthetic Windows registry hive (REGF) builder for tests.

Writes a structurally valid hive (base block with checksum, one hbin, nk/lf/vk/value-list/data cells) from a tree
of ``K(name, values=[...], subkeys=[...], lw=<epoch>)``. Values: ``sz(name, s)``, ``dword(name, n)``,
``qword(name, n)``, ``binary(name, bytes)``, ``multi(name, [..])``, ``raw(name, type, bytes)``.
"""
from __future__ import annotations

import struct

FT_EPOCH = 11644473600


def ft(epoch: float) -> int:
    return int((epoch + FT_EPOCH) * 1e7)


class K:
    def __init__(self, name, values=(), subkeys=(), lw: float = 1700000000.0):
        self.name, self.values, self.subkeys, self.lw = name, list(values), list(subkeys), lw


def raw(name, type_, data: bytes):
    return (name, type_, data)


def sz(name, s: str, type_=1):
    return (name, type_, (s + "\0").encode("utf-16-le"))


def dword(name, n: int):
    return (name, 4, struct.pack("<I", n & 0xFFFFFFFF))


def qword(name, n: int):
    return (name, 11, struct.pack("<Q", n))


def binary(name, b: bytes):
    return (name, 3, b)


def multi(name, items):
    return (name, 7, ("\0".join(items) + "\0\0").encode("utf-16-le"))


def systemtime(y, mo, d, h=0, mi=0, s=0, dow=0) -> bytes:
    return struct.pack("<8H", y, mo, dow, d, h, mi, s, 0)


class _W:
    def __init__(self):
        self.buf = bytearray(b"\0" * 0x20)  # hbin header placeholder

    def alloc(self, payload: bytes) -> int:
        off = len(self.buf)
        n = (len(payload) + 4 + 7) & ~7
        self.buf += struct.pack("<i", -n) + payload + b"\0" * (n - 4 - len(payload))
        return off


def _key(w: _W, k: K, root=False) -> int:
    child_offs = sorted(((c.name.upper(), _key(w, c)) for c in k.subkeys))
    sub_off = 0xFFFFFFFF
    if child_offs:
        lf = b"lf" + struct.pack("<H", len(child_offs)) + b"".join(
            struct.pack("<I", o) + n.encode("latin-1", "replace")[:4].ljust(4, b"\0") for n, o in child_offs)
        sub_off = w.alloc(lf)
    val_off = 0xFFFFFFFF
    if k.values:
        offs = []
        for name, typ, data in k.values:
            nb = name.encode("latin-1")
            if len(data) <= 4:
                dsize, doff = len(data) | 0x80000000, struct.unpack("<I", data.ljust(4, b"\0"))[0]
            else:
                dsize, doff = len(data), w.alloc(data)
            offs.append(w.alloc(b"vk" + struct.pack("<HIIIHH", len(nb), dsize, doff, typ, 1, 0) + nb))
        val_off = w.alloc(b"".join(struct.pack("<I", o) for o in offs))
    nb = k.name.encode("latin-1")
    nk = (b"nk" + struct.pack("<HQIIIIIIIIIIIIIIIHH", 0x2C if root else 0x20, ft(k.lw), 0, 0, len(child_offs), 0,
                                sub_off, 0xFFFFFFFF, len(k.values), val_off, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0, 0, 0, 0,
                                len(nb), 0) + nb)
    return w.alloc(nk)


def build(root: K, embedded_name: str = "") -> bytes:
    w = _W()
    root_off = _key(w, root, root=True)
    size = (len(w.buf) + 4095) & ~4095
    # free tail as one unallocated cell
    tail = size - len(w.buf)
    if tail >= 8:
        w.buf += struct.pack("<i", tail) + b"\0" * (tail - 4)
    else:
        w.buf += b"\0" * tail
    w.buf[0:0x20] = b"hbin" + struct.pack("<III", 0, size, 0) + b"\0" * 4 + struct.pack("<QI", ft(root.lw), 0)
    base = bytearray(4096)
    struct.pack_into("<4sIIQIIIII", base, 0, b"regf", 1, 1, ft(root.lw), 1, 5, 0, 1, root_off)
    struct.pack_into("<II", base, 40, size, 1)
    en = embedded_name.encode("utf-16-le")[:64]
    base[48:48 + len(en)] = en
    chk = 0
    for i in range(127):
        chk ^= struct.unpack_from("<I", base, 4 * i)[0]
    struct.pack_into("<I", base, 508, chk)
    return bytes(base) + bytes(w.buf)
