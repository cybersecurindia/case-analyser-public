"""Carvers for archives and Windows / system records (extension module loaded by carvers.py).

Archives: RAR4 / RAR5 (header chain to the end block, header CRCs), 7z (start header -> next header offset + size
= exact end, both CRCs), GZIP (deflate stream end + CRC32 / ISIZE trailer, multi-member), BZIP2 (stream end marker
via the decompressor, multi-stream), XZ (stream end + footer magic), CAB (cbCabinet + CFFOLDER / CFFILE walk).

System records: EVTX files ("ElfFile", header CRC, chunk count -> size; every chunk CRC-checked) and orphan EVTX
chunks ("ElfChnk", 64 KiB, header + records CRC), registry hives ("regf" header checksum + hive bin chain) and orphan
hive bins ("hbin" chain, cell walk), LNK shortcuts (header CLSID + structure walk to the terminal block), Prefetch
(uncompressed SCCA: size in header; Windows 10+ MAM: shortest length that decompresses), $I recycle-bin records,
SQLite WAL files (header checksum + frame checksum chain) and orphan NTFS USN change-journal records (record length +
version 2/3 + plausible FILETIME, consecutive records carved as one run).

Every carver follows the contract of carvers.py (``_res``; None = false positive; valid / partial / invalid).
"""
from __future__ import annotations

import bz2
import io
import lzma
import struct
import zlib

from .carvers import KB, MB, MAX_SIZE, _res

GB = 1024 * MB

# ============================================================================ helpers
_FT_LO = 125911584000000000      # 2000-01-01 as FILETIME
_FT_HI = 157766400000000000      # 2100-01-01


def _ft_ok(v: int) -> bool:
    return _FT_LO <= v <= _FT_HI


def _crc32(b: bytes) -> int:
    return zlib.crc32(b) & 0xFFFFFFFF


def _stream_end(r, start: int, limit: int, dec, feed_chunk: int = 16 * KB):
    """Feed [start, limit) to a decompressor object until eof. Returns (end offset or None, error or None, out
    bytes count, crc32 of the output). On an error, ``_stream_end.good`` = end of the last chunk that decoded."""
    pos = start
    out_n = 0
    crc = 0
    _stream_end.good = start
    while pos < limit:
        b = r.read(pos, min(feed_chunk, limit - pos))
        if not b:
            break
        try:
            o = dec.decompress(b)
        except (zlib.error, OSError, EOFError, lzma.LZMAError, ValueError) as e:
            _stream_end.good = pos
            return None, f"{type(e).__name__}: {str(e)[:80]}", out_n, crc
        out_n += len(o)
        crc = zlib.crc32(o, crc)
        if dec.eof:
            return pos + len(b) - len(dec.unused_data), None, out_n, crc & 0xFFFFFFFF
        pos += len(b)
    return None, None, out_n, crc & 0xFFFFFFFF


# ============================================================================ RAR
RAR4_SIG = b"Rar!\x1a\x07\x00"
RAR5_SIG = b"Rar!\x1a\x07\x01\x00"


def carve_rar4(r, off, limit, opts):
    if r.read(off, 7) != RAR4_SIG:
        return None
    pos = off + 7
    n = files = 0
    method = "rar4: block chain (header CRCs) to the end-of-archive block"
    while pos + 7 <= limit:
        h = r.read(pos, 11)
        if len(h) < 7:
            break
        crc, typ, flags, size = struct.unpack("<HBHH", h[:7])
        if size < 7 or not 0x72 <= typ <= 0x7B:
            break
        add = 0
        if flags & 0x8000 or typ in (0x74, 0x7A):
            if len(h) < 11:
                break
            add = struct.unpack("<I", h[7:11])[0]
        hdr = r.read(pos + 2, size - 2)
        if len(hdr) < size - 2 or (_crc32(hdr) & 0xFFFF) != crc:
            if typ == 0x74 and n:      # headers with a high-size extension: CRC covers the whole header as well
                pass
            break
        if typ == 0x74 and size >= 32:
            hp = 0
            if flags & 0x100 and size >= 40:
                hp = struct.unpack("<I", hdr[30:34])[0]
            add += hp << 32
            files += 1
        n += 1
        pos += size + add
        if typ == 0x7B:
            return _res("rar", "rar", "application/vnd.rar", pos - off, "valid", method,
                        f"{n} blocks ({files} file headers), all header CRCs correct")
        if n == 1 and typ != 0x73:
            return None
    if n == 0:
        return None
    return _res("rar", "rar", "application/vnd.rar", min(pos, limit) - off, "partial", method,
                f"{n} valid blocks ({files} file headers); no end-of-archive block (truncated or overwritten)")


