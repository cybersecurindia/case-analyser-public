"""Sliding-window signature scan over byte ranges + carving (in-process or in worker processes).

A *piece* is ``(start, hit_end, range_end)``: headers are looked for in ``[start, hit_end)``; a carved file may
continue up to ``range_end`` (end of the unallocated run). Large runs are split into pieces of ``chunk`` bytes so
worker processes can share them; overlapping results across piece borders are resolved by :func:`merge_results`.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable, Iterable

from . import carvers as C
from .reader import Reader

WINDOW = 8 << 20

try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy is a dependency, but keep a pure-Python path
    _np = None

_TEXT_TABLE = bytes(1 if (32 <= i < 127 or i in (9, 10, 13, 12) or i >= 0x80) else 0 for i in range(256))


def normalise(opts: dict | None) -> dict:
    o = dict(opts or {})
    types = o.get("types") or list(C.DEFAULT_TYPES) + (["text"] if o.get("text") else [])
    o["types"] = [t for t in types if t in C.ALL_TYPES]
    if o.get("text") and "text" not in o["types"]:
        o["types"].append("text")
    a = int(o.get("alignment") or 512)
    o["alignment"] = a if a in (1, 512, 4096) else 512
    o["keep_invalid"] = bool(o.get("keep_invalid"))
    o["validate_max"] = int(o.get("validate_max") or C.VALIDATE_MAX)
    ms = dict(C.MAX_SIZE)
    ms.update({k: int(v) for k, v in (o.get("max_sizes") or {}).items() if k in ms})
    o["max_sizes"] = ms
    o["text_min"] = int(o.get("text_min") or 512)
    o["text_max"] = int(o.get("text_max") or ms["text"])
    o["chunk"] = int(o.get("chunk") or (64 << 20))
    return o


def _signatures(o: dict):
    sigs = [s for s in C.SIGNATURES if s[0] in o["types"]]
    if "eml" in o["types"] and o["alignment"] > 1:     # mail headers only at sector starts (too common otherwise)
        sigs += C.EMAIL_SIGNATURES
    return sigs


def _candidates(buf: bytes, base: int, o: dict, sigs) -> list[tuple[int, str, object]]:
    """(absolute offset, type, carver) of every signature hit in buf (base = absolute offset of buf[0])."""
    align = o["alignment"]
    out = []
    if align == 1:
        pat = re.compile(b"|".join(re.escape(s[1]) for s in sigs))
        by = {s[1]: s for s in sigs}
        for m in pat.finditer(buf):
            s = by[m.group()]
            out.append((base + m.start(), s[0], s[2]))
        return out
    n = len(buf) // align
    if n == 0:
        return out
    if _np is not None:
        arr = _np.frombuffer(buf, dtype=_np.uint8, count=n * align).reshape(n, align)
        first = arr[:, 0]
        # cheap pre-filter on the first byte of every sector
        firsts = {s[1][0] for s in sigs}
        mask = _np.isin(first, _np.array(sorted(firsts), dtype=_np.uint8))
        idx = _np.nonzero(mask)[0]
    else:
        firsts = {s[1][0] for s in sigs}
        idx = [i for i in range(n) if buf[i * align] in firsts]
    for i in idx:
        p = int(i) * align
        for typ, sig, fn in sigs:
            if buf.startswith(sig, p):
                out.append((base + p, typ, fn))
                break
    return out


def _text_starts(buf: bytes, base: int, align: int) -> list[int]:
    """Aligned offsets where an all-text sector follows a non-text one (start of a text run)."""
    n = len(buf) // align
    if n == 0 or _np is None:
        return []
    arr = _np.frombuffer(buf, dtype=_np.uint8, count=n * align).reshape(n, align)
    tbl = _np.frombuffer(_TEXT_TABLE, dtype=_np.uint8).astype(bool)
    ok = tbl[arr].all(axis=1)
    prev = _np.concatenate(([False], ok[:-1]))
    return [base + int(i) * align for i in _np.nonzero(ok & ~prev)[0]]


def scan_piece(reader: Reader, start: int, hit_end: int, range_end: int, o: dict,
               cancel: Callable[[], bool] | None = None) -> list[dict]:
    """Carve every file whose header lies in [start, hit_end) (it may extend to range_end)."""
    align = o["alignment"]
    sigs = _signatures(o)
    want_text = "text" in o["types"] and align > 1
    out: list[dict] = []
    pos = start + (-start % align)
    skip_until = pos
    while pos < hit_end:
        if cancel and cancel():
            break
        if skip_until > pos:
            pos = skip_until + (-skip_until % align)
            continue
        n = min(WINDOW, hit_end - pos)
        buf = reader.read(pos, n + (16 if align == 1 else 0))
        if not buf:
            break
        cands = _candidates(buf if align > 1 else buf, pos, o, sigs)
        if want_text:
            have = {c[0] for c in cands}
            cands += [(t, "text", C.carve_text) for t in _text_starts(buf[:n], pos, align) if t not in have]
            cands.sort(key=lambda c: c[0])
        for off, typ, fn in cands:
            if off >= hit_end or off < skip_until:
                continue
            limit = min(range_end, off + o["max_sizes"].get(typ, C.MAX_SIZE.get(typ, 1 << 30)))
            try:
                res = fn(reader, off, limit, o)
            except Exception as e:  # noqa: BLE001 - one damaged structure never stops the scan
                res = {"type": typ, "ext": "bin", "mime": "application/octet-stream", "length": 0,
                       "validation": "invalid", "method": typ, "detail": f"carver error: {type(e).__name__}: {e}"}
            if not res or res["length"] <= 0:
                continue
            res["offset"] = off
            if res["validation"] == "invalid" and not o["keep_invalid"]:
                out.append({**res, "dropped": True})
                continue
            out.append(res)
            if res["validation"] == "valid":      # a partial file's end is uncertain: keep looking inside it
                skip_until = max(skip_until, off + res["length"])
        pos += n
    kept = [r for r in out if not r.get("dropped")]
    for i, res in enumerate(kept):
        if res["validation"] == "partial":       # a later file starting inside a partial one ends it
            nxt = next((x for x in kept[i + 1:] if x["validation"] in ("valid", "partial")
                        and x["offset"] > res["offset"]), None)
            if nxt and nxt["offset"] < res["offset"] + res["length"]:
                res["length"] = nxt["offset"] - res["offset"]
                res["detail"] += f"; ends where another carved file starts (+{res['length']})"
        res["sha256"] = hash_range(reader, res["offset"], res["length"])
    return out


def hash_range(reader: Reader, off: int, n: int) -> str:
    h = hashlib.sha256()
    for _, b in reader.iter_chunks(off, off + n):
        h.update(b)
    return h.hexdigest()


def make_pieces(ranges: Iterable[tuple[int, int]], chunk: int) -> list[list[tuple[int, int, int]]]:
    """Group (offset, length) ranges into tasks of about ``chunk`` bytes of header search space."""
    tasks: list[list[tuple[int, int, int]]] = []
    cur: list[tuple[int, int, int]] = []
    acc = 0
    for off, ln in ranges:
        end = off + ln
        p = off
        while p < end:
            e = min(end, p + chunk - acc)
            cur.append((p, e, end))
            acc += e - p
            p = e
            if acc >= chunk:
                tasks.append(cur)
                cur, acc = [], 0
    if cur:
        tasks.append(cur)
    return tasks


def merge_results(results: list[dict]) -> list[dict]:
    """Sort by offset; drop results that lie inside an earlier valid file (embedded thumbnails, members found by a
    neighbouring piece) and exact duplicates. Files inside a *partial* one are kept (its end is uncertain)."""
    kept: list[dict] = []
    end = -1
    seen = set()
    for r in sorted(results, key=lambda x: (x["offset"], -x["length"])):
        if r.get("dropped"):
            continue
        k = (r["offset"], r["length"], r["type"])
        if k in seen:
            continue
        seen.add(k)
        if r["offset"] < end:
            continue
        kept.append(r)
        if r["validation"] == "valid":
            end = max(end, r["offset"] + r["length"])
    return kept
