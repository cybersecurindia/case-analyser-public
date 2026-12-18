"""ext2/3/4 via libfsext. Deleted inodes (links=0, deletion time set) are listed best effort in
'[Orphaned files]' as ``inode-<n>`` (names are not recoverable from inodes; ext3/4 usually wipe block
pointers, so content is often empty). Unallocated space comes from the block bitmaps (own parser)."""
from __future__ import annotations

import struct
from typing import Iterator

from .._io import LibyalFileObject
from ..errors import CorruptImageError, UnsupportedImageError
from . import ORPHAN_DIR, FileEntry, empty_times, extent_slack, free_runs, merge_runs
from ._tree import S_IFLNK, S_IFMT, LibyalTreeFS


def _ns(v) -> float | None:
    return v / 1e9 if v else None


class ExtFileSystem(LibyalTreeFS):
    fs_type = "ext"

    def __init__(self, volume):
        super().__init__(volume)
        try:
            import pyfsext
        except ImportError as e:
            raise UnsupportedImageError("libfsext-python is not installed: ext2/3/4 cannot be read") from e
        self._fo = LibyalFileObject(volume.source)
        self.v = pyfsext.volume()
        try:
            self.v.open_file_object(self._fo)
        except (IOError, OSError) as e:
            raise CorruptImageError(f"ext volume {volume.id} could not be opened: {e}", path=volume.image.path,
                                    offset=volume.offset, where=volume.id) from e
        sb = volume.source.read_at(1024, 1024)
        self._sb = sb
        self.block_size = 1024 << struct.unpack_from("<I", sb, 24)[0]
        compat, incompat, ro = struct.unpack_from("<III", sb, 92)
        kind = "ext4" if incompat & (0x40 | 0x80 | 0x200) else "ext3" if compat & 0x4 else "ext2"
        self.info = {"variant": kind, "label": self.v.label, "block_size": self.block_size,
                     "inodes": self.v.number_of_file_entries, "last_mount_path": self.v.last_mount_path}

    def close(self):
        with self.lock:
            try:
                self.v.close()
            except Exception:  # noqa: BLE001
                pass

    def _root(self):
        return self.v.get_root_directory()

    def _entry_id(self, e) -> int:
        return e.inode_number

    def _by_id(self, ident):
        return self.v.get_file_entry_by_inode(ident)

    def _make(self, e, path, name, parent_id, deleted=False, orphan=False) -> FileEntry:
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
        extra = {"mode": mode, "uid": e.owner_identifier, "gid": e.group_identifier, "links": e.number_of_links}
        dt = e.get_deletion_time_as_integer() if hasattr(e, "get_deletion_time_as_integer") else 0
        if dt:
            extra["deleted_time"] = _ns(dt) if dt > 1e12 else float(dt)
        ino = e.inode_number
        note = None
        if deleted:
            note = "deleted inode: original name and folder are not recoverable from the inode; content is " \
                   "often unrecoverable on ext3/ext4 (block pointers cleared)"
        return FileEntry(self, {"id": ino, "link": link}, path, name, is_dir=is_dir,
                         size=0 if is_dir else (len(link.encode()) if link is not None else e.size),
                         allocated=not deleted, deleted=deleted, times=times,
                         ids={"mft_entry": None, "mft_sequence": None, "inode": ino, "parent_ref": parent_id},
                         attributes=mode, owner_sid=None, link_target=link, orphan=orphan, note=note, extra=extra)

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        n = self.v.number_of_file_entries
        seen = bytearray(n // 8 + 2)
        yield from self.walk_allocated(seen)
        if not include_deleted:
            return
        first_ino = struct.unpack_from("<I", self._sb, 84)[0] or 11
        emitted_dir = False
        for ino in range(first_ino, n + 1):
            if seen[ino >> 3] & (1 << (ino & 7)):
                continue
            with self.lock:
                try:
                    e = self.v.get_file_entry_by_inode(ino)
                    if not e.file_mode or e.number_of_links:
                        continue
                    if not e.get_deletion_time_as_integer():
                        continue
                    name = f"inode-{ino}"
                    fe = self._make(e, f"/{ORPHAN_DIR}/{name}", name, None, deleted=True, orphan=True)
                except (IOError, OSError):
                    continue
            if not emitted_dir:
                emitted_dir = True
                yield self.orphan_dir_entry()
            yield fe

    # slack (carving engine): libfsext extents are (volume offset, length, flags) in logical order
    def _split(self, fe: FileEntry):
        ident = fe._key.get("id")
        if ident is None or fe._key.get("link") is not None:
            return [], []
        with self.lock:
            e = self.v.get_file_entry_by_inode(ident)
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

    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        sb = self._sb
        blocks_lo, = struct.unpack_from("<I", sb, 4)
        first_data, = struct.unpack_from("<I", sb, 20)
        bpg, = struct.unpack_from("<I", sb, 32)
        incompat, = struct.unpack_from("<I", sb, 96)
        is64 = bool(incompat & 0x80)
        desc_size = struct.unpack_from("<H", sb, 254)[0] if is64 else 32
        desc_size = desc_size or 32
        blocks = blocks_lo | ((struct.unpack_from("<I", sb, 336)[0] << 32) if is64 else 0)
        bs = self.block_size
        groups = -(-(blocks - first_data) // bpg)
        gdt_off = (first_data + 1) * bs
        src = self.volume.source

        def runs():
            for g in range(groups):
                d = src.read_at(gdt_off + g * desc_size, desc_size)
                if len(d) < 32:
                    return
                bb = struct.unpack_from("<I", d, 0)[0]
                if is64 and desc_size >= 64:
                    bb |= struct.unpack_from("<I", d, 32)[0] << 32
                flags = struct.unpack_from("<H", d, 18)[0]
                base = first_data + g * bpg
                count = min(bpg, blocks - base)
                if flags & 0x2:   # BLOCK_UNINIT: bitmap never written; treat as free (best effort)
                    yield base, count
                    continue
                bits = src.read_at(bb * bs, (count + 7) // 8)
                yield from free_runs(bits, count, base=base)
        for s, n in merge_runs(runs()):
            yield s * bs, n * bs