def _vint(b: bytes, i: int):
    v = sh = 0
    while i < len(b) and sh < 70:
        x = b[i]
        v |= (x & 0x7F) << sh
        i += 1
        if not x & 0x80:
            return v, i
        sh += 7
    raise ValueError("vint")


def carve_rar5(r, off, limit, opts):
    if r.read(off, 8) != RAR5_SIG:
        return None
    pos = off + 8
    n = files = 0
    method = "rar5: header chain (CRC32) to the end-of-archive header"
    while pos + 7 <= limit:
        h = r.read(pos, 16)
        try:
            hsize, i = _vint(h, 4)
        except ValueError:
            break
        if hsize < 3 or hsize > 2 * MB:
            break
        body = r.read(pos + 4, i - 4 + hsize)
        if len(body) < i - 4 + hsize or _crc32(body) != struct.unpack("<I", h[:4])[0]:
            break
        hb = body[i - 4:]
        try:
            typ, j = _vint(hb, 0)
            flags, j = _vint(hb, j)
            if flags & 1:
                _extra, j = _vint(hb, j)
            dsize = 0
            if flags & 2:
                dsize, j = _vint(hb, j)
        except ValueError:
            break
        if n == 0 and typ not in (1, 4):
            return None
        n += 1
        files += typ == 2
        pos += 4 + (i - 4) + hsize + dsize
        if typ == 5:
            return _res("rar", "rar", "application/vnd.rar", pos - off, "valid", method,
                        f"{n} headers ({files} files), all header CRCs correct")
    if n == 0:
        return None
    return _res("rar", "rar", "application/vnd.rar", min(pos, limit) - off, "partial", method,
                f"{n} valid headers ({files} files); no end-of-archive header (truncated or overwritten)")


# ============================================================================ 7z
SEVENZ_SIG = b"7z\xbc\xaf\x27\x1c"


def carve_7z(r, off, limit, opts):
    h = r.read(off, 32)
    if len(h) < 32 or h[:6] != SEVENZ_SIG or h[6] != 0 or not 1 <= h[7] <= 4:
        return None
    if _crc32(h[12:32]) != struct.unpack("<I", h[8:12])[0]:
        return None
    nho, nhs, nhcrc = struct.unpack("<QQI", h[12:32])
    method = "7z: start header -> next header offset + size (CRC32 of both)"
    end = off + 32 + nho + nhs
    if nhs == 0 or nhs > 256 * MB or end > off + MAX_SIZE["7z"]:
        return _res("7z", "7z", "application/x-7z-compressed", min(limit, off + 32) - off, "invalid", method,
                    "implausible next-header size")
    if end > limit:
        return _res("7z", "7z", "application/x-7z-compressed", limit - off, "partial", method,
                    f"declared end +{end - off} lies beyond the carvable range (truncated or overwritten)")
    nh = r.read(off + 32 + nho, nhs)
    if _crc32(nh) != nhcrc or nh[:1] not in (b"\x01", b"\x17"):
        return _res("7z", "7z", "application/x-7z-compressed", end - off, "partial", method,
                    "next header CRC mismatch (end of the archive overwritten)")
    return _res("7z", "7z", "application/x-7z-compressed", end - off, "valid", method,
                f"start and next header CRCs correct ({'encoded' if nh[0] == 0x17 else 'plain'} header)")


# ============================================================================ GZIP / BZIP2 / XZ
def _gzip_member(r, pos, limit):
    """(end, out_bytes, error) of one gzip member at pos, or None if the header is implausible."""
    h = r.read(pos, 10)
    if len(h) < 10 or h[:3] != b"\x1f\x8b\x08" or h[3] & 0xE0 or h[9] not in set(range(14)) | {255}:
        return None
    flg = h[3]
    p = pos + 10
    if flg & 4:
        xl = struct.unpack("<H", r.read(p, 2))[0]
        p += 2 + xl
    for bit in (8, 16):
        if flg & bit:
            z = r.find(b"\x00", p, min(limit, p + 4096))
            if z < 0:
                return None
            p = z + 1
    if flg & 2:
        p += 2
    end, err, n, crc = _stream_end(r, p, limit, zlib.decompressobj(-15))
    if end is None:
        good = _stream_end.good if err else limit
        return (max(good, p), n, err or "deflate stream does not end in the carvable range") if n >= 512 else None
    t = r.read(end, 8)
    if len(t) < 8:
        return end, n, "trailer missing"
    c, isize = struct.unpack("<II", t)
    if c != crc or isize != n & 0xFFFFFFFF:
        return end + 8, n, "CRC32 / size trailer mismatch"
    return end + 8, n, None


