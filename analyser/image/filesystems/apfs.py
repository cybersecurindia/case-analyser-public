"""APFS (macOS / iOS). EXPERIMENTAL.

* Live tree: libfsapfs (handles FileVault-encrypted volumes with a password from the case password list, and
  all compression types). Without libfsapfs, or if it cannot open the container, the built-in reader
  (:mod:`.apfs_raw`) lists unencrypted volumes.
* Snapshots (built-in reader): every snapshot in the volume's snapshot-metadata tree is listed as its own
  virtual root ``/[APFS snapshots]/<name> (xid N)/...`` with the snapshot's own tree and content.
* Recovered objects (built-in reader, best effort): inodes present in an *older* checkpoint's file-system tree
  (still intact in the checkpoint descriptor ring) or in stale file-system B-tree leaf nodes found in free
  space, that are no longer in the current tree, are listed under
  ``/[Recovered APFS objects]/xid <N>/<original path>`` (N = transaction id of the tree/node they came from).
  Their content is read from the extents recorded then; those blocks may since have been reused.
* Unallocated space: the space manager's chunk bitmaps (reported once per container, on its first volume).

Snapshots and recovered objects are listed by ``walk(include_deleted=True)`` only. Software-encrypted volumes:
the built-in reader cannot decrypt metadata, so snapshots / recovery are unavailable there (reported in info).
"""
from __future__ import annotations

import os
import posixpath
import struct
import threading
from typing import BinaryIO, Iterator

from .._io import ReaderIO
from ..errors import ImageReadError, UnsupportedImageError
from . import FileEntry, empty_times, extent_slack, merge_runs
from ._tree import S_IFLNK, S_IFMT, LibyalTreeFS
from . import apfs_raw as R

SNAP_ROOT = "[APFS snapshots]"
REC_ROOT = "[Recovered APFS objects]"
MAX_SNAPSHOTS = int(os.environ.get("CASE_ANALYSER_APFS_MAX_SNAPSHOTS", "64"))
RECOVERY_SCAN_MB = int(os.environ.get("CASE_ANALYSER_APFS_RECOVERY_SCAN_MB", "256"))
MAX_REC_EXTENTS = 4096
REC_NOTE = ("recovered APFS object (best effort): inode no longer in the current file-system tree, found in "
            "{src}; content is read from the extents recorded then - those blocks may have been reused")


def _ns(v) -> float | None:
    return v / 1e9 if v else None


