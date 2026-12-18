"""HFS+ / HFSX via libfshfs. Resource forks exposed as stream 'rsrc'. Unallocated space from the allocation file."""
from __future__ import annotations

import struct
from typing import Iterator

from .._io import LibyalFileObject
from ..errors import CorruptImageError, UnsupportedImageError
from . import FileEntry, empty_times, free_runs, merge_runs
from ._tree import S_IFLNK, S_IFMT, LibyalTreeFS

HFS_EPOCH_DELTA = 2082844800


def _hfs(v) -> float | None:
    return float(v - HFS_EPOCH_DELTA) if v else None


class HfsFileSystem(LibyalTreeFS):
    fs_type = "hfs"

    def __init__(self, volume):
        super().__init__(volume)
        try:
            import pyfshfs
        except ImportError as e:
            raise UnsupportedImageError("libfshfs-python is not installed: HFS+ cannot be read") from e
        self._fo = LibyalFileObject(volume.source)
        self.v = pyfshfs.volume()
        try:
            self.v.open_file_object(self._fo)
        except (IOError, OSError) as e:
            raise CorruptImageError(f"HFS+ volume {volume.id} could not be opened: {e}", path=volume.image.path,
                                    offset=volume.offset, where=volume.id) from e
        self.info = {"volume_name": self.v.name}

    def close(self):
        with self.lock:
            try:
                self.v.close()
            except Exception:  # noqa: BLE001
                pass

    def _root(self):
        return self.v.get_root_directory()

    def _entry_id(self, e) -> int:
        return e.identifier

    def _by_id(self, ident):
        return self.v.get_file_entry_by_identifier(ident)

    def _stream_obj(self, e, stream):
        if stream == "rsrc":
            rf = e.get_resource_fork()
            if rf is None:
                raise UnsupportedImageError("no resource fork")
            return rf
        return super()._stream_obj(e, stream)

    def _make(self, e, path, name, parent_id) -> FileEntry:
        times = empty_times()
        times["created"] = _hfs(e.get_creation_time_as_integer())
        times["modified"] = _hfs(e.get_modification_time_as_integer())
        times["accessed"] = _hfs(e.get_access_time_as_integer())
        times["changed"] = _hfs(e.get_entry_modification_time_as_integer())
        mode = e.file_mode
        is_dir = self._mode_is_dir(e)
        link = None
        if mode and (mode & S_IFMT) == S_IFLNK:
            try:
                link = e.symbolic_link_target
            except (IOError, OSError):
                pass
        streams = []
        try:
            if not is_dir and e.has_resource_fork():
                streams.append("rsrc")
        except (IOError, OSError):
            pass
        added = e.get_added_time_as_integer() if hasattr(e, "get_added_time_as_integer") else None
        extra = {"mode": mode, "uid": e.owner_identifier, "gid": e.group_identifier,
                 "backup_time": _hfs(e.get_backup_time_as_integer()), "added_time": added and float(added)}
        ident = e.identifier
        return FileEntry(self, {"id": ident, "link": link}, path, name, is_dir=is_dir,
                         size=0 if is_dir else (len(link.encode()) if link is not None else e.size),
                         times=times, ids={"mft_entry": None, "mft_sequence": None, "inode": ident,
                                           "parent_ref": parent_id},
                         attributes=mode, streams=streams, link_target=link, extra=extra)

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        yield from self.walk_allocated()   # deleted catalog records are not recovered for HFS+

    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        vh = self.volume.source.read_at(1024, 512)
        if vh[0:2] not in (b"H+", b"HX"):
            return
        bs, total = struct.unpack_from(">II", vh, 40)
        extents = [struct.unpack_from(">II", vh, 112 + 16 + i * 8) for i in range(8)]
        src = self.volume.source

        def runs():
            done = 0
            for start, cnt in extents:
                if not cnt:
                    break
                data = src.read_at(start * bs, cnt * bs)
                nunits = min(len(data) * 8, total - done)
                if nunits <= 0:
                    break
                yield from free_runs(data, nunits, msb_first=True, base=done)
                done += nunits
        for s, n in merge_runs(runs()):
            yield s * bs, n * bs