def carve_gzip(r, off, limit, opts):
    m = _gzip_member(r, off, limit)
    if m is None:
        return None
    method = "gzip: deflate stream end + CRC32/ISIZE trailer"
    end, n, err = m
    members = 1
    total = n
    while err is None and end < limit and r.read(end, 3) == b"\x1f\x8b\x08":
        m2 = _gzip_member(r, end, limit)
        if m2 is None or m2[2] is not None:
            break
        end, n2, _ = m2
        members += 1
        total += n2
    if err:
        return _res("gzip", "gz", "application/gzip", end - off, "partial", method, f"{err}; {total} bytes inflated")
    return _res("gzip", "gz", "application/gzip", end - off, "valid", method,
                f"{members} member(s), {total} bytes inflated, CRC32 correct")


def carve_bzip2(r, off, limit, opts):
    h = r.read(off, 10)
    if len(h) < 10 or h[:3] != b"BZh" or not 0x31 <= h[3] <= 0x39 or h[4:10] != b"1AY&SY":
        return None
    method = "bzip2: end-of-stream marker + combined CRC (decompressor)"
    end, err, n, _ = _stream_end(r, off, limit, bz2.BZ2Decompressor())
    if end is None:
        if n < 512:
            return _res("bzip2", "bz2", "application/x-bzip2", min(limit, off + 512) - off, "invalid", method,
                        err or "no data")
        return _res("bzip2", "bz2", "application/x-bzip2", (_stream_end.good if err else limit) - off, "partial", method,
                    f"{err or 'stream does not end in the carvable range'}; {n} bytes decompressed")
    streams = 1
    while end < limit and r.read(end, 4)[:3] == b"BZh":
        e2, err2, n2, _ = _stream_end(r, end, limit, bz2.BZ2Decompressor())
        if e2 is None or err2:
            break
        end, n, streams = e2, n + n2, streams + 1
    return _res("bzip2", "bz2", "application/x-bzip2", end - off, "valid", method,
                f"{streams} stream(s), {n} bytes decompressed")


XZ_SIG = b"\xfd7zXZ\x00"


def carve_xz(r, off, limit, opts):
    h = r.read(off, 12)
    if len(h) < 12 or h[:6] != XZ_SIG or _crc32(h[6:8]) != struct.unpack("<I", h[8:12])[0]:
        return None
    method = "xz: stream end (decompressor, block / index checks) + footer magic"
    end, err, n, _ = _stream_end(r, off, limit, lzma.LZMADecompressor(format=lzma.FORMAT_XZ))
    if end is None:
        return _res("xz", "xz", "application/x-xz", (_stream_end.good if err else limit) - off if n else
                    min(limit, off + 512) - off,
                    "partial" if n else "invalid", method,
                    f"{err or 'stream does not end in the carvable range'}; {n} bytes decompressed")
    if r.read(end - 2, 2) != b"YZ":
        return _res("xz", "xz", "application/x-xz", end - off, "partial", method, "footer magic missing")
    return _res("xz", "xz", "application/x-xz", end - off, "valid", method, f"{n} bytes decompressed, checks OK")


# ============================================================================ CAB
def carve_cab(r, off, limit, opts):
    h = r.read(off, 36)
    if len(h) < 36 or h[:8] != b"MSCF\x00\x00\x00\x00":
        return None
    cb, _r2, coff, _r3, vmin, vmaj, nfold, nfiles, flags = struct.unpack("<IIIIBBHHH", h[8:32])
    method = "cab: cbCabinet + CFFOLDER / CFFILE walk"
    if vmaj != 1 or vmin != 3 or not 36 <= coff < cb or nfold == 0 or nfiles == 0 or cb > MAX_SIZE["cab"]:
        return None
    end = off + cb
    p = off + coff
    names = []
    for _ in range(min(nfiles, 65535)):
        fh = r.read(p, 16 + 256)
        if len(fh) < 17:
            break
        z = fh.find(b"\x00", 16)
        if z < 0:
            break
        nm = fh[16:z]
        if not nm or any(c < 0x20 for c in nm):
            break
        names.append(nm.decode("utf-8" if struct.unpack("<H", fh[14:16])[0] & 0x80 else "latin-1", "replace"))
        p += z + 1
    if len(names) != nfiles:
        return _res("cab", "cab", "application/vnd.ms-cab-compressed", min(end, limit) - off, "partial", method,
                    f"file table damaged after {len(names)} of {nfiles} entries")
    if end > limit:
        return _res("cab", "cab", "application/vnd.ms-cab-compressed", limit - off, "partial", method,
                    f"declared size {cb} exceeds the carvable range")
    return _res("cab", "cab", "application/vnd.ms-cab-compressed", cb, "valid", method,
                f"{nfold} folder(s), {nfiles} file(s): {', '.join(names[:5])}")


