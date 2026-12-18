"""APFS via libfsapfs (EXPERIMENTAL: libfsapfs is marked experimental upstream). Allocated files only;
snapshots and deleted-object recovery are not supported; unallocated space is not reported."""
from __future__ import annotations

from typing import Iterator

from ..errors import UnsupportedImageError
from . import FileEntry, empty_times
from ._tree import S_IFLNK, S_IFMT, LibyalTreeFS


def _ns(v) -> float | None:
    return v / 1e9 if v else None


class ApfsFileSystem(LibyalTreeFS):
    fs_type = "apfs"
    experimental = True

    def __init__(self, volume):
        super().__init__(volume)
        if not volume._apfs:
            raise UnsupportedImageError(volume.error or "APFS container not available")
        container, idx, lock = volume._apfs
        self.lock = lock  # share the container lock across APFS volumes
        self.av = container.get_volume(idx)
        self.info = {"volume_name": self.av.name, "experimental": True, "unallocated_supported": False}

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

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        yield from self.walk_allocated()
