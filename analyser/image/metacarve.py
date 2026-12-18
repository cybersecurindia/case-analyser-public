"""Metadata carving - recover file-system records that the directory walk cannot see.

Comparable to X-Ways "particularly thorough file system data structure search", FTK "Meta Carve" and EnCase
"Recover Folders": orphaned *metadata* structures are searched for and turned into recovered file entries WITH their
original names, sizes and timestamps, and with content where their data runs / cluster chains still point at data
that is not allocated to another file now.

What is searched (read-only, every hit validated structurally before it is reported):

NTFS
  * FILE records (MFT entries, 1024 / 4096 bytes) in unallocated space: magic, update-sequence (fixup) array checked
    for every sector and applied, attribute chain parsed to its end marker; $STANDARD_INFORMATION, $FILE_NAME (best
    namespace), $DATA (resident bytes recovered directly; non-resident data runs decoded and range-checked).
  * INDX records (directory index blocks, fixups validated) in unallocated space: every index entry.
  * INDX slack of live directories (``indx_slack``): entries left behind in the unused part of index blocks of
    allocated directories - names of deleted / renamed files with their $FILE_NAME times, size and parent reference.
FAT12/16/32
  * orphan directory clusters in unallocated space: runs of valid 32-byte directory entries (LFN chains with their
    checksum, 8.3 names, valid dates, cluster numbers inside the volume); '.' / '..' entries link orphan folders.
exFAT
  * File directory entry sets (0x85/0x05 + stream extension 0xC0/0x40 + file name entries 0xC1/0x41) in unallocated
    space, accepted only when the SetChecksum matches.
ext2/3/4 (best effort)
  * JBD2 journal copies of inode-table blocks: earlier versions of inodes that are deleted now (links > 0 and valid
    extents in the copy) - size, times and extents (content when the blocks are not allocated now).
  * directory blocks (journal copies and live directories): entries hidden in record-length gaps -> names of
    deleted inodes.

Every result says where it was found (``source_offset``: volume byte offset of the structure), how it was validated,
a confidence and - when content is offered - the allocation state of its clusters now (analyser.image.overwrite).
Content whose clusters are all allocated to other files now is NOT offered (``content='overwritten'``).
Results that duplicate what the normal walk lists (same MFT reference + sequence and name; same FAT name + start
cluster + size; same inode) are dropped and counted.
"""
from __future__ import annotations

import os
import re
import struct
from typing import Callable, Iterator

from .overwrite import AllocationMap, classify

MC_DIR = "[Recovered by metadata carving]"
UNKNOWN_PATH = "[Path unknown]"
_REF_MASK = (1 << 48) - 1
_FT_EPOCH = 116444736000000000
_FT_MIN = 119600064000000000      # 1980-01-01
_FT_MAX = 157469184000000000      # 2100-01-01
CHUNK = 4 << 20
MAX_RESIDENT = 4096
NS_RANK = {1: 3, 3: 3, 0: 2, 2: 1}


def _ft(v: int) -> float | None:
    if not v or not (_FT_MIN <= v <= _FT_MAX):
        return None
    return (v - _FT_EPOCH) / 1e7


def _ft_ok(v: int) -> bool:
    return _FT_MIN <= v <= _FT_MAX


def empty_times() -> dict:
    return dict.fromkeys(("created", "modified", "accessed", "changed", "fn_created", "fn_modified", "fn_accessed",
                          "fn_changed"))


# =============================================================================================== NTFS parsing
def apply_fixups(rec: bytes) -> bytes | None:
    """Validate + apply the update sequence array of an NTFS multi-sector record (FILE / INDX). None if invalid."""
    if len(rec) < 48:
        return None
    usa_ofs, usa_cnt = struct.unpack_from("<HH", rec, 4)
    nsec = usa_cnt - 1
    if nsec < 1 or nsec * 512 > len(rec) or usa_ofs < 0x28 or usa_ofs + 2 * usa_cnt > 512 or usa_ofs & 1:
        return None
    usn = rec[usa_ofs:usa_ofs + 2]
    b = bytearray(rec[:nsec * 512])
    for i in range(nsec):
        end = (i + 1) * 512 - 2
        if b[end:end + 2] != usn:
            return None
        b[end:end + 2] = rec[usa_ofs + 2 + 2 * i:usa_ofs + 4 + 2 * i]
    return bytes(b)


def decode_runs(buf: bytes, pos: int, end: int) -> list[tuple[int | None, int]] | None:
    """NTFS mapping pairs -> [(lcn | None (sparse), cluster count)]. None if malformed."""
    runs: list[tuple[int | None, int]] = []
    lcn = 0
    while pos < end:
        h = buf[pos]
        if h == 0:
            return runs
        ln, lo = h & 0x0F, h >> 4
        if ln == 0 or ln > 8 or lo > 8 or pos + 1 + ln + lo > end:
            return None
        count = int.from_bytes(buf[pos + 1:pos + 1 + ln], "little")
        if count <= 0:
            return None
        if lo:
            lcn += int.from_bytes(buf[pos + 1 + ln:pos + 1 + ln + lo], "little", signed=True)
            if lcn < 0:
                return None
            runs.append((lcn, count))
        else:
            runs.append((None, count))
        pos += 1 + ln + lo
    return runs


def parse_fn(buf: bytes, off: int, strict: bool = True) -> dict | None:
    """A $FILE_NAME value at ``off`` (MFT attribute value or index-entry key). None if implausible."""
    if off + 66 > len(buf):
        return None
    parent, c, m, e, a, alloc, real, flags, _rep = struct.unpack_from("<QQQQQQQII", buf, off)
    nlen, ns = buf[off + 64], buf[off + 65]
    if nlen == 0 or ns > 3 or off + 66 + 2 * nlen > len(buf):
        return None
    if strict and not (_ft_ok(c) and _ft_ok(m) and _ft_ok(e) and _ft_ok(a)):
        return None
    if not strict and not (_ft_ok(c) or _ft_ok(m)):
        return None
    if (parent & _REF_MASK) >= 1 << 32 or real > 1 << 44 or alloc > 1 << 44:
        return None
    try:
        name = buf[off + 66:off + 66 + 2 * nlen].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    if any(ord(ch) < 0x20 for ch in name) or "/" in name or "\x00" in name:
        return None
    return {"parent_ref": parent & _REF_MASK, "parent_seq": parent >> 48, "fn_created": _ft(c),
            "fn_modified": _ft(m), "fn_changed": _ft(e), "fn_accessed": _ft(a), "alloc_size": alloc,
            "real_size": real, "flags": flags, "name": name, "namespace": ns, "length": 66 + 2 * nlen}


def parse_file_record(raw: bytes, *, fixed: bool = False) -> dict | None:
    """Parse an MFT FILE record (fixups applied unless ``fixed``). None if structurally invalid."""
    if raw[:4] != b"FILE":
        return None
    rec = raw if fixed else apply_fixups(raw)
    if rec is None:
        return None
    seq, links, aoff, flags, used, alloc = struct.unpack_from("<HHHHII", rec, 0x10)
    base_ref, = struct.unpack_from("<Q", rec, 0x20)
    recno = struct.unpack_from("<I", rec, 0x2C)[0] if aoff >= 0x30 else None
    if alloc not in (1024, 2048, 4096) or used > alloc or used > len(rec) or aoff < 0x2A or aoff >= used:
        return None
    out = {"seq": seq, "links": links, "flags": flags, "in_use": bool(flags & 1), "is_dir": bool(flags & 2),
           "base_ref": base_ref & _REF_MASK, "record_number": recno, "size": alloc, "si": None, "fns": [],
           "data": None, "attr_list": False, "i30_alloc": None, "index_block_size": None, "ads": []}
    p = aoff
    n = 0
    while p + 8 <= used:
        atype, alen = struct.unpack_from("<II", rec, p)
        if atype == 0xFFFFFFFF:
            break
        if alen < 16 or alen & 7 or p + alen > used or n > 64:
            return None
        n += 1
        nonres, name_len, name_off = rec[p + 8], rec[p + 9], struct.unpack_from("<H", rec, p + 10)[0]
        aname = rec[p + name_off:p + name_off + 2 * name_len].decode("utf-16-le", "replace") if name_len else ""
        if not nonres:
            vlen, voff = struct.unpack_from("<IH", rec, p + 16)
            if voff + vlen > alen:
                return None
            val = rec[p + voff:p + voff + vlen]
            if atype == 0x10 and vlen >= 48:
                c, m, e, a = struct.unpack_from("<QQQQ", val, 0)
                fa, = struct.unpack_from("<I", val, 32)
                out["si"] = {"created": _ft(c), "modified": _ft(m), "changed": _ft(e), "accessed": _ft(a),
                             "attributes": fa}
            elif atype == 0x30:
                fn = parse_fn(val, 0, strict=False)
                if fn:
                    out["fns"].append(fn)
            elif atype == 0x20:
                out["attr_list"] = True
            elif atype == 0x80:
                if not aname and out["data"] is None:
                    out["data"] = {"resident": True, "size": vlen, "bytes": val}
                elif aname:
                    out["ads"].append(aname)
            elif atype == 0x90 and aname == "$I30" and vlen >= 16:
                out["index_block_size"] = struct.unpack_from("<I", val, 8)[0]
        else:
            if alen < 64:
                return None
            svcn, lvcn = struct.unpack_from("<QQ", rec, p + 16)
            roff, = struct.unpack_from("<H", rec, p + 32)
            asize, dsize, isize = struct.unpack_from("<QQQ", rec, p + 40)
            if roff >= alen:
                return None
            runs = decode_runs(rec, p + roff, p + alen)
            if atype == 0x80:
                if not aname and out["data"] is None:
                    out["data"] = {"resident": False, "size": dsize, "init_size": isize, "alloc_size": asize,
                                   "start_vcn": svcn, "last_vcn": lvcn, "runs": runs,
                                   "compressed": bool(struct.unpack_from("<H", rec, p + 12)[0] & 0x00FF)}
                elif aname:
                    out["ads"].append(aname)
            elif atype == 0xA0 and aname == "$I30" and runs is not None:
                out["i30_alloc"] = {"runs": runs, "size": dsize}
        p += alen
    else:
        return None
    return out