# ============================================================================ EVTX
EVTX_CHUNK = 65536


def _chunk_ok(c: bytes) -> tuple[bool, str]:
    if len(c) < 512 or c[:8] != b"ElfChnk\x00":
        return False, "no chunk signature"
    if _crc32(c[:120] + c[128:512]) != struct.unpack("<I", c[124:128])[0]:
        return False, "chunk header CRC mismatch"
    free = struct.unpack("<I", c[48:52])[0]
    if not 512 <= free <= EVTX_CHUNK or free > len(c):
        return False, "free-space offset out of range"
    if _crc32(c[512:free]) != struct.unpack("<I", c[52:56])[0]:
        return False, "event records CRC mismatch"
    return True, ""


def carve_evtx(r, off, limit, opts):
    h = r.read(off, 4096)
    if len(h) < 128 or h[:8] != b"ElfFile\x00":
        return None
    hsize, minor, major, bsize, nchunks = struct.unpack("<IHHHH", h[32:44])
    if hsize != 128 or major != 3 or bsize != 4096:
        return None
    method = "evtx: file header (CRC) + chunk count, every chunk CRC-checked"
    hdr_ok = _crc32(h[:120]) == struct.unpack("<I", h[124:128])[0]
    pos = off + 4096
    good = bad = 0
    while pos + EVTX_CHUNK <= limit and good + bad < 0xFFFF:
        c = r.read(pos, EVTX_CHUNK)
        if c[:8] != b"ElfChnk\x00":
            break
        ok, _why = _chunk_ok(c)
        good += ok
        bad += not ok
        pos += EVTX_CHUNK
    end = max(pos, off + 4096 + nchunks * EVTX_CHUNK) if good + bad >= nchunks else pos
    end = min(end, limit)
    det = f"{good} chunk(s) CRC-valid" + (f", {bad} damaged" if bad else "") + f" (header: {nchunks} chunks)"
    if not hdr_ok:
        det += "; file header CRC mismatch (log was not closed cleanly or damaged)"
    v = "valid" if good and not bad and good + bad >= nchunks else ("partial" if good else "invalid")
    if v == "partial" and good + bad < nchunks:
        det += "; fewer chunks than the header declares (truncated)"
    return _res("evtx", "evtx", "application/x-ms-evtx", end - off, v, method, det)


def carve_evtx_chunk(r, off, limit, opts):
    if limit - off < 512:
        return None
    c = r.read(off, min(EVTX_CHUNK, limit - off))
    if c[:8] != b"ElfChnk\x00":
        return None
    method = "evtx chunk: 64 KiB ElfChnk, header + records CRC"
    if _crc32(c[:120] + c[128:512]) != struct.unpack("<I", c[124:128])[0]:
        return _res("evtx_chunk", "evtx", "application/x-ms-evtx", min(512, len(c)), "invalid", method,
                    "chunk header CRC mismatch")
    first, last = struct.unpack("<QQ", c[24:40])
    if len(c) < EVTX_CHUNK:
        return _res("evtx_chunk", "evtx", "application/x-ms-evtx", len(c), "partial", method,
                    "chunk truncated by the end of the range")
    ok, why = _chunk_ok(c)
    return _res("evtx_chunk", "evtx", "application/x-ms-evtx", EVTX_CHUNK, "valid" if ok else "partial", method,
                f"orphan event-log chunk, record ids {first}-{last}" + ("" if ok else f"; {why}"))


