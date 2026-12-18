"""Minimal, fast, read-only Windows registry hive (REGF) reader — no dependencies.

Covers what artifact parsing needs: keys (name, last-written time, class name), subkey lists (lf/lh/li/ri), values
(vk, inline data, big data 'db' segments), all value types. Transaction logs (.LOG1/.LOG2) are NOT applied: a dirty
hive (sequence numbers differ) is reported via ``Hive.dirty`` so the examiner knows recent changes may be missing.
Bad cells are skipped, never fatal.
"""
from __future__ import annotations

import struct
from typing import Iterator, Optional

from ._common import filetime

REG_NONE, REG_SZ, REG_EXPAND_SZ, REG_BINARY, REG_DWORD, REG_DWORD_BE, REG_LINK, REG_MULTI_SZ = range(8)
REG_QWORD = 11
BASE = 4096


class RegfError(ValueError):
    pass


class Hive:
    def __init__(self, data: bytes):
        if len(data) < BASE + 32 or data[:4] != b"regf":
            raise RegfError("not a registry hive (no 'regf' signature)")
        self.data = data
        self.mv = memoryview(data)
        seq1, seq2 = struct.unpack_from("<II", data, 4)
        self.dirty = seq1 != seq2
        self.last_written = filetime(data[12:20])
        self.major, self.minor = struct.unpack_from("<II", data, 20)
        self.root_off = struct.unpack_from("<I", data, 36)[0]
        self.embedded_name = data[48:112].decode("utf-16-le", "replace").split("\0")[0]
        self.root = self.key_at(self.root_off)
        if self.root is None:
            raise RegfError("root key cell is damaged")

    # ---------------------------------------------------------------- cells
    def cell(self, off: int) -> Optional[memoryview]:
        p = BASE + off
        if off <= 0 or off == 0xFFFFFFFF or p + 4 > len(self.data):
            return None
        size = struct.unpack_from("<i", self.data, p)[0]
        n = -size if size < 0 else size
        if n < 8 or p + n > len(self.data):
            return None
        return self.mv[p + 4:p + n]

    def key_at(self, off: int) -> Optional["Key"]:
        c = self.cell(off)
        if c is None or bytes(c[:2]) != b"nk" or len(c) < 76:
            return None
        return Key(self, off, c)

    def _list(self, off: int, depth: int = 0) -> Iterator[int]:
        c = self.cell(off)
        if c is None or len(c) < 4 or depth > 4:
            return
        sig = bytes(c[:2])
        n = struct.unpack_from("<H", c, 2)[0]
        if sig in (b"lf", b"lh"):
            for i in range(min(n, (len(c) - 4) // 8)):
                yield struct.unpack_from("<I", c, 4 + 8 * i)[0]
        elif sig == b"li":
            for i in range(min(n, (len(c) - 4) // 4)):
                yield struct.unpack_from("<I", c, 4 + 4 * i)[0]
        elif sig == b"ri":
            for i in range(min(n, (len(c) - 4) // 4)):
                yield from self._list(struct.unpack_from("<I", c, 4 + 4 * i)[0], depth + 1)

    def get(self, path: str) -> Optional["Key"]:
        k = self.root
        for part in [p for p in path.replace("/", "\\").split("\\") if p]:
            k = k.subkey(part) if k else None
            if k is None:
                return None
        return k


class Value:
    __slots__ = ("name", "type", "raw")

    def __init__(self, name: str, type_: int, raw: bytes):
        self.name, self.type, self.raw = name, type_, raw

    @property
    def value(self):
        t, b = self.type, self.raw
        try:
            if t in (REG_SZ, REG_EXPAND_SZ, REG_LINK):
                if len(b) >= 2 and len(b) % 2 == 0 and (b[1:2] == b"\0" or b"\0\0" in b):
                    return b.decode("utf-16-le", "replace").split("\0")[0]
                return b.split(b"\0")[0].decode("cp1252", "replace")
            if t == REG_MULTI_SZ:
                return [s for s in b.decode("utf-16-le", "replace").split("\0") if s]
            if t == REG_DWORD and len(b) >= 4:
                return struct.unpack_from("<I", b)[0]
            if t == REG_DWORD_BE and len(b) >= 4:
                return struct.unpack_from(">I", b)[0]
            if t == REG_QWORD and len(b) >= 8:
                return struct.unpack_from("<Q", b)[0]
        except (UnicodeDecodeError, struct.error):
            pass
        return b

    def text(self) -> str:
        v = self.value
        if isinstance(v, bytes):
            return v[:64].hex() + ("…" if len(v) > 64 else "")
        if isinstance(v, list):
            return "; ".join(v)
        return str(v)


class Key:
    __slots__ = ("hive", "off", "c", "flags", "_name")

    def __init__(self, hive: Hive, off: int, c: memoryview):
        self.hive, self.off, self.c = hive, off, c
        self.flags = struct.unpack_from("<H", c, 2)[0]
        self._name = None

    @property
    def name(self) -> str:
        if self._name is None:
            n = struct.unpack_from("<H", self.c, 72)[0]
            raw = bytes(self.c[76:76 + n])
            self._name = raw.decode("latin-1") if self.flags & 0x20 else raw.decode("utf-16-le", "replace")
        return self._name

    @property
    def last_written(self) -> Optional[float]:
        return filetime(bytes(self.c[4:12]))

    @property
    def class_name(self) -> Optional[str]:
        off = struct.unpack_from("<I", self.c, 48)[0]
        ln = struct.unpack_from("<H", self.c, 74)[0]
        cc = self.hive.cell(off) if ln else None
        return bytes(cc[:ln]).decode("utf-16-le", "replace") if cc is not None else None

    def subkeys(self) -> Iterator["Key"]:
        n = struct.unpack_from("<I", self.c, 20)[0]
        if not n:
            return
        for off in self.hive._list(struct.unpack_from("<I", self.c, 28)[0]):
            k = self.hive.key_at(off)
            if k is not None:
                yield k

    def subkey(self, name: str) -> Optional["Key"]:
        low = name.lower()
        for k in self.subkeys():
            if k.name.lower() == low:
                return k
        return None

    def get(self, path: str) -> Optional["Key"]:
        k = self
        for part in [p for p in path.replace("/", "\\").split("\\") if p]:
            k = k.subkey(part) if k else None
        return k

    def values(self) -> Iterator[Value]:
        n = struct.unpack_from("<I", self.c, 36)[0]
        if not n:
            return
        lst = self.hive.cell(struct.unpack_from("<I", self.c, 40)[0])
        if lst is None:
            return
        for i in range(min(n, len(lst) // 4)):
            v = self._value(struct.unpack_from("<I", lst, 4 * i)[0])
            if v is not None:
                yield v

    def _value(self, off: int) -> Optional[Value]:
        h = self.hive
        c = h.cell(off)
        if c is None or len(c) < 20 or bytes(c[:2]) != b"vk":
            return None
        nlen, dsize, doff, vtype, flags = struct.unpack_from("<HIIIH", c, 2)
        raw_name = bytes(c[20:20 + nlen])
        name = raw_name.decode("latin-1") if flags & 1 else raw_name.decode("utf-16-le", "replace")
        if dsize & 0x80000000:
            data = struct.pack("<I", doff)[:dsize & 0x7FFFFFFF]
        elif dsize == 0:
            data = b""
        else:
            dc = h.cell(doff)
            if dc is None:
                data = b""
            elif dsize > 16344 and bytes(dc[:2]) == b"db" and h.minor >= 4:
                cnt, seg_off = struct.unpack_from("<HI", dc, 2)
                segs = h.cell(seg_off)
                parts = []
                if segs is not None:
                    for i in range(min(cnt, len(segs) // 4)):
                        s = h.cell(struct.unpack_from("<I", segs, 4 * i)[0])
                        if s is not None:
                            parts.append(bytes(s[:16344]))
                data = b"".join(parts)[:dsize]
            else:
                data = bytes(dc[:dsize])
        return Value(name, vtype, data)

    def value(self, name: str) -> Optional[Value]:
        low = name.lower()
        for v in self.values():
            if v.name.lower() == low:
                return v
        return None

    def val(self, name: str, default=None):
        v = self.value(name)
        return default if v is None else v.value

    def walk(self, path: str = "", depth: int = 0, max_depth: int = 64) -> Iterator[tuple[str, "Key"]]:
        p = path + "\\" + self.name if path else self.name
        yield p, self
        if depth < max_depth:
            for k in self.subkeys():
                yield from k.walk(p, depth + 1, max_depth)