def best_fn(fns: list[dict], prefer_parent: int | None = None) -> dict | None:
    best, rank = None, -1
    for f in fns:
        r = NS_RANK.get(f["namespace"], 0) + (10 if prefer_parent is not None and f["parent_ref"] == prefer_parent
                                              else 0)
        if r > rank:
            best, rank = f, r
    return best


def parse_indx(raw: bytes, slack_only: bool = False) -> list[dict] | None:
    """Index entries of an INDX record (fixups applied). Each entry: $FILE_NAME dict + file_ref/seq + 'slack'.
    In-use entries are parsed by walking the entry list; slack (bytes after the used part) is searched for
    plausible $FILE_NAME keys at 8-byte alignment. None if the record is invalid."""
    if raw[:4] != b"INDX":
        return None
    rec = apply_fixups(raw)
    if rec is None:
        return None
    hdr = 0x18
    eoff, used, alloc = struct.unpack_from("<III", rec, hdr)
    start, end_used, end_alloc = hdr + eoff, hdr + used, min(hdr + alloc, len(rec))
    if eoff < 0x10 or start > end_used or end_used > end_alloc:
        return None
    out: list[dict] = []
    p = start
    if not slack_only:
        while p + 16 <= end_used:
            fref, elen, klen, eflags = struct.unpack_from("<QHHI", rec, p)
            if elen < 16 or p + elen > end_used:
                break
            if eflags & 2:
                break
            if klen >= 66:
                fn = parse_fn(rec, p + 16)
                if fn:
                    out.append({**fn, "file_ref": fref & _REF_MASK, "file_seq": fref >> 48, "slack": False,
                                "rec_offset": p})
            p += elen
    # slack: deleted / moved entries remain after the used part
    q = (end_used + 7) & ~7
    while q + 82 <= end_alloc:
        fn = parse_fn(rec, q + 16) if q + 16 + 66 <= end_alloc else None
        if fn:
            fref, elen, klen, _fl = struct.unpack_from("<QHHI", rec, q)
            consistent = klen == fn["length"] and elen >= 16 + klen
            out.append({**fn, "file_ref": (fref & _REF_MASK) if consistent else None,
                        "file_seq": (fref >> 48) if consistent else None, "slack": True, "rec_offset": q,
                        "header_consistent": consistent})
            q += max(8, (16 + fn["length"] + 7) & ~7)
            continue
        q += 8
    return out


# =============================================================================================== results
def clip_runs(runs: list, limit: int) -> list:
    """Byte runs cut at ``limit`` bytes of file data."""
    out = []
    pos = 0
    for o, n in runs:
        if pos >= limit:
            break
        k = min(n, limit - pos)
        out.append((o, k))
        pos += k
    return out


def _rec(kind: str, name: str, **kw) -> dict:
    r = {"kind": kind, "name": name, "is_dir": False, "size": 0, "times": empty_times(), "ids": {},
         "source_offset": None, "parent_path": None, "content": "none", "runs": None, "resident_data": None,
         "allocation": None, "confidence": "medium", "validation": "", "record_in_use": None, "note": "",
         "extra": {}}
    r.update(kw)
    return r