# ============================================================================ registry
def _hbin_ok(b: bytes, expect_off: int | None) -> int:
    """Size of a hive bin whose cells walk exactly to its end, else 0."""
    if len(b) < 32 or b[:4] != b"hbin":
        return 0
    hoff, size = struct.unpack("<II", b[4:12])
    if size < 4096 or size % 4096 or size > 16 * MB or hoff % 4096 or (expect_off is not None and hoff != expect_off):
        return 0
    if len(b) < size:
        return 0
    p = 32
    while p < size:
        cs = struct.unpack("<i", b[p:p + 4])[0]
        n = abs(cs)
        if n < 8 or n % 8 or p + n > size:
            return 0
        p += n
    return size if p == size else 0


def carve_regf(r, off, limit, opts):
    h = r.read(off, 4096)
    if len(h) < 4096 or h[:4] != b"regf":
        return None
    major, _minor, _typ, fmt = struct.unpack("<IIII", h[20:36])
    size = struct.unpack("<I", h[40:44])[0]
    if major != 1 or fmt != 1 or size % 4096 or size > MAX_SIZE["regf"]:
        return None
    method = "registry hive: regf header (checksum) + hive bins data size, hive-bin chain + cell walk"
    xs = 0
    for (d,) in struct.iter_unpack("<I", h[:508]):
        xs ^= d
    ck_ok = xs == struct.unpack("<I", h[508:512])[0]
    pos = off + 4096
    hoff = 0
    while hoff < size and pos < limit:
        b = r.read(pos, 64 * KB)
        if b[:4] != b"hbin":
            break
        bs = struct.unpack("<I", b[8:12])[0]
        if bs > len(b):
            b = r.read(pos, bs)
        n = _hbin_ok(b, hoff)
        if not n:
            break
        pos += n
        hoff += n
    name = h[48:112].decode("utf-16-le", "replace").split("\x00")[0]
    det = f"{hoff} of {size} bytes of hive bins valid" + (f"; embedded name {name!r}" if name else "")
    if not ck_ok:
        det += "; header checksum mismatch"
    if hoff == 0:
        return _res("regf", "regf", "application/x-ms-registry", 4096, "invalid", method, det)
    v = "valid" if hoff >= size and ck_ok else "partial"
    return _res("regf", "regf", "application/x-ms-registry", pos - off, v, method, det)


def carve_hbin(r, off, limit, opts):
    b = r.read(off, 64 * KB)
    if b[:4] != b"hbin":
        return None
    first = struct.unpack("<I", b[4:8])[0]
    pos = off
    expect = first
    n = 0
    while pos < limit:
        b = r.read(pos, 64 * KB)
        if b[:4] != b"hbin":
            break
        bs = struct.unpack("<I", b[8:12])[0]
        if bs > len(b):
            b = r.read(pos, min(bs, 16 * MB))
        k = _hbin_ok(b, expect)
        if not k:
            break
        pos += k
        expect += k
        n += 1
    if n == 0:
        return None
    return _res("hbin", "hbin", "application/octet-stream", pos - off, "valid",
                "registry hive bins: hbin chain + cell walk (no regf header)",
                f"{n} orphan hive bin(s) = hive offsets {first}-{expect} of an unknown hive; every cell chain "
                f"checked; NOT a complete hive (no regf base block)")


# ============================================================================ LNK
LNK_HDR = b"L\x00\x00\x00\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46"


def carve_lnk(r, off, limit, opts):
    h = r.read(off, 76)
    if len(h) < 76 or h[:20] != LNK_HDR or h[66:76] != bytes(10):
        return None
    flags = struct.unpack("<I", h[20:24])[0]
    show = struct.unpack("<I", h[60:64])[0]
    times = struct.unpack("<QQQ", h[28:52])
    if show not in (1, 3, 7) or any(t and not _ft_ok(t) for t in times):
        return None
    method = "lnk: header CLSID + ID list / LinkInfo / strings / extra-data walk"
    p = off + 76
    try:
        if flags & 1:
            p += 2 + struct.unpack("<H", r.read(p, 2))[0]
        if flags & 2:
            n = struct.unpack("<I", r.read(p, 4))[0]
            if n < 28 or n > 64 * KB:
                raise ValueError("LinkInfo size")
            p += n
        for bit in (4, 8, 0x10, 0x20, 0x40):
            if flags & bit:
                c = struct.unpack("<H", r.read(p, 2))[0]
                p += 2 + c * (2 if flags & 0x80 else 1)
        nb = 0
        while p + 4 <= limit and nb < 64:
            sz = struct.unpack("<I", r.read(p, 4))[0]
            if sz < 4:
                p += 4
                break
            sig = struct.unpack("<I", r.read(p + 4, 4))[0]
            if not 0xA0000001 <= sig <= 0xA000000C or sz > 64 * KB:
                raise ValueError("extra data block")
            p += sz
            nb += 1
        else:
            raise ValueError("no terminal block")
    except (ValueError, struct.error) as e:
        return _res("lnk", "lnk", "application/x-ms-shortcut", min(limit, max(p, off + 76)) - off, "partial",
                    method, f"structure broken: {e}")
    if p > limit:
        return _res("lnk", "lnk", "application/x-ms-shortcut", limit - off, "partial", method, "truncated")
    det = "structure complete"
    try:
        from analyser.extract.parsers.windows import lnk as L
        res = L.lnk_result(r.read(off, p - off), "carved.lnk", 10)
        tgt = ((res or {}).get("meta") or {}).get("lnk_target") or ""
        if tgt:
            det += f"; target {str(tgt)[:120]}"
    except Exception:  # noqa: BLE001 - the parser is optional here
        pass
    return _res("lnk", "lnk", "application/x-ms-shortcut", p - off, "valid", method, det)


