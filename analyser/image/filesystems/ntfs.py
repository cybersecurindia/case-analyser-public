"""NTFS via libfsntfs: directory walk (allocated), then deleted MFT entries (recovered, re-parented by
$FILE_NAME parent reference + sequence check; unresolvable → '[Orphaned files]'). $STANDARD_INFORMATION times
go to created/modified/accessed/changed, $FILE_NAME times to fn_*. ADS listed in ``streams``."""
from __future__ import annotations

import array
import struct
from collections import OrderedDict
from typing import BinaryIO, Iterator

from .._io import LibyalFileObject, ReaderIO
from ..errors import CorruptImageError, ImageReadError, UnsupportedImageError
from ..volumes import filetime
from . import ORPHAN_DIR, FileEntry, FileSystem, empty_times, extent_slack, free_runs, merge_runs

ROOT = 5
_REF_MASK = (1 << 48) - 1
FILE_ATTRIBUTE_DIRECTORY = 0x10
DUP_FILE_NAME_INDEX_PRESENT = 0x10000000  # directory flag in $FILE_NAME / $SI file attribute flags


def sid_to_str(sd: bytes | None) -> str | None:
    """Owner SID from a self-relative SECURITY_DESCRIPTOR."""
    if not sd or len(sd) < 20:
        return None
    try:
        off_owner = struct.unpack_from("<I", sd, 4)[0]
        if not off_owner or off_owner + 8 > len(sd):
            return None
        rev, cnt = sd[off_owner], sd[off_owner + 1]
        auth = int.from_bytes(sd[off_owner + 2:off_owner + 8], "big")
        subs = struct.unpack_from(f"<{cnt}I", sd, off_owner + 8)
        return "S-%d-%d" % (rev, auth) + "".join(f"-{s}" for s in subs)
    except struct.error:
        return None


