"""Small I/O building blocks shared by containers, volumes and file systems.

* :class:`Source` - anything with ``size`` and ``read_at(offset, size) -> bytes``.
* :class:`RangeSource` - a window (partition) of another source.
* :class:`LibyalFileObject` - adapter so libyal ``open_file_object`` can read from a Source.
* :class:`ReaderIO` - read-only, seekable ``BinaryIO`` over a ``read_at`` callable (what ``entry.open()`` returns).
"""
from __future__ import annotations

import io
import os
import threading
from typing import Callable, Protocol

from .errors import ImageReadError


class Source(Protocol):
    size: int

    def read_at(self, offset: int, size: int) -> bytes: ...


class RangeSource:
    """Bytes ``[base, base+size)`` of ``parent``. Reads past the end are truncated (never wrap)."""

    def __init__(self, parent: Source, base: int, size: int, name: str = ""):
        self.parent = parent
        self.base = base
        self.size = max(0, size)
        self.name = name

    def read_at(self, offset: int, size: int) -> bytes:
        if offset < 0:
            raise ImageReadError(f"negative offset {offset} in {self.name or 'volume'}", offset=offset)
        if offset >= self.size or size <= 0:
            return b""
        size = min(size, self.size - offset)
        return self.parent.read_at(self.base + offset, size)


class LibyalSource:
    """Source over a libyal object that has ``read_buffer_at_offset`` (bde/luksde/vshadow store...).

    libyal handles are not thread-safe: every call is serialised with a lock."""

    def __init__(self, obj, size: int, name: str = "", lock: threading.Lock | None = None):
        self.obj = obj
        self.size = size
        self.name = name
        self._lock = lock or threading.Lock()

    def read_at(self, offset: int, size: int) -> bytes:
        if offset >= self.size or size <= 0:
            return b""
        size = min(size, self.size - offset)
        try:
            with self._lock:
                return self.obj.read_buffer_at_offset(size, offset)
        except (IOError, OSError) as e:
            raise ImageReadError(f"unable to read {size} bytes at offset {offset} of {self.name}: {e}",
                                 offset=offset, length=size, where=self.name) from e


class LibyalFileObject:
    """File-like object handed to libyal ``open_file_object`` (needs read/seek/tell/get_size)."""

    def __init__(self, src: Source):
        self.src = src
        self.pos = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self.src.size - self.pos
        data = self.src.read_at(self.pos, size)
        self.pos += len(data)
        return data

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            self.pos = offset
        elif whence == os.SEEK_CUR:
            self.pos += offset
        elif whence == os.SEEK_END:
            self.pos = self.src.size + offset
        else:
            raise ValueError("bad whence")
        return self.pos

    def tell(self) -> int:
        return self.pos

    def get_size(self) -> int:
        return self.src.size

    def get_offset(self) -> int:  # some libyal versions call this
        return self.pos

    def close(self) -> None:
        pass


class ReaderIO(io.RawIOBase):
    """Read-only seekable stream over ``read_at(offset, n)`` with a known size."""

    def __init__(self, read_at: Callable[[int, int], bytes], size: int, name: str = ""):
        super().__init__()
        self._read_at = read_at
        self._size = size
        self._pos = 0
        self.name = name

    # io API
    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self._pos + offset
        elif whence == io.SEEK_END:
            pos = self._size + offset
        else:
            raise ValueError("invalid whence")
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def tell(self) -> int:
        return self._pos

    @property
    def size(self) -> int:
        return self._size

    def readinto(self, b) -> int:
        n = len(b)
        if self._pos >= self._size or n == 0:
            return 0
        n = min(n, self._size - self._pos)
        data = self._read_at(self._pos, n)
        k = len(data)
        b[:k] = data
        self._pos += k
        return k

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self._size - self._pos
        if self._pos >= self._size or size == 0:
            return b""
        size = min(size, self._size - self._pos)
        data = self._read_at(self._pos, size)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def write(self, b):  # pragma: no cover - explicit for clarity
        raise io.UnsupportedOperation("read-only evidence stream")