# ============================================================================ Prefetch
def _scca_ok(data: bytes) -> tuple[bool, str]:
    try:
        import pyscca
    except ImportError:
        return True, "structure only (libscca not available)"
    f = pyscca.file()
    try:
        f.open_file_object(io.BytesIO(data))
        exe = f.executable_filename or ""
        n = f.run_count
        f.close()
        return True, f"{exe}, run count {n}"
    except Exception as e:  # noqa: BLE001
        return False, f"libscca: {str(e)[:100]}"


def carve_prefetch(r, off, limit, opts):
    h = r.read(off, 84)
    if len(h) < 84 or h[4:8] != b"SCCA":
        return None
    ver, _sig, _u, size = struct.unpack("<I4sII", h[:16])
    if ver not in (17, 23, 26, 30, 31) or not 84 <= size <= 16 * MB:
        return None
    name = h[16:76].decode("utf-16-le", "replace").split("\x00")[0]
    if not name or "." not in name or any(not 32 <= ord(c) < 127 for c in name):
        return None                      # executable names are stored upper-case ASCII ("NOTEPAD.EXE")
    method = "prefetch: SCCA header file size + libscca parse"
    if off + size > limit:
        return _res("prefetch", "pf", "application/x-ms-prefetch", limit - off, "partial", method,
                    f"{name}: declared size {size} exceeds the carvable range")
    ok, det = _scca_ok(r.read(off, size))
    return _res("prefetch", "pf", "application/x-ms-prefetch", size, "valid" if ok else "partial", method,
                f"{name} (format {ver}); {det}")


def carve_prefetch_mam(r, off, limit, opts):
    h = r.read(off, 8)
    if len(h) < 8 or h[:4] != b"MAM\x04":
        return None
    usize = struct.unpack("<I", h[4:8])[0]
    if not 84 <= usize <= 16 * MB:
        return None
    method = "prefetch (Windows 10+ MAM / LZXPRESS-Huffman): shortest length that decompresses and parses"
    hi = min(limit, off + usize + 4096)
    ok, det = _scca_ok(r.read(off, hi - off))
    if not ok:
        return None
    lo = off + 8                      # invariant: lo fails, hi parses
    steps = 0
    while hi - lo > 1 and steps < 40:
        mid = (lo + hi) // 2
        if _scca_ok(r.read(off, mid - off))[0]:
            hi = mid
        else:
            lo = mid
        steps += 1
    return _res("prefetch", "pf", "application/x-ms-prefetch", hi - off, "valid", method,
                f"{det}; compressed size is not stored in MAM files: the end is the shortest length that "
                f"decompresses ({usize} bytes uncompressed)")


# ============================================================================ $I recycle-bin records
def carve_recycle_i(r, off, limit, opts):
    h = r.read(off, 544)
    if len(h) < 32:
        return None
    ver = h[0]
    if h[1:8] != bytes(7) or ver not in (1, 2):
        return None
    size, ft = struct.unpack("<QQ", h[8:24])
    if not _ft_ok(ft) or size > 1 << 44:
        return None
    if ver == 1:
        nm, total = h[24:544], 544
    else:
        nchars = struct.unpack("<I", h[24:28])[0]
        if not 4 <= nchars <= 32768:
            return None
        total = 28 + 2 * nchars
        nm = r.read(off + 28, 2 * nchars)
    try:
        name = nm.decode("utf-16-le").split("\x00")[0]
    except UnicodeDecodeError:
        return None
    if len(name) < 3 or not (name[1:3] == ":\\" or name.startswith("\\\\")) or any(ord(c) < 32 for c in name):
        return None
    if off + total > limit:
        return None
    return _res("recycle_i", "ri", "application/x-ms-recycle-i", total, "valid",
                "$I recycle-bin record: version + FILETIME + original path",
                f"$I v{ver}: {name} ({size} bytes) deleted (FILETIME {ft})")


