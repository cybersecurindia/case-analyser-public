"""Random-access reader with a small block cache, used by the scanner and the carvers (read-only)."""
from __future__ import annotations

from collections import OrderedDict
from typing import Callable

BLOCK = 1 << 20


class Reader:
    """Read ``[0, size)`` of a volume through ``read_fn(offset, n)``; clips at the end; caches 1 MiB blocks so the
    carvers' many small structure reads (JPEG segments, ZIP headers ...) cost one device read per block."""

    def __init__(self, read_fn: Callable[[int, int], bytes], size: int, cache_blocks: int = 24):
        self._read = read_fn
        self.size = int(size)
        self._cache: "OrderedDict[int, bytes]" = OrderedDict()
        self._max = max(2, cache_blocks)
        self.bytes_read = 0

    def _block(self, bi: int) -> bytes:
        b = self._cache.get(bi)
        if b is not None:
            self._cache.move_to_end(bi)
            return b
        off = bi * BLOCK
        n = min(BLOCK, self.size - off)
        b = self._read(off, n) if n > 0 else b""
        if b is None:
            b = b""
        self.bytes_read += len(b)
        self._cache[bi] = b
        while len(self._cache) > self._max:
            self._cache.popitem(last=False)
        return b

    def read(self, off: int, n: int) -> bytes:
        if off < 0:
            n += off
            off = 0
        n = min(n, self.size - off)
        if n <= 0:
            return b""
        first, last = off // BLOCK, (off + n - 1) // BLOCK
        if first == last:
            b = self._block(first)
            s = off - first * BLOCK
            return b[s:s + n]
        parts = []
        for bi in range(first, last + 1):
            b = self._block(bi)
            s = off - bi * BLOCK if bi == first else 0
            e = off + n - bi * BLOCK if bi == last else len(b)
            parts.append(b[s:e])
        return b"".join(parts)

    def find(self, needle: bytes, start: int, end: int, chunk: int = BLOCK) -> int:
        """Absolute offset of the first ``needle`` in [start, end) or -1."""
        end = min(end, self.size)
        k = len(needle)
        pos = start
        while pos < end:
            b = self.read(pos, min(chunk, end - pos) + k - 1)
            i = b.find(needle)
            if i >= 0 and pos + i + k <= end:
                return pos + i
            pos += chunk
        return -1

    def iter_chunks(self, start: int, end: int, chunk: int = BLOCK):
        pos = start
        while pos < end:
            b = self.read(pos, min(chunk, end - pos))
            if not b:
                return
            yield pos, b
            pos += len(b)
