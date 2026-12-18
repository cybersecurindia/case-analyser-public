"""Generic depth-first walker + reader for libyal file systems with ``sub_file_entries`` (ext, HFS+, APFS)."""
from __future__ import annotations

from typing import BinaryIO, Iterator

from .._io import ReaderIO
from ..errors import ImageReadError, UnsupportedImageError
from . import FileEntry, FileSystem

S_IFMT, S_IFDIR, S_IFLNK = 0o170000, 0o040000, 0o120000


class LibyalTreeFS(FileSystem):
    """Subclasses define: _root(), _entry_id(e), _by_id(id), _make(e, path, name) -> FileEntry."""

    def _root(self):
        raise NotImplementedError

    def _entry_id(self, e) -> int:
        raise NotImplementedError

    def _by_id(self, ident: int):
        raise NotImplementedError

    def _make(self, e, path: str, name: str, parent_id: int | None) -> FileEntry:
        raise NotImplementedError

    @staticmethod
    def _mode_is_dir(e) -> bool:
        try:
            m = e.file_mode
            if m:
                return (m & S_IFMT) == S_IFDIR
        except (IOError, OSError, AttributeError):
            pass
        try:
            return e.number_of_sub_file_entries > 0
        except (IOError, OSError):
            return False

    def walk_allocated(self, seen: bytearray | None = None) -> Iterator[FileEntry]:
        with self.lock:
            root = self._root()
            rid = self._entry_id(root)
            n = root.number_of_sub_file_entries
        stack = [(root, "/", 0, n, rid, frozenset([rid]))]
        while stack:
            d, dpath, idx, n, did, anc = stack[-1]
            if idx >= n:
                stack.pop()
                continue
            stack[-1] = (d, dpath, idx + 1, n, did, anc)
            with self.lock:
                try:
                    e = d.get_sub_file_entry(idx)
                    name = e.name or f"[unnamed {idx}]"
                    if name in (".", ".."):
                        continue
                    ident = self._entry_id(e)
                    fe = self._make(e, self.join(dpath, name), name, did)
                    nsub = e.number_of_sub_file_entries if fe.is_dir else 0
                except (IOError, OSError) as ex:
                    nm = f"[unreadable entry {idx}]"
                    fe = FileEntry(self, {"virtual": True}, self.join(dpath, nm), nm, is_dir=False, size=0,
                                   virtual=True, note=f"directory entry could not be read: {ex}")
                    yield fe
                    continue
            if seen is not None and 0 <= ident < len(seen) * 8:
                seen[ident >> 3] |= 1 << (ident & 7)
            yield fe
            if fe.is_dir and ident not in anc:
                stack.append((e, fe.path, 0, nsub, ident, anc | {ident}))

    def _stream_obj(self, e, stream: str | None):
        if stream:
            raise UnsupportedImageError(f"{self.fs_type}: no stream named {stream}")
        return e

    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        if key.get("virtual"):
            raise UnsupportedImageError("virtual entry has no content")
        ident = key["id"]
        if key.get("link") is not None:   # symbolic link: content is the target path (as stored)
            data = key["link"].encode("utf-8")
            return ReaderIO(lambda o, n: data[o:o + n], len(data), name=f"{self.fs_type} link {ident}")
        with self.lock:
            e = self._by_id(ident)
            obj = self._stream_obj(e, stream)
            size = obj.get_size() if obj is not None else 0
        vol = self.volume
        label = f"{self.fs_type} id {ident}{':' + stream if stream else ''}"

        def read_at(off: int, n: int) -> bytes:
            with self.lock:
                try:
                    return obj.read_buffer_at_offset(n, off)
                except (IOError, OSError) as ex:
                    raise ImageReadError(f"unable to read {n} bytes at offset {off} of {label} on volume "
                                         f"{vol.id}: {ex}", path=vol.image.path, offset=off, length=n,
                                         where=label) from ex
        return ReaderIO(read_at, size, name=label)