# ============================================================================ SQLite WAL
def _wal_ck(data: bytes, s0: int, s1: int, big: bool):
    fmt = ">" if big else "<"
    n = len(data) // 8
    for x0, x1 in struct.iter_unpack(fmt + "II", data[:n * 8]):
        s0 = (s0 + x0 + s1) & 0xFFFFFFFF
        s1 = (s1 + x1 + s0) & 0xFFFFFFFF
    return s0, s1


def carve_wal(r, off, limit, opts):
    h = r.read(off, 32)
    if len(h) < 32:
        return None
    magic, ver, psz, _ck, salt1, salt2, c1, c2 = struct.unpack(">IIIIIIII", h)
    if magic not in (0x377F0682, 0x377F0683) or ver != 3007000:
        return None
    if psz == 1:
        psz = 65536
    if psz < 512 or psz > 65536 or psz & (psz - 1):
        return None
    big = bool(magic & 1)
    s0, s1 = _wal_ck(h[:24], 0, 0, big)
    method = "sqlite wal: header checksum + frame checksum chain (salts)"
    if (s0, s1) != (c1, c2):
        return _res("sqlite_wal", "sqlite-wal", "application/x-sqlite3-wal", 32, "invalid", method,
                    "WAL header checksum mismatch")
    pos = off + 32
    fsz = 24 + psz
    valid = commits = 0
    while pos + fsz <= limit:
        f = r.read(pos, fsz)
        pg, commit, fs1, fs2, k1, k2 = struct.unpack(">IIIIII", f[:24])
        if pg == 0 or fs1 != salt1 or fs2 != salt2:
            break
        a, b = _wal_ck(f[:8], s0, s1, big)
        a, b = _wal_ck(f[24:], a, b, big)
        if (a, b) != (k1, k2):
            break
        s0, s1 = a, b
        valid += 1
        commits += commit != 0
        pos += fsz
    end = pos
    stale = 0                      # frames of earlier WAL generations that follow: salt-1 is incremented at every
    gen = None                     # WAL reset, so an older generation has a smaller salt-1 (one pair per generation)
    while end + fsz <= limit and stale < 1_000_000:
        f = r.read(end, 24)
        pg, _c, fs1, fs2 = struct.unpack(">IIII", f[:16])
        if pg == 0 or pg > 1 << 31 or not (0 < (salt1 - fs1) & 0xFFFFFFFF < 65536):
            break
        if gen is not None and gen != (fs1, fs2) and fs1 >= gen[0]:
            break
        if not r.read(end + 24, psz).strip(b"\x00"):
            break
        gen = (fs1, fs2)
        stale += 1
        end += fsz
    return _res("sqlite_wal", "sqlite-wal", "application/x-sqlite3-wal", end - off, "valid", method,
                f"page size {psz}: {valid} valid frame(s), {commits} commit(s)"
                + (f", {stale} older frame(s) of earlier WAL generations kept" if stale else ""))


# ============================================================================ USN change-journal records
_USN_REASONS = 0x80FFFFFF


def usn_record_len(b: bytes, i: int = 0) -> int:
    """Length of a plausible USN_RECORD_V2 / V3 at b[i:], else 0."""
    if i + 64 > len(b):
        return 0
    rl, maj, mnr = struct.unpack_from("<IHH", b, i)
    if rl < 64 or rl > 1024 or rl % 8 or maj not in (2, 3) or mnr != 0 or i + rl > len(b):
        return 0
    if maj == 2:
        ts, reason, _src, _sec, _attr, nl, no = struct.unpack_from("<QIIIIHH", b, i + 32)
        if no != 60:
            return 0
    else:
        if rl < 80:
            return 0
        ts, reason, _src, _sec, _attr, nl, no = struct.unpack_from("<QIIIIHH", b, i + 48)
        if no != 76:
            return 0
    if not _ft_ok(ts) or not reason or reason & ~_USN_REASONS or not nl or nl % 2 or no + nl > rl:
        return 0
    try:
        nm = b[i + no:i + no + nl].decode("utf-16-le")
    except UnicodeDecodeError:
        return 0
    if any(ord(c) < 32 for c in nm):
        return 0
    return rl


