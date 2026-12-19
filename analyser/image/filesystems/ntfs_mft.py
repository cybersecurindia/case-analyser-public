"""Fast NTFS listing from sequential reads of $MFT (the default NTFS walk; ``CA_NTFS_WALK=libfsntfs`` restores the
directory-by-directory libfsntfs walk).

Why: the libfsntfs walk visits the directory tree folder by folder. Every directory index and every MFT entry is a
small random read; on a compressed E01 each random read decompresses a whole chunk, so a large volume lists at a few
hundred entries per second. Here the MFT is read front to back in large blocks (default 16 MiB), each 1 KiB record
is fixed up and parsed in Python, and the directory tree is rebuilt from the $FILE_NAME parent references.

Output contract: :class:`MftWalker` yields the SAME :class:`FileEntry` objects (path, name, times incl. fn_*, ids,
attributes, owner SID, streams, resident flag, notes, '(deleted #id)' suffixes, '[Orphaned files]') as the libfsntfs
walk in ntfs.py. Only the ORDER differs: allocated folders first (parent before child), then allocated files in MFT
order, then deleted entries in exactly the order ntfs.py uses. Equivalence is tested entry for entry
(tests/test_ntfs_mft.py, docs/validation/ntfs-mft-walk.md).

Safety nets: any record this parser does not fully understand (fixup mismatch, malformed attribute, missing
$STANDARD_INFORMATION, attribute list it cannot resolve, undecodable name) is built with libfsntfs instead (per-record
fallback); any failure before the first entry is yielded switches the whole volume to the libfsntfs walk; a failure
mid-walk finishes with the libfsntfs walk, skipping paths already emitted. Read-only: nothing is written anywhere.
"""
from __future__ import annotations

import array
import bisect
import logging
import os
import queue
import struct
import threading
import time
from collections import OrderedDict
from typing import Callable, Iterator

from ..volumes import filetime
from . import ORPHAN_DIR, FileEntry, empty_times

log = logging.getLogger(__name__)

ROOT = 5
_REF_MASK = (1 << 48) - 1
DUP_FILE_NAME_INDEX_PRESENT = 0x10000000
BLOCK_BYTES = 16 << 20          # one $MFT read (the EWF layer turns this into sequential chunk reads)

AT_SI, AT_ATTRLIST, AT_FN, AT_SD, AT_DATA, AT_INDEX_ROOT, AT_REPARSE = 0x10, 0x20, 0x30, 0x50, 0x80, 0x90, 0xC0
_END = 0xFFFFFFFF
_RANK = {1: 3, 3: 3, 0: 2, 2: 1}

_HDR = struct.Struct("<4sHHQHHHHIIQH")      # sig usa_ofs usa_cnt lsn seq links attr_off flags used alloc base next_id
_AH = struct.Struct("<IIBBHHH")             # type len nonres name_len name_off flags id
_RES = struct.Struct("<IH")                 # value_len value_off (at +16)
_NONRES = struct.Struct("<QQH")             # lowest_vcn highest_vcn runlist_off (at +16)
_SIZES = struct.Struct("<QQQ")              # allocated data initialized (at +40)
_SI = struct.Struct("<QQQQI")               # created modified mft_changed accessed attributes
_FN = struct.Struct("<QQQQQ")               # parent created modified mft_changed accessed (then sizes/flags)
_U32 = struct.Struct("<I")
_U16 = struct.Struct("<H")
_U64 = struct.Struct("<Q")


HOOK_MARK = "_mft_walk_hook"     # set on exceptions raised by the caller's progress hook (never a parse failure)


def from_progress_hook(ex: BaseException) -> bool:
    """True for an exception raised by MftWalker.on_progress (e.g. the ingest's Cancelled): it must propagate and
    must never trigger the libfsntfs fallback."""
    return bool(getattr(ex, HOOK_MARK, False))


class MftParseError(Exception):
    """A record (or the $MFT itself) could not be parsed; callers fall back to libfsntfs."""


def walk_mode() -> str:
    """'mft' (default) or 'libfsntfs' (CA_NTFS_WALK=libfsntfs)."""
    v = (os.environ.get("CA_NTFS_WALK") or "mft").strip().lower()
    return "libfsntfs" if v in ("libfsntfs", "legacy", "old", "tree") else "mft"


# ---------------------------------------------------------------------------------------------- record parsing
class MftRecord:
    """One parsed MFT record (base record merged with its extension records when it has an attribute list).

    ``fns``: [(parent_ref, created, modified, mft_changed, accessed, namespace, name)] in attribute order.
    ``si``: (created, modified, mft_changed, accessed, file_attributes, security_id|None) or None.
    ``data``: (size, nonresident, n_runs) of the unnamed $DATA or None. ``ads``: named $DATA names (order kept).
    ``fallback``: reason the record must be built with libfsntfs (None = parsed fully here)."""

    __slots__ = ("mft", "seq", "in_use", "dir_flag", "base_ref", "si", "fns", "has_i30", "data", "ads", "sd",
                 "reparse", "attrlist", "fallback", "valid")

    def __init__(self, mft: int):
        self.mft = mft
        self.seq = 0
        self.in_use = False
        self.dir_flag = False
        self.base_ref = 0
        self.si = None
        self.fns: list = []
        self.has_i30 = False
        self.data = None
        self.ads: list = []
        self.sd = None
        self.reparse = None
        self.attrlist = None
        self.fallback = None
        self.valid = False

    @property
    def flags(self):
        return self.si[4] if self.si else None

    @property
    def is_dir(self) -> bool:
        f = self.si[4] if self.si else None
        return self.has_i30 or bool(f and f & DUP_FILE_NAME_INDEX_PRESENT)

    def best_fn(self, prefer_parent: int | None = None):
        """Same choice as NtfsFileSystem._fn_attr: Win32/Win32&DOS > POSIX > DOS; parent preference first."""
        best, best_rank = None, -1
        for fn in self.fns:
            rank = _RANK.get(fn[5], 0)
            if prefer_parent is not None and (fn[0] & _REF_MASK) == prefer_parent:
                rank += 10
            if rank > best_rank:
                best, best_rank = fn, rank
        return best


