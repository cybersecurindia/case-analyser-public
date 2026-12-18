"""Map raw-search hits (media / volume byte offsets) to what owns the bytes, and search across fragment junctions.

:class:`VolumeMap` walks one volume's file system once (allocated AND deleted entries) and records, in volume byte
coordinates:

* ``file``     - logical data of an allocated file / alternate data stream (from its data runs)
* ``dir``      - directory data (FAT directory clusters / root directory area)
* ``dentry``   - a FAT directory entry (+ its long-name entries) - names live there
* ``slack``    - file slack of an allocated file (bytes between its logical end and the end of its last cluster)
* ``deleted``  - data runs still recorded for a deleted entry (FAT: contiguous assumption from the first cluster,
                 exactly as the file view recovers it; NTFS: runs of the unused MFT record)
* ``fs``       - file-system structures with a fixed position (boot sector / reserved area, FAT tables)
* ``unallocated`` - free clusters

NTFS resident data (small files, resident streams) lives inside an MFT record: a hit inside ``$MFT`` is attributed
to the record's own file (``resident``). Lookup precedence: dentry > file/dir > slack > deleted > fs > unallocated
> "allocated, not attributed" (in use but no walked entry claims it). Backends without block maps (HFS+, APFS,
F2FS) yield only unallocated / not-attributed. Read-only; nothing is written.
"""
from __future__ import annotations

import bisect
import os
import threading
from collections import OrderedDict
from typing import Callable

from .rawscan import merge

KIND_RANK = {"dentry": 0, "file": 1, "dir": 1, "slack": 2, "deleted": 3, "fs": 4}
MAX_DELETED_BACK = 256


class _Intervals:
    """Sorted, possibly overlapping intervals with payloads; point query returns the best-ranked covering one."""

    def __init__(self, items: list[tuple[int, int, int, dict]]):
        # items: (start, end, rank, payload)
        items.sort(key=lambda x: (x[0], x[2], x[1]))
        self.starts = [x[0] for x in items]
        self.items = items
        pm, m = [], -1
        for x in items:
            m = max(m, x[1])
            pm.append(m)
        self.prefmax = pm

    def query(self, off: int) -> dict | None:
        i = bisect.bisect_right(self.starts, off) - 1
        best = None
        n = 0
        while i >= 0 and self.prefmax[i] > off and n < 100_000:
            s, e, rank, p = self.items[i]
            if s <= off < e and (best is None or rank < best[0] or (rank == best[0] and s > best[1])):
                best = (rank, s, p)
            i -= 1
            n += 1
        return best[2] if best else None

    def __len__(self):
        return len(self.items)


