"""Deleted-file status ("Deleted" vs "Deleted - overwritten", as EnCase / X-Ways report it).

For a deleted entry the file system no longer protects its data clusters. Whether the bytes that can still be read
at the entry's recorded (or assumed) location are the deleted file's content depends on whether those clusters were
allocated to another file since. This module answers that question from the volume's allocation structures:

* NTFS   - ``$Bitmap`` (MFT entry 6), cluster granularity; data runs from the deleted MFT entry
* FAT    - the FAT itself (a non-zero entry = cluster in use); runs = contiguous assumption from the first cluster
           (FAT zeroes the chain on delete - the method is recorded)
* exFAT  - the allocation bitmap; NoFatChain files are contiguous by definition
* ext    - the block-group block bitmaps; extents of the deleted inode (usually cleared by ext3/ext4)

Status values (stable API, stored in ``recovery_status.status``):

  recoverable            no cluster of the entry is allocated to another file now
  partially_overwritten  some clusters are allocated now (fraction + byte ranges inside the file are reported)
  overwritten            every cluster is allocated now - the bytes there belong to the current allocation
  fragmentation_suspected  FAT/exFAT: the run assumed contiguous crosses the first cluster of another entry (or the
                         cluster such a fragmented file most likely continued in): the recovered bytes are probably
                         not all this file's (the FAT chain that recorded the fragments is erased on delete)
  resident               the content is stored inside the metadata record itself (NTFS resident data)
  no_content             the entry records no data clusters (empty file, cleared block pointers)
  unknown                allocation could not be determined (unsupported file system, unreadable metadata)

Only the image is read. Nothing here decides what is *shown* as content: callers must not present bytes of
overwritten ranges as the deleted file's content (analyser/ingest/recovery_ingest.py excludes / annotates them).
"""
from __future__ import annotations

import struct
from collections import OrderedDict

STATUSES = ("recoverable", "partially_overwritten", "overwritten", "fragmentation_suspected", "resident", "no_content",
            "unknown")
STATUS_LABELS = {
    "recoverable": "Deleted - recoverable",
    "partially_overwritten": "Deleted - partially overwritten",
    "overwritten": "Deleted - overwritten",
    "fragmentation_suspected": "Deleted - recovered content doubtful (file was fragmented)",
    "resident": "Deleted - recoverable (resident data)",
    "no_content": "Deleted - no data recorded",
    "unknown": "Deleted - allocation not determined",
}
_BLOCK = 65536


