"""ext2 / ext3 indirect-block skipping for carving (classic DFTT #12 case).

ext2/3 files are addressed through block pointers: after the 12 direct data blocks the file system writes a block of
32-bit block numbers (IND); after IND's P = block_size / 4 data blocks comes a double-indirect block (DIND) followed
by an IND, then P data blocks, an IND, P data blocks ... When the file was allocated contiguously these pointer
blocks sit *between* its data blocks, so a byte-contiguous carve contains them and is wrong.

:func:`retry` detects a pointer block exactly where the first IND must be (start + 12 blocks: a run of consecutive
block numbers pointing at the very next block, then zeros), then re-runs the same carver on a logical view that
leaves out every IND / DIND block of the ext2 layout (each one checked to be a pointer block that points at the data
following it). The result keeps the exact media ``runs`` of the data blocks; method gets
"+ ext2/3 indirect-block skip". Only contiguous allocation is reconstructed (as ext2/3 allocates small files).
"""
from __future__ import annotations

import struct

BLOCK_SIZES = (1024, 2048, 4096)


def _ptr_block(b: bytes, first: int | None = None, stride: int = 1) -> int:
    """Number of leading block numbers (each = previous + stride) in a pointer block followed only by zeros
    (0 = not a pointer block). stride 1 for IND (data blocks), block_size/4 + 1 for DIND (IND blocks)."""
    if len(b) < 64:
        return 0
    vals = struct.unpack(f"<{len(b) // 4}I", b[:len(b) // 4 * 4])
    if not vals[0] or (first is not None and vals[0] != first):
        return 0
    n = 1
    while n < len(vals) and vals[n] == vals[n - 1] + stride:
        n += 1
    if any(vals[n:]):
        return 0
    return n


def detect(r, off: int) -> tuple[int, int] | None:
    """(block size, file-system byte base) when a first IND block sits at off + 12 blocks, else None."""
    for bs in BLOCK_SIZES:
        if off % 512:
            return None
        b = r.read(off + 12 * bs, bs)
        n = _ptr_block(b)
        if n < 1:
            continue
        nxt = off + 13 * bs                        # the first data block after IND
        base = nxt - struct.unpack("<I", b[:4])[0] * bs
        if base < 0 or base % 512:
            continue
        ind_no = (off + 12 * bs - base) // bs       # IND's own block number must not be inside its list
        if b[:4] == struct.pack("<I", ind_no):
            continue
        return bs, base
    return None


class SkipReader:
    """Logical view of a contiguously allocated ext2 file starting at ``off`` with the pointer blocks removed.
    Positions < off read the media unchanged (carvers only read from off on)."""

    def __init__(self, r, off: int, bs: int, base: int, phys_limit: int):
        self.r, self.off, self.bs, self.base = r, off, bs, base
        self.size = r.size
        self.bytes_read = 0
        self.runs: list[tuple[int, int, int]] = []        # (logical start, physical start, length)
        self.skipped: list[int] = []                       # physical offsets of the pointer blocks left out
        self._build(phys_limit)

    def _blockno(self, phys: int) -> int:
        return (phys - self.base) // self.bs

    def _build(self, phys_limit: int) -> None:
        bs, P = self.bs, self.bs // 4
        phys = self.off
        logical = self.off

        def data(nblocks: int) -> bool:
            nonlocal phys, logical
            n = min(nblocks * bs, max(0, phys_limit - phys))
            if n <= 0:
                return False
            self.runs.append((logical, phys, n))
            phys += n
            logical += n
            return n == nblocks * bs

        def meta(kind: str) -> bool:
            nonlocal phys
            if phys + bs > phys_limit:
                return False
            b = self.r.read(phys, bs)
            expect = self._blockno(phys + bs)              # IND points at the next block; DIND at the next IND
            if not _ptr_block(b, expect, P + 1 if kind == "DIND" else 1):
                return False
            self.skipped.append(phys)
            phys += bs
            return True

        if not data(12) or not meta("IND") or not data(P):
            return
        if not meta("DIND"):
            return
        for _ in range(P):
            if not meta("IND") or not data(P):
                return

    @property
    def logical_end(self) -> int:
        return self.runs[-1][0] + self.runs[-1][2] if self.runs else self.off

    def _map(self, pos: int, n: int):
        for ls, ps, ln in self.runs:
            if pos < ls + ln and pos + n > ls:
                a = max(pos, ls)
                b = min(pos + n, ls + ln)
                yield ps + (a - ls), b - a

    def read(self, pos: int, n: int) -> bytes:
        if n <= 0:
            return b""
        if pos < self.off:
            k = min(n, self.off - pos)
            return self.r.read(pos, k) + (self.read(self.off, n - k) if n > k else b"")
        n = min(n, self.logical_end - pos)
        if n <= 0:
            return b""
        return b"".join(self.r.read(p, k) for p, k in self._map(pos, n))

    def find(self, needle: bytes, start: int, end: int, chunk: int = 1 << 20) -> int:
        end = min(end, self.logical_end)
        k = len(needle)
        pos = start
        while pos < end:
            b = self.read(pos, min(chunk, end - pos) + k - 1)
            i = b.find(needle)
            if i >= 0 and pos + i + k <= end:
                return pos + i
            pos += chunk
        return -1

    def iter_chunks(self, start: int, end: int, chunk: int = 1 << 20):
        pos = start
        while pos < end:
            b = self.read(pos, min(chunk, end - pos))
            if not b:
                return
            yield pos, b
            pos += len(b)

    def physical_runs(self, off: int, length: int) -> list[tuple[int, int]]:
        out: list[list[int]] = []
        for p, k in self._map(off, length):
            if out and out[-1][0] + out[-1][1] == p:
                out[-1][1] += k
            else:
                out.append([p, k])
        return [(a, b) for a, b in out]


def retry(reader, off: int, fn, range_end: int, limit: int, opts: dict, res: dict) -> dict | None:
    """Re-carve with pointer blocks removed when the carved range contains the first IND block."""
    if res["length"] <= 12 * 1024:
        return None
    det = detect(reader, off)
    if det is None:
        return None
    bs, base = det
    if off + 12 * bs >= off + res["length"] and res["validation"] == "valid":
        return None                                    # the carve ended before the pointer block
    sr = SkipReader(reader, off, bs, base, range_end)
    if not sr.skipped:
        return None
    try:
        alt = fn(sr, off, min(limit, sr.logical_end), opts)
    except Exception:  # noqa: BLE001
        return None
    if not alt or alt["length"] <= 12 * bs:
        return None
    rank = {"valid": 2, "partial": 1, "invalid": 0}
    if rank.get(alt["validation"], 0) < rank.get(res["validation"], 0):
        return None
    runs = sr.physical_runs(off, alt["length"])
    nskip = sum(1 for p in sr.skipped if p < runs[-1][0] + runs[-1][1])
    alt["runs"] = runs
    alt["offset"] = off
    alt["method"] = f"{alt.get('method') or ''} + ext2/3 indirect-block skip"
    alt["detail"] = (f"{alt.get('detail') or ''}; {nskip} ext2/3 pointer block(s) of {bs} bytes left out "
                     f"(block-map layout reconstructed: 12 direct, IND, DIND)")
    alt["contiguous_detail"] = res.get("detail")
    return alt
