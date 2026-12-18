"""64-bit simhash over word 3-shingles + LSH near-duplicate grouping."""
from __future__ import annotations

import re
from hashlib import blake2b
from typing import Optional

try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy is a core dependency
    _np = None

_WORD = re.compile(r"\w+", re.UNICODE)
MAX_TOKENS = 200_000


def simhash(text: str) -> Optional[str]:
    toks = _WORD.findall(text.lower(), 0, 4_000_000)[:MAX_TOKENS]
    if not toks:
        return None
    if len(toks) < 3:
        shingles = toks
    else:
        shingles = [" ".join(toks[i:i + 3]) for i in range(len(toks) - 2)]
    total = len(shingles)
    if _np is not None:   # vectorised bit counting: identical result, ~5x faster (docs/validation/speed.md)
        buf = b"".join(blake2b(sh.encode("utf-8", "surrogatepass"), digest_size=8).digest() for sh in shingles)
        bits = _np.unpackbits(_np.frombuffer(buf, dtype=_np.uint8).reshape(-1, 8), axis=1, bitorder="little")
        cnt = bits.sum(axis=0, dtype=_np.int64)
        out = 0
        for i in _np.nonzero(cnt * 2 > total)[0]:
            out |= 1 << int(i)
        return "%016x" % out
    return _simhash_py(shingles)


def _simhash_py(shingles: list) -> str:
    """Pure-Python reference implementation (used without numpy; tests compare both)."""
    # per-byte histograms: 8 positions x 256 values -> avoids 64 ops per shingle
    hist = [[0] * 256 for _ in range(8)]
    for sh in shingles:
        d = blake2b(sh.encode("utf-8", "surrogatepass"), digest_size=8).digest()
        for pos in range(8):
            hist[pos][d[pos]] += 1
    total = len(shingles)
    out = 0
    for pos in range(8):
        h = hist[pos]
        bits = [0] * 8
        for val in range(256):
            c = h[val]
            if c:
                for b in range(8):
                    if val >> b & 1:
                        bits[b] += c
        for b in range(8):
            if bits[b] * 2 > total:
                out |= 1 << (pos * 8 + b)
    return "%016x" % out


def hamming(a, b) -> int:
    if isinstance(a, str):
        a = int(a, 16)
    if isinstance(b, str):
        b = int(b, 16)
    return (a ^ b).bit_count()


def group_near_duplicates(rows: list[tuple[int, str]], max_distance: int = 3) -> dict[int, int]:
    """item_id -> group_id (smallest item_id in group); only items with >=1 near-duplicate.

    4-band LSH on 16-bit blocks: two 64-bit hashes within distance <= 3 share at
    least one identical block (pigeonhole). Candidates are verified exactly.
    """
    by_val: dict[int, list[int]] = {}
    for iid, h in rows:
        if not h:
            continue
        try:
            v = int(h, 16)
        except (TypeError, ValueError):
            continue
        by_val.setdefault(v, []).append(iid)
    vals = list(by_val)
    idx = {v: i for i, v in enumerate(vals)}
    parent = list(range(len(vals)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    nbands = 4 if max_distance <= 3 else max(4, max_distance + 1)
    width = 64 // nbands
    mask = (1 << width) - 1
    for band in range(nbands):
        shift = band * width
        buckets: dict[int, list[int]] = {}
        for v in vals:
            buckets.setdefault((v >> shift) & mask, []).append(v)
        for members in buckets.values():
            if len(members) < 2:
                continue
            if len(members) <= 2000:
                for i in range(len(members)):
                    a = members[i]
                    for j in range(i + 1, len(members)):
                        b = members[j]
                        if (a ^ b).bit_count() <= max_distance:
                            union(idx[a], idx[b])
            else:  # degenerate bucket: compare within a sorted window
                ms = sorted(members)
                for i in range(len(ms)):
                    for j in range(i + 1, min(len(ms), i + 64)):
                        if (ms[i] ^ ms[j]).bit_count() <= max_distance:
                            union(idx[ms[i]], idx[ms[j]])

    groups: dict[int, list[int]] = {}
    for v, ids in by_val.items():
        groups.setdefault(find(idx[v]), []).extend(ids)
    out: dict[int, int] = {}
    for ids in groups.values():
        if len(ids) < 2:
            continue
        g = min(ids)
        for i in ids:
            out[i] = g
    return out