def apply_fixups(buf: bytearray, rec_size: int, sector: int = 512) -> bool:
    """Apply the update sequence array in place; False on a mismatch (torn / corrupt record)."""
    usa_ofs, usa_cnt = struct.unpack_from("<HH", buf, 4)
    if usa_cnt < 2 or usa_ofs + 2 * usa_cnt > rec_size or (usa_cnt - 1) * sector > rec_size:
        return False
    usn = buf[usa_ofs:usa_ofs + 2]
    ok = True
    for i in range(1, usa_cnt):
        p = i * sector - 2
        if buf[p:p + 2] != usn:
            ok = False
        buf[p:p + 2] = buf[usa_ofs + 2 * i:usa_ofs + 2 * i + 2]
    return ok


def count_runs(buf, off: int, end: int) -> int:
    n = 0
    while off < end:
        h = buf[off]
        if h == 0:
            break
        off += 1 + (h & 0x0F) + (h >> 4)
        n += 1
    return n


def decode_runs(buf, off: int, end: int) -> list[tuple[int, int | None]]:
    """[(length_in_clusters, lcn or None for sparse)] from a mapping-pairs array."""
    runs = []
    lcn = 0
    while off < end:
        h = buf[off]
        if h == 0:
            break
        ln_sz, off_sz = h & 0x0F, h >> 4
        off += 1
        if ln_sz == 0 or off + ln_sz + off_sz > end:
            raise MftParseError("malformed data run")
        length = int.from_bytes(buf[off:off + ln_sz], "little")
        off += ln_sz
        if off_sz:
            lcn += int.from_bytes(buf[off:off + off_sz], "little", signed=True)
            off += off_sz
            runs.append((length, lcn))
        else:
            runs.append((length, None))
    return runs


def _iter_attrs(buf, rec_size: int):
    """(type, name, nonresident, attr_id, offset, length) of each attribute header in a fixed-up record."""
    off = _U16.unpack_from(buf, 20)[0]
    used = min(_U32.unpack_from(buf, 24)[0], rec_size)
    while off + 8 <= used:
        atype = _U32.unpack_from(buf, off)[0]
        if atype == _END:
            return
        _t, alen, nonres, nlen, noff, _fl, aid = _AH.unpack_from(buf, off)
        if alen < 16 or off + alen > used or alen & 7:
            raise MftParseError(f"malformed attribute at offset {off}")
        if nlen:
            if noff + 2 * nlen > alen:
                raise MftParseError("attribute name out of bounds")
            name = buf[off + noff:off + noff + 2 * nlen].decode("utf-16-le")
        else:
            name = ""
        yield atype, name, nonres, aid, off, alen
        off += alen
    raise MftParseError("attribute list not terminated")


def _resident_value(buf, off: int, alen: int) -> bytes:
    vlen, voff = _RES.unpack_from(buf, off + 16)
    if voff + vlen > alen:
        raise MftParseError("resident value out of bounds")
    return bytes(buf[off + voff:off + voff + vlen])


def parse_header(buf, rec: MftRecord) -> bool:
    """Fill header fields; False for an empty / non-FILE record (treated as never used)."""
    if buf[0:4] != b"FILE":
        return False
    (_s, _uo, _uc, _lsn, seq, _links, _aoff, flags, _used, _alloc, base, _nid) = _HDR.unpack_from(buf, 0)
    rec.seq = seq
    rec.in_use = bool(flags & 1)
    rec.dir_flag = bool(flags & 2)
    rec.base_ref = base
    rec.valid = True
    return True


def interpret(rec: MftRecord, attrs) -> None:
    """Interpret attributes [(type, name, nonres, buf, off, alen)] in order (one record or a merged set)."""
    seen_ads = set()
    data_seen = False
    for atype, name, nonres, buf, off, alen in attrs:
        if atype == AT_SI:
            if rec.si is None:
                if nonres:
                    raise MftParseError("non-resident $STANDARD_INFORMATION")
                v = _resident_value(buf, off, alen)
                if len(v) < 36:
                    raise MftParseError("short $STANDARD_INFORMATION")
                c, m, ch, a, fa = _SI.unpack_from(v, 0)
                sid = _U32.unpack_from(v, 52)[0] if len(v) >= 72 else None
                rec.si = (c, m, ch, a, fa, sid)
        elif atype == AT_FN:
            if nonres:
                raise MftParseError("non-resident $FILE_NAME")
            v = _resident_value(buf, off, alen)
            if len(v) < 66:
                raise MftParseError("short $FILE_NAME")
            parent, c, m, ch, a = _FN.unpack_from(v, 0)
            nlen, ns = v[64], v[65]
            if 66 + 2 * nlen > len(v):
                raise MftParseError("$FILE_NAME name out of bounds")
            fname = v[66:66 + 2 * nlen].decode("utf-16-le")     # strict: odd surrogates -> libfsntfs fallback
            rec.fns.append((parent, c, m, ch, a, ns, fname))
        elif atype == AT_DATA:
            if name:
                if name not in seen_ads:
                    seen_ads.add(name)
                    rec.ads.append(name)
                continue
            if not nonres:
                if data_seen:
                    continue
                vlen = _RES.unpack_from(buf, off + 16)[0]
                rec.data = (vlen, False, 0)
                data_seen = True
                continue
            lowest, _hi, rl_off = _NONRES.unpack_from(buf, off + 16)
            nruns = count_runs(buf, off + rl_off, off + alen)
            if lowest == 0 and not data_seen:
                size = _SIZES.unpack_from(buf, off + 40)[1]
                rec.data = (size, True, nruns)
                data_seen = True
            elif rec.data is not None and rec.data[1]:
                rec.data = (rec.data[0], True, rec.data[2] + nruns)
            elif not data_seen:      # a later segment seen before the first one: let libfsntfs decide
                raise MftParseError("$DATA segments out of order")
        elif atype == AT_INDEX_ROOT:
            if name == "$I30":
                rec.has_i30 = True
        elif atype == AT_SD:
            if rec.sd is None:
                if nonres:
                    _lo, _hi, rl_off = _NONRES.unpack_from(buf, off + 16)
                    size = _SIZES.unpack_from(buf, off + 40)[1]
                    rec.sd = (size, decode_runs(buf, off + rl_off, off + alen))
                else:
                    rec.sd = _resident_value(buf, off, alen)
        elif atype == AT_REPARSE:
            if rec.reparse is None:
                if nonres:
                    raise MftParseError("non-resident $REPARSE_POINT")
                rec.reparse = _resident_value(buf, off, alen)
        elif atype == AT_ATTRLIST:
            if rec.attrlist is None:
                if nonres:
                    _lo, _hi, rl_off = _NONRES.unpack_from(buf, off + 16)
                    size = _SIZES.unpack_from(buf, off + 40)[1]
                    rec.attrlist = (size, decode_runs(buf, off + rl_off, off + alen))
                else:
                    rec.attrlist = _resident_value(buf, off, alen)