class AllocationMap:
    """Current allocation state of the allocation units (clusters / blocks) of one file system."""

    def __init__(self, fs):
        self.fs = fs
        self.fs_type = fs.fs_type
        self.unit = 0
        self._cache: OrderedDict = OrderedDict()
        self.units = 0
        self.method = ""
        t = self.fs_type
        if t == "ntfs":
            self.unit = int(fs.cluster_size)
            self.units = int(fs.volume.size) // self.unit
            with fs.lock:
                self._bm = fs.v.get_file_entry(6)       # $Bitmap
                self._bm_size = self._bm.get_size()
            self.method = "$Bitmap"
        elif t in ("fat", "exfat"):
            self.unit = int(fs.cluster_size)
            self.units = int(fs.cluster_count)
            self.method = "FAT" if t == "fat" else "exFAT allocation bitmap"
        elif t == "ext":
            self._ext_setup()
            self.method = "block bitmaps"
        else:
            raise ValueError(f"allocation state of {t or 'this'} file systems is not supported")

    # ------------------------------------------------------------------ unit <-> byte offset
    def unit_of(self, vol_off: int) -> int:
        if self.fs_type in ("fat", "exfat"):
            return (vol_off - self.fs.heap_offset) // self.unit + 2
        return vol_off // self.unit

    def offset_of(self, unit: int) -> int:
        if self.fs_type in ("fat", "exfat"):
            return self.fs.heap_offset + (unit - 2) * self.unit
        return unit * self.unit

    def valid_unit(self, u: int) -> bool:
        if self.fs_type in ("fat", "exfat"):
            return 2 <= u < self.units + 2
        return 0 <= u < self.units

    # ------------------------------------------------------------------ state
    def allocated(self, u: int) -> bool | None:
        """True if unit ``u`` is in use now, None if unknown / outside the volume."""
        if not self.valid_unit(u):
            return None
        t = self.fs_type
        try:
            if t == "ntfs":
                byte = self._ntfs_byte(u >> 3)
                return None if byte is None else bool(byte >> (u & 7) & 1)
            if t == "fat":
                with self.fs.lock:
                    return self.fs.fat_entry(u) != 0
            if t == "exfat":
                with self.fs.lock:
                    if not self.fs.bitmap:
                        return None
                    return bool(self.fs._cluster_in_use(u))
            if t == "ext":
                return self._ext_alloc(u)
        except Exception:  # noqa: BLE001 - unreadable allocation structure
            return None
        return None

    def _ntfs_byte(self, bi: int) -> int | None:
        blk_i, off = divmod(bi, _BLOCK)
        blk = self._cache.get(blk_i)
        if blk is None:
            start = blk_i * _BLOCK
            if start >= self._bm_size:
                return None
            with self.fs.lock:
                blk = self._bm.read_buffer_at_offset(min(_BLOCK, self._bm_size - start), start)
            self._cache[blk_i] = blk
            if len(self._cache) > 64:
                self._cache.popitem(last=False)
        return blk[off] if off < len(blk) else None

    def _ext_setup(self):
        fs = self.fs
        sb = fs._sb
        self.unit = int(fs.block_size)
        blocks_lo, = struct.unpack_from("<I", sb, 4)
        self._first_data, = struct.unpack_from("<I", sb, 20)
        self._bpg, = struct.unpack_from("<I", sb, 32)
        incompat, = struct.unpack_from("<I", sb, 96)
        self._is64 = bool(incompat & 0x80)
        ds = struct.unpack_from("<H", sb, 254)[0] if self._is64 else 32
        self._desc_size = ds or 32
        self.units = blocks_lo | ((struct.unpack_from("<I", sb, 336)[0] << 32) if self._is64 else 0)
        self._gdt_off = (self._first_data + 1) * self.unit

    def _ext_alloc(self, b: int) -> bool | None:
        if b < self._first_data:
            return True
        g, idx = divmod(b - self._first_data, self._bpg)
        bits = self._cache.get(g)
        if bits is None:
            src = self.fs.volume.source
            d = src.read_at(self._gdt_off + g * self._desc_size, self._desc_size)
            if len(d) < 32:
                return None
            bb = struct.unpack_from("<I", d, 0)[0]
            if self._is64 and self._desc_size >= 64:
                bb |= struct.unpack_from("<I", d, 32)[0] << 32
            flags = struct.unpack_from("<H", d, 18)[0]
            bits = b"" if flags & 0x2 else src.read_at(bb * self.unit, (self._bpg + 7) // 8)
            self._cache[g] = bits
            if len(self._cache) > 256:
                self._cache.popitem(last=False)
        if not bits:            # BLOCK_UNINIT: never used
            return False
        if idx // 8 >= len(bits):
            return None
        return bool(bits[idx // 8] >> (idx & 7) & 1)

    # ------------------------------------------------------------------ runs
    def check_runs(self, runs, size: int | None = None) -> dict:
        """Allocation state of byte runs ``[(volume_offset, length), ...]`` (``None`` offset = sparse, skipped)
        in file order. Returns units total / allocated / unknown and the overwritten ranges as
        ``[(file_offset, length)]`` (merged) clipped to ``size``."""
        total = alloc = unknown = 0
        ranges: list[list[int]] = []
        fpos = 0
        u = self.unit
        limit = size if size is not None else None
        for off, ln in runs:
            if ln <= 0:
                continue
            if limit is not None and fpos >= limit:
                break
            ln_eff = ln if limit is None else min(ln, limit - fpos)
            if off is None:
                fpos += ln
                continue
            first = self.unit_of(off)
            n = -(-ln_eff // u)
            for k in range(n):
                st = self.allocated(first + k)
                total += 1
                if st is None:
                    unknown += 1
                elif st:
                    alloc += 1
                    a = fpos + k * u
                    b = min(fpos + (k + 1) * u, fpos + ln_eff)
                    if ranges and ranges[-1][0] + ranges[-1][1] == a:
                        ranges[-1][1] += b - a
                    else:
                        ranges.append([a, b - a])
            fpos += ln
        return {"units": total, "allocated": alloc, "unknown": unknown, "ranges": ranges, "unit_size": u}


def classify(check: dict | None, *, resident: bool = False, has_data: bool = True) -> dict:
    """Status dict from :meth:`AllocationMap.check_runs` output."""
    if resident:
        return {"status": "resident", "overwritten_pct": 0.0, "ranges": [], "units": 0, "allocated": 0}
    if not has_data:
        return {"status": "no_content", "overwritten_pct": 0.0, "ranges": [], "units": 0, "allocated": 0}
    if check is None:
        return {"status": "unknown", "overwritten_pct": None, "ranges": [], "units": 0, "allocated": 0}
    n, a, unk = check["units"], check["allocated"], check["unknown"]
    if n == 0:
        st = "no_content"
    elif unk == n:
        st = "unknown"
    elif a == 0 and unk == 0:
        st = "recoverable"
    elif a >= n - unk and unk == 0:
        st = "overwritten"
    elif a == 0:
        st = "unknown" if unk else "recoverable"
    else:
        st = "partially_overwritten"
    pct = round(100.0 * a / n, 2) if n else 0.0
    return {"status": st, "overwritten_pct": pct, "ranges": check["ranges"][:500], "units": n, "allocated": a,
            "unknown_units": unk, "unit_size": check.get("unit_size")}


# ---------------------------------------------------------------------------------------------- per entry
def entry_runs(fs, key: dict, size: int | None, stream: str | None = None):
    """(runs, method, resident) of a deleted entry, from its file-system key (``FileEntry._key`` / locator key).
    runs: [(volume_offset | None, length)] in file order, or None if not determinable."""
    if key.get("virtual") or key.get("broken"):
        return None, "virtual entry", False
    t = fs.fs_type
    if t == "ntfs":
        if stream:
            return None, "named stream: extents not exposed", False
        with fs.lock:
            e = fs.v.get_file_entry(int(key["mft"]))
            if key.get("seq") is not None and (e.file_reference >> 48) != key["seq"]:
                return None, "MFT entry reused (sequence changed)", False
            if not e.has_default_data_stream():
                return [], "no $DATA attribute", False
            n = e.number_of_extents
            if n == 0:
                return [], "resident $DATA in the MFT entry", e.get_size() > 0
            runs = []
            for i in range(n):
                off, ln, flags = e.get_extent(i)
                runs.append((None if flags & 1 else int(off), int(ln)))
        return runs, "data runs of the deleted MFT entry", False
    if t in ("fat", "exfat"):
        first = int(key.get("c") or 0)
        s = int(key.get("s") or 0)
        if key.get("d") or s == 0 or first < 2:
            return [], "no data clusters recorded", False
        n = -(-s // fs.cluster_size)
        method = ("contiguous by definition (NoFatChain)" if key.get("nfc") else
                  "contiguous clusters assumed from the first cluster (the FAT chain is cleared on delete)")
        return [(fs.cluster_offset(first), n * fs.cluster_size)], method, False
    if t == "ext":
        with fs.lock:
            e = fs.v.get_file_entry_by_inode(int(key["id"]))
            n = e.number_of_extents
            runs = []
            for i in range(n):
                off, ln, flags = e.get_extent(i)
                runs.append((None if flags & 1 else int(off), int(ln)))
        if not runs:
            return [], "block pointers / extents cleared in the deleted inode", False
        return runs, "extents of the deleted inode", False
    return None, f"{t}: not supported", False


def deleted_status(fs, key: dict, size: int | None, amap: AllocationMap | None = None,
                   stream: str | None = None) -> dict:
    """Status of one deleted entry (see module doc)."""
    try:
        runs, method, resident = entry_runs(fs, key, size, stream)
    except Exception as e:  # noqa: BLE001
        return {"status": "unknown", "overwritten_pct": None, "ranges": [], "method": f"error: {e}"}
    if runs is None:
        return {"status": "unknown", "overwritten_pct": None, "ranges": [], "method": method}
    if resident:
        r = classify(None, resident=True)
    elif not runs or not size:
        r = classify(None, has_data=False)
    else:
        try:
            amap = amap or AllocationMap(fs)
            r = classify(amap.check_runs(runs, size))
        except Exception as e:  # noqa: BLE001
            r = {"status": "unknown", "overwritten_pct": None, "ranges": [], "method": f"error: {e}"}
            return r
        r["allocation_source"] = amap.method
    r["method"] = method
    return r


def fat_fragmentation_suspects(fs) -> dict[str, str]:
    """FAT / exFAT: deleted files whose contiguous-cluster recovery is doubtful. {fs path: reason}.

    A deleted FAT file is read from its first cluster assuming contiguous clusters (the chain is erased). When that
    run contains the FIRST cluster of another directory entry, the file cannot have been contiguous there: its
    recovered bytes after that point belong to another file. A fragmented file most likely continued in the next
    free cluster after its run; a deleted file whose assumed run contains that cluster is flagged too."""
    if fs.fs_type not in ("fat", "exfat"):
        return {}
    ents = []
    firsts: dict[int, set] = {}
    for e in fs.walk(include_deleted=True):
        c = int((e.ids or {}).get("first_cluster") or 0)
        if c < 2 or e.virtual:
            continue
        firsts.setdefault(c, set()).add(e.name)
        if e.deleted and not e.is_dir and e.size and not (e._key or {}).get("nfc"):
            ents.append((c, -(-int(e.size) // fs.cluster_size), e.path, e.name))
    out: dict[str, str] = {}
    try:
        amap = AllocationMap(fs)
    except Exception:  # noqa: BLE001
        amap = None
    conflicted = []
    for c, n, path, name in ents:
        hit = [k for k in range(c + 1, c + n) if k in firsts]
        if hit:
            who = sorted({x for k in hit for x in firsts[k]})[:3]
            out[path] = (f"fragmentation suspected: the clusters assumed contiguous ({c}-{c + n - 1}) include "
                         f"cluster(s) {', '.join(map(str, hit[:5]))} where other entries start ({', '.join(who)}); "
                         f"bytes from offset {(hit[0] - c) * fs.cluster_size} on are probably not this file's")
            conflicted.append((c, n, name))
    for c, n, name in conflicted:
        k = c + 1
        while k < c + 4096 and (k in firsts or (amap is not None and amap.allocated(k))):
            k += 1
        for c2, n2, path2, name2 in ents:
            if c2 != c and c2 < k < c2 + n2 and path2 not in out:
                out[path2] = (f"fragmentation suspected: cluster {k} inside the assumed contiguous run "
                              f"({c2}-{c2 + n2 - 1}) is where the fragmented deleted file {name} most likely "
                              f"continued; the recovered content may mix the two files")
    return out


def content_note(status: dict) -> str | None:
    """Neutral sentence for the item detail / report about what the readable bytes are."""
    st = status.get("status")
    if st == "fragmentation_suspected":
        return status.get("fragmentation") or "fragmentation suspected: recovered content may be wrong"
    if st == "overwritten":
        return ("overwritten: every cluster of this deleted entry is now allocated to another file; the bytes at "
                "its recorded location belong to the current allocation and are not presented as its content")
    if st == "partially_overwritten":
        rng = ", ".join(f"{a}-{a + n - 1}" for a, n in (status.get("ranges") or [])[:10])
        return (f"partially overwritten: {status.get('overwritten_pct')}% of the clusters are now allocated to "
                f"other files; bytes {rng}{' ...' if len(status.get('ranges') or []) > 10 else ''} of the content "
                f"belong to the current allocation")
    return None
