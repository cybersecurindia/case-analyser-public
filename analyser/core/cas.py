"""Content-addressed store: append-only pack files with per-chunk zstd.

Layout: <case>/store/pack-00001.dat, pack-00002.dat, ...
Each blob = concatenation of chunks. Every chunk holds CHUNK_SIZE original
bytes (last chunk may be shorter) and is stored either zstd-compressed ('z')
or raw ('r', when compression does not help). Chunking gives random access
(hex view / HTTP Range) without decompressing whole files.

The blob index lives in the case DB table `blobs`. Only one writer at a time.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import threading
from typing import BinaryIO, Iterator

import zstandard as zstd

CHUNK_SIZE = 4 * 1024 * 1024
PACK_ROLL = 2 * 1024 * 1024 * 1024  # start a new pack after ~2 GiB
_ZLEVEL = 3

# Types that are already compressed: skip zstd attempt.
INCOMPRESSIBLE_EXT = {
    "jpg", "jpeg", "png", "gif", "webp", "heic", "mp4", "mov", "avi", "mkv", "mp3",
    "m4a", "aac", "ogg", "zip", "7z", "rar", "gz", "bz2", "xz", "docx", "xlsx",
    "pptx", "odt", "ods", "odp", "pdf", "apk", "jar",
}


class CAS:
    def __init__(self, store_dir: str, db: sqlite3.Connection):
        self.dir = store_dir
        self.db = db
        os.makedirs(store_dir, exist_ok=True)
        self._lock = threading.Lock()
        self._cctx = zstd.ZstdCompressor(level=_ZLEVEL)
        self._dctx = zstd.ZstdDecompressor()
        self._dirty: set[int] = set()

    def sync(self):
        """fsync packs written since the last sync (call at commit points / end of ingest)."""
        with self._lock:
            for n in sorted(self._dirty):
                with open(self._pack_path(n), "rb+") as f:
                    os.fsync(f.fileno())
            self._dirty.clear()

    # ------------------------------------------------------------- helpers
    def _pack_path(self, n: int) -> str:
        return os.path.join(self.dir, f"pack-{n:05d}.dat")

    def _current_pack(self) -> int:
        packs = sorted(f for f in os.listdir(self.dir) if f.startswith("pack-") and f.endswith(".dat"))
        if not packs:
            return 1
        n = int(packs[-1][5:10])
        if os.path.getsize(self._pack_path(n)) >= PACK_ROLL:
            return n + 1
        return n

    def has(self, sha256: str) -> bool:
        return self.db.execute("SELECT 1 FROM blobs WHERE sha256=?", (sha256,)).fetchone() is not None

    def _encode(self, chunk: bytes, try_compress: bool) -> tuple[bytes, str]:
        if try_compress and len(chunk) > 256:
            c = self._cctx.compress(chunk)
            if len(c) < len(chunk) * 0.95:
                return c, "z"
        return chunk, "r"

    # -------------------------------------------------------------- writes
    def put_bytes(self, data: bytes, sha256: str | None = None, ext: str = "") -> str:
        """Store bytes; returns sha256. No-op if already stored (dedup)."""
        sha256 = sha256 or hashlib.sha256(data).hexdigest()
        if self.has(sha256):
            return sha256
        return self._write(io.BytesIO(data), sha256, ext)

    def put_file(self, path: str, sha256: str, ext: str = "") -> str:
        """Store a file whose sha256 is already known (computed while hashing)."""
        if self.has(sha256):
            return sha256
        with open(path, "rb") as f:
            return self._write(f, sha256, ext)

    def _write(self, src: BinaryIO, sha256: str, ext: str) -> str:
        try_compress = ext.lower() not in INCOMPRESSIBLE_EXT
        with self._lock:
            if self.has(sha256):
                return sha256
            n = self._current_pack()
            path = self._pack_path(n)
            chunks: list[list] = []
            total = 0
            with open(path, "ab") as pack:
                offset = pack.tell()
                while True:
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    enc, codec = self._encode(chunk, try_compress)
                    pack.write(enc)
                    chunks.append([len(enc), codec])
                    total += len(chunk)
                pack.flush()
            self._dirty.add(n)
            self.db.execute(
                "INSERT OR IGNORE INTO blobs(sha256, pack_no, offset, orig_len, chunks) VALUES (?,?,?,?,?)",
                (sha256, n, offset, total, json.dumps(chunks, separators=(",", ":"))),
            )
            return sha256

    # --------------------------------------------------------------- reads
    def _row(self, sha256: str):
        r = self.db.execute(
            "SELECT pack_no, offset, orig_len, chunks FROM blobs WHERE sha256=?", (sha256,)
        ).fetchone()
        if r is None:
            raise KeyError(sha256)
        return r[0], r[1], r[2], json.loads(r[3])

    def size(self, sha256: str) -> int:
        return self._row(sha256)[2]

    def iter_chunks(self, sha256: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        """Yield original bytes in [start, end)."""
        pack_no, offset, orig_len, chunks = self._row(sha256)
        end = orig_len if end is None else min(end, orig_len)
        if start >= end:
            return
        with open(self._pack_path(pack_no), "rb") as f:
            pos_stored = offset
            pos_orig = 0
            for stored_len, codec in chunks:
                chunk_orig_end = min(pos_orig + CHUNK_SIZE, orig_len)
                if chunk_orig_end > start and pos_orig < end:
                    f.seek(pos_stored)
                    raw = f.read(stored_len)
                    data = self._dctx.decompress(raw, max_output_size=CHUNK_SIZE) if codec == "z" else raw
                    a = max(start - pos_orig, 0)
                    b = min(end - pos_orig, len(data))
                    yield data[a:b]
                pos_stored += stored_len
                pos_orig = chunk_orig_end
                if pos_orig >= end:
                    break

    def read(self, sha256: str, start: int = 0, end: int | None = None) -> bytes:
        return b"".join(self.iter_chunks(sha256, start, end))

    def verify(self, sha256: str) -> bool:
        h = hashlib.sha256()
        for c in self.iter_chunks(sha256):
            h.update(c)
        return h.hexdigest() == sha256