class NtfsFileSystem(FileSystem):
    fs_type = "ntfs"

    def __init__(self, volume):
        super().__init__(volume)
        try:
            import pyfsntfs
        except ImportError as e:
            raise UnsupportedImageError("libfsntfs-python is not installed: NTFS cannot be read") from e
        self._fo = LibyalFileObject(volume.source)
        self.v = pyfsntfs.volume()
        try:
            self.v.open_file_object(self._fo)
        except (IOError, OSError) as e:
            raise CorruptImageError(f"NTFS volume {volume.id} could not be opened: {e}",
                                    path=volume.image.path, offset=volume.offset, where=volume.id) from e
        self.cluster_size = self.v.cluster_block_size
        self.info = {"volume_name": self.v.name, "serial_number": f"{self.v.serial_number:016x}",
                     "cluster_size": self.cluster_size, "mft_entry_size": self.v.mft_entry_size,
                     "mft_entries": self.v.number_of_file_entries}

    def close(self) -> None:
        with self.lock:
            try:
                self.v.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ entry construction
    def _fn_attr(self, e, prefer_parent: int | None = None):
        """Best $FILE_NAME attribute: Win32/Win32&DOS over POSIX over DOS-only; optional parent preference."""
        best, best_rank = None, -1
        for i in range(e.number_of_attributes):
            try:
                a = e.get_attribute(i)
            except (IOError, OSError):
                continue
            if a.attribute_type != 0x30:
                continue
            ns = a.name_space
            rank = {1: 3, 3: 3, 0: 2, 2: 1}.get(ns, 0)
            if prefer_parent is not None and (a.parent_file_reference & _REF_MASK) == prefer_parent:
                rank += 10
            if rank > best_rank:
                best, best_rank = a, rank
        return best

    def _make(self, e, mft: int, path: str, name: str, *, deleted: bool, orphan: bool = False,
              parent_hint: int | None = None) -> FileEntry:
        times = empty_times()
        try:
            times["created"] = filetime(e.get_creation_time_as_integer())
            times["modified"] = filetime(e.get_modification_time_as_integer())
            times["accessed"] = filetime(e.get_access_time_as_integer())
            times["changed"] = filetime(e.get_entry_modification_time_as_integer())
        except (IOError, OSError, AttributeError):
            pass
        fn = self._fn_attr(e, parent_hint)
        parent_ref = parent_seq = None
        if fn is not None:
            try:
                times["fn_created"] = filetime(fn.get_creation_time_as_integer())
                times["fn_modified"] = filetime(fn.get_modification_time_as_integer())
                times["fn_accessed"] = filetime(fn.get_access_time_as_integer())
                times["fn_changed"] = filetime(fn.get_entry_modification_time_as_integer())
            except (IOError, OSError):
                pass
            parent_ref = fn.parent_file_reference & _REF_MASK
            parent_seq = fn.parent_file_reference >> 48
        ref = e.file_reference
        seq = ref >> 48
        try:
            flags = e.file_attribute_flags
        except (IOError, OSError):
            flags = None
        is_dir = self._is_dir(e, flags)
        has_data = False
        size = 0
        resident = False
        note = None
        try:
            has_data = e.has_default_data_stream()
            if has_data:
                size = e.get_size()
                resident = e.number_of_extents == 0
        except (IOError, OSError) as ex:
            note = f"data attribute unreadable: {ex}"
        streams = []
        try:
            for i in range(e.number_of_alternate_data_streams):
                streams.append(e.get_alternate_data_stream(i).name)
        except (IOError, OSError):
            pass
        sid = None
        try:
            sid = sid_to_str(e.security_descriptor_data)
        except (IOError, OSError):
            pass
        link = None
        try:
            link = e.symbolic_link_target
        except (IOError, OSError, AttributeError):
            pass
        if deleted and not is_dir and size:
            note = (note or "") + ("deleted: resident content recovered from the MFT entry" if resident else
                                   "deleted: content read from the entry's original data runs; clusters may have "
                                   "been reallocated and overwritten")
        if flags and flags & 0x800:
            note = ((note + "; ") if note else "") + "NTFS-compressed"
        if flags and flags & 0x4000:
            note = ((note + "; ") if note else "") + "EFS-encrypted (content is ciphertext)"
        key = {"mft": mft, "seq": seq}
        return FileEntry(self, key, path, name, is_dir=is_dir, size=0 if is_dir else size,
                         allocated=not deleted, deleted=deleted, times=times,
                         ids={"mft_entry": mft, "mft_sequence": seq, "inode": None, "parent_ref": parent_ref,
                              "parent_sequence": parent_seq},
                         attributes=flags, owner_sid=sid, streams=streams, resident=resident, orphan=orphan,
                         link_target=link, note=note)

    @staticmethod
    def _is_dir(e, flags) -> bool:
        try:
            if e.has_directory_entries_index():
                return True
        except (IOError, OSError):
            pass
        return bool(flags and flags & DUP_FILE_NAME_INDEX_PRESENT)

    # ------------------------------------------------------------------ walk
    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        """Default: listing from sequential reads of $MFT (ntfs_mft.py, same entries, parent folders first);
        CA_NTFS_WALK=libfsntfs (or any $MFT parse failure) uses the directory-by-directory libfsntfs walk."""
        from .ntfs_mft import MftWalker, walk_mode
        if walk_mode() == "libfsntfs":
            self.info["walk"] = "libfsntfs"
            yield from self.walk_libfsntfs(include_deleted)
            return
        w = MftWalker(self)
        w.on_progress = getattr(self, "on_walk_progress", None)   # optional caller hook (ingest progress / cancel)
        self.mft_walker = w
        self.info["walk"] = "mft"                      # progress / stats for callers (records read, entries, phase)
        it = w.walk(include_deleted)
        done = 0
        try:
            for fe in it:
                done += 1
                yield fe
        except GeneratorExit:
            raise
        except Exception as ex:  # noqa: BLE001 - never lose the listing: fall back to libfsntfs
            from .ntfs_mft import from_progress_hook
            if from_progress_hook(ex):    # raised by the caller's progress hook (e.g. Cancelled): no fallback
                raise
            import logging
            reason = f"{type(ex).__name__}: {ex}"
            logging.getLogger(__name__).warning("NTFS $MFT walk failed on volume %s after %d entries (%s); "
                                                "using the libfsntfs walk", self.volume.id, done, reason)
            self.info["walk"] = f"libfsntfs (MFT walk failed: {reason[:200]})"
            if done == 0:
                yield from self.walk_libfsntfs(include_deleted)
                return
            for fe in self.walk_libfsntfs(include_deleted):
                if not w.already_listed(fe.path):      # finish the listing without repeating entries
                    yield fe
            return
        self.info["walk"] = "mft"
        self.info["walk_stats"] = dict(w.stats)

    def walk_libfsntfs(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        """Directory-by-directory walk through libfsntfs (the original implementation; reference for ntfs_mft)."""
        with self.lock:
            root = self.v.get_root_directory()
        stack = [(root, "/", 0, root.number_of_sub_file_entries, {ROOT})]
        while stack:
            d, dpath, idx, n, anc = stack[-1]
            if idx >= n:
                stack.pop()
                continue
            stack[-1] = (d, dpath, idx + 1, n, anc)
            with self.lock:
                try:
                    e = d.get_sub_file_entry(idx)
                    name = e.name
                    mft = e.file_reference & _REF_MASK
                    parent_mft = d.file_reference & _REF_MASK
                    fe = self._make(e, mft, self.join(dpath, name), name, deleted=False, parent_hint=parent_mft)
                    nsub = e.number_of_sub_file_entries if fe.is_dir else 0
                except (IOError, OSError) as ex:
                    yield self._broken(dpath, idx, ex)
                    continue
            yield fe
            if fe.is_dir and mft not in anc and mft != ROOT:
                stack.append((e, fe.path, 0, nsub, anc | {mft}))
        if include_deleted:
            yield from self._deleted()

    def _broken(self, dpath: str, idx: int, ex: Exception) -> FileEntry:
        name = f"[unreadable entry {idx}]"
        return FileEntry(self, {"broken": True}, self.join(dpath, name), name, is_dir=False, size=0,
                         allocated=True, note=f"directory entry could not be read: {ex}", virtual=True)

    # ------------------------------------------------------------------ deleted entries
    def _deleted(self) -> Iterator[FileEntry]:
        n = self.v.number_of_file_entries
        del_dirs: list[int] = []
        del_files = array.array("q")
        for i in range(16, n):  # 0-15 are metadata files / reserved
            with self.lock:
                try:
                    e = self.v.get_file_entry(i)
                    if e.is_allocated():
                        continue
                    if e.base_record_file_reference & _REF_MASK:
                        continue  # extension record of another entry
                    if self._fn_attr(e) is None:
                        continue  # never used / wiped
                    (del_dirs if self._is_dir(e, e.file_attribute_flags) else del_files).append(i)
                except (IOError, OSError):
                    continue
        self._pcache: OrderedDict = OrderedDict()
        self._emitted_deleted: set[int] = set()
        orphan_emitted = False
        depth_sorted = sorted(del_dirs, key=lambda i: self._depth(i))
        for seq_list in (depth_sorted, del_files):
            for i in seq_list:
                with self.lock:
                    try:
                        e = self.v.get_file_entry(i)
                        fn = self._fn_attr(e)
                        name = fn.name
                        parent_path, orphan = self._resolve_parent(fn.parent_file_reference)
                        path = self._unique(self.join(parent_path, name), i)
                        fe = self._make(e, i, path, name, deleted=True, orphan=orphan)
                    except (IOError, OSError, AttributeError):
                        continue
                if fe.is_dir:
                    self._cache_put(i, (path, orphan))
                if orphan and not orphan_emitted:
                    orphan_emitted = True
                    yield self.orphan_dir_entry()
                yield fe

    def _depth(self, i: int) -> int:
        d = 0
        seen = set()
        with self.lock:
            while i != ROOT and d < 256 and i not in seen:
                seen.add(i)
                try:
                    fn = self._fn_attr(self.v.get_file_entry(i))
                    i = fn.parent_file_reference & _REF_MASK
                except (IOError, OSError, AttributeError):
                    break
                d += 1
        return d

    def _cache_put(self, k, v):
        self._pcache[k] = v
        if len(self._pcache) > 200_000:
            self._pcache.popitem(last=False)

    def _resolve_parent(self, parent_ref: int, depth: int = 0) -> tuple[str, bool]:
        """Path of the parent directory for a $FILE_NAME parent reference, or the orphan folder."""
        pm, ps = parent_ref & _REF_MASK, parent_ref >> 48
        if pm == ROOT:
            return "/", False
        orphan_dir = "/" + ORPHAN_DIR
        if depth > 128:
            return orphan_dir, True
        if pm in self._pcache:
            return self._pcache[pm]
        try:
            p = self.v.get_file_entry(pm)
        except (IOError, OSError):
            return orphan_dir, True
        pseq = p.file_reference >> 48
        alloc = p.is_allocated()
        if not self._is_dir(p, p.file_attribute_flags):
            return orphan_dir, True
        if alloc and pseq != ps:
            return orphan_dir, True       # parent MFT entry reused by another directory
        if not alloc and ps not in (pseq, pseq - 1):
            return orphan_dir, True
        fn = self._fn_attr(p)
        if fn is None:
            return orphan_dir, True
        gp, orphan = self._resolve_parent(fn.parent_file_reference, depth + 1)
        res = (self.join(gp, fn.name), orphan)
        if alloc:
            self._cache_put(pm, res)
        return res

    def _unique(self, path: str, mft: int) -> str:
        """Keep vpaths unique: a deleted entry colliding with a live entry or an earlier deleted one gets a suffix."""
        h = hash(path)
        clash = h in self._emitted_deleted
        if not clash:
            try:
                clash = self.v.get_file_entry_by_path(path.replace("/", "\\")) is not None
            except (IOError, OSError):
                clash = False
        if clash:
            path = f"{path} (deleted #{mft})"
            h = hash(path)
        self._emitted_deleted.add(h)
        return path

    # ------------------------------------------------------------------ content
    def _entry(self, key: dict):
        if key.get("virtual") or key.get("broken"):
            raise UnsupportedImageError("virtual entry has no content")
        e = self.v.get_file_entry(key["mft"])
        if key.get("seq") is not None and (e.file_reference >> 48) != key["seq"]:
            raise CorruptImageError(f"MFT entry {key['mft']} sequence changed ({e.file_reference >> 48} != "
                                    f"{key['seq']}): the locator does not match this volume")
        return e

    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        with self.lock:
            e = self._entry(key)
            if stream:
                obj = e.get_alternate_data_stream_by_name(stream)
                if obj is None:
                    raise UnsupportedImageError(f"stream {stream} not found in MFT entry {key['mft']}")
                size = obj.get_size()
            else:
                if not e.has_default_data_stream():
                    return ReaderIO(lambda o, n: b"", 0)
                obj = e
                size = e.get_size()
        mft = key["mft"]
        vol = self.volume

        def read_at(off: int, n: int) -> bytes:
            with self.lock:
                try:
                    return obj.read_buffer_at_offset(n, off)
                except (IOError, OSError) as ex:
                    raise ImageReadError(f"unable to read {n} bytes at offset {off} of MFT entry {mft}"
                                         f"{':' + stream if stream else ''} on volume {vol.id}: {ex}",
                                         path=vol.image.path, offset=off, length=n, where=f"mft:{mft}") from ex
        return ReaderIO(read_at, size, name=f"mft:{mft}{':' + stream if stream else ''}")

    # ------------------------------------------------------------------ slack (carving engine)
    def _split(self, fe: FileEntry):
        """(data runs, slack runs) of a non-resident, uncompressed, unencrypted default data stream."""
        key = fe._key
        if "mft" not in key or (fe.attributes or 0) & (0x800 | 0x4000) or fe.resident:
            return [], []
        with self.lock:
            e = self._entry(key)
            if not e.has_default_data_stream():
                return [], []
            n = e.number_of_extents
            if not n:
                return [], []
            ext = [e.get_extent(i) for i in range(n)]
            size = e.get_size()
        if any(f & 0x2 for _o, _l, f in ext):     # compressed runs: on-disk layout is not the logical layout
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

    # ------------------------------------------------------------------ unallocated
    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        cs = self.cluster_size
        with self.lock:
            bm = self.v.get_file_entry(6)  # $Bitmap
            size = bm.get_size()
        total_clusters = self.volume.size // cs
        chunk = 1 << 20

        def runs():
            off = 0
            while off < size:
                with self.lock:
                    data = bm.read_buffer_at_offset(min(chunk, size - off), off)
                if not data:
                    break
                base = off * 8
                nunits = min(len(data) * 8, max(0, total_clusters - base))
                yield from free_runs(data, nunits, base=base)
                off += len(data)
        for s, n in merge_runs(runs()):
            yield s * cs, n * cs