def parse_record(raw, mft: int, rec_size: int, light: bool = False) -> MftRecord:
    """Parse one raw record (fixups applied here). Never raises: problems are recorded in ``rec.fallback``.
    ``light``: header, $STANDARD_INFORMATION, $FILE_NAME and $I30 only (tree building)."""
    rec = MftRecord(mft)
    buf = bytearray(raw)
    if not parse_header(buf, rec):
        return rec
    if not apply_fixups(buf, rec_size):
        rec.fallback = "fixup mismatch"
        return rec
    try:
        attrs = []
        for atype, name, nonres, _aid, off, alen in _iter_attrs(buf, rec_size):
            if light and atype not in (AT_SI, AT_FN, AT_INDEX_ROOT, AT_ATTRLIST):
                continue
            attrs.append((atype, name, nonres, buf, off, alen))
        interpret(rec, attrs)
    except (MftParseError, struct.error, UnicodeDecodeError, IndexError, ValueError) as e:
        rec.fallback = f"parse: {e}"
    return rec


def record_attrs(raw, rec_size: int) -> tuple[MftRecord, list]:
    """(header record, raw attribute tuples) for merging extension records into their base."""
    rec = MftRecord(-1)
    buf = bytearray(raw)
    if not parse_header(buf, rec) or not apply_fixups(buf, rec_size):
        raise MftParseError("bad extension record")
    return rec, [(t, n, nr, aid, buf, off, alen) for t, n, nr, aid, off, alen in _iter_attrs(buf, rec_size)]


def parse_attrlist(v: bytes) -> list[tuple[int, str, int, int, int]]:
    """[(type, name, lowest_vcn, segment_ref, attr_id)] from a resident $ATTRIBUTE_LIST value."""
    out = []
    off = 0
    while off + 26 <= len(v):
        atype, elen, nlen, noff = struct.unpack_from("<IHBB", v, off)
        if elen < 26 or off + elen > len(v):
            raise MftParseError("malformed attribute list")
        lvcn, seg, aid = struct.unpack_from("<QQH", v, off + 8)
        name = v[off + noff:off + noff + 2 * nlen].decode("utf-16-le") if nlen else ""
        out.append((atype, name, lvcn, seg, aid))
        off += elen
    return out


