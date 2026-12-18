"""Streaming ZIP writer for the data export: ZIP64, Deflate / Store, UTF-8 names, file times (DOS time in the
export time zone + UTC extended timestamp 0x5455 + NTFS times 0x000A) and optional WinZip AES-256 encryption (AE-2,
the format 7-Zip, WinZip, WinRAR and Windows 11 Explorer read). Own implementation on top of the ``cryptography``
package (already a dependency; Apache-2.0 / BSD) - no GPL code, no extra dependency.

AE-2 (WinZip "AES encryption information"): key = PBKDF2-HMAC-SHA1(password, 16-byte random salt, 1000 iterations,
66 bytes) -> 32-byte AES key, 32-byte HMAC key, 2-byte password verifier; data encrypted with AES-256 in CTR mode
(little-endian counter starting at 1); authentication code = first 10 bytes of HMAC-SHA1 over the encrypted data;
CRC-32 field 0 (AE-2). ``iter_member()`` reads members back (decrypting and checking the HMAC) for the
re-hash verification of the written archive.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import struct
import time
import zipfile
import zlib
from datetime import datetime, timezone

try:
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

FFFF = 0xFFFFFFFF
AES_METHOD = 99
EPOCH_AS_FILETIME = 116444736000000000


class ZipError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ AES (AE-2)
def _derive(password: bytes, salt: bytes):
    k = hashlib.pbkdf2_hmac("sha1", password, salt, 1000, 66)
    return k[:32], k[32:64], k[64:66]


class _CTR:
    """AES-256 CTR with the WinZip little-endian 128-bit counter (starts at 1)."""

    def __init__(self, key: bytes):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self.enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        self.counter = 1
        self.rest = b""

    def _stream(self, n: int) -> bytes:
        blocks = (n + 15) // 16
        c0 = self.counter
        if _np is not None:
            arr = _np.zeros((blocks, 2), dtype="<u8")
            arr[:, 0] = _np.arange(c0, c0 + blocks, dtype=_np.uint64)
            ctr = arr.tobytes()
        else:
            ctr = b"".join((c0 + i).to_bytes(16, "little") for i in range(blocks))
        self.counter += blocks
        return self.enc.update(ctr)

    def process(self, data: bytes) -> bytes:
        if not data:
            return b""
        n = len(data)
        ks = self.rest
        if len(ks) < n:
            ks += self._stream(n - len(ks))
        self.rest = ks[n:]
        ks = ks[:n]
        if _np is not None:
            return (_np.frombuffer(data, dtype=_np.uint8) ^ _np.frombuffer(ks, dtype=_np.uint8)).tobytes()
        return (int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")).to_bytes(n, "little")


# ------------------------------------------------------------------------------------------------ times
def _dos_time(t: float | None, tz) -> tuple[int, int]:
    if t is None or t < 315532800:        # before 1980: DOS time cannot hold it
        return 0, (0 << 9) | (1 << 5) | 1
    try:
        d = datetime.fromtimestamp(t, tz or timezone.utc)
    except (OverflowError, OSError, ValueError):
        return 0, (0 << 9) | (1 << 5) | 1
    if d.year > 2107:
        d = d.replace(year=2107)
    return (d.hour << 11) | (d.minute << 5) | (d.second // 2), ((d.year - 1980) << 9) | (d.month << 5) | d.day


def _filetime(t: float | None) -> int:
    if t is None:
        return 0
    try:
        return max(0, int(round(t * 10_000_000)) + EPOCH_AS_FILETIME)
    except (OverflowError, ValueError):
        return 0


def _u32time(t) -> int | None:
    if t is None:
        return None
    try:
        v = int(t)
    except (OverflowError, ValueError, TypeError):
        return None
    return v if 0 <= v <= 0xFFFFFFFF else None


def time_extras(mtime, atime, ctime, central: bool) -> bytes:
    out = b""
    m, a, c = _u32time(mtime), _u32time(atime), _u32time(ctime)
    if m is not None:
        flags, body = 1, struct.pack("<I", m)
        if not central:
            if a is not None:
                flags |= 2
                body += struct.pack("<I", a)
            if c is not None:
                flags |= 4
                body += struct.pack("<I", c)
        out += struct.pack("<HHB", 0x5455, 1 + len(body), flags) + body
    if mtime is not None:
        ft = struct.pack("<QQQ", _filetime(mtime), _filetime(atime if atime is not None else mtime),
                         _filetime(ctime if ctime is not None else mtime))
        body = struct.pack("<IHH", 0, 1, 24) + ft
        out += struct.pack("<HH", 0x000A, len(body)) + body
    return out


# ------------------------------------------------------------------------------------------------ writer
class _Member:
    __slots__ = ("name", "offset", "method", "flags", "dtime", "ddate", "crc", "csize", "usize", "extra_c",
                 "is_dir", "aes", "actual")


class ZipWriter:
    """One ZIP file. ``add_dir(name, times)``; ``open(name, times, compress)`` -> handle with write(b) / close()."""

    def __init__(self, path: str, password: str | None = None, tz=None, level: int = 6):
        self.path = path
        self.f = open(path, "wb")
        self.members: list[_Member] = []
        self.password = password.encode("utf-8") if password else None
        self.tz = tz
        self.level = level
        self.closed = False

    def tell(self) -> int:
        return self.f.tell()

    def _local(self, m: _Member, name_b: bytes, extra_times: bytes):
        z64 = struct.pack("<HHQQ", 0x0001, 16, 0, 0)
        aes = struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, m.actual) if m.aes else b""
        extra = z64 + aes + extra_times
        version = 51 if m.aes else 45
        hdr = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", version, m.flags, m.method, m.dtime, m.ddate, 0, FFFF, FFFF,
                          len(name_b), len(extra))
        self.f.write(hdr + name_b + extra)
        return 30 + len(name_b) + 4        # position of the zip64 sizes inside the header

    def add_dir(self, name: str, mtime=None, atime=None, ctime=None):
        name = name.rstrip("/") + "/"
        m = _Member()
        m.name, m.is_dir, m.aes, m.actual = name, True, False, 0
        m.offset = self.f.tell()
        m.method, m.flags = 0, 0x0800
        m.dtime, m.ddate = _dos_time(mtime, self.tz)
        nb = name.encode("utf-8")
        self._local(m, nb, time_extras(mtime, atime, ctime, False))
        m.crc, m.csize, m.usize = 0, 0, 0
        m.extra_c = time_extras(mtime, atime, ctime, True)
        self.members.append(m)

    def open(self, name: str, mtime=None, atime=None, ctime=None, compress: bool = True) -> "_Handle":
        m = _Member()
        m.name, m.is_dir = name, False
        m.offset = self.f.tell()
        m.actual = 8 if compress else 0
        m.aes = self.password is not None
        m.method = AES_METHOD if m.aes else m.actual
        m.flags = 0x0800 | (1 if m.aes else 0)
        m.dtime, m.ddate = _dos_time(mtime, self.tz)
        nb = name.encode("utf-8")
        size_pos = m.offset + self._local(m, nb, time_extras(mtime, atime, ctime, False))
        m.extra_c = time_extras(mtime, atime, ctime, True)
        return _Handle(self, m, size_pos)

    def _finish(self, m: _Member, size_pos: int):
        end = self.f.tell()
        self.f.seek(m.offset + 14)
        self.f.write(struct.pack("<I", m.crc))
        self.f.seek(size_pos)
        self.f.write(struct.pack("<QQ", m.usize, m.csize))
        self.f.seek(end)
        self.members.append(m)

    def close(self):
        if self.closed:
            return
        cd_start = self.f.tell()
        for m in self.members:
            nb = m.name.encode("utf-8")
            z64 = struct.pack("<HHQQQ", 0x0001, 24, m.usize, m.csize, m.offset)
            aes = struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, m.actual) if m.aes else b""
            extra = z64 + aes + m.extra_c
            ext_attr = ((0o40755 << 16) | 0x10) if m.is_dir else (0o100644 << 16)
            version = 51 if m.aes else 45
            self.f.write(struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", (3 << 8) | 63, version, m.flags, m.method,
                                     m.dtime, m.ddate, m.crc, FFFF, FFFF, len(nb), len(extra), 0, 0, 0, ext_attr,
                                     FFFF) + nb + extra)
        cd_end = self.f.tell()
        n = len(self.members)
        z64_off = cd_end
        self.f.write(struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, (3 << 8) | 63, 45, 0, 0, n, n,
                                 cd_end - cd_start, cd_start))
        self.f.write(struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_off, 1))
        self.f.write(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, min(n, 0xFFFF), min(n, 0xFFFF),
                                 min(cd_end - cd_start, FFFF), min(cd_start, FFFF), 0))
        self.f.flush()
        os.fsync(self.f.fileno())
        self.f.close()
        self.closed = True

    def abort(self):
        try:
            self.f.close()
        except OSError:
            pass
        self.closed = True


class _Handle:
    def __init__(self, zw: ZipWriter, m: _Member, size_pos: int):
        self.zw, self.m, self.size_pos = zw, m, size_pos
        self.crc = 0
        self.usize = 0
        self.csize = 0
        self.comp = zlib.compressobj(zw.level, zlib.DEFLATED, -15) if m.actual == 8 else None
        self.ctr = self.mac = None
        if m.aes:
            salt = os.urandom(16)
            key, mkey, pv = _derive(zw.password, salt)
            self.ctr = _CTR(key)
            self.mac = hmac.new(mkey, digestmod=hashlib.sha1)
            zw.f.write(salt + pv)
            self.csize += 18

    def _out(self, b: bytes):
        if not b:
            return
        if self.ctr is not None:
            b = self.ctr.process(b)
            self.mac.update(b)
        self.zw.f.write(b)
        self.csize += len(b)

    def write(self, b: bytes):
        if not b:
            return
        self.usize += len(b)
        if not self.m.aes:
            self.crc = zlib.crc32(b, self.crc)
        self._out(self.comp.compress(b) if self.comp else b)

    def close(self):
        if self.comp is not None:
            self._out(self.comp.flush())
        if self.mac is not None:
            tag = self.mac.digest()[:10]
            self.zw.f.write(tag)
            self.csize += 10
        m = self.m
        m.crc = 0 if m.aes else (self.crc & 0xFFFFFFFF)
        m.usize, m.csize = self.usize, self.csize
        self.zw._finish(m, self.size_pos)


# ------------------------------------------------------------------------------------------------ reader
def _aes_extra(extra: bytes) -> int | None:
    i = 0
    while i + 4 <= len(extra):
        hid, ln = struct.unpack("<HH", extra[i:i + 4])
        if hid == 0x9901 and ln >= 7:
            return struct.unpack("<H", extra[i + 4 + 5:i + 4 + 7])[0]
        i += 4 + ln
    return None


def iter_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, password: str | None = None, block: int = 1 << 20):
    """Plain bytes of one member (decrypting AE-2, verifying its HMAC; ZipError on a wrong password / bad data)."""
    if info.compress_type != AES_METHOD:
        with zf.open(info) as fh:
            for b in iter(lambda: fh.read(block), b""):
                yield b
        return
    if not password:
        raise ZipError(f"{info.filename}: encrypted, no password given")
    actual = _aes_extra(info.extra)
    fp = zf.fp
    fp.seek(info.header_offset)
    h = fp.read(30)
    if h[:4] != b"PK\x03\x04":
        raise ZipError(f"{info.filename}: bad local header")
    nlen, elen = struct.unpack("<HH", h[26:30])
    start = info.header_offset + 30 + nlen + elen
    fp.seek(start)
    salt = fp.read(16)
    pv = fp.read(2)
    key, mkey, pv2 = _derive(password.encode("utf-8"), salt)
    if pv != pv2:
        raise ZipError(f"{info.filename}: wrong password")
    ctr = _CTR(key)
    mac = hmac.new(mkey, digestmod=hashlib.sha1)
    left = info.compress_size - 28
    dec = zlib.decompressobj(-15) if actual == 8 else None
    while left > 0:
        b = fp.read(min(block, left))
        if not b:
            raise ZipError(f"{info.filename}: truncated")
        left -= len(b)
        mac.update(b)
        p = ctr.process(b)
        yield dec.decompress(p) if dec else p
    tag = fp.read(10)
    if dec is not None:
        tail = dec.flush()
        if tail:
            yield tail
    if not hmac.compare_digest(tag, mac.digest()[:10]):
        raise ZipError(f"{info.filename}: authentication code mismatch (data altered or wrong password)")


def hash_member(zf, info, password=None) -> tuple[str, str, int]:
    sh, mh, n = hashlib.sha256(), hashlib.md5(), 0
    for b in iter_member(zf, info, password):
        sh.update(b)
        mh.update(b)
        n += len(b)
    return sh.hexdigest(), mh.hexdigest(), n


__all__ = ["ZipWriter", "ZipError", "iter_member", "hash_member", "time_extras"]
_ = time