def carve_usn(r, off, limit, opts):
    buf = r.read(off, min(limit - off, 4 * MB))
    if not usn_record_len(buf, 0):
        return None
    p = n = 0
    while p < len(buf):
        k = usn_record_len(buf, p)
        if k:
            p += k
            n += 1
            continue
        if p % 4096 and not buf[p:p + 8].strip(b"\x00"):     # zero padding up to the next 4 KiB page
            nxt = p + (-p % 4096)
            if buf[p:nxt].strip(b"\x00") or not usn_record_len(buf, nxt):
                break
            p = nxt
            continue
        break
    return _res("usn", "usn", "application/x-ntfs-usn", p, "valid",
                "usn: consecutive USN_RECORD_V2/V3 (length, version, FILETIME, name checks)",
                f"{n} orphan USN change-journal record(s)")


# ============================================================================ registry of this module
MAX_SIZE.update({"rar": 4 * GB, "7z": 4 * GB, "gzip": 1 * GB, "bzip2": 1 * GB, "xz": 1 * GB, "cab": 2 * GB,
                 "evtx": 1 * GB, "evtx_chunk": EVTX_CHUNK, "regf": 512 * MB, "hbin": 256 * MB, "lnk": 1 * MB,
                 "prefetch": 16 * MB, "recycle_i": 70 * KB, "sqlite_wal": 512 * MB, "usn": 4 * MB})

SIGNATURES = [
    ("rar", RAR5_SIG, carve_rar5),
    ("rar", RAR4_SIG, carve_rar4),
    ("7z", SEVENZ_SIG, carve_7z),
    ("gzip", b"\x1f\x8b\x08", carve_gzip),
    ("bzip2", b"BZh", carve_bzip2),
    ("xz", XZ_SIG, carve_xz),
    ("cab", b"MSCF\x00\x00\x00\x00", carve_cab),
    ("evtx", b"ElfFile\x00", carve_evtx),
    ("evtx_chunk", b"ElfChnk\x00", carve_evtx_chunk),
    ("regf", b"regf", carve_regf),
    ("hbin", b"hbin", carve_hbin),
    ("lnk", LNK_HDR, carve_lnk),
    ("prefetch", b"SCCA", carve_prefetch, 4),
    ("prefetch", b"MAM\x04", carve_prefetch_mam),
    ("recycle_i", b"\x01\x00\x00\x00\x00\x00\x00\x00", carve_recycle_i),
    ("recycle_i", b"\x02\x00\x00\x00\x00\x00\x00\x00", carve_recycle_i),
    ("sqlite_wal", b"\x37\x7f\x06\x82", carve_wal),
    ("sqlite_wal", b"\x37\x7f\x06\x83", carve_wal),
    ("usn", b"\x02\x00\x00\x00", carve_usn, 4),
    ("usn", b"\x03\x00\x00\x00", carve_usn, 4),
]
ALL_TYPES = ("rar", "7z", "gzip", "bzip2", "xz", "cab", "evtx", "evtx_chunk", "regf", "hbin", "lnk", "prefetch",
             "recycle_i", "sqlite_wal", "usn")
DEFAULT_TYPES = ALL_TYPES
TYPE_INFO = {
    "rar": {"label": "RAR archive", "group": "Archives"}, "7z": {"label": "7-Zip archive", "group": "Archives"},
    "gzip": {"label": "GZIP", "group": "Archives"}, "bzip2": {"label": "BZIP2", "group": "Archives"},
    "xz": {"label": "XZ", "group": "Archives"}, "cab": {"label": "Windows cabinet (CAB)", "group": "Archives"},
    "evtx": {"label": "Windows event log (EVTX)", "group": "System"},
    "evtx_chunk": {"label": "Event log chunk (orphan)", "group": "System"},
    "regf": {"label": "Registry hive", "group": "System"},
    "hbin": {"label": "Registry hive bins (orphan)", "group": "System"},
    "lnk": {"label": "Shortcut (LNK)", "group": "System"}, "prefetch": {"label": "Prefetch", "group": "System"},
    "recycle_i": {"label": "Recycle bin $I record", "group": "System"},
    "sqlite_wal": {"label": "SQLite WAL", "group": "System"},
    "usn": {"label": "USN journal records (orphan)", "group": "System"},
}