class MetaCarver:
    """Run metadata carving over one file system. ``run()`` yields result dicts; ``stats`` summarises."""

    def __init__(self, fs, *, scope: str = "unallocated", indx_slack: bool = True, journal: bool = True,
                 logfile: bool = True,
                 progress: Callable[[int, int], None] | None = None, cancel: Callable[[], bool] | None = None,
                 max_results: int = 500_000):
        self.fs = fs
        self.t = fs.fs_type
        self.scope = scope if scope in ("unallocated", "all") else "unallocated"
        self.indx_slack = indx_slack
        self.journal = journal
        self.logfile = logfile
        self.progress = progress
        self.cancel = cancel
        self.max_results = max_results
        self.stats = {"fs_type": self.t, "scope": self.scope, "bytes_scanned": 0, "candidates": 0, "valid": 0,
                      "invalid": 0, "duplicates": 0, "results": 0, "by_kind": {}, "notes": []}
        try:
            self.amap = AllocationMap(fs)
        except Exception as e:  # noqa: BLE001
            self.amap = None
            self.stats["notes"].append(f"allocation state unavailable: {e}")
        self._seen: set = set()
        self._done = 0
        self._total = 0

    # ------------------------------------------------------------------ helpers
    def _read(self, off: int, n: int) -> bytes:
        return self.fs.volume.source.read_at(off, n)

    def _tick(self, n: int):
        self._done += n
        self.stats["bytes_scanned"] += n
        if self.cancel is not None and self.cancel():
            from .errors import OperationCancelled
            raise OperationCancelled("metadata carving cancelled")
        if self.progress is not None:
            self.progress(self._done, self._total)

    def _ranges(self) -> list[tuple[int, int]]:
        if self.scope == "all":
            return [(0, int(self.fs.volume.size))]
        return list(self.fs.unallocated_ranges())

    def _emit(self, r: dict, dedupe_key) -> dict | None:
        if dedupe_key is not None:
            if dedupe_key in self._seen:
                self.stats["duplicates"] += 1
                return None
            self._seen.add(dedupe_key)
        self.stats["results"] += 1
        k = self.stats["by_kind"].setdefault(r["kind"], 0)
        self.stats["by_kind"][r["kind"]] = k + 1
        return r

    def _content(self, r: dict, byte_runs: list[tuple[int | None, int]], size: int, method: str):
        """Attach runs + allocation status; content withheld when every cluster is allocated now."""
        vol_size = int(self.fs.volume.size)
        if any(o is not None and (o < 0 or o + n > vol_size) for o, n in byte_runs):
            r["content"] = "none"
            r["note"] = (r["note"] + "; " if r["note"] else "") + "data runs point outside the volume (not used)"
            r["confidence"] = "low"
            return
        r["runs"] = [[o, n] for o, n in byte_runs]
        st = classify(self.amap.check_runs(byte_runs, size)) if self.amap and size else None
        if st:
            st["allocation_source"] = self.amap.method
        r["allocation"] = st
        r["extra"]["content_method"] = method
        if st and st["status"] == "overwritten":
            r["content"] = "overwritten"
        else:
            r["content"] = "runs"

    def run(self) -> Iterator[dict]:
        n = 0
        gen = {"ntfs": self._ntfs, "fat": self._fat, "exfat": self._exfat, "ext": self._ext}.get(self.t)
        if gen is None:
            self.stats["notes"].append(f"metadata carving is not available for {self.t or 'this'} file systems")
            return
        for r in gen():
            if r is None:
                continue
            n += 1
            yield r
            if n >= self.max_results:
                self.stats["notes"].append(f"stopped after {n} results (limit)")
                return

    # ------------------------------------------------------------------ generic block scan
    def _scan(self, ranges, needles: tuple[bytes, ...], align: int, rec_len: int):
        """Yield (volume offset, needle) for aligned hits of any needle in ``ranges``."""
        self._total += sum(n for _, n in ranges)
        pat = re.compile(b"|".join(re.escape(x) for x in needles))
        for start, length in ranges:
            pos = start
            end = start + length
            while pos < end:
                n = min(CHUNK, end - pos)
                buf = self._read(pos, n)
                if not buf:
                    break
                for m in pat.finditer(buf):
                    off = pos + m.start()
                    if off % align == 0 and off + 8 <= end:
                        yield off, m.group()
                self._tick(len(buf))
                pos += len(buf)

    # ================================================================== NTFS
    def _ntfs_known(self, mft: int, seq: int, name: str | None) -> bool:
        """True if the live MFT holds this entry (allocated with that sequence, or freed right after it)."""
        fs = self.fs
        try:
            with fs.lock:
                e = fs.v.get_file_entry(mft)
                cur = e.file_reference >> 48
                alloc = e.is_allocated()
                names = set()
                for i in range(e.number_of_attributes):
                    try:
                        a = e.get_attribute(i)
                    except (IOError, OSError):
                        continue
                    if a.attribute_type == 0x30:
                        names.add(a.name)
        except (IOError, OSError, AttributeError, OverflowError, ValueError):
            return False
        same = cur == seq if alloc else cur in (seq, seq + 1)
        return bool(same and (name is None or name in names))

    def _ntfs_live_name(self, dpath: str | None, name: str) -> bool:
        if dpath is None:
            return False
        p = (dpath.rstrip("/") + "/" + name).replace("/", "\\")
        try:
            with self.fs.lock:
                return self.fs.v.get_file_entry_by_path(p) is not None
        except (IOError, OSError, OverflowError, ValueError):
            return False

    def _ntfs_parent_path(self, ref: int, seq: int | None, depth: int = 0) -> str | None:
        if ref == 5:
            return "/"
        cache = self.__dict__.setdefault("_pcache", {})
        k = (ref, seq)
        if k in cache:
            return cache[k]
        res = None
        if depth < 64:
            fs = self.fs
            try:
                with fs.lock:
                    e = fs.v.get_file_entry(ref)
                    cur = e.file_reference >> 48
                    ok = e.is_allocated() and (seq is None or cur == seq) and fs._is_dir(e, e.file_attribute_flags)
                    fn = fs._fn_attr(e) if ok else None
                    pr = (fn.parent_file_reference & _REF_MASK, fn.parent_file_reference >> 48) if fn else None
                    nm = fn.name if fn else None
                if pr:
                    gp = self._ntfs_parent_path(pr[0], pr[1], depth + 1)
                    if gp is not None:
                        res = (gp.rstrip("/") + "/" + nm) if gp != "/" else "/" + nm
            except (IOError, OSError, AttributeError, OverflowError, ValueError):
                res = None
        cache[k] = res
        return res

    def _ntfs(self) -> Iterator[dict]:
        fs = self.fs
        cs = fs.cluster_size
        rsize = int(fs.info.get("mft_entry_size") or 1024)
        mft_ext = []
        with fs.lock:
            m0 = fs.v.get_file_entry(0)
            for i in range(m0.number_of_extents):
                o, n, f = m0.get_extent(i)
                if not f & 1:
                    mft_ext.append((o, o + n))
        ranges = self._ranges()
        indx_seen: set[int] = set()
        for off, needle in self._scan(ranges, (b"FILE", b"INDX"), 512, rsize):
            self.stats["candidates"] += 1
            if needle == b"FILE":
                if any(a <= off < b for a, b in mft_ext):
                    continue                       # the live MFT: listed by the walk
                raw = self._read(off, 4096)
                if len(raw) < 1024:
                    continue
                alloc = struct.unpack_from("<I", raw, 0x1C)[0]
                rec = parse_file_record(raw[:alloc] if alloc in (1024, 2048, 4096) else raw[:rsize])
                if rec is None or not rec["fns"]:
                    self.stats["invalid"] += 1
                    continue
                if rec["base_ref"]:
                    self.stats["invalid"] += 1     # extension record: no names of its own
                    continue
                self.stats["valid"] += 1
                r = self._ntfs_from_record(rec, off, cs)
                if r is not None:
                    yield r
            else:
                if off in indx_seen:
                    continue
                raw = self._read(off, 4096)
                ents = parse_indx(raw)
                if ents is None:
                    self.stats["invalid"] += 1
                    continue
                indx_seen.add(off)
                self.stats["valid"] += 1
                for ent in ents:
                    r = self._ntfs_from_index(ent, off, "ntfs.index_record")
                    if r is not None:
                        yield r
        if self.indx_slack:
            yield from self._ntfs_indx_slack(rsize, cs)
        if self.logfile:
            try:
                yield from self._ntfs_logfile(rsize, cs)
            except Exception as e:  # noqa: BLE001 - damaged / unusual $LogFile: keep the other results
                from .errors import OperationCancelled
                if isinstance(e, OperationCancelled):
                    raise
                self.stats["notes"].append(f"$LogFile not fully read: {type(e).__name__}: {e}")

    def _ntfs_from_record(self, rec: dict, off: int, cs: int, kind: str = "ntfs.file_record",
                          validation: str | None = None) -> dict | None:
        fn = best_fn(rec["fns"])
        mft, seq = rec["record_number"], rec["seq"]
        if mft is not None and self._ntfs_known(mft, seq, fn["name"]):
            self.stats["duplicates"] += 1
            return None
        times = empty_times()
        if rec["si"]:
            for k in ("created", "modified", "accessed", "changed"):
                times[k] = rec["si"][k]
        for k in ("fn_created", "fn_modified", "fn_accessed", "fn_changed"):
            times[k] = fn[k]
        parent_path = self._ntfs_parent_path(fn["parent_ref"], fn["parent_seq"])
        r = _rec(kind, fn["name"], is_dir=rec["is_dir"], times=times, source_offset=off,
                 ids={"mft_entry": mft, "mft_sequence": seq, "parent_ref": fn["parent_ref"],
                      "parent_sequence": fn["parent_seq"]},
                 parent_path=parent_path, record_in_use=rec["in_use"], confidence="high",
                 validation=validation or ("FILE record: update sequence array verified on every sector, attribute "
                                           "chain parsed to its end marker"
                                           + (", $STANDARD_INFORMATION present" if rec["si"] else "")),
                 extra={"attributes": rec["si"]["attributes"] if rec["si"] else None,
                        "names": sorted({f["name"] for f in rec["fns"]}), "streams": rec["ads"],
                        "record_size": rec["size"]})
        d = rec["data"]
        if not rec["is_dir"] and d is not None:
            if d["resident"]:
                r["size"] = d["size"]
                if d["size"] <= MAX_RESIDENT:
                    r["content"] = "resident"
                    r["resident_data"] = d["bytes"]
                    r["allocation"] = classify(None, resident=True)
            else:
                r["size"] = int(d["size"])
                if d.get("compressed"):
                    r["note"] = "NTFS-compressed data: content not decompressed by metadata carving"
                elif d["runs"] is None:
                    r["note"] = "data runs malformed"
                    r["confidence"] = "medium"
                elif d["start_vcn"] != 0 or rec["attr_list"]:
                    r["note"] = "data runs continue in another MFT record (attribute list): content not recovered"
                elif r["size"]:
                    byte_runs = [(None if lcn is None else lcn * cs, cnt * cs) for lcn, cnt in d["runs"]]
                    vdl = int(d.get("init_size", r["size"]))
                    if vdl < r["size"]:
                        byte_runs = clip_runs(byte_runs, vdl) + [(None, r["size"] - vdl)]
                        r["note"] = (r["note"] + "; " if r["note"] else "") + \
                            f"valid data length {vdl} < size {r['size']}: bytes after it read as zeros (as NTFS does)"
                    self._content(r, byte_runs, r["size"], "data runs of the recovered FILE record")
        elif rec["fns"] and not rec["is_dir"]:
            r["size"] = int(fn["real_size"])
        if not rec["in_use"]:
            r["note"] = (r["note"] + "; " if r["note"] else "") + "record marked not in use (deleted)"
        return self._emit(r, ("ntfs", mft, seq, fn["name"], fn["parent_ref"]))

    # ------------------------------------------------------------------ $LogFile
    def _logfile_stream(self):
        """Fixed-up data areas of the $LogFile RCRD pages -> (stream bytes, [(stream pos, volume offset)])."""
        fs = self.fs
        with fs.lock:
            le = fs.v.get_file_entry(2)
            size = le.get_size()
            ext = []
            for i in range(le.number_of_extents):
                o, n, f = le.get_extent(i)
                ext.append((None if f & 1 else o, n))
        self._total += size
        parts, posmap = [], []
        pos = 0
        page = 4096
        foff = 0
        chunk = 1 << 20
        while foff < size:
            with fs.lock:
                blob = le.read_buffer_at_offset(min(chunk, size - foff), foff)
            if not blob:
                break
            self._tick(len(blob))
            for k in range(0, len(blob) - page + 1, page):
                pg = blob[k:k + page]
                if pg[:4] != b"RCRD":
                    continue
                fixed = apply_fixups(pg)
                if fixed is None:
                    continue
                data = fixed[0x40:]
                vo, acc = None, 0
                fo = foff + k + 0x40
                for o, n in ext:
                    if fo < acc + n:
                        vo = None if o is None else o + fo - acc
                        break
                    acc += n
                posmap.append((pos, vo))
                parts.append(data)
                pos += len(data)
            foff += len(blob)
        return b"".join(parts), posmap

    def _ntfs_logfile(self, rsize: int, cs: int) -> Iterator[dict]:
        """Earlier versions of MFT records rebuilt from $LogFile records (InitializeFileRecordSegment images,
        CreateAttribute / UpdateMappingPairs / SetNewAttributeSizes / UpdateResidentValue redo data, and the
        record image kept as undo data of DeallocateFileRecordSegment), and index entries logged for directories."""
        import bisect
        stream, posmap = self._logfile_stream()
        if not stream:
            return
        starts = [p for p, _ in posmap]

        def vol_off(p):
            i = bisect.bisect_right(starts, p) - 1
            if i < 0 or posmap[i][1] is None:
                return None
            return posmap[i][1] + (p - starts[i])
        recs = []
        i = 0
        n = len(stream)
        while i + 0x58 <= n:
            lsn, = struct.unpack_from("<Q", stream, i)
            cdl, = struct.unpack_from("<I", stream, i + 0x18)
            rt, = struct.unpack_from("<I", stream, i + 0x20)
            if lsn and rt == 1 and 0x20 <= cdl <= 0x10000 and i + 0x30 + cdl <= n:
                redo, undo, ro, rl, uo, ul, _ta, lcf, roff, aoff, cbo = struct.unpack_from("<HHHHHHHHHHH", stream,
                                                                                         i + 0x30)
                if redo <= 0x21 and undo <= 0x21 and ro + rl <= cdl and uo + ul <= cdl and lcf <= 32:
                    vcn, = struct.unpack_from("<Q", stream, i + 0x48)
                    c0 = i + 0x30
                    recs.append((lsn, redo, undo, stream[c0 + ro:c0 + ro + rl], stream[c0 + uo:c0 + uo + ul],
                                 vcn, roff, aoff, cbo, i))
                    i += (0x30 + cdl + 7) & ~7
                    continue
            i += 8
        recs.sort(key=lambda r: r[0])
        per_rec = max(1, cs // rsize) if cs >= rsize else 0

        def mft_no(vcn, cbo):
            return vcn * per_rec + (cbo * 512) // rsize if per_rec else (vcn * cs) // rsize

        images: dict[int, bytearray] = {}
        found: list[tuple[bytes, int]] = []        # (record image, stream pos)
        index_entries: list[tuple[bytes, int]] = []

        def snapshot(no, pos):
            img = images.get(no)
            if img is not None:
                found.append((bytes(img), pos))
        for lsn, redo, undo, rdata, udata, vcn, roff, aoff, cbo, pos in recs:
            if redo in (12, 14) and len(rdata) >= 82:
                index_entries.append((rdata, pos))
            if undo in (12, 14) and len(udata) >= 82:
                index_entries.append((udata, pos))
            if redo == 3 and undo == 2 and udata[:4] == b"FILE":      # deallocation: full image as undo data
                found.append((udata, pos))
                continue
            no = mft_no(vcn, cbo)
            if redo == 2 and rdata[:4] == b"FILE":
                snapshot(no, pos)
                images[no] = bytearray(rdata.ljust(rsize, b"\0")[:rsize])
                continue
            img = images.get(no)
            if img is None:
                continue
            try:
                if redo == 5 and rdata:                                   # CreateAttribute: insert
                    img[roff:roff] = rdata
                    del img[rsize:]
                elif redo == 6:                                           # DeleteAttribute
                    ln = struct.unpack_from("<I", img, roff + 4)[0]
                    if 16 <= ln <= rsize - roff:
                        del img[roff:roff + ln]
                        img.extend(b"\0" * ln)
                elif redo in (7, 9) and rdata:                            # resident value / mapping pairs
                    p0 = roff + aoff
                    img[p0:p0 + len(rdata)] = rdata
                    del img[rsize:]
                elif redo == 11 and len(rdata) >= 24:                     # SetNewAttributeSizes
                    p0 = roff + 0x28
                    img[p0:p0 + 24] = rdata[:24]
                elif redo == 3:                                           # DeallocateFileRecordSegment
                    snapshot(no, pos)
                    images.pop(no, None)
            except (struct.error, IndexError, ValueError):
                images.pop(no, None)
        for no in list(images):
            snapshot(no, len(stream))
        best: dict[tuple, tuple] = {}
        for raw, pos in found:
            b = bytearray(raw.ljust(rsize, b"\0")[:rsize])
            struct.pack_into("<I", b, 0x18, rsize)       # bytes in use is not kept current by the replay
            try:
                rec = parse_file_record(bytes(b), fixed=True)
            except (struct.error, IndexError, ValueError):
                rec = None
            if rec is None or not rec["fns"] or rec["base_ref"] or rec["record_number"] is None:
                continue
            fn = best_fn(rec["fns"])
            k = (rec["record_number"], rec["seq"], fn["name"])
            score = (rec["data"] is not None and (rec["data"]["resident"] or bool(rec["data"].get("runs"))), pos)
            if k not in best or score >= best[k][0]:
                best[k] = (score, rec, pos)
        self.stats["valid"] += len(best)
        emitted = set()
        for (no, seq, name), (_sc, rec, pos) in sorted(best.items(), key=lambda kv: kv[1][2]):
            vo = vol_off(pos)
            r = self._ntfs_from_record(rec, vo if vo is not None else -1, cs, kind="ntfs.logfile_record",
                                       validation="$LogFile: RCRD page fixups verified; MFT record rebuilt from "
                                                  "logged record image and attribute redo/undo data")
            if r is not None:
                r["confidence"] = "medium"
                r["extra"]["logfile_lsn_position"] = pos
                r["note"] = ((r["note"] + "; ") if r["note"] else "") + \
                    "earlier version of the MFT record recovered from $LogFile"
                emitted.add((no, seq, name.lower()))
                yield r
        for data, pos in index_entries:
            fref, elen, klen, _fl = struct.unpack_from("<QHHI", data, 0)
            fn = parse_fn(data, 16) if klen >= 66 else None
            if not fn or klen != fn["length"]:
                continue
            ref, seq = fref & _REF_MASK, fref >> 48
            if (ref, seq, fn["name"].lower()) in emitted:
                continue
            vo = vol_off(pos)
            r = self._ntfs_from_index({**fn, "file_ref": ref, "file_seq": seq, "slack": False, "rec_offset": 0,
                                       "header_consistent": True}, vo if vo is not None else -1,
                                      "ntfs.logfile_index_entry")
            if r is not None:
                r["confidence"] = "medium"
                r["validation"] = "$LogFile: index entry logged for a directory; $FILE_NAME key plausible"
                r["note"] = r["note"].replace("directory index entry", "directory index entry from $LogFile", 1)
                yield r

    def _ntfs_from_index(self, ent: dict, off: int, kind: str, dir_path: str | None = None,
                         dir_ref: int | None = None) -> dict | None:
        fref, fseq = ent.get("file_ref"), ent.get("file_seq")
        nent = int(self.fs.info.get("mft_entries") or 0)
        if fref is not None and nent and fref >= max(nent, 1 << 20):
            fref = fseq = None                          # implausible reference (damaged slack header)
        if fref is not None and fref < 16:
            return None                                 # metadata files
        if fref is not None and self._ntfs_known(fref, fseq, ent["name"]):
            self.stats["duplicates"] += 1
            return None
        if fref is None and self._ntfs_live_name(dir_path if dir_path is not None else
                                                 self._ntfs_parent_path(ent["parent_ref"], ent["parent_seq"]),
                                                 ent["name"]):
            self.stats["duplicates"] += 1
            return None
        if ent["namespace"] == 2 and fref is not None:
            # DOS 8.3 alias of an entry: only useful when the long name is not there
            key = ("ntfs-ix-dos", fref, fseq, ent["parent_ref"])
            if key in self._seen:
                return None
        times = empty_times()
        for k in ("fn_created", "fn_modified", "fn_accessed", "fn_changed"):
            times[k] = ent[k]
            times[k.replace("fn_", "")] = None
        is_dir = bool(ent["flags"] & 0x10000000)
        parent_path = dir_path if dir_path is not None else self._ntfs_parent_path(ent["parent_ref"],
                                                                                    ent["parent_seq"])
        reused = None
        wiped = False
        same_name = False
        if fref is not None:
            try:
                with self.fs.lock:
                    ce = self.fs.v.get_file_entry(fref)
                    wiped = ce.number_of_attributes == 0
                    cur = ce.file_reference >> 48
                    same_name = not wiped and getattr(ce, "name", None) == ent["name"]
                reused = None if wiped else cur not in (fseq, (fseq or 0) + 1)
            except (IOError, OSError, OverflowError, ValueError):
                wiped = True
        note = ("directory index entry in index slack" if ent["slack"] else "directory index entry") + \
            (" (orphan INDX record in unallocated space)" if kind == "ntfs.index_record" else "")
        if wiped:
            note += f"; MFT entry {fref} is empty / unreadable now (content not recoverable from it)"
        elif reused:
            note += f"; MFT entry {fref} has been reused by another file (content not recoverable from it)"
        elif fref is not None:
            note += (f"; index entry of an earlier version (sequence {fseq}) of MFT entry {fref}, same name"
                     if same_name else
                     f"; MFT entry {fref} now holds a different name for the same file (renamed / moved?)")
        r = _rec(kind, ent["name"], is_dir=is_dir, size=0 if is_dir else int(ent["real_size"]), times=times,
                 source_offset=off + ent["rec_offset"],
                 ids={"mft_entry": fref, "mft_sequence": fseq, "parent_ref": ent["parent_ref"],
                      "parent_sequence": ent["parent_seq"]},
                 parent_path=parent_path, record_in_use=False if ent["slack"] else None,
                 confidence="high" if not ent["slack"] or ent.get("header_consistent") else "medium",
                 validation="INDX record: update sequence array verified; $FILE_NAME key plausible (times, name, "
                            "sizes)" + ("; index entry header consistent" if ent.get("header_consistent") else ""),
                 note=note, content="none",
                 extra={"index_slack": ent["slack"], "namespace": ent["namespace"], "alloc_size": ent["alloc_size"],
                        "flags": ent["flags"], "directory_ref": dir_ref})
        if fref is not None:
            self._seen.add(("ntfs-ix-dos", fref, fseq, ent["parent_ref"]))
        return self._emit(r, ("ntfs-ix", fref, fseq, ent["name"].lower(), ent["parent_ref"]))

    def _ntfs_indx_slack(self, rsize: int, cs: int) -> Iterator[dict]:
        """Index slack of allocated directories (raw MFT records parsed for their $I30 index allocation)."""
        fs = self.fs
        with fs.lock:
            m0 = fs.v.get_file_entry(0)
            msize = m0.get_size()
        nrec = msize // rsize
        self._total += nrec * rsize
        batch = 256
        for first in range(0, nrec, batch):
            with fs.lock:
                blob = m0.read_buffer_at_offset(min(batch, nrec - first) * rsize, first * rsize)
            self._tick(len(blob))
            for k in range(len(blob) // rsize):
                raw = blob[k * rsize:(k + 1) * rsize]
                if raw[:4] != b"FILE" or not raw[0x16] & 2 or not raw[0x16] & 1:
                    continue
                rec = parse_file_record(raw)
                if rec is None or not rec["i30_alloc"] or not rec["i30_alloc"]["runs"]:
                    continue
                mft = first + k
                ibs = rec["index_block_size"] or 4096
                dpath = self._ntfs_parent_path(mft, rec["seq"]) if mft != 5 else "/"
                vcn_bytes = 0
                for lcn, cnt in rec["i30_alloc"]["runs"]:
                    if lcn is None:
                        vcn_bytes += cnt * cs
                        continue
                    base = lcn * cs
                    nbytes = cnt * cs
                    if base + nbytes > fs.volume.size:
                        break
                    data = self._read(base, nbytes)
                    for b in range(0, len(data) - ibs + 1, ibs):
                        if data[b:b + 4] != b"INDX":
                            continue
                        ents = parse_indx(data[b:b + ibs], slack_only=True)
                        if not ents:
                            continue
                        for ent in ents:
                            if ent["parent_ref"] != mft:
                                continue          # slack entry of a different directory (stale block reuse)
                            r = self._ntfs_from_index(ent, base + b, "ntfs.index_slack", dpath, mft)
                            if r is not None:
                                yield r
                    vcn_bytes += nbytes

    # ================================================================== FAT
    def _fat_known(self):
        known: set = set()
        dirs: dict[int, str] = {}
        for e in self.fs.walk(include_deleted=True):
            c = (e.ids or {}).get("first_cluster")
            if e.is_dir and c:
                dirs.setdefault(int(c), e.path)
            known.add((int(c or 0), int(e.size or 0), e.name.lower()))
            known.add((int(c or 0), int(e.size or 0), None))
        return known, dirs

    @staticmethod
    def _fat_entry_ok(e: bytes, nclusters: int, vol_size: int) -> int:
        """1 valid short entry, 2 valid LFN, 0 end marker, -1 invalid."""
        if e[0] == 0:
            return 0
        attr = e[11]
        if attr == 0x0F:
            if e[12] != 0 or e[26] or e[27]:
                return -1
            seq = e[0] & 0x1F if e[0] != 0xE5 else 1
            return 2 if 1 <= seq <= 20 else -1
        if attr & 0xC0 or e[12] & ~0x18:
            return -1
        for i, ch in enumerate(e[0:11]):
            if ch < 0x20 and not (i == 0 and ch == 0x05):
                return -1
            if ch in b'"*+,/:;<=>?[\\]|':
                return -1
        if e[0] == 0x20:
            return -1
        ct, cd, ad, hi, wt, wd, lo, size = struct.unpack_from("<HHHHHHHI", e, 14)
        for d in (cd, ad, wd):
            if d and not (1 <= (d >> 5) & 0x0F <= 12 and 1 <= d & 0x1F <= 31):
                return -1
        for t in (ct, wt):
            if t and not (t >> 11 < 24 and (t >> 5) & 0x3F < 60 and (t & 0x1F) < 30):
                return -1
        c = lo | (hi << 16)
        if c and not (2 <= c < nclusters + 2):
            return -1
        if attr & 0x10 and size:
            return -1
        if size > vol_size:
            return -1
        return 1

    def _fat_cluster_ok(self, data: bytes) -> bool:
        fs = self.fs
        nshort = 0
        dated = 0
        for p in range(0, len(data) - 31, 32):
            e = data[p:p + 32]
            st = self._fat_entry_ok(e, fs.cluster_count, int(fs.volume.size))
            if st == 0:
                break
            if st < 0:
                return False
            if st == 1:
                nshort += 1
                if struct.unpack_from("<H", e, 24)[0]:
                    dated += 1
        dotdot = data[0:11] == b".          " and data[32:43] == b"..         "
        return dotdot or (nshort >= 2 and dated >= 1)

    def _fat(self) -> Iterator[dict]:
        fs = self.fs
        cs = fs.cluster_size
        known, live_dirs = self._fat_known()
        found: list[tuple[int, bytes]] = []
        ranges = self._ranges()
        self._total += sum(n for _, n in ranges)
        for start, length in ranges:
            pos = start
            end = start + length
            while pos < end:
                n = min(CHUNK - CHUNK % cs, end - pos)
                buf = self._read(pos, n)
                if not buf:
                    break
                for k in range(0, len(buf) - cs + 1, cs):
                    d = buf[k:k + cs]
                    if d[0] == 0 or d[0] == 0xF6 and d.count(0xF6) == cs:
                        continue
                    self.stats["candidates"] += 1
                    if self._fat_cluster_ok(d):
                        found.append((pos + k, d))
                        self.stats["valid"] += 1
                self._tick(len(buf))
                pos += len(buf)
        # link orphan folders through '.' / '..' and directory entries pointing at carved clusters
        own: dict[int, int] = {}          # carved cluster offset -> its own first cluster ('.' entry)
        parent_of: dict[int, int] = {}
        names_of_cluster: dict[int, tuple[str, int]] = {}
        for off, d in found:
            if d[0:11] == b".          ":
                own[off] = struct.unpack_from("<H", d, 26)[0] | (struct.unpack_from("<H", d, 20)[0] << 16)
                parent_of[off] = struct.unpack_from("<H", d, 58)[0] | (struct.unpack_from("<H", d, 52)[0] << 16)
            for name, _short, e, _pos, _del in fs._parse_dir(d, True):
                if e[11] & 0x10:
                    c = struct.unpack_from("<H", e, 26)[0] | (struct.unpack_from("<H", e, 20)[0] << 16)
                    if c >= 2:
                        names_of_cluster.setdefault(c, (name, off))
        cl_to_off = {c: o for o, c in own.items()}

        def path_of_cluster(c: int, depth: int = 0) -> str | None:
            if c in live_dirs:
                return live_dirs[c]
            if c == 0 or (fs.fs_type == "fat" and c == getattr(fs, "root_cluster", -1)):
                return "/"
            if depth > 32:
                return None
            if c in names_of_cluster:
                nm, holder = names_of_cluster[c]
                hc = own.get(holder)
                pp = path_of_cluster(hc, depth + 1) if hc is not None else None
                if pp is not None:
                    return (pp.rstrip("/") + "/" + nm) if pp != "/" else "/" + nm
            if c in cl_to_off:            # carved folder whose own name is lost: named after its first cluster
                par = parent_of.get(cl_to_off[c])
                pp = path_of_cluster(par, depth + 1) if par is not None else None
                base_p = pp if pp is not None else "/" + UNKNOWN_PATH
                return base_p.rstrip("/") + f"/[folder at cluster {c}]"
            return None

        for off, d in found:
            self_c = own.get(off)
            dpath = path_of_cluster(self_c) if self_c is not None else None
            for name, short, e, pos, is_del in fs._parse_dir(d, True):
                attr = e[11]
                if attr & 0x08 and not attr & 0x10:
                    continue
                c = struct.unpack_from("<H", e, 26)[0] | ((struct.unpack_from("<H", e, 20)[0] << 16)
                                                          if fs.fat_bits == 32 else 0)
                size, = struct.unpack_from("<I", e, 28)
                is_dir = bool(attr & 0x10)
                if (c, 0 if is_dir else size, name.lower()) in known or (not is_dir and c >= 2 and size and
                                                                         (c, size, None) in known):
                    self.stats["duplicates"] += 1
                    continue
                from .filesystems.fat import _dos_time
                ct, cd, ad, _hi, wt, wd = struct.unpack_from("<HHHHHH", e, 14)
                times = empty_times()
                times["created"] = _dos_time(cd, ct, e[13])
                times["modified"] = _dos_time(wd, wt)
                times["accessed"] = _dos_time(ad, 0)
                r = _rec("fat.dir_entry", name, is_dir=is_dir, size=0 if is_dir else size, times=times,
                         source_offset=off + pos, ids={"first_cluster": c, "parent_ref": self_c},
                         parent_path=dpath, record_in_use=not is_del, confidence="high" if self_c else "medium",
                         validation="orphan directory cluster: every 32-byte entry valid (names, attributes, dates, "
                                    "cluster numbers)" + ("; '.' and '..' entries present" if self_c else ""),
                         note=("entry marked deleted (0xE5)" if is_del else "entry from an orphan directory cluster"),
                         extra={"short_name": short, "times_local": True})
                if not is_dir and size and c >= 2:
                    n = -(-size // cs)
                    self._content(r, [(fs.cluster_offset(c), n * cs)], size,
                                  "contiguous clusters assumed from the first cluster")
                out = self._emit(r, ("fat", c, size, name.lower(), dpath))
                if out is not None:
                    yield out

    # ================================================================== exFAT
    @staticmethod
    def _exfat_checksum(entries: bytes) -> int:
        cs = 0
        for i, b in enumerate(entries):
            if i in (2, 3):
                continue
            cs = (((cs & 1) << 15) | (cs >> 1)) + b & 0xFFFF
        return cs

    def _exfat(self) -> Iterator[dict]:
        fs = self.fs
        cs = fs.cluster_size
        known, _dirs = self._fat_known()
        pat = re.compile(rb"[\x85\x05][\x02-\x12].{30}[\xc0\x40]", re.S)
        ranges = self._ranges()
        self._total += sum(n for _, n in ranges)
        for start, length in ranges:
            pos = start
            end = start + length
            while pos < end:
                n = min(CHUNK, end - pos)
                buf = self._read(pos, n)
                if not buf:
                    break
                for m in pat.finditer(buf):
                    p = m.start()
                    if (pos + p) % 32:
                        continue
                    self.stats["candidates"] += 1
                    sec = buf[p + 1]
                    blob = buf[p:p + 32 * (sec + 1)]
                    if len(blob) < 32 * (sec + 1):
                        blob = self._read(pos + p, 32 * (sec + 1))
                    fixed = bytearray(blob)
                    for k in range(sec + 1):
                        fixed[k * 32] |= 0x80
                    if self._exfat_checksum(bytes(fixed)) != struct.unpack_from("<H", blob, 2)[0]:
                        self.stats["invalid"] += 1
                        continue
                    if any(fixed[k * 32] != 0xC1 for k in range(2, sec + 1)):
                        self.stats["invalid"] += 1
                        continue
                    self.stats["valid"] += 1
                    r = self._exfat_record(bytes(fixed), blob[0] == 0x05, pos + p, known, cs)
                    if r is not None:
                        yield r
                self._tick(len(buf))
                pos += len(buf)

    def _exfat_record(self, ent: bytes, deleted: bool, off: int, known, cs: int) -> dict | None:
        fs = self.fs
        attr, = struct.unpack_from("<H", ent, 4)
        cts, mts, ats = struct.unpack_from("<III", ent, 8)
        st = ent[32:64]
        flags, name_len = st[1], st[3]
        valid_len, = struct.unpack_from("<Q", st, 8)
        c, size = struct.unpack_from("<IQ", st, 20)
        name = "".join(ent[k:k + 32][2:32].decode("utf-16-le", "replace") for k in range(64, len(ent), 32))
        name = name[:name_len]
        if not name:
            return None
        is_dir = bool(attr & 0x10)
        if (c, 0 if is_dir else size, name.lower()) in known or (not is_dir and c >= 2 and size and
                                                                 (c, size, None) in known):
            self.stats["duplicates"] += 1
            return None
        times = empty_times()
        times["created"] = fs._ts(cts, ent[20], ent[22])
        times["modified"] = fs._ts(mts, ent[21], ent[23])
        times["accessed"] = fs._ts(ats, 0, ent[24])
        r = _rec("exfat.entry_set", name, is_dir=is_dir, size=0 if is_dir else size, times=times,
                 source_offset=off, ids={"first_cluster": c}, record_in_use=not deleted, confidence="high",
                 validation="exFAT file entry set: SetChecksum verified over all entries",
                 note="entry set marked not in use (deleted)" if deleted else "entry set in unallocated space",
                 extra={"valid_data_length": valid_len, "no_fat_chain": bool(flags & 2),
                        "times_local": not (ent[22] & 0x80)})
        if not is_dir and size and 2 <= c < fs.cluster_count + 2:
            n = -(-size // cs)
            self._content(r, [(fs.cluster_offset(c), n * cs)], size,
                          "contiguous clusters" + (" (NoFatChain)" if flags & 2 else " assumed from the first cluster"))
        return self._emit(r, ("exfat", c, size, name.lower()))

    # ================================================================== ext
    def _ext(self) -> Iterator[dict]:
        fs = self.fs
        sb = fs._sb
        bs = fs.block_size
        ipg, = struct.unpack_from("<I", sb, 40)
        isz = struct.unpack_from("<H", sb, 88)[0] if struct.unpack_from("<I", sb, 76)[0] >= 1 else 128
        jino, = struct.unpack_from("<I", sb, 0xE0)
        incompat, = struct.unpack_from("<I", sb, 96)
        is64 = bool(incompat & 0x80)
        dsz = (struct.unpack_from("<H", sb, 254)[0] or 32) if is64 else 32
        first_data, = struct.unpack_from("<I", sb, 20)
        bpg, = struct.unpack_from("<I", sb, 32)
        blocks = self.amap.units if self.amap else fs.volume.size // bs
        groups = -(-(blocks - first_data) // bpg)
        gdt = (first_data + 1) * bs
        itables: list[tuple[int, int, int]] = []         # (first block, nblocks, group)
        for g in range(groups):
            d = self._read(gdt + g * dsz, dsz)
            if len(d) < 32:
                break
            it = struct.unpack_from("<I", d, 8)[0] | ((struct.unpack_from("<I", d, 40)[0] << 32)
                                                       if is64 and dsz >= 64 else 0)
            itables.append((it, -(-ipg * isz // bs), g))

        def inode_of_block(b: int):
            for it, nb, g in itables:
                if it <= b < it + nb:
                    return g * ipg + (b - it) * (bs // isz) + 1
            return None

        names: dict[int, tuple[str, int, int]] = {}      # inode -> (name, dir inode, source offset)
        jcopies: dict[int, tuple[int, bytes, int]] = {}  # inode -> (transaction seq, raw inode, journal offset)
        if self.journal and jino:
            try:
                for fsblock, seq, data, joff in self._jbd2(jino, bs, is64):
                    ino0 = inode_of_block(fsblock)
                    if ino0 is not None:
                        for k in range(bs // isz):
                            raw = data[k * isz:(k + 1) * isz]
                            ino = ino0 + k
                            links = struct.unpack_from("<H", raw, 26)[0]
                            if links and raw[0:2] != b"\0\0":
                                prev = jcopies.get(ino)
                                if prev is None or seq >= prev[0]:
                                    jcopies[ino] = (seq, raw, joff + k * isz)
                    else:
                        self._dirents(data, names, joff, from_journal=True)
            except Exception as e:  # noqa: BLE001 - journal damaged / unsupported variant
                self.stats["notes"].append(f"journal not fully read: {type(e).__name__}: {e}")
        # current directories: entries hidden in record-length gaps
        try:
            for e in fs.walk_allocated():
                if not e.is_dir:
                    continue
                ino = e.ids.get("inode")
                self.__dict__.setdefault("_ext_dirs", {2: "/"})[ino] = e.path
                with fs.lock:
                    le = fs.v.get_file_entry_by_inode(ino)
                    ext = [le.get_extent(i) for i in range(le.number_of_extents)]
                for o, n, f in ext:
                    if f & 1 or n > 64 << 20:
                        continue
                    self._dirents(self._read(o, n), names, o, from_journal=False, dir_ino=ino)
        except Exception as e:  # noqa: BLE001
            self.stats["notes"].append(f"directory slack not fully read: {type(e).__name__}: {e}")
        self._tick(0)
        # current state of the inodes that have journal copies / names
        for ino in sorted(set(jcopies) | set(names)):
            cur = self._ext_inode(ino, itables, ipg, isz, bs)
            if cur is None:
                continue
            cur_links = struct.unpack_from("<H", cur, 26)[0]
            cur_dtime = struct.unpack_from("<I", cur, 20)[0]
            if cur_links and not cur_dtime:
                continue                       # live inode: the walk lists it
            jc = jcopies.get(ino)
            nm = names.get(ino)
            r = self._ext_record(ino, jc, nm, cur_dtime)
            if r is not None:
                yield r

    def _ext_inode(self, ino: int, itables, ipg: int, isz: int, bs: int) -> bytes | None:
        g, idx = divmod(ino - 1, ipg)
        if g >= len(itables):
            return None
        it = itables[g][0]
        raw = self._read(it * bs + idx * isz, isz)
        return raw if len(raw) == isz else None

    def _ext_record(self, ino: int, jc, nm, cur_dtime: int) -> dict | None:
        fs = self.fs
        bs = fs.block_size
        name = nm[0] if nm else f"inode-{ino}"
        times = empty_times()
        size = 0
        is_dir = False
        r = _rec("ext.journal_inode" if jc else "ext.dir_entry", name, times=times, ids={"inode": ino},
                 source_offset=(jc[2] if jc else nm[2]), record_in_use=False,
                 parent_path=None, confidence="medium")
        if nm:
            r["ids"]["parent_ref"] = nm[1]
            r["parent_path"] = self.__dict__.get("_ext_dirs", {2: "/"}).get(nm[1]) if nm[1] else None
            r["extra"]["name_source"] = "directory entry " + ("in a journal copy" if nm[3] else "in directory slack")
        if jc:
            raw = jc[1]
            mode = struct.unpack_from("<H", raw, 0)[0]
            is_dir = (mode & 0o170000) == 0o040000
            size = struct.unpack_from("<I", raw, 4)[0] | (struct.unpack_from("<I", raw, 108)[0] << 32)
            at, ct, mt, dt = struct.unpack_from("<IIII", raw, 8)
            times["accessed"], times["changed"], times["modified"] = (at or None), (ct or None), (mt or None)
            if len(raw) > 0x94 and struct.unpack_from("<H", raw, 0x80)[0] >= 0x18:
                times["created"] = struct.unpack_from("<I", raw, 0x90)[0] or None
            r["extra"].update({"mode": mode, "journal_transaction": jc[0], "deleted_time": cur_dtime or None})
            r["is_dir"] = is_dir
            r["size"] = 0 if is_dir else size
            r["validation"] = "JBD2 journal copy of an inode-table block (descriptor tag verified); inode " + \
                              "links > 0 in the copy"
            flags = struct.unpack_from("<I", raw, 32)[0]
            if not is_dir and size and flags & 0x80000:
                runs = self._ext_extents(raw[40:100], bs)
                if runs:
                    self._content(r, runs, size, "extents from the journal copy of the inode")
                    r["confidence"] = "high"
                else:
                    r["note"] = "extent tree in the journal copy could not be followed"
            elif not is_dir and size:
                runs = self._ext_blockmap(raw[40:100], size, bs)
                if runs:
                    self._content(r, runs, size, "block map (direct / indirect blocks) from the journal copy of "
                                                 "the inode")
                    r["confidence"] = "high"
                else:
                    r["note"] = "block map in the journal copy could not be followed"
            r["note"] = (r["note"] + "; " if r["note"] else "") + \
                "earlier version of a deleted inode found in the file-system journal"
        else:
            r["validation"] = "directory entry: inode number, record length and name length consistent"
            r["note"] = (f"name of deleted inode {ino} (listed by the file-system walk as inode-{ino} under "
                         f"[Orphaned files]); no earlier inode version found")
            r["confidence"] = "medium"
        return self._emit(r, ("ext", ino))

    def _ext_blockmap(self, iblock: bytes, size: int, bs: int):
        """ext2/3 block map -> byte runs (0 = hole). Indirect blocks are read from the volume as they are now."""
        need = -(-size // bs)
        nblocks = max(1, int(self.fs.volume.size) // bs)
        ptrs = list(struct.unpack_from("<15I", iblock, 0))
        per = bs // 4
        blocks: list[int] = []

        def walk(b: int, level: int) -> bool:
            if len(blocks) >= need:
                return True
            if b == 0:
                blocks.extend([0] * min(need - len(blocks), per ** level))
                return True
            if b >= nblocks:
                return False
            data = self._read(b * bs, bs)
            for x in struct.unpack_from(f"<{per}I", data, 0):
                if len(blocks) >= need:
                    break
                if level == 1:
                    if x >= nblocks:
                        return False
                    blocks.append(x)
                elif not walk(x, level - 1):
                    return False
            return True
        for b in ptrs[:12]:
            if len(blocks) >= need:
                break
            if b >= nblocks:
                return None
            blocks.append(b)
        for lvl, b in ((1, ptrs[12]), (2, ptrs[13]), (3, ptrs[14])):
            if len(blocks) >= need:
                break
            if not walk(b, lvl):
                return None
        if not any(blocks):
            return None
        runs: list[tuple[int | None, int]] = []
        for b in blocks[:need]:
            o = None if b == 0 else b * bs
            if runs and ((o is None and runs[-1][0] is None) or
                         (o is not None and runs[-1][0] is not None and runs[-1][0] + runs[-1][1] == o)):
                runs[-1] = (runs[-1][0], runs[-1][1] + bs)
            else:
                runs.append((o, bs))
        return runs

    def _ext_extents(self, iblock: bytes, bs: int, depth_limit: int = 3):
        magic, n, _mx, depth = struct.unpack_from("<HHHH", iblock, 0)
        if magic != 0xF30A or n == 0 or n > 340:
            return None
        runs = []
        if depth == 0:
            ents = []
            for k in range(n):
                lblk, ln, hi, lo = struct.unpack_from("<IHHI", iblock, 12 + 12 * k)
                if ln > 32768:
                    ln -= 32768          # uninitialised extent
                ents.append((lblk, (hi << 32) | lo, ln))
            ents.sort()
            pos = 0
            for lblk, pblk, ln in ents:
                if lblk * bs > pos:
                    runs.append((None, lblk * bs - pos))
                runs.append((pblk * bs, ln * bs))
                pos = (lblk + ln) * bs
            return runs
        if depth_limit <= 0:
            return None
        for k in range(n):
            _lblk, lo, hi, _u = struct.unpack_from("<IIHH", iblock, 12 + 12 * k)
            child = self._read(((hi << 32) | lo) * bs, bs)
            sub = self._ext_extents(child, bs, depth_limit - 1)
            if sub is None:
                return None
            runs += sub
        return runs

    def _jbd2(self, jino: int, bs: int, fs64: bool):
        """Yield (fs block, transaction seq, data block bytes, journal byte offset) of journal block copies."""
        fs = self.fs
        with fs.lock:
            je = fs.v.get_file_entry_by_inode(jino)
            jsize = je.get_size()

        def jread(off, n):
            with fs.lock:
                return je.read_buffer_at_offset(n, off)
        sbj = jread(0, 1024)
        magic, btype = struct.unpack_from(">II", sbj, 0)
        if magic != 0xC03B3998 or btype not in (3, 4):
            return
        jbs, maxlen, first = struct.unpack_from(">III", sbj, 12)
        incompat = struct.unpack_from(">I", sbj, 40)[0] if btype == 4 else 0
        j64 = bool(incompat & 0x2)
        csum3 = bool(incompat & 0x10)
        csum2 = bool(incompat & 0x8)
        nblocks = min(maxlen, jsize // jbs)
        self._total += nblocks * jbs
        tag_size = (16 if j64 else 12) if csum3 else (12 if j64 else 8) + (0 if not csum2 else 0)
        b = first
        while b < nblocks:
            hdr = jread(b * jbs, jbs)
            self._tick(jbs)
            if len(hdr) < 12 or struct.unpack_from(">I", hdr, 0)[0] != 0xC03B3998:
                b += 1
                continue
            btype, seq = struct.unpack_from(">II", hdr, 4)
            if btype != 1:
                b += 1
                continue
            p = 12
            k = 1
            end = jbs - (4 if (csum2 or csum3) else 0)
            while p + tag_size <= end:
                if csum3:
                    lo, flags = struct.unpack_from(">II", hdr, p)
                    hi = struct.unpack_from(">I", hdr, p + 8)[0] if j64 else 0
                else:
                    lo, _ck, flags = struct.unpack_from(">IHH", hdr, p)
                    hi = struct.unpack_from(">I", hdr, p + 8)[0] if j64 else 0
                p += tag_size
                if not flags & 0x2:
                    p += 16                     # UUID follows
                fsb = (hi << 32) | lo
                jb = b + k
                if jb < nblocks:
                    data = jread(jb * jbs, jbs)
                    if flags & 0x1:
                        data = struct.pack(">I", 0xC03B3998) + data[4:]
                    yield fsb, seq, data, jb * jbs
                k += 1
                if flags & 0x8:
                    break
            b += k

    def _dirents(self, data: bytes, names: dict, base_off: int, *, from_journal: bool, dir_ino: int | None = None):
        """Collect directory entries of ext directory blocks: every entry of journal copies (names the inodes had
        then), and entries hidden in record-length gaps (deleted entries) of current directory blocks."""
        bs = self.fs.block_size
        ninodes = int(self.fs.info.get("inodes") or 0)
        for blk in range(0, len(data) - bs + 1, bs):
            d = data[blk:blk + bs]
            chain = []
            p = 0
            ok = True
            while p < bs:
                if p + 8 > bs:
                    ok = False
                    break
                ino, rl, nl, ft = struct.unpack_from("<IHBB", d, p)
                if rl < 8 or rl % 4 or p + rl > bs or 8 + nl > rl or (ft > 7 and not (ft == 0xDE and ino == 0)):
                    ok = False
                    break
                chain.append((p, ino, rl, nl))
                p += rl
            if not ok or p != bs or not any(c[1] for c in chain):
                continue
            this_dir = dir_ino
            if chain[0][3] == 1 and d[8:9] == b".":
                this_dir = chain[0][1]
            for p, ino, rl, nl in chain:
                if from_journal and ino and nl:
                    self._name(d, p, ino, nl, names, this_dir, base_off + blk + p, True)
                q = p + ((8 + nl + 3) & ~3)
                while q + 12 <= p + rl:
                    hi, hrl, hnl, hft = struct.unpack_from("<IHBB", d, q)
                    hneed = (8 + hnl + 3) & ~3
                    if hi and hnl and hft <= 7 and hrl >= hneed and hrl % 4 == 0 and q + hneed <= p + rl and \
                            (not ninodes or hi <= ninodes):
                        if self._name(d, q, hi, hnl, names, this_dir, base_off + blk + q, from_journal):
                            q += hneed
                            continue
                    q += 4

    @staticmethod
    def _name(d: bytes, p: int, ino: int, nl: int, names: dict, dir_ino, off: int, from_journal: bool) -> bool:
        raw = d[p + 8:p + 8 + nl]
        try:
            nm = raw.decode("utf-8")
        except UnicodeDecodeError:
            return False
        if not nm or nm in (".", "..") or any(ord(c) < 0x20 for c in nm) or "/" in nm:
            return False
        names.setdefault(ino, (nm, dir_ino, off, from_journal))
        return True


def metadata_carve(fs, **kw) -> tuple[list[dict], dict]:
    """Convenience: run :class:`MetaCarver` and return (results, stats)."""
    mc = MetaCarver(fs, **kw)
    res = list(mc.run())
    return res, mc.stats


# =============================================================================================== locators
def recovered_locator(image_path: str, volume_id: str, r: dict) -> dict | None:
    """JSON-able locator for the content of a recovered entry, or None when no content is offered."""
    if r["content"] == "resident" and r.get("resident_data") is not None:
        return {"v": 1, "kind": "metacarved", "image": image_path, "volume": volume_id,
                "size": len(r["resident_data"]), "resident": r["resident_data"].hex(), "runs": None,
                "source_offset": r["source_offset"]}
    if r["content"] == "runs" and r.get("runs"):
        return {"v": 1, "kind": "metacarved", "image": image_path, "volume": volume_id, "size": int(r["size"]),
                "runs": r["runs"], "resident": None, "source_offset": r["source_offset"]}
    return None


def open_recovered(locator: dict, *, passwords=(), bitlocker_keys=()):
    """Read-only seekable stream over a recovered entry's content (any process)."""
    from . import _cached_image, _default_keys
    from ._io import ReaderIO
    if locator.get("resident") is not None:
        data = bytes.fromhex(locator["resident"])
        return ReaderIO(lambda o, n: data[o:o + n], len(data), name="metacarved:resident")
    path = locator["image"]
    dp, dk = _default_keys.get(os.path.abspath(path), ((), ()))
    img = _cached_image(path, tuple(passwords) or dp, tuple(bitlocker_keys) or dk)
    vid = locator["volume"]
    vol = img.volume(vid, include_vss=str(vid).startswith("vss"))
    return ReaderIO(runs_reader(vol.read, locator["runs"], int(locator["size"])), int(locator["size"]),
                    name=f"metacarved:{vid}@{locator.get('source_offset')}")


def runs_reader(read: Callable[[int, int], bytes], runs, size: int):
    starts = []
    acc = 0
    for o, n in runs:
        starts.append(acc)
        acc += n

    def read_at(off: int, n: int) -> bytes:
        end = min(off + n, size)
        out = []
        pos = off
        for i, (o, ln) in enumerate(runs):
            s = starts[i]
            if pos >= end:
                break
            if pos >= s + ln:
                continue
            k = min(end, s + ln) - pos
            if o is None:
                out.append(b"\0" * k)
            else:
                out.append(read(o + pos - s, k))
            pos += k
        if pos < end:
            out.append(b"\0" * 0)
        return b"".join(out)
    return read_at
