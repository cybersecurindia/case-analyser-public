"""Bounded LRU cache of decoded media blocks + sequential read-ahead for compressed image formats.

Why: E01 (and VMDK / VHDX / QCOW) data is stored in compressed chunks (E01: 32 KiB by default). File-system
libraries (libfsntfs, libfsext, ...) read metadata in small pieces (512 B - 4 KiB) at scattered offsets, through
the Python file-like object in :mod:`analyser.image._io`, which ends in :meth:`Image.read`. Without a cache every
such small read can mean another seek on the (often external) evidence disk plus another decompression of the
whole chunk; libewf's own chunk cache only holds a handful of chunks.

What this does, below :meth:`Image.read`:

* media is split into aligned blocks (one format chunk: 32 KiB for a default E01, else 64 KiB); a read is served from
  cached blocks; missing *adjacent* blocks are fetched with ONE backend read (coalescing tiny reads into large
  aligned reads);
* sequential streams (up to 8 tracked at once, e.g. a file being hashed while libfsntfs reads metadata) are
  detected and read ahead with a growing window (up to 4 MiB);
* large reads (>= 1 MiB, e.g. hashing, file content, a bulk $MFT read) bypass the cache so they do not evict
  everything else (sequential small reads are read ahead instead, see above);
* the cache is bounded (bytes) and shared by every image open in the process: 256 MiB in the main process,
  64 MiB in each ingest worker process by default; ``CA_IMAGE_CACHE_MB`` overrides (``0`` disables it).

The cache only ever holds copies of bytes returned by the format library for the same media offsets, so the
bytes a caller receives are identical with and without it (tests/test_image_read_cache.py compares them; the
images validation suite re-hashes images through it). Nothing is written anywhere.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Callable

DEFAULT_BLOCK = 64 * 1024      # formats without a known chunk size (VMDK grain / QCOW cluster size)
MAIN_CACHE_MB = 256
WORKER_CACHE_MB = 64
MAX_READAHEAD = 4 * 1024 * 1024
BYPASS = 1024 * 1024            # reads at least this large go straight to the backend (no copy, no eviction)
_STREAMS = 8


def default_cache_bytes() -> int:
    env = os.environ.get("CA_IMAGE_CACHE_MB")
    if env not in (None, ""):
        try:
            return max(0, int(float(env) * 1024 * 1024))
        except ValueError:
            pass
    try:
        import multiprocessing
        worker = multiprocessing.parent_process() is not None
    except Exception:  # noqa: BLE001
        worker = False
    return (WORKER_CACHE_MB if worker else MAIN_CACHE_MB) * 1024 * 1024


def block_size_for(chunk_size: int | None) -> int:
    """Cache granule: one format chunk (E01: usually 32 KiB) - measured best: a bigger granule decompresses data
    nobody asked for (scattered metadata reads), a smaller one splits chunks. ``CA_IMAGE_CACHE_BLOCK_KB``
    overrides (rounded to whole chunks)."""
    env = os.environ.get("CA_IMAGE_CACHE_BLOCK_KB")
    want = int(chunk_size or 0) or DEFAULT_BLOCK
    if env:
        try:
            want = max(4096, int(env) * 1024)
        except ValueError:
            pass
    c = int(chunk_size or 0)
    if c <= 0 or c > want:
        return max(want, c) if c > 0 else want
    return max(c, (want // c) * c)      # a whole number of format chunks


class _Store:
    """Bounded LRU of decoded blocks, keyed by (cache id, block number). One shared store per process, so the
    budget holds however many images the process has open (server previews, scan, cached locators)."""

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.blocks: "OrderedDict[tuple[int, int], bytes]" = OrderedDict()
        self.bytes = 0
        self.lock = threading.Lock()


_shared: _Store | None = None
_shared_lock = threading.Lock()
_ids = iter(range(1, 1 << 62))


def shared_store() -> _Store:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = _Store(default_cache_bytes())
        return _shared


class BlockCache:
    """Read-through cache in front of ``read(offset, size) -> bytes`` of a medium of ``size`` bytes.
    ``capacity=None`` uses the process-wide store (default); an explicit capacity gives a private store."""

    def __init__(self, read: Callable[[int, int], bytes], size: int, *, block: int = DEFAULT_BLOCK,
                 capacity: int | None = None):
        self._read = read
        self.size = size
        self.block = max(512, int(block))
        self._store = shared_store() if capacity is None else _Store(max(0, int(capacity)))
        self.capacity = self._store.capacity
        self._id = next(_ids)
        self._lock = self._store.lock
        self._streams: "OrderedDict[int, int]" = OrderedDict()   # next expected offset -> read-ahead window
        self.stats = {"reads": 0, "hits": 0, "misses": 0, "backend_reads": 0, "backend_bytes": 0,
                      "bypass_reads": 0, "readahead_bytes": 0}

    @property
    def enabled(self) -> bool:
        return self.capacity >= self.block

    # ------------------------------------------------------------------ public
    def read(self, offset: int, size: int) -> bytes:
        if size <= 0 or offset >= self.size:
            return b""
        size = min(size, self.size - offset)
        if not self.enabled:
            return self._read(offset, size)
        self.stats["reads"] += 1
        end = offset + size
        B = self.block
        b0, b1 = offset // B, (end - 1) // B
        window = self._stream_window(offset, end)
        if size >= BYPASS:
            return self._bypass(offset, end)
        with self._lock:
            got = {}
            missing = []
            blocks, me = self._store.blocks, self._id
            for b in range(b0, b1 + 1):
                d = blocks.get((me, b))
                if d is None:
                    missing.append(b)
                else:
                    blocks.move_to_end((me, b))
                    got[b] = d
        if missing:
            self.stats["misses"] += 1
            last = missing[-1]
            if window:                    # sequential stream: fetch ahead too
                extra = max(0, (window + B - 1) // B)
                maxb = (self.size - 1) // B
                with self._lock:
                    for b in range(last + 1, min(maxb, last + extra) + 1):
                        if (self._id, b) in self._store.blocks:
                            break
                        missing.append(b)
                        last = b
                        self.stats["readahead_bytes"] += B
            try:
                for run in _runs(missing):
                    self._fetch(run[0], run[-1], got)
            except Exception:  # noqa: BLE001 - a bad block: behave exactly as without the cache
                self.stats["backend_reads"] += 1
                return self._read(offset, size)
        else:
            self.stats["hits"] += 1
        if b0 == b1:
            d = got[b0]
            s = offset - b0 * B
            return d[s:s + size]
        parts = [got[b] for b in range(b0, b1 + 1)]
        buf = b"".join(parts)
        s = offset - b0 * B
        return buf[s:s + size]

    def clear(self) -> None:
        """Drop this medium's blocks (on close)."""
        st = self._store
        with self._lock:
            for k in [k for k in st.blocks if k[0] == self._id]:
                st.bytes -= len(st.blocks.pop(k))
            self._streams.clear()

    @property
    def cached_bytes(self) -> int:
        """Bytes held by the store this cache uses (process-wide for the shared store)."""
        return self._store.bytes

    # ------------------------------------------------------------------ internals
    def _stream_window(self, offset: int, end: int) -> int:
        """Read-ahead window for this read: 0 unless it continues a recent read (sequential stream)."""
        with self._lock:
            w = self._streams.pop(offset, None)
            if w is None:   # tolerate a small gap/overlap inside the same block (e.g. aligned re-reads)
                for k in self._streams:
                    if k - self.block <= offset <= k:
                        w = self._streams.pop(k)
                        break
            nw = 0 if w is None else min(MAX_READAHEAD, max(self.block, w * 2))
            self._streams[end] = nw
            while len(self._streams) > _STREAMS:
                self._streams.popitem(last=False)
        return nw

    def _bypass(self, offset: int, end: int) -> bytes:
        self.stats["bypass_reads"] += 1
        self.stats["backend_reads"] += 1
        self.stats["backend_bytes"] += end - offset
        return self._read(offset, end - offset)

    def _fetch(self, first: int, last: int, got: dict) -> None:
        B = self.block
        start = first * B
        stop = min(self.size, (last + 1) * B)
        data = self._read(start, stop - start)
        self.stats["backend_reads"] += 1
        self.stats["backend_bytes"] += len(data)
        if len(data) != stop - start:     # short read from the backend: do not cache a partial picture
            raise _ShortRead()
        st = self._store
        with self._lock:
            for i, b in enumerate(range(first, last + 1)):
                d = data[i * B:(i + 1) * B] if (first != last) else data
                got[b] = d
                k = (self._id, b)
                old = st.blocks.pop(k, None)
                if old is not None:
                    st.bytes -= len(old)
                st.blocks[k] = d
                st.bytes += len(d)
            while st.bytes > st.capacity and st.blocks:
                _, old = st.blocks.popitem(last=False)
                st.bytes -= len(old)


class _ShortRead(Exception):
    pass


def _runs(blocks: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for b in sorted(set(blocks)):
        if out and out[-1][-1] + 1 == b:
            out[-1].append(b)
        else:
            out.append([b])
    return out