class ApfsFileSystem(LibyalTreeFS):
    fs_type = "apfs"
    experimental = True

    def __init__(self, volume):
        super().__init__(volume)
        self.av = None
        apfs = getattr(volume, "_apfs", None)
        index = 0
        if apfs:
            container, idx, lock = apfs
            self.lock = lock  # share the container lock across APFS volumes
            self.av = getattr(volume, "_apfs_volume", None) or container.get_volume(idx)
            index = idx
        else:
            index = int(getattr(volume, "_apfs_raw_index", 0) or 0)
        self.info = {"experimental": True}
        self.rlock = threading.RLock()   # built-in reader caches (image sources are thread-safe themselves)
        # built-in reader (snapshots, recovery, unallocated; live tree when libfsapfs is unavailable)
        self.rc: R.Container | None = None
        self.rv: R.VolumeReader | None = None
        self.raw_error: str | None = None
        try:
            self.rc = R.Container(volume.source)
            vols = self.rc.volume_superblocks()
            pick = None
            if self.av is not None:
                try:
                    ident = str(self.av.identifier).lower().replace("-", "")
                    pick = next((i for i, _pa, b in vols if b[240:256].hex() == ident), None)
                except Exception:  # noqa: BLE001
                    pick = None
            if pick is None and index < len(vols):
                pick = vols[index][0]
            if pick is not None:
                self.rv = self.rc.volume(pick)
                self.rv.check_readable()
        except (R.ApfsError, ImageReadError, struct.error) as e:
            self.raw_error = str(e)
            if self.rv is not None and self.rv.encrypted:
                self.raw_error = ("volume metadata is software-encrypted: snapshots and recovered objects are "
                                  "not available to the built-in reader (the live tree needs libfsapfs and the "
                                  "password)")
            self.rv = None
        if self.av is None and self.rv is None:
            raise UnsupportedImageError(volume.error or self.raw_error or "APFS container not available")
        self.first_volume = index == 0
        name = self.av.name if self.av is not None else self.rv.name
        self.info.update({"volume_name": name, "reader": "libfsapfs" if self.av is not None else "built-in",
                          "unallocated_supported": self.rc is not None and self.first_volume})
        if self.rc is not None:
            self.info.update({"container_xid": self.rc.xid, "block_size": self.rc.block_size,
                              "checkpoints": [x for x, _a, _b in self.rc.checkpoints]})
        if self.rv is not None:
            self.info.update({"role": R.VOLUME_ROLES.get(self.rv.role, hex(self.rv.role)),
                              "formatted_by": self.rv.formatted_by, "case_insensitive": self.rv.hashed,
                              "sealed": self.rv.sealed, "files": self.rv.num_files,
                              "directories": self.rv.num_dirs, "snapshots_declared": self.rv.num_snapshots})
            try:
                self.snaps = self.rv.snapshots()
            except (R.ApfsError, ImageReadError):
                self.snaps = []
            self.info["snapshots"] = [{"name": s["name"], "xid": s["xid"], "created": s["created"]}
                                      for s in self.snaps]
        else:
            self.snaps = []
            self.info["snapshots_error"] = self.raw_error
        if not self.first_volume:
            self.info["unallocated_note"] = "unallocated space is reported once per container (first volume)"
        self._rec_cache: dict[int, tuple] = {}

    # ------------------------------------------------------------------ libfsapfs live tree
    def _root(self):
        return self.av.get_root_directory()

    def _entry_id(self, e) -> int:
        return e.identifier

    def _by_id(self, ident):
        return self.av.get_file_entry_by_identifier(ident)

    def _make(self, e, path, name, parent_id) -> FileEntry:
        times = empty_times()
        times["created"] = _ns(e.get_creation_time_as_integer())
        times["modified"] = _ns(e.get_modification_time_as_integer())
        times["accessed"] = _ns(e.get_access_time_as_integer())
        times["changed"] = _ns(e.get_inode_change_time_as_integer())
        mode = e.file_mode
        is_dir = self._mode_is_dir(e)
        link = None
        if mode and (mode & S_IFMT) == S_IFLNK:
            try:
                link = e.symbolic_link_target
            except (IOError, OSError):
                pass
        ident = e.identifier
        extra = {"mode": mode, "uid": e.owner_identifier, "gid": e.group_identifier,
                 "added_time": _ns(e.get_added_time_as_integer())}
        return FileEntry(self, {"id": ident, "link": link}, path, name, is_dir=is_dir,
                         size=0 if is_dir else (len(link.encode()) if link is not None else e.size), times=times,
                         ids={"mft_entry": None, "mft_sequence": None, "inode": ident, "parent_ref": parent_id},
                         attributes=mode, link_target=link, extra=extra,
                         note="APFS support is experimental")

    # ------------------------------------------------------------------ built-in reader entries
    def _raw_entry(self, vr: R.VolumeReader, ino: R.Inode, path: str, name: str, *, key: dict,
                   deleted: bool = False, note: str | None = None, extra: dict | None = None,
                   added: float | None = None) -> FileEntry:
        times = empty_times()
        times["created"], times["modified"], times["accessed"], times["changed"] = (ino.crtime, ino.mtime,
                                                                                      ino.atime, ino.chtime)
        link = None
        if ino.is_link:
            try:
                link = vr.symlink_target(ino)
            except (R.ApfsError, ImageReadError, struct.error):
                link = None
            if link is not None:
                key = dict(key, link=link)
        ex = {"mode": ino.mode, "uid": ino.uid, "gid": ino.gid, "added_time": added, "bsd_flags": ino.bsd_flags,
              "private_id": ino.private_id}
        if extra:
            ex.update(extra)
        notes = ["APFS support is experimental"]
        if ino.compressed:
            notes.append("decmpfs-compressed")
        if note:
            notes.append(note)
        size = 0 if ino.is_dir else (len(link.encode()) if link is not None else ino.size)
        return FileEntry(self, key, path, name, is_dir=ino.is_dir, size=size, allocated=not deleted,
                         deleted=deleted, times=times,
                         ids={"mft_entry": None, "mft_sequence": None, "inode": ino.id, "parent_ref": ino.parent},
                         attributes=ino.mode, link_target=link, extra=ex, note="; ".join(notes))

    def _vdir(self, path: str, note: str, extra: dict | None = None, times: dict | None = None) -> FileEntry:
        return FileEntry(self, {"virtual": True}, path, posixpath.basename(path), is_dir=True, size=0,
                         allocated=True, times=times, note=note, extra=extra)

    def _walk_index(self, vr: R.VolumeReader, t: R.TreeIndex, base: str, keyf, extra=None) -> Iterator[FileEntry]:
        stack = [(R.ROOT_DIR_INO_NUM, base, frozenset([R.ROOT_DIR_INO_NUM]))]
        while stack:
            did, dpath, anc = stack.pop()
            kids = []
            for name, fid, _dt, added in sorted(t.drecs.get(did, ()), key=lambda x: x[0]):
                ino = t.inodes.get(fid)
                path = self.join(dpath, name) if dpath != "/" else "/" + name
                if ino is None:
                    yield FileEntry(self, {"virtual": True}, path, name, is_dir=False, size=0, virtual=True,
                                    ids={"mft_entry": None, "mft_sequence": None, "inode": fid, "parent_ref": did},
                                    note=f"directory entry points to inode {fid}, which is not in the tree")
                    continue
                yield self._raw_entry(vr, ino, path, name, key=keyf(fid), extra=extra, added=added)
                if ino.is_dir and fid not in anc:
                    kids.append((fid, path, anc | {fid}))
            stack.extend(reversed(kids))

    # ------------------------------------------------------------------ walk
    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        if self.av is not None:
            yield from self.walk_allocated()
        else:
            with self.rlock:
                t = self.rv.scan()
            yield from self._walk_index(self.rv, t, "/", lambda fid: {"raw": "live", "id": fid})
        if not include_deleted or self.rv is None:
            return
        yield from self._walk_snapshots()
        yield from self._walk_recovered()

    def _walk_snapshots(self) -> Iterator[FileEntry]:
        if not self.snaps:
            return
        yield self._vdir("/" + SNAP_ROOT, "virtual folder: APFS snapshots of this volume (read-only point-in-time "
                                          "copies of the file-system tree)")
        for s in self.snaps[-MAX_SNAPSHOTS:]:
            label = f"{s['name']} (xid {s['xid']})".replace("/", "_")
            base = f"/{SNAP_ROOT}/{label}"
            times = empty_times()
            times["created"] = s["created"]
            times["changed"] = s["changed"]
            sx = {"snapshot": s["name"], "snapshot_xid": s["xid"]}
            try:
                with self.rlock:
                    svr = self.rv.snapshot(s)
                    t = svr.scan()
            except (R.ApfsError, ImageReadError, struct.error) as e:
                yield FileEntry(self, {"virtual": True}, base, label, is_dir=False, size=0, virtual=True,
                                note=f"APFS snapshot could not be read: {e}")
                continue
            yield self._vdir(base, f"virtual folder: root of APFS snapshot {s['name']!r} (transaction {s['xid']})",
                             extra=sx, times=times)
            xid = s["xid"]
            yield from self._walk_index(svr, t, base, lambda fid, x=xid: {"snap": x, "id": fid},
                                        extra=sx)
        if len(self.snaps) > MAX_SNAPSHOTS:
            self.info["snapshots_listed"] = MAX_SNAPSHOTS

    # ------------------------------------------------------------------ recovery (best effort)
    def recover(self) -> list[dict]:
        """Recovered inode candidates: [{ino, name, parent, xid, source, extents, path_parts, ...}]."""
        cur = self.rv
        found: dict[int, dict] = {}
        drec_names: dict[int, tuple[int, str]] = {}
        stats = {"older_checkpoints": 0, "stale_nodes": 0, "scan_blocks_read": 0,
                 "scan_budget_mb": RECOVERY_SCAN_MB}
        with self.rlock:
            current_ids_cache: dict[int, bool] = {}

            def in_current(oid: int) -> bool:
                v = current_ids_cache.get(oid)
                if v is None:
                    try:
                        v = cur.inode(oid) is not None
                    except (R.ApfsError, ImageReadError):
                        v = True   # unknown: do not claim it was deleted
                    current_ids_cache[oid] = v
                return v

            def absorb(records, xid: int, source: str, vr_for_ext):
                inodes, ext, rec_drecs = {}, {}, []
                for k, v in records:
                    oid, typ = R.jkey_split(k)
                    try:
                        if typ == R.APFS_TYPE_INODE:
                            inodes[oid] = R.Inode(oid, v, xid)
                        elif typ == R.APFS_TYPE_FILE_EXTENT:
                            logical = struct.unpack_from("<Q", k, 8)[0]
                            lf, phys = struct.unpack_from("<QQ", v, 0)
                            ext.setdefault(oid, []).append((logical, lf & 0x00FFFFFFFFFFFFFF, phys))
                        elif typ == R.APFS_TYPE_DIR_REC:
                            rec_drecs.append(R.parse_drec(k, v, cur.hashed))
                    except struct.error:
                        continue
                for p, name, fid, _dt, _added in rec_drecs:
                    drec_names.setdefault(fid, (p, name))
                for oid, ino in inodes.items():
                    if oid in found or oid <= R.PRIV_DIR_INO_NUM or in_current(oid):
                        continue
                    e = sorted(set(ext.get(ino.private_id, [])))
                    if not e and vr_for_ext is not None and not ino.is_dir and ino.size:
                        try:
                            e = vr_for_ext.extents(ino.private_id)
                        except (R.ApfsError, ImageReadError):
                            e = []
                    found[oid] = {"ino": ino, "xid": xid, "source": source, "extents": e[:MAX_REC_EXTENTS],
                                  "extents_truncated": len(e) > MAX_REC_EXTENTS}

            # 1. older checkpoints still present in the checkpoint descriptor ring
            for cxid, _addr, _b in self.rc.checkpoints[1:]:
                try:
                    oc = R.Container(self.rc.src, checkpoint_xid=cxid)
                    ovs = {i: (pa, b) for i, pa, b in oc.volume_superblocks()}
                    if cur.fs_index not in ovs:
                        continue
                    pa, b = ovs[cur.fs_index]
                    ovr = R.VolumeReader(oc, b, pa)
                    recs = list(self._changed_records(ovr, cur))
                except (R.ApfsError, ImageReadError, struct.error):
                    continue
                stats["older_checkpoints"] += 1
                absorb(recs, ovr.sb_xid, f"older checkpoint (transaction {cxid})", ovr)
            # 2. stale file-system leaf nodes in free space (bounded scan)
            budget = (RECOVERY_SCAN_MB << 20) // self.rc.block_size
            if budget > 0:
                single = len(self.rc.fs_oids) == 1

                def want(oid: int) -> bool:
                    if single:
                        return True
                    try:
                        return cur.resolve(oid) is not None
                    except (R.ApfsError, ImageReadError):
                        return False
                try:
                    nodes, nread = R.scan_fs_nodes(self.rc, self.rc.free_block_runs(), budget, want)
                except (R.ApfsError, ImageReadError, struct.error):
                    nodes, nread = [], 0
                stats["scan_blocks_read"] = nread
                stats["stale_nodes"] = len(nodes)
                for n in sorted(nodes, key=lambda n: (-n.xid, n.addr)):
                    absorb(list(zip(n.keys, n.vals)), n.xid, f"stale B-tree node at block {n.addr} "
                                                            f"(transaction {n.xid})", None)
        self.info["recovery"] = stats
        out = []
        for oid, r in sorted(found.items()):
            ino = r["ino"]
            p, name = drec_names.get(oid, (ino.parent, ino.name))
            r["name"] = name or ino.name or f"inode-{oid}"
            r["parent"] = p
            out.append(r)
        return out

    def _changed_records(self, old: R.VolumeReader, cur: R.VolumeReader) -> Iterator[tuple[bytes, bytes]]:
        """Leaf records of ``old``'s tree in nodes that are not shared with the current tree (copy-on-write:
        a node still mapped to the same physical block is unchanged, so its whole subtree is skipped)."""
        c = old.c
        stack = [(old.root_tree_oid, old.root_addr)]
        seen = 0
        while stack:
            oid, addr = stack.pop()
            seen += 1
            if seen > 1_000_000:
                return
            try:
                if cur.resolve(oid) == addr:
                    continue
            except (R.ApfsError, ImageReadError):
                pass
            n = c.node(addr, None, expect_subtype=R.OT_FSTREE)
            if n.xid > old.xid or n.oid != oid:
                continue   # block reused since that checkpoint
            if n.is_leaf:
                yield from zip(n.keys, n.vals)
                continue
            for v in n.vals:
                coid = struct.unpack_from("<Q", v, 0)[0]
                ca = old.resolve(coid)
                if ca is not None:
                    stack.append((coid, ca))

    def _current_path(self, oid: int, rec: dict[int, dict], depth: int = 0) -> list[str] | None:
        if oid == R.ROOT_DIR_INO_NUM:
            return []
        if depth > 128:
            return None
        if oid in rec:
            r = rec[oid]
            pp = self._current_path(r["parent"], rec, depth + 1)
            return None if pp is None else pp + [r["name"]]
        try:
            with self.rlock:
                ino = self.rv.inode(oid)
        except (R.ApfsError, ImageReadError):
            return None
        if ino is None or ino.name is None:
            return None
        pp = self._current_path(ino.parent, rec, depth + 1)
        return None if pp is None else pp + [ino.name]

    def _walk_recovered(self) -> Iterator[FileEntry]:
        try:
            recs = self.recover()
        except (R.ApfsError, ImageReadError, struct.error) as e:
            self.info["recovery_error"] = str(e)
            return
        if not recs:
            return
        by_id = {r["ino"].id: r for r in recs}
        yield self._vdir("/" + REC_ROOT, "virtual folder: APFS objects recovered from older checkpoints / stale "
                                         "metadata (best effort, investigative aid)")
        made: set[str] = {"/" + REC_ROOT}
        used: set[str] = set()
        free = None
        for r in sorted(recs, key=lambda r: (r["xid"], r["ino"].id)):
            ino = r["ino"]
            parts = self._current_path(r["parent"], by_id) if r["parent"] else None
            folder = f"/{REC_ROOT}/xid {r['xid']}"
            note_path = None
            if parts is None:
                parts = ["[unknown parent]"]
                note_path = "original folder could not be resolved"
            for i in range(0, len(parts) + 1):
                d = "/".join([folder] + [p.replace("/", "_") for p in parts[:i]])
                if d not in made:
                    made.add(d)
                    yield self._vdir(d, "virtual folder: reconstructed original path of recovered APFS objects")
            path = "/".join([folder] + [p.replace("/", "_") for p in parts] + [r["name"].replace("/", "_")])
            if path in used or path in made:
                path = f"{path} (inode {ino.id})"
            used.add(path)
            if ino.is_dir:
                made.add(path)
            note = REC_NOTE.format(src=r["source"])
            if note_path:
                note += "; " + note_path
            if r["extents_truncated"]:
                note += f"; only the first {MAX_REC_EXTENTS} extents are used"
            if not ino.is_dir and ino.size:
                if not r["extents"]:
                    note += "; no extent records found: content not recoverable from metadata (try carving)"
                else:
                    if free is None:
                        free = self._free_checker()
                    if free is not None:
                        bs = self.rc.block_size
                        total = sum(-(-ln // bs) for _l, ln, ph in r["extents"] if ph)
                        busy = sum(free(ph, -(-ln // bs)) for _l, ln, ph in r["extents"] if ph)
                        note += (f"; {busy} of {total} blocks are now allocated (content likely overwritten)"
                                 if busy else f"; all {total} data blocks are currently unallocated")
            key = {"rec": 1, "id": ino.id, "size": ino.size,
                   "ext": [[lo, ln, ph] for lo, ln, ph in r["extents"]], "xid": r["xid"]}
            if ino.is_dir:
                key = {"virtual": True}
            fe = self._raw_entry(self.rv, ino, path, r["name"], key=key, deleted=True, note=note,
                                 extra={"recovered_xid": r["xid"], "recovered_from": r["source"]})
            if ino.compressed and not ino.is_dir:
                fe.note += "; compressed content is returned as stored (decmpfs data not recovered)"
            yield fe

    def _free_checker(self):
        try:
            runs = list(self.rc.free_block_runs())
        except (R.ApfsError, ImageReadError, struct.error):
            return None
        import bisect
        starts = [s for s, _n in runs]

        def busy(block: int, count: int) -> int:
            n_busy = 0
            for b in range(block, block + min(count, 65536)):
                i = bisect.bisect_right(starts, b) - 1
                if i < 0 or b >= runs[i][0] + runs[i][1]:
                    n_busy += 1
            return n_busy
        return busy

    # ------------------------------------------------------------------ content
    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        if key.get("virtual"):
            raise UnsupportedImageError("virtual entry has no content")
        if "raw" not in key and "snap" not in key and "rec" not in key:
            return super().open_key(key, stream)
        if stream:
            raise UnsupportedImageError(f"apfs: no stream named {stream}")
        ident = key["id"]
        if key.get("link") is not None:
            data = key["link"].encode("utf-8")
            return ReaderIO(lambda o, n: data[o:o + n], len(data), name=f"apfs link {ident}")
        if self.rv is None:
            raise UnsupportedImageError(f"APFS built-in reader unavailable: {self.raw_error}")
        if key.get("rec"):
            ext = [tuple(x) for x in key.get("ext") or []]
            size = int(key.get("size") or 0)
            vr = self.rv

            def read_rec(off: int, n: int) -> bytes:
                return vr.read_stream(ext, size, off, n)
            return ReaderIO(read_rec, size, name=f"apfs recovered inode {ident} (xid {key.get('xid')})")
        with self.rlock:
            if "snap" in key:
                snap = next((s for s in self.snaps if s["xid"] == key["snap"]), None)
                if snap is None:
                    raise UnsupportedImageError(f"APFS snapshot xid {key['snap']} not found")
                vr = self.rv.snapshot(snap)
                label = f"apfs snapshot {key['snap']} inode {ident}"
            else:
                vr = self.rv
                label = f"apfs inode {ident}"
            ino = vr.inode(ident)
            if ino is None:
                raise UnsupportedImageError(f"APFS inode {ident} not found")
            read, size, _note = vr.file_content(ino)
        lock = self.rlock

        def read_at(off: int, n: int) -> bytes:
            with lock:
                try:
                    return read(off, n)
                except (R.ApfsError, struct.error) as ex:
                    raise ImageReadError(f"unable to read {n} bytes at offset {off} of {label}: {ex}",
                                         path=self.volume.image.path, offset=off, length=n, where=label) from ex
        return ReaderIO(read_at, size, name=label)

    # ------------------------------------------------------------------ carving support
    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        if self.rc is None or not self.first_volume:
            return
        bs = self.rc.block_size
        with self.rlock:
            runs = list(self.rc.free_block_runs())
        for s, n in merge_runs(iter(sorted(runs))):
            yield s * bs, n * bs

    def _split(self, fe: FileEntry):
        key = fe._key
        if key.get("virtual") or key.get("link") is not None or fe.is_dir:
            return [], []
        if self.volume.encrypted:   # FileVault: on-disk bytes past the logical end are ciphertext
            return [], []
        if "rec" in key:
            return [], []
        bs = self.rc.block_size if self.rc is not None else 4096
        if "raw" in key or "snap" in key:
            if self.rv is None:
                return [], []
            with self.rlock:
                vr = self.rv if "raw" in key else self.rv.snapshot(next(s for s in self.snaps
                                                                        if s["xid"] == key["snap"]))
                ino = vr.inode(key["id"])
                if ino is None or ino.compressed:
                    return [], []
                ext = vr.extents(ino.private_id)
            runs = [(ph * bs, ln, 0 if ph else 1) for _lo, ln, ph in ext]
            return extent_slack(runs, ino.size)
        if self.av is None:
            return [], []
        with self.lock:
            e = self.av.get_file_entry_by_identifier(key["id"])
            n = e.number_of_extents
            ext = [e.get_extent(i) for i in range(n)]
            size = e.size
        if not ext:
            return [], []
        return extent_slack(ext, size)

    def entry_slack(self, fe: FileEntry) -> list[tuple[int, int]]:
        return self._split(fe)[1]

    def file_data_runs(self, cancel=None) -> Iterator[tuple[int, int]]:
        for i, fe in enumerate(self.walk(include_deleted=False)):
            if cancel is not None and i % 1024 == 0 and cancel():
                return
            if fe.is_dir or fe.virtual or not fe.size:
                continue
            try:
                yield from self._split(fe)[0]
            except Exception:  # noqa: BLE001
                continue