# ---------------------------------------------------------------------------------------------- $MFT reading
class MftLayout:
    """Where the $MFT lives: record size, cluster size, its data runs and record count (from the boot sector and
    record 0; record 0's attribute list is followed when the $MFT is so fragmented that its runs spill over)."""

    def __init__(self, read_at: Callable[[int, int], bytes], prefetch: bool = True):
        self.read_at = read_at
        self.prefetch = prefetch
        boot = read_at(0, 512)
        if len(boot) < 512 or boot[3:11] != b"NTFS    ":
            raise MftParseError("not an NTFS boot sector")
        bps = _U16.unpack_from(boot, 11)[0]
        spc = boot[13]
        if spc > 0x80:                      # 2^(256-x) sectors per cluster (large clusters)
            spc = 1 << (256 - spc)
        self.cluster_size = bps * spc
        if not self.cluster_size or self.cluster_size & (self.cluster_size - 1):
            raise MftParseError("bad cluster size")
        self.mft_lcn = _U64.unpack_from(boot, 48)[0]
        c = struct.unpack_from("<b", boot, 64)[0]
        self.rec_size = (1 << -c) if c < 0 else c * self.cluster_size
        if self.rec_size < 256 or self.rec_size > 65536:
            raise MftParseError("bad MFT record size")
        raw0 = read_at(self.mft_lcn * self.cluster_size, self.rec_size)
        rec0, attrs = record_attrs(raw0, self.rec_size)
        self.runs: list[tuple[int, int | None]] = []
        self.data_size = None
        segs = []                                     # (lowest_vcn, runs)
        alist = None
        for t, n, nr, _aid, buf, off, alen in attrs:
            if t == AT_DATA and not n and nr:
                lowest, _hi, rl = _NONRES.unpack_from(buf, off + 16)
                if lowest == 0:
                    self.data_size = _SIZES.unpack_from(buf, off + 40)[1]
                segs.append((lowest, decode_runs(buf, off + rl, off + alen)))
            elif t == AT_ATTRLIST:
                if nr:
                    raise MftParseError("$MFT has a non-resident attribute list")
                alist = _resident_value(buf, off, alen)
        if alist is not None:
            self.runs = [r for _l, rs in sorted(segs) for r in rs]
            for atype, name, lvcn, seg, _aid in parse_attrlist(alist):
                if atype != AT_DATA or name or (seg & _REF_MASK) == 0:
                    continue
                rec, eattrs = record_attrs(self.record_raw(seg & _REF_MASK), self.rec_size)
                for t, n, nr, _aid, buf, off, alen in eattrs:
                    if t == AT_DATA and not n and nr:
                        lowest, _hi, rl = _NONRES.unpack_from(buf, off + 16)
                        if lowest == 0 and self.data_size is None:
                            self.data_size = _SIZES.unpack_from(buf, off + 40)[1]
                        if all(lv != lowest for lv, _r in segs):
                            segs.append((lowest, decode_runs(buf, off + rl, off + alen)))
                self.runs = [r for _l, rs in sorted(segs) for r in rs]
        self.runs = [r for _l, rs in sorted(segs) for r in rs]
        if self.data_size is None or not self.runs:
            raise MftParseError("$MFT data attribute not found")
        self.n_records = self.data_size // self.rec_size
        if sum(n for n, _ in self.runs) * self.cluster_size < self.data_size:
            raise MftParseError("$MFT data runs shorter than its size")

    def _extents(self, start: int, length: int) -> Iterator[tuple[int | None, int]]:
        """(volume offset or None for sparse, length) covering $MFT bytes [start, start+length)."""
        cs = self.cluster_size
        pos = 0
        end = start + length
        for n, lcn in self.runs:
            rb = n * cs
            if pos + rb > start and pos < end:
                s = max(start, pos)
                e = min(end, pos + rb)
                yield (None if lcn is None else lcn * cs + (s - pos)), e - s
            pos += rb
            if pos >= end:
                break

    def read_mft(self, start: int, length: int) -> bytes:
        parts = []
        for voff, ln in self._extents(start, length):
            if voff is None:
                parts.append(bytes(ln))
            else:
                b = self.read_at(voff, ln)
                if len(b) < ln:
                    b = b + bytes(ln - len(b))
                parts.append(b)
        return b"".join(parts)

    def record_raw(self, i: int) -> bytes:
        return self.read_mft(i * self.rec_size, self.rec_size)

    def blocks(self, block_bytes: int = BLOCK_BYTES, first: int = 0,
               last: int | None = None) -> Iterator[tuple[int, bytes]]:
        """(first record number, raw bytes of whole records) for records [first, last), sequentially."""
        rs = self.rec_size
        per = max(1, block_bytes // rs)
        last = self.n_records if last is None else min(last, self.n_records)
        spans = []
        i = first
        while i < last:
            n = min(per, last - i)
            spans.append((i, n))
            i += n
        if not self.prefetch or len(spans) < 2:
            for i, n in spans:
                yield i, self.read_mft(i * rs, n * rs)
            return
        # read-ahead: the next block is read (E01: decompressed, GIL released by libewf) while this one is parsed
        q: queue.Queue = queue.Queue(maxsize=2)
        stop = threading.Event()

        def reader():
            try:
                for i, n in spans:
                    if stop.is_set():
                        return
                    q.put((i, self.read_mft(i * rs, n * rs)))
                q.put(None)
            except BaseException as e:  # noqa: BLE001 - re-raised in the consumer
                q.put(e)
        t = threading.Thread(target=reader, name="mft-readahead", daemon=True)
        t.start()
        try:
            while True:
                item = q.get()
                if item is None:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            stop.set()
            while t.is_alive():                 # unblock a reader waiting on a full queue
                try:
                    q.get(timeout=0.05)
                except queue.Empty:
                    pass


def iter_mft(volume_reader, fs_info: dict | None = None, *, light: bool = False,
             block_bytes: int = BLOCK_BYTES) -> Iterator[MftRecord]:
    """Every MFT record in MFT order from one sequential pass over $MFT (``volume_reader``: anything with
    ``read_at(offset, size)`` or ``read(offset, size)`` over the volume). Records needing libfsntfs are yielded
    with ``fallback`` set; extension records are yielded as they are (``base_ref`` != 0), not merged."""
    read_at = getattr(volume_reader, "read_at", None) or volume_reader.read
    lay = MftLayout(read_at)
    if fs_info is not None:
        fs_info.update({"mft_records": lay.n_records, "mft_record_size": lay.rec_size,
                        "cluster_size": lay.cluster_size})
    rs = lay.rec_size
    for first, blob in lay.blocks(block_bytes):
        mv = memoryview(blob)
        for k in range(len(blob) // rs):
            yield parse_record(mv[k * rs:(k + 1) * rs], first + k, rs, light=light)


# ---------------------------------------------------------------------------------------------- security / reparse
def sd_hash(sd: bytes) -> int:
    """NTFS security-descriptor hash ($SDS / $SDH): rotate left 3 and add, over little-endian 32-bit words."""
    h = 0
    for (w,) in struct.iter_unpack("<I", sd[:len(sd) & ~3]):
        h = ((((h << 3) | (h >> 29)) & 0xFFFFFFFF) + w) & 0xFFFFFFFF
    return h


def _sds_owner_map(data: bytes) -> dict[int, bytes]:
    """security_id -> self-relative security descriptor, scanning $Secure:$SDS (primary and mirror copies)."""
    out: dict[int, bytes] = {}
    block = 0x40000
    n = len(data)
    base = 0
    while base < n:
        off = base
        end = min(n, base + block)
        while off + 20 <= end:
            h, sid, eoff, elen = struct.unpack_from("<IIQI", data, off)
            if elen < 20 or eoff != off or off + elen > end:
                break
            if sid not in out:
                sd = data[off + 20:off + elen]
                if sd_hash(sd) == h:             # integrity check: never attribute a damaged descriptor
                    out[sid] = sd
            off += (elen + 15) & ~15
        base += block
    return out


def reparse_link_target(v: bytes | None) -> str | None:
    """Substitute name of a symbolic-link reparse point (what libfsntfs reports as symbolic_link_target)."""
    if not v or len(v) < 8:
        return None
    tag = _U32.unpack_from(v, 0)[0]
    if tag != 0xA000000C:              # libfsntfs reports symbolic links only (not junctions / mount points)
        return None
    d = v[8:]
    if len(d) < 8:
        return None
    soff, slen, _poff, _plen = struct.unpack_from("<HHHH", d, 0)
    pb = 12
    s = d[pb + soff:pb + soff + slen]
    if len(s) != slen:
        return None
    return s.decode("utf-16-le", "replace")


class _KeySet:
    """Compact set of 64-bit hashes: appended during the walk, sorted once, then bisected (8 bytes per entry
    instead of ~60 for a Python set of ints; matters at millions of entries)."""

    def __init__(self):
        self._a = array.array("q")
        self._sorted = True

    def add(self, k: int) -> None:
        self._a.append(k)
        self._sorted = False

    def __contains__(self, k: int) -> bool:
        if not self._sorted:
            self._a = array.array("q", sorted(self._a))
            self._sorted = True
        a = self._a
        i = bisect.bisect_left(a, k)
        return i < len(a) and a[i] == k


# ---------------------------------------------------------------------------------------------- the walk
F_INUSE, F_DIR, F_FN, F_BASE, F_FALLBACK, F_VALID = 1, 2, 4, 8, 16, 32


class MftWalker:
    """Builds the libfsntfs-equivalent listing from MFT records. Owned by an NtfsFileSystem (``fs``)."""

    def __init__(self, fs, block_bytes: int = BLOCK_BYTES, raw_cache_bytes: int = 32 << 20):
        self.fs = fs
        self.block_bytes = block_bytes
        self.raw_cache_bytes = raw_cache_bytes
        self.stats: dict = {}
        self.progress = {"phase": "", "records": 0, "total": 0, "entries": 0}
        # optional caller hook fn(progress dict), called after each block of the sequential passes and during the
        # phases that yield no entries (pass 1 reads the whole $MFT before the first entry). Whatever it raises
        # (e.g. the ingest's Cancelled) is marked with HOOK_MARK and propagates; NtfsFileSystem.walk re-raises it
        # instead of falling back to the libfsntfs walk.
        self.on_progress: Callable[[dict], None] | None = None

    def _tick(self) -> None:
        cb = self.on_progress
        if cb is None:
            return
        try:
            cb(dict(self.progress))
        except BaseException as ex:  # noqa: BLE001 - marked and re-raised: never a reason for the fallback
            try:
                setattr(ex, HOOK_MARK, True)
            except (AttributeError, TypeError):
                pass
            raise

    # -- reading
    def _read_at(self, off: int, n: int) -> bytes:
        with self.fs.lock:
            return self.fs.volume.source.read_at(off, n)

    def _rec_from_lib(self, i: int, reason: str) -> MftRecord:
        """Structural fields of a record via libfsntfs (records this parser does not fully understand)."""
        rec = MftRecord(i)
        rec.fallback = reason
        fb = self.stats.setdefault("libfsntfs_records", {})
        key = reason.split(":")[0]
        fb[key] = fb.get(key, 0) + 1
        try:
            with self.fs.lock:
                e = self.fs.v.get_file_entry(i)
                rec.valid = True
                rec.seq = e.file_reference >> 48
                rec.in_use = bool(e.is_allocated())
                rec.base_ref = e.base_record_file_reference
                fl = e.file_attribute_flags
                rec.si = None if fl is None else (0, 0, 0, 0, fl, None)
                try:
                    rec.has_i30 = bool(e.has_directory_entries_index())
                except (IOError, OSError):
                    rec.has_i30 = False
                for k in range(e.number_of_attributes):
                    try:
                        a = e.get_attribute(k)
                    except (IOError, OSError):
                        continue
                    if a.attribute_type == AT_FN:
                        rec.fns.append((a.parent_file_reference, 0, 0, 0, 0, a.name_space, a.name))
        except (IOError, OSError) as ex:
            rec.valid = False
            rec.fallback = f"{reason}; libfsntfs: {ex}"
        return rec

    # -- merged records
    def _merge(self, rec: MftRecord, raw, rs: int) -> MftRecord:
        """Re-parse a base record that has an attribute list together with its extension records."""
        if rec.attrlist is None or not rec.in_use:
            return self._rec_from_lib(rec.mft, "attribute list")
        try:
            al = rec.attrlist
            if isinstance(al, tuple):                # non-resident list: read its clusters
                size, runs = al
                cs = self.lay.cluster_size
                if size > (16 << 20) or any(lcn is None for _n, lcn in runs):
                    return self._rec_from_lib(rec.mft, "attribute list: unusual non-resident list")
                al = b"".join(self._read_at(lcn * cs, n * cs) for n, lcn in runs)[:size]
                if len(al) < size:
                    return self._rec_from_lib(rec.mft, "attribute list: short read")
            entries = parse_attrlist(al)
            hdr, battrs = record_attrs(raw, rs)
            segs = {rec.mft: battrs}
            for _t, _n, _l, seg, _aid in entries:
                m = seg & _REF_MASK
                if m in segs:
                    continue
                got = self._ext.get(m)
                if got is None or got[0] != (seg >> 48) or (got[1] & _REF_MASK) != rec.mft:
                    return self._rec_from_lib(rec.mft, "attribute list: extension record missing")
                segs[m] = record_attrs(got[2], rs)[1]
            ordered = []
            used = set()
            for atype, name, _lv, seg, aid in entries:
                m = seg & _REF_MASK
                for t, n, nr, a_id, buf, off, alen in segs[m]:
                    if t == atype and a_id == aid and n == name and (m, off) not in used:
                        used.add((m, off))
                        ordered.append((t, n, nr, buf, off, alen))
                        break
                else:
                    return self._rec_from_lib(rec.mft, "attribute list: attribute not found")
            out = MftRecord(rec.mft)
            parse_header(bytearray(raw[:48]), out)
            interpret(out, ordered)
            return out
        except (MftParseError, struct.error, UnicodeDecodeError, IndexError, ValueError) as e:
            return self._rec_from_lib(rec.mft, f"attribute list: {e}")

    def _full(self, i: int, raw, rs: int) -> MftRecord:
        rec = parse_record(raw, i, rs)
        if rec.fallback is not None:
            return self._rec_from_lib(i, rec.fallback)
        if rec.attrlist is not None:
            rec = self._merge(rec, raw, rs)          # libfsntfs record when the list cannot be resolved here
        if rec.fallback is None and rec.valid and rec.fns and rec.si is None:
            rec = self._rec_from_lib(i, "no $STANDARD_INFORMATION")
        return rec

    # -- metadata helpers
    def _load_upcase(self) -> None:
        self._up = None
        try:
            with self.fs.lock:
                e = self.fs.v.get_file_entry(10)
                d = e.read_buffer_at_offset(e.get_size(), 0)
            if len(d) == 131072:
                tbl = struct.unpack("<65536H", d)
                self._up = {i: u for i, u in enumerate(tbl) if u != i and not 0xD800 <= u < 0xE000}
        except Exception as ex:  # noqa: BLE001
            log.debug("NTFS $UpCase unreadable (%s); using str.upper()", ex)

    def _ukey(self, path: str) -> int:
        """Case-insensitive key as NTFS compares names ($UpCase; for ASCII that is exactly a-z -> A-Z)."""
        if path.isascii():
            return hash(path.upper())
        if self._up is not None:
            return hash(path.translate(self._up))
        return hash("".join(c.upper() if len(c.upper()) == 1 else c for c in path))

    def _load_sds(self) -> None:
        self._sds: dict[int, bytes] = {}
        self._sid_cache: dict[int, str | None] = {}
        self._sd_cache: dict[bytes, str | None] = {}
        try:
            with self.fs.lock:
                e = self.fs.v.get_file_entry(9)
                s = e.get_alternate_data_stream_by_name("$SDS")
                size = s.get_size() if s is not None else 0
            parts = []
            off = 0
            while off < size:
                with self.fs.lock:
                    b = s.read_buffer_at_offset(min(8 << 20, size - off), off)
                if not b:
                    break
                parts.append(b)
                off += len(b)
            self._sds = _sds_owner_map(b"".join(parts))
        except Exception as ex:  # noqa: BLE001
            log.debug("NTFS $Secure:$SDS unreadable (%s)", ex)

    def _owner(self, rec: MftRecord):
        from .ntfs import sid_to_str
        if rec.sd is not None:
            sd = rec.sd
            if isinstance(sd, tuple):                   # non-resident $SECURITY_DESCRIPTOR (mkntfs root folder)
                size, runs = sd
                cs = self.lay.cluster_size
                if size > (1 << 20) or any(lcn is None for _n, lcn in runs):
                    return None
                sd = b"".join(self._read_at(lcn * cs, n * cs) for n, lcn in runs)[:size]
            got = self._sd_cache.get(sd, False)
            if got is False:
                got = sid_to_str(sd)
                if len(self._sd_cache) < 65536:
                    self._sd_cache[sd] = got
            return got
        sid = rec.si[5] if rec.si else None
        if sid is None:
            return None
        if sid not in self._sid_cache:
            self._sid_cache[sid] = sid_to_str(self._sds.get(sid))
        return self._sid_cache[sid]

    # -- FileEntry (mirror of NtfsFileSystem._make)
    def _make(self, rec: MftRecord, path: str, name: str, *, deleted: bool, orphan: bool = False,
              parent_hint: int | None = None) -> FileEntry:
        fs = self.fs
        if rec.fallback is not None:
            with fs.lock:
                e = fs.v.get_file_entry(rec.mft)
                return fs._make(e, rec.mft, path, name, deleted=deleted, orphan=orphan, parent_hint=parent_hint)
        times = empty_times()
        si = rec.si
        times["created"] = filetime(si[0])
        times["modified"] = filetime(si[1])
        times["accessed"] = filetime(si[3])
        times["changed"] = filetime(si[2])
        fn = rec.best_fn(parent_hint)
        parent_ref = parent_seq = None
        if fn is not None:
            times["fn_created"] = filetime(fn[1])
            times["fn_modified"] = filetime(fn[2])
            times["fn_accessed"] = filetime(fn[4])
            times["fn_changed"] = filetime(fn[3])
            parent_ref = fn[0] & _REF_MASK
            parent_seq = fn[0] >> 48
        flags = si[4]
        is_dir = rec.is_dir
        size = 0
        resident = False
        note = None
        if rec.data is not None:
            size, nonres, nruns = rec.data
            resident = (not nonres) or nruns == 0
        if deleted and not is_dir and size:
            note = ("deleted: resident content recovered from the MFT entry" if resident else
                    "deleted: content read from the entry's original data runs; clusters may have "
                    "been reallocated and overwritten")
        if flags and flags & 0x800:
            note = ((note + "; ") if note else "") + "NTFS-compressed"
        if flags and flags & 0x4000:
            note = ((note + "; ") if note else "") + "EFS-encrypted (content is ciphertext)"
        return FileEntry(fs, {"mft": rec.mft, "seq": rec.seq}, path, name, is_dir=is_dir,
                         size=0 if is_dir else size, allocated=not deleted, deleted=deleted, times=times,
                         ids={"mft_entry": rec.mft, "mft_sequence": rec.seq, "inode": None,
                              "parent_ref": parent_ref, "parent_sequence": parent_seq},
                         attributes=flags, owner_sid=self._owner(rec), streams=list(rec.ads), resident=resident,
                         orphan=orphan, link_target=reparse_link_target(rec.reparse), note=note)

    # -- pass 1: tree
    def _pass1(self) -> None:
        lay = self.lay
        rs = lay.rec_size
        n = lay.n_records
        self.seq = array.array("H", bytes(2 * n))
        self.flags = bytearray(n)
        self.parent = array.array("q", [-1]) * n      # best-fn parent MFT number (-1: no $FILE_NAME)
        self.dirs: dict[int, MftRecord] = {}          # allocated base directories (full parse)
        self.deleted_dirs: dict[int, MftRecord] = {}
        self.raw_cache: dict[int, bytes] = {}         # deleted candidates (bounded)
        self._ext: dict[int, tuple] = {}              # extension records: mft -> (seq, base_ref, raw)
        self.del_dirs: list[int] = []
        self.del_files = array.array("q")
        self.dir_names: dict[int, tuple] = {}         # any directory: (best name, best parent ref) for resolution
        self.n_attrlist = 0
        pending_lists = []
        self.progress.update(phase="Reading file table (MFT)", records=0, total=n)
        for first, blob in lay.blocks(self.block_bytes):
            mv = memoryview(blob)
            for k in range(len(blob) // rs):
                i = first + k
                raw = mv[k * rs:(k + 1) * rs]
                rec = parse_record(raw, i, rs, light=True)
                if rec.fallback is not None:
                    rec = self._rec_from_lib(i, rec.fallback)
                if not rec.valid:
                    continue
                if rec.base_ref & _REF_MASK:
                    if rec.in_use:
                        self._ext[i] = (rec.seq, rec.base_ref, bytes(raw))
                    self.seq[i] = rec.seq
                    self.flags[i] = F_VALID | (F_INUSE if rec.in_use else 0)
                    continue
                if rec.attrlist is not None:
                    self.n_attrlist += 1
                    pending_lists.append(i)
                    full = None
                else:
                    full = rec
                self._note(i, rec, raw, full)
            self.progress["records"] = min(n, first + len(blob) // rs)
            self._tick()
        # base records with attribute lists: merge now that every extension record is known
        for k, i in enumerate(pending_lists):
            raw = lay.record_raw(i)
            rec = self._full(i, raw, rs)
            self._note(i, rec, raw, rec, merged=True)
            if not k & 255:
                self._tick()
        self.stats["attribute_list_records"] = self.n_attrlist

    def _note(self, i: int, rec: MftRecord, raw, full: MftRecord | None, merged: bool = False) -> None:
        self.seq[i] = rec.seq
        fl = F_VALID | F_BASE
        if rec.in_use:
            fl |= F_INUSE
        is_dir = rec.is_dir
        if is_dir:
            fl |= F_DIR
        if rec.fns:
            fl |= F_FN
        if rec.fallback is not None:
            fl |= F_FALLBACK
        self.flags[i] = fl
        if full is None:
            return                        # attribute list: re-noted after merging
        bf = rec.best_fn()
        if bf is not None:
            self.parent[i] = bf[0] & _REF_MASK
        if is_dir and bf is not None:
            self.dir_names[i] = (bf[6], bf[0])
        if rec.in_use:
            if is_dir:
                # folders are parsed fully now (no second read for them); files are parsed in the second pass
                self.dirs[i] = rec if merged else self._full(i, raw, self.lay.rec_size)
        elif i >= 16 and rec.fns:
            if is_dir:
                self.del_dirs.append(i)
            else:
                self.del_files.append(i)
            if self.raw_cache_bytes > 0 and len(raw) <= self.raw_cache_bytes:
                self.raw_cache[i] = bytes(raw)
                self.raw_cache_bytes -= len(raw)

    # -- record access by number (deleted processing / directories)
    def _record(self, i: int) -> MftRecord:
        raw = self.raw_cache.get(i)
        if raw is None:
            raw = self._block_record(i)
        return self._full(i, raw, self.lay.rec_size)

    def _block_record(self, i: int) -> bytes:
        rs = self.lay.rec_size
        per = max(1, (1 << 20) // rs)
        b0 = (i // per) * per
        if self._blk is None or self._blk[0] != b0:
            self._blk = (b0, self.lay.read_mft(b0 * rs, min(per, self.lay.n_records - b0) * rs))
        k = i - b0
        return self._blk[1][k * rs:(k + 1) * rs]

    # -- walk
    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        t0 = time.time()
        self._blk = None
        self.lay = MftLayout(self._read_at)
        if self.lay.rec_size != self.fs.v.mft_entry_size:
            raise MftParseError("MFT record size differs from libfsntfs")
        self._pass1()
        self._load_upcase()
        self._load_sds()
        self._tick()
        self.live = _KeySet()
        t1 = time.time()
        self.stats.update(mft_records=self.lay.n_records, record_size=self.lay.rec_size, pass1_s=round(t1 - t0, 3))
        n = 0
        for fe in self._allocated():
            n += 1
            self.progress["entries"] = n
            yield fe
        t2 = time.time()
        self.stats["allocated_s"] = round(t2 - t1, 3)
        if include_deleted:
            for fe in self._deleted():
                n += 1
                self.progress["entries"] = n
                yield fe
            self.stats["deleted_s"] = round(time.time() - t2, 3)
        dt = time.time() - t0
        self.stats.update(entries=n, seconds=round(dt, 3), entries_per_s=round(n / dt) if dt > 0 else None)

    def _dir_children(self) -> dict[int, list]:
        """Allocated directory MFT -> path, from $FILE_NAME links whose parent is an allocated directory with the
        same sequence number (what the directory indexes hold), walked from the root."""
        children: dict[int, list] = {}
        seq, flags = self.seq, self.flags
        n = len(flags)
        for d in self.dirs:
            rec = self.dirs[d]
            links = rec.fns if rec is not None else None
            if links is None:
                continue
            for pref, *_r, ns, name in links:
                if ns == 2:
                    continue
                pm = pref & _REF_MASK
                if pm == d or pm >= n or not (flags[pm] & F_INUSE and flags[pm] & F_DIR and flags[pm] & F_BASE):
                    continue
                if seq[pm] != pref >> 48:
                    continue
                children.setdefault(pm, []).append((name, d))
        return children

    def _allocated(self) -> Iterator[FileEntry]:
        lay = self.lay
        rs = lay.rec_size
        # 2a: allocated folders (fully parsed during pass 1), parent first
        if ROOT not in self.dirs:
            raise MftParseError("root directory record not found / not allocated")
        children = self._dir_children()
        dpath: dict[int, str] = {ROOT: "/"}
        visited = {ROOT}

        def kids(d):
            return iter(sorted(children.get(d, ()), key=lambda x: (x[0].upper(), x[0], x[1])))
        # parent-first, deterministic: depth-first pre-order, siblings by name (upper case), then MFT number
        stack = [(ROOT, "/", frozenset((ROOT,)), kids(ROOT))]
        while stack:
            d, p, anc, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                continue
            name, c = nxt
            cp = self.fs.join(p, name)
            yield self._make(self.dirs[c], cp, name, deleted=False, parent_hint=d)
            self._mark_live(cp)
            if c not in anc and c not in visited:
                visited.add(c)
                dpath[c] = cp
                stack.append((c, cp, anc | {c}, kids(c)))
        self.dpath = dpath
        # 2b: allocated files in MFT order (second sequential pass)
        self.progress.update(phase="Listing files", records=0)
        seq, flags = self.seq, self.flags
        n = lay.n_records
        for first, blob in lay.blocks(self.block_bytes):
            mv = memoryview(blob)
            for k in range(len(blob) // rs):
                i = first + k
                fl = flags[i]
                if (fl & (F_INUSE | F_BASE | F_FN | F_DIR)) != (F_INUSE | F_BASE | F_FN):
                    continue
                if i == ROOT:
                    continue
                rec = None
                raw = mv[k * rs:(k + 1) * rs]
                rec = self._full(i, raw, rs)
                if not rec.valid:
                    continue
                if rec.is_dir:         # became a directory after merging: listed with the folders only
                    continue
                for pref, *_r, ns, name in rec.fns:
                    if ns == 2:
                        continue
                    pm = pref & _REF_MASK
                    p = dpath.get(pm)
                    if p is None or pm == i or seq[pm] != pref >> 48:
                        continue
                    path = self.fs.join(p, name)
                    fe = self._make(rec, path, name, deleted=False, parent_hint=pm)
                    self._mark_live(path)
                    for dn in self._dos_names(rec, pm):
                        self.live.add(self._ukey(self.fs.join(p, dn)))
                    yield fe
            self.progress["records"] = min(n, first + len(blob) // rs)
            self._tick()                    # blocks of deleted / unused records yield nothing

    @staticmethod
    def _dos_names(rec: MftRecord, pm: int):
        return [f[6] for f in rec.fns if f[5] == 2 and (f[0] & _REF_MASK) == pm]

    def _mark_live(self, path: str) -> None:
        self.live.add(self._ukey(path))

    def already_listed(self, path: str) -> bool:
        """For the mid-walk libfsntfs fallback: was this path (case-insensitively) or deleted path emitted?"""
        return hash(path) in getattr(self, "_emitted_deleted", ()) or (
            hasattr(self, "live") and self._ukey(path) in self.live)

    # -- deleted entries: same algorithm and order as NtfsFileSystem._deleted
    def _deleted(self) -> Iterator[FileEntry]:
        self.progress.update(phase="Listing deleted entries", records=0, total=len(self.del_dirs))
        self._tick()
        for k, i in enumerate(self.del_dirs):
            self.deleted_dirs[i] = self._record(i)
            if not k & 255:
                self.progress["records"] = k
                self._tick()
        self.progress.update(records=len(self.del_dirs))
        self._pcache: OrderedDict = OrderedDict()
        self._emitted_deleted: set[int] = set()
        orphan_emitted = False
        depth_sorted = sorted(self.del_dirs, key=self._depth)
        for is_dirs, seq_list in ((True, depth_sorted), (False, self.del_files)):
            for i in seq_list:
                try:
                    rec = self.deleted_dirs[i] if is_dirs else self._record(i)
                    if not rec.valid:
                        continue
                    fn = rec.best_fn()
                    name = fn[6]
                    parent_path, orphan = self._resolve_parent(fn[0])
                    path = self._unique(self.fs.join(parent_path, name), i)
                    fe = self._make(rec, path, name, deleted=True, orphan=orphan)
                except (IOError, OSError, AttributeError, TypeError):
                    continue
                if fe.is_dir:
                    self._cache_put(i, (path, orphan))
                if orphan and not orphan_emitted:
                    orphan_emitted = True
                    yield self.fs.orphan_dir_entry()
                yield fe

    def _depth(self, i: int) -> int:
        d = 0
        seen = set()
        parent = self.parent
        n = len(parent)
        while i != ROOT and d < 256 and i not in seen:
            seen.add(i)
            if i < 0 or i >= n or parent[i] < 0:
                break
            i = parent[i]
            d += 1
        return d

    def _cache_put(self, k, v):
        self._pcache[k] = v
        if len(self._pcache) > 200_000:
            self._pcache.popitem(last=False)

    def _resolve_parent(self, parent_ref: int, depth: int = 0) -> tuple[str, bool]:
        pm, ps = parent_ref & _REF_MASK, parent_ref >> 48
        if pm == ROOT:
            return "/", False
        orphan_dir = "/" + ORPHAN_DIR
        if depth > 128:
            return orphan_dir, True
        if pm in self._pcache:
            return self._pcache[pm]
        if pm >= len(self.flags):
            return orphan_dir, True
        fl = self.flags[pm]
        pseq = self.seq[pm]
        alloc = bool(fl & F_INUSE)
        if not fl & F_DIR:
            return orphan_dir, True
        if alloc and pseq != ps:
            return orphan_dir, True
        if not alloc and ps not in (pseq, pseq - 1):
            return orphan_dir, True
        dn = self.dir_names.get(pm)
        if dn is None:
            return orphan_dir, True
        gp, orphan = self._resolve_parent(dn[1], depth + 1)
        res = (self.fs.join(gp, dn[0]), orphan)
        if alloc:
            self._cache_put(pm, res)
        return res

    def _unique(self, path: str, mft: int) -> str:
        h = hash(path)
        clash = h in self._emitted_deleted
        if not clash:
            clash = self._ukey(path) in self.live
        if clash:
            path = f"{path} (deleted #{mft})"
            h = hash(path)
        self._emitted_deleted.add(h)
        return path