class VolumeMap:
    def __init__(self, vol, cancel: Callable[[], bool] | None = None):
        self.volume = vol
        self.fs_type = vol.fs_type
        self.error = None
        self.files: list[dict] = []          # data-run records used by the fragment-junction pass
        self.mft_records: dict[int, dict] = {}
        self.mft_runs: list[tuple[int, int, int]] = []   # (vol start, vol end, logical start) of $MFT
        self.mft_entry_size = 1024
        items: list = []
        self.unalloc: list[tuple[int, int]] = []
        fs = None
        try:
            fs = vol.open_fs()
        except Exception as ex:  # noqa: BLE001
            self.error = f"file system could not be opened: {ex}"
        self.fs = fs
        if fs is not None:
            try:
                self.unalloc = merge((o, o + n) for o, n in fs.unallocated_ranges())
            except Exception as ex:  # noqa: BLE001
                self.error = f"unallocated map unavailable: {ex}"
            try:
                self._walk(fs, items, cancel)
            except Exception as ex:  # noqa: BLE001
                self.error = f"file-system walk incomplete: {ex}"
        self.iv = _Intervals(items)
        self.un_starts = [s for s, _e in self.unalloc]

    # ------------------------------------------------------------------ building
    def _add_runs(self, items, runs, kind, fe, stream=None, logical=True):
        lpos = 0
        rec = {"path": fe.path, "stream": stream, "deleted": bool(fe.deleted), "kind": kind}
        out = []
        for off, ln in runs:
            if ln <= 0:
                continue
            p = dict(rec, lstart=lpos if logical else None, rstart=int(off))
            items.append((int(off), int(off + ln), KIND_RANK[kind], p))
            out.append((int(off), int(ln)))
            lpos += ln
        if kind in ("file", "deleted") and len(out) > 1:
            self.files.append({**rec, "runs": out})

    def _walk(self, fs, items, cancel):
        t = fs.fs_type
        if t in ("fat", "exfat"):
            self._fat_static(fs, items)
        if t == "ext":
            self._ext_journal(fs, items)
        if t == "ntfs":
            try:
                self.mft_entry_size = int(fs.v.mft_entry_size or 1024)
            except Exception:  # noqa: BLE001
                pass
        for i, fe in enumerate(fs.walk(include_deleted=True)):
            if cancel is not None and i % 512 == 0 and cancel():
                return
            if fe.virtual:
                continue
            try:
                if t in ("fat", "exfat"):
                    self._fat_entry(fs, fe, items)
                elif t == "ntfs":
                    self._ntfs_entry(fs, fe, items)
                else:
                    self._generic_entry(fs, fe, items)
            except Exception:  # noqa: BLE001 - one unreadable entry never stops the map
                continue

    def _ext_journal(self, fs, items):
        """ext3/4 journal (inode 8): file-system metadata - names and data of recent writes often appear there."""
        try:
            with fs.lock:
                e = fs.v.get_file_entry_by_inode(8)
                ext = [e.get_extent(i) for i in range(e.number_of_extents)]
        except Exception:  # noqa: BLE001
            return
        for o, ln, f in ext:
            if not f & 1:
                items.append((o, o + ln, KIND_RANK["fs"], {"kind": "fs", "label": "ext journal (inode 8)"}))
        try:                                  # the root directory (inode 2) is not a walked entry
            with fs.lock:
                e = fs.v.get_file_entry_by_inode(2)
                ext = [e.get_extent(i) for i in range(e.number_of_extents)]
        except Exception:  # noqa: BLE001
            return
        for o, ln, f in ext:
            if not f & 1:
                items.append((o, o + ln, KIND_RANK["dir"], {"kind": "dir", "path": "/", "stream": None,
                                                            "deleted": False, "label": "root directory"}))

    def _fat_static(self, fs, items):
        rank = KIND_RANK["fs"]
        if getattr(fs, "fat_offset", 0):
            items.append((0, fs.fat_offset, rank, {"kind": "fs", "label": "boot sector / reserved area"}))
        ro = getattr(fs, "root_offset", None)
        if ro and fs.fat_offset < ro:
            items.append((fs.fat_offset, ro, rank, {"kind": "fs", "label": "file allocation tables (FAT)"}))
        if getattr(fs, "root_size", 0):
            items.append((ro, ro + fs.root_size, KIND_RANK["dir"],
                          {"kind": "dir", "path": "/", "stream": None, "deleted": False, "label": "root directory"}))

    def _fat_entry(self, fs, fe, items):
        key = fe._key
        de = key.get("de")
        if de is not None and de >= 0:
            nlfn = 0
            short = (fe.extra or {}).get("short_name")
            if short and short != fe.name:
                nlfn = -(-len(fe.name) // 13)
            items.append((de - 32 * nlfn, de + 32, KIND_RANK["dentry"],
                          {"kind": "dentry", "path": fe.path, "stream": None, "deleted": bool(fe.deleted)}))
        cs = fs.cluster_size
        c = key.get("c") or 0
        if c < 2:
            return
        if fe.is_dir:
            with fs.lock:
                runs = fs._dir_runs(c, bool(key.get("del")))
            if runs:
                self._add_runs(items, [(fs.cluster_offset(s), n * cs) for s, n in runs],
                               "deleted" if fe.deleted else "dir", fe, logical=False)
            return
        size = key.get("s") or 0
        if size <= 0:
            return
        if fe.deleted:
            nclus = -(-size // cs)
            self._add_runs(items, [(fs.cluster_offset(c), size)] if nclus else [], "deleted", fe)
            return
        runs = fs._file_runs(fe)
        left, data = size, []
        for s, n in runs:
            k = min(left, n * cs)
            if k > 0:
                data.append((fs.cluster_offset(s), k))
            left -= k
        self._add_runs(items, data, "file", fe)
        for off, ln in fs.entry_slack(fe):
            items.append((off, off + ln, KIND_RANK["slack"], {"kind": "slack", "path": fe.path, "stream": None,
                                                              "deleted": False}))

    def _ntfs_entry(self, fs, fe, items):
        key = fe._key
        mft = key.get("mft")
        if mft is None:
            return
        self.mft_records.setdefault(mft, {"path": fe.path, "deleted": bool(fe.deleted)})
        with fs.lock:
            e = fs._entry(key)
            streams = [(None, e)] if e.has_default_data_stream() else []
            for i in range(e.number_of_alternate_data_streams):
                a = e.get_alternate_data_stream(i)
                streams.append((a.name, a))
            ext_by = []
            for name, obj in streams:
                n = obj.number_of_extents
                ext_by.append((name, [obj.get_extent(i) for i in range(n)], obj.get_size()))
        compressed = bool((fe.attributes or 0) & (0x800 | 0x4000))
        from .filesystems import extent_slack
        for name, ext, size in ext_by:
            if not ext:
                continue
            if any(f & 0x2 for _o, _l, f in ext) or compressed:
                # compressed / encrypted: the on-disk layout is not the logical layout - attribute clusters only
                runs = [(o, ln) for o, ln, f in ext if not f & 1]
                self._add_runs(items, runs, "deleted" if fe.deleted else "file", fe, stream=name, logical=False)
                continue
            data, slack = extent_slack(ext, size)
            self._add_runs(items, data, "deleted" if fe.deleted else "file", fe, stream=name)
            if mft == 0 and name is None and not fe.deleted:
                lp = 0
                for o, ln in data:
                    self.mft_runs.append((o, o + ln, lp))
                    lp += ln
            if not fe.deleted:
                for off, ln in slack:
                    items.append((off, off + ln, KIND_RANK["slack"], {"kind": "slack", "path": fe.path,
                                                                      "stream": name, "deleted": False}))

    def _generic_entry(self, fs, fe, items):
        split = getattr(fs, "_split", None)
        if split is None or fe.link_target:
            return
        data, slack = split(fe)
        if fe.is_dir:
            self._add_runs(items, data + slack, "deleted" if fe.deleted else "dir", fe, logical=False)
            return
        self._add_runs(items, data, "deleted" if fe.deleted else "file", fe)
        if not fe.deleted:
            for off, ln in slack:
                items.append((off, off + ln, KIND_RANK["slack"], {"kind": "slack", "path": fe.path, "stream": None,
                                                                  "deleted": False}))

    # ------------------------------------------------------------------ lookup
    def is_unallocated(self, off: int) -> bool:
        i = bisect.bisect_right(self.un_starts, off) - 1
        return i >= 0 and self.unalloc[i][0] <= off < self.unalloc[i][1]

    def locate(self, off: int) -> dict:
        """{location, owner_path, owner_stream, logical_offset, deleted, label, unallocated} for a volume offset."""
        p = self.iv.query(off)
        un = self.is_unallocated(off) if self.unalloc else None
        out = {"location": None, "owner_path": None, "owner_stream": None, "logical_offset": None,
               "label": None, "unallocated": un}
        if p is not None:
            k = p["kind"]
            out["owner_path"] = p.get("path")
            out["owner_stream"] = p.get("stream")
            if p.get("lstart") is not None:
                # logical offset = lstart + (off - run start); recover run start from the interval list
                out["logical_offset"] = self._logical(off, p)
            if k == "file" and p.get("path") == "/$MFT" and self.mft_runs:
                rec = self._mft_record(off)
                if rec is not None:
                    num, r = rec
                    if r is not None:
                        out.update(location="deleted" if r["deleted"] else "resident", owner_path=r["path"],
                                   owner_stream=None, logical_offset=None,
                                   label=f"MFT record {num} (resident data / attributes of {r['path']})")
                    else:
                        out.update(location="fs", owner_path="/$MFT", label=f"MFT record {num} (not in use)")
                    return out
            loc = {"file": "file", "dir": "fs", "dentry": "fs", "slack": "slack", "deleted": "deleted",
                   "fs": "fs"}[k]
            if k == "dentry":
                out["label"] = f"directory entry of {p.get('path')}"
            elif k == "dir":
                out["label"] = p.get("label") or f"directory {p.get('path')}"
            elif k == "fs":
                out["label"] = p.get("label")
            elif k == "slack":
                out["label"] = f"file slack of {p.get('path')}"
            elif k == "deleted":
                out["label"] = f"deleted {p.get('path')}" + (" (now unallocated)" if un else
                                                             " (clusters re-used by allocated data)")
            out["location"] = loc
            return out
        if un:
            out.update(location="unallocated", label="unallocated space")
        elif self.fs is None:
            out.update(location="volume", label=self.error or "volume without a readable file system")
        else:
            out.update(location="fs", label="allocated, not attributed to a file (file-system metadata / "
                                            "journal / unknown)")
        return out

    @staticmethod
    def _logical(off: int, p: dict) -> int | None:
        return p["lstart"] + (off - p["rstart"]) if p.get("rstart") is not None else None

    def _mft_record(self, off: int):
        for s, e, lp in self.mft_runs:
            if s <= off < e:
                num = (lp + off - s) // self.mft_entry_size
                return num, self.mft_records.get(num)
        return None


# ---------------------------------------------------------------------------- cache (per process)
_lock = threading.Lock()
_cache: "OrderedDict[tuple, VolumeMap]" = OrderedDict()


def volume_map(vol, cancel=None) -> VolumeMap:
    path = getattr(getattr(vol, "image", None), "path", None) or ""
    try:
        st = os.stat(path)
        sig = (st.st_size, int(st.st_mtime))
    except OSError:
        sig = None
    k = (path, vol.id, sig)
    with _lock:
        m = _cache.get(k)
        if m is not None:
            _cache.move_to_end(k)
            return m
    m = VolumeMap(vol, cancel=cancel)
    with _lock:
        _cache[k] = m
        while len(_cache) > 4:
            _cache.popitem(last=False)
    return m


# ---------------------------------------------------------------------------- locating hits
class Locator:
    """Resolve (source, offset) of a hit to media / volume coordinates and the owning object."""

    def __init__(self, img, cancel=None):
        self.img = img
        self.cancel = cancel
        from .rawscan import scan_volumes
        self.vols = scan_volumes(img)
        self.by_id = {v.id: v for v in self.vols}
        self.maps: dict[str, VolumeMap] = {}

    def vmap(self, vid: str) -> VolumeMap:
        m = self.maps.get(vid)
        if m is None:
            m = self.maps[vid] = volume_map(self.by_id[vid], cancel=self.cancel)
        return m

    def resolve(self, source: str, offset: int, length: int = 1) -> dict:
        out = {"media_offset": None, "volume_id": None, "volume_offset": None, "fs_type": None}
        if source == "media":
            out["media_offset"] = offset
            vol = None
            for v in self.vols:
                if v.offset is not None and v.offset <= offset < v.offset + v.size:
                    vol = v
                    break
            if vol is None:
                out.update(location="outside", label="outside every partition (gap / unpartitioned space)",
                           owner_path=None, owner_stream=None, logical_offset=None, unallocated=None)
                return out
            out["volume_id"] = vol.id
            out["fs_type"] = vol.fs_type
            if vol.encrypted:
                out.update(volume_offset=offset - vol.offset, location="encrypted",
                           label=f"{vol.encrypted} volume {vol.id} (ciphertext on the media)", owner_path=None,
                           owner_stream=None, logical_offset=None, unallocated=None)
                return out
            vo = offset - vol.offset
        else:
            vol = self.by_id.get(source)
            if vol is None:
                out.update(location="volume", label=f"volume {source}", owner_path=None, owner_stream=None,
                           logical_offset=None, unallocated=None)
                return out
            out["volume_id"] = vol.id
            out["fs_type"] = vol.fs_type
            vo = offset
            if vol.offset is not None and not vol.encrypted:
                out["media_offset"] = vol.offset + offset
        out["volume_offset"] = vo
        m = self.vmap(vol.id)
        loc = m.locate(vo)
        out.update(loc)
        if length > 1:
            end = m.locate(vo + length - 1)
            if (end["location"], end["owner_path"]) != (loc["location"], loc["owner_path"]):
                out["spans"] = end["label"] or " ".join(x for x in (end["location"], end["owner_path"]) if x)
        return out


# ---------------------------------------------------------------------------- fragment junctions
def junction_hits(vol, vmap: VolumeMap, variants, overlap: int, *, include_deleted: bool = True,
                  cancel=None) -> list[dict]:
    """Search across the junctions between consecutive data runs of fragmented files (a term split over two
    non-adjacent clusters is invisible to a physical scan). Returns hits {offset (volume, of the first byte),
    length, variant, path, stream, deleted, logical_offset, junction}."""
    from .rawscan import scan_buffer
    w = max(1, overlap)
    out = []
    for n, f in enumerate(vmap.files):
        if cancel is not None and n % 256 == 0 and cancel():
            break
        if f["deleted"] and not include_deleted:
            continue
        runs = f["runs"]
        lpos = 0
        for i in range(len(runs) - 1):
            (a, al), (b, bl) = runs[i], runs[i + 1]
            lpos += al
            if a + al == b:
                continue                     # physically contiguous: the physical scan already covers it
            ta = min(al, w)
            # a long match may also start further back; logical bytes before the tail come from earlier runs
            tail = vol.read(a + al - ta, ta)
            head = vol.read(b, min(bl, w))
            buf = tail + head
            # matches that start in the tail and end in the head (i.e. cross the junction)
            for o, ln, vi in scan_buffer(buf, 0, 0, len(tail), variants)[0]:
                if o + ln <= len(tail):
                    continue
                out.append({"offset": a + al - ta + o, "length": ln, "variant": vi, "path": f["path"],
                            "stream": f["stream"], "deleted": f["deleted"],
                            "logical_offset": lpos - ta + o,
                            "junction": {"from": a + al, "to": b, "head_bytes": o + ln - len(tail)}})
    return out
