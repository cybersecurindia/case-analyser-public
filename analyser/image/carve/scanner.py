"""Sliding-window signature scan over byte ranges + carving (in-process or in worker processes).

A *piece* is ``(start, hit_end, range_end)``: headers are looked for in ``[start, hit_end)``; a carved file may
continue up to ``range_end`` (end of the unallocated run). Large runs are split into pieces of ``chunk`` bytes so
worker processes can share them; overlapping results across piece borders are resolved by :func:`merge_results`.
"""
from __future__ import annotations

import bisect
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
    o["min_sizes"] = {str(k): int(v) for k, v in (o.get("min_sizes") or {}).items() if int(v or 0) > 0}
    o["carve_slack"] = bool(o.get("carve_slack", True))
    o["slack_strings"] = bool(o.get("slack_strings", True))
    o["slack_min"] = int(o.get("slack_min") or 16)
    o["fragments"] = bool(o.get("fragments", True))
    o["scope"] = "volume" if o.get("scope") == "volume" else "unallocated"
    o["skip_allocated"] = bool(o.get("skip_allocated", True))
    o["duplicates"] = "skip" if o.get("duplicates") == "skip" else "mark"
    sigs = o.get("user_signatures") or []
    if sigs:
        from .usersigs import validate_list
        o["user_signatures"] = validate_list(sigs)[0]
    else:
        o["user_signatures"] = []
    return o


def _signatures(o: dict):
    sigs = [s for s in C.SIGNATURES if s[0] in o["types"]]
    if "eml" in o["types"] and o["alignment"] > 1:     # mail headers only at sector starts (too common otherwise)
        sigs += C.EMAIL_SIGNATURES
    if o["alignment"] > 1:                              # weak magics (1-byte, digits): sector starts only
        sigs += [s for s in getattr(C, "ALIGNED_SIGNATURES", ()) if s[0] in o["types"]]
    if o.get("user_signatures"):                        # examiner-defined signatures (usersigs.py), always last
        from .usersigs import compile_signatures
        sigs += compile_signatures(o["user_signatures"])
    return sigs


def _at(sig) -> int:
    """Position of the magic inside the file header: optional 4th element of a signature tuple (default 0), e.g. 4
    for ISO-BMFF ``<size>ftyp`` or 8 for a RIFF form type."""
    return sig[3] if len(sig) > 3 else 0


def _sector_mask(arr, sigs):
    """Sectors (rows) whose bytes at a signature's position equal the first (up to) 4 bytes of its magic - an exact
    vectorised pre-filter, so zero / 0xFF / text sectors cost nothing even with short or 0x00-leading magics."""
    by_at: dict[int, list[bytes]] = {}
    for s in sigs:
        by_at.setdefault(_at(s), []).append(s[1][:4])
    mask = _np.zeros(arr.shape[0], dtype=bool)
    for at, mags in by_at.items():
        if at + 4 > arr.shape[1]:
            continue
        key = _np.zeros(arr.shape[0], dtype=_np.uint32)
        for j in range(4):
            key = (key << _np.uint32(8)) | arr[:, at + j]
        for k in range(1, 5):
            vals = sorted({int.from_bytes(m, "big") for m in mags if len(m) == k})
            if vals:
                mask |= _np.isin(key >> _np.uint32(8 * (4 - k)), _np.array(vals, dtype=_np.uint32))
    return mask


_LUT_CACHE: dict = {}


def _unaligned_luts(mags: tuple):
    """Lookup tables for :func:`_unaligned_hits` (cached per magic set): 1-byte magics, 2-byte prefixes of all
    longer magics (64 KiB, cache-resident pre-filter), exact 2-byte magics, and for >= 3-byte magics a 3-byte prefix
    index into rows of allowed 4th bytes."""
    key = tuple(sorted(set(mags)))
    t = _LUT_CACHE.get(key)
    if t is None:
        l1, pre2, l2 = _np.zeros(256, dtype=bool), _np.zeros(65536, dtype=bool), _np.zeros(65536, dtype=bool)
        idx = _np.zeros(1 << 24, dtype=_np.uint16)
        rows = [_np.zeros(256, dtype=bool)]
        for m in key:
            if len(m) == 1:
                l1[m[0]] = True
                continue
            pre2[(m[0] << 8) | m[1]] = True
            if len(m) == 2:
                l2[(m[0] << 8) | m[1]] = True
                continue
            k = (m[0] << 16) | (m[1] << 8) | m[2]
            if not idx[k]:
                idx[k] = len(rows)
                rows.append(_np.zeros(256, dtype=bool))
            if len(m) == 3:
                rows[idx[k]][:] = True
            else:
                rows[idx[k]][m[3]] = True
        t = _LUT_CACHE[key] = (l1 if l1.any() else None, pre2, l2, idx, _np.stack(rows))
        if len(_LUT_CACHE) > 16:
            _LUT_CACHE.pop(next(iter(_LUT_CACHE)))
    return t


def _unaligned_hits(buf: bytes, mags: tuple):
    """Positions in buf where one of the magics starts - exact on the first 4 bytes, vectorised: a 2-byte prefix
    table selects candidates, a 3-byte prefix index + 4th byte confirms them. The cost does not grow with the
    number of signatures (a regex alternation does)."""
    l1, pre2, l2, idx, grp = _unaligned_luts(mags)
    a = _np.frombuffer(buf, dtype=_np.uint8)
    n = len(a) - 3
    k16 = (a[:n + 2].astype(_np.uint16) << 8) | a[1:n + 3]
    m = pre2[k16[:n]]
    if not any(len(set(x[:4])) == 1 for x in mags):      # runs of one byte value (zeros, 0xFF, spaces) never match
        m &= ~((k16[:n] == k16[2:n + 2]) & (a[:n] == a[1:n + 1]))
    if l1 is not None:
        m |= l1[a[:n]]
    c = _np.nonzero(m)[0]
    if not len(c):
        return c
    kc = k16[c]
    ok = grp[idx[(kc.astype(_np.uint32) << 8) | a[c + 2]], a[c + 3]] | l2[kc]
    if l1 is not None:
        ok |= l1[a[c]]
    return c[ok]


def _candidates(buf: bytes, base: int, o: dict, sigs) -> list[tuple[int, str, object]]:
    """(absolute offset, type, carver) of every signature hit in buf (base = absolute offset of buf[0]). A
    signature is (type, magic, carver) or (type, magic, carver, at): the magic lies ``at`` bytes into the header."""
    align = o["alignment"]
    out = []
    if align == 1:
        by: dict[bytes, dict[int, tuple]] = {}
        for s in sigs:
            by.setdefault(s[1], {})[_at(s)] = s
        if _np is not None and len(buf) >= 8:
            for p in _unaligned_hits(buf, tuple(by)):
                p = int(p)
                for mg, ats in by.items():
                    if buf.startswith(mg, p):
                        for at, s in ats.items():
                            if p >= at:
                                out.append((base + p - at, s[0], s[2]))
                        break
        else:
            pat = re.compile(b"|".join(re.escape(m) for m in by))
            for m in pat.finditer(buf):
                for at, s in by[m.group()].items():
                    if m.start() >= at:
                        out.append((base + m.start() - at, s[0], s[2]))
        out.sort(key=lambda c: c[0])
        return out
    n = len(buf) // align
    if n == 0:
        return out
    if _np is not None:
        arr = _np.frombuffer(buf, dtype=_np.uint8, count=n * align).reshape(n, align)
        idx = _np.nonzero(_sector_mask(arr, sigs))[0]
    else:
        idx = [i for i in range(n) if any(buf.startswith(s[1], i * align + _at(s)) for s in sigs)]
    for i in idx:
        p = int(i) * align
        for s in sigs:
            if buf.startswith(s[1], p + _at(s)):
                out.append((base + p, s[0], s[2]))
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


def first_run_len(res: dict) -> int:
    runs = res.get("runs")
    return int(runs[0][1]) if runs else int(res["length"])


def run_carver(reader, off: int, typ: str, fn, range_end: int, o: dict) -> dict | None:
    """Call one carver (never raises); applies bifragment recovery, minimum sizes and the invalid filter."""
    limit = min(range_end, off + o["max_sizes"].get(typ, C.MAX_SIZE.get(typ, 1 << 30)))
    try:
        res = fn(reader, off, limit, o)
    except Exception as e:  # noqa: BLE001 - one damaged structure never stops the scan
        res = {"type": typ, "ext": "bin", "mime": "application/octet-stream", "length": 0,
               "validation": "invalid", "method": typ, "detail": f"carver error: {type(e).__name__}: {e}"}
    if not res or res["length"] <= 0:
        return None
    res["offset"] = off
    if o.get("ext_indirect", True) and not o.get("_slack") and res["validation"] != "invalid" \
            and res["length"] > 12 * 1024:
        try:                                   # ext2/3 pointer blocks between the data blocks (ext_indirect.py)
            from .ext_indirect import retry
            alt = retry(reader, off, fn, range_end, limit, o, res)
        except Exception:  # noqa: BLE001 - best effort
            alt = None
        if alt:
            res = alt
    if res["type"] == "jpeg" and res["validation"] == "partial" and o.get("fragments") and not o.get("_slack") \
            and not res.get("runs"):
        try:
            from .fragments import bifragment_jpeg
            fr = bifragment_jpeg(reader, off, o, hint_end=off + res["length"])
        except Exception:  # noqa: BLE001 - recovery is best effort
            fr = None
        if fr:
            fr["offset"] = off
            fr["contiguous_detail"] = res.get("detail")
            res = fr
    mn = (o.get("min_sizes") or {}).get(res["type"])
    if mn and res["length"] < mn:
        return {**res, "dropped": True, "drop_reason": "below minimum size"}
    if res["validation"] == "invalid" and not o["keep_invalid"]:
        return {**res, "dropped": True, "drop_reason": "invalid"}
    return res


class SkipIndex:
    """Sorted (offset, length) runs: is an offset inside one of them (allocated file data)?"""

    def __init__(self, runs):
        merged: list = []
        for a, n in sorted((int(a), int(n)) for a, n in runs if n > 0):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], a + n)
            else:
                merged.append([a, a + n])
        self.starts = [m[0] for m in merged]
        self.ends = [m[1] for m in merged]

    def inside(self, off: int) -> bool:
        i = bisect.bisect_right(self.starts, off) - 1
        return i >= 0 and off < self.ends[i]

    def subtract(self, a: int, b: int) -> list[tuple[int, int]]:
        """(offset, length) parts of [a, b) outside the runs."""
        out = []
        i = max(0, bisect.bisect_right(self.starts, a) - 1)
        p = a
        while p < b and i < len(self.starts):
            s, e = self.starts[i], self.ends[i]
            if e <= p:
                i += 1
                continue
            if s >= b:
                break
            if s > p:
                out.append((p, s - p))
            p = max(p, e)
            i += 1
        if p < b:
            out.append((p, b - p))
        return out


def scan_piece(reader: Reader, start: int, hit_end: int, range_end: int, o: dict,
               cancel: Callable[[], bool] | None = None, skip: "SkipIndex | None" = None) -> list[dict]:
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
            if off >= hit_end or off < skip_until or off < start:
                continue
            if skip is not None and skip.inside(off):
                continue                          # whole-volume mode: header inside an allocated file
            res = run_carver(reader, off, typ, fn, range_end, o)
            if res is None:
                continue
            out.append(res)
            if res.get("dropped"):
                continue
            if res["validation"] == "valid":      # a partial file's end is uncertain: keep looking inside it
                skip_until = max(skip_until, off + first_run_len(res))
        pos += n
    kept = [r for r in out if not r.get("dropped")]
    for i, res in enumerate(kept):
        if res["validation"] == "partial":       # a later file starting inside a partial one ends it
            nxt = next((x for x in kept[i + 1:] if x["validation"] in ("valid", "partial")
                        and x["offset"] > res["offset"]), None)
            if nxt and nxt["offset"] < res["offset"] + res["length"]:
                res["length"] = nxt["offset"] - res["offset"]
                res["detail"] += f"; ends where another carved file starts (+{res['length']})"
        res["sha256"] = hash_result(reader, res)
    return out


def hash_range(reader: Reader, off: int, n: int) -> str:
    h = hashlib.sha256()
    for _, b in reader.iter_chunks(off, off + n):
        h.update(b)
    return h.hexdigest()

def hash_result(reader, res: dict) -> str:
    """SHA-256 of a carved result (concatenation of its runs for multi-run results)."""
    runs = res.get("runs")
    if not runs:
        return hash_range(reader, res["offset"], res["length"])
    h = hashlib.sha256()
    for off, n in runs:
        for _, b in reader.iter_chunks(int(off), int(off) + int(n)):
            h.update(b)
    return h.hexdigest()


# ============================================================================ file slack
class BufReader:
    """Reader-compatible view of one in-memory slack buffer at absolute offset ``base`` (reads outside it are
    empty): carvers working on slack cannot run past the slack range."""

    def __init__(self, base: int, data: bytes):
        self.base, self.data = base, data
        self.size = base + len(data)
        self.bytes_read = 0

    def read(self, off: int, n: int) -> bytes:
        i = off - self.base
        if i < 0:
            n += i
            i = 0
        return self.data[i:i + n] if n > 0 else b""

    def find(self, needle: bytes, start: int, end: int, chunk: int = 0) -> int:
        i = self.data.find(needle, max(0, start - self.base), max(0, end - self.base))
        return -1 if i < 0 else self.base + i

    def iter_chunks(self, start: int, end: int, chunk: int = 1 << 20):
        b = self.read(start, end - start)
        if b:
            yield start, b


_ASCII_RUN = re.compile(rb"[\x20-\x7e\t\r\n]{8,}")
_U16_RUN = re.compile(rb"(?:[\x20-\x7e\t\r\n]\x00){8,}")
_WORD = re.compile(rb"[A-Za-z]{3,}")


def slack_strings(data: bytes, min_chars: int = 16) -> list[str]:
    """Readable text fragments (ASCII / UTF-16LE runs with at least two words) in a slack buffer."""
    out = []
    for m in _ASCII_RUN.finditer(data):
        g = m.group()
        if len(g) >= min_chars and len(_WORD.findall(g)) >= 2:
            out.append(g.decode("ascii", "replace").strip())
    for m in _U16_RUN.finditer(data):
        g = m.group()[::2]
        if len(g) >= min_chars and len(_WORD.findall(g)) >= 2:
            out.append(g.decode("ascii", "replace").strip())
    return [s for s in out if s]


def scan_slack(read_fn: Callable[[int, int], bytes], slack: Iterable[tuple[int, int, str]], o: dict,
               cancel: Callable[[], bool] | None = None, progress: Callable | None = None) -> tuple[list, dict]:
    """Carve objects and text fragments from file slack. ``slack`` = (offset, length, owning path). Each slack range
    is read directly (no block cache: ranges are small and scattered). Results carry source='slack' and
    slack_of=<owning file path>; objects can never extend past their slack range. Returns (results, stats)."""
    oo = {**o, "_slack": True}
    sigs = _signatures(oo)
    align = oo["alignment"]
    out: list[dict] = []
    st = {"files": 0, "bytes": 0, "nonzero": 0, "objects": 0, "text": 0}
    items = sorted(slack)
    for i, (off, n, path) in enumerate(items):
        if cancel and i % 256 == 0 and cancel():
            break
        if progress and i % 2048 == 0:
            progress(i, len(items))
        st["files"] += 1
        st["bytes"] += n
        data = read_fn(off, n) or b""
        if not data.strip(b"\x00"):
            continue
        st["nonzero"] += 1
        r = BufReader(off, data)
        covered: list = []
        a0 = off + (-off % align) if align > 1 else off
        sub = data[a0 - off:]
        cands = _candidates(sub, a0, oo, sigs) if sigs and sub else []
        for coff, typ, fn in cands:
            if coff < off or any(a <= coff < b for a, b in covered):
                continue
            res = run_carver(r, coff, typ, fn, off + len(data), oo)
            if res is None or res.get("dropped"):
                continue
            res.update(source="slack", slack_of=path, slack_offset=off, slack_length=len(data))
            res["sha256"] = hash_range(r, coff, res["length"])
            out.append(res)
            covered.append((coff, coff + res["length"]))
            st["objects"] += 1
        if oo["slack_strings"]:
            rest = bytearray(data)
            for a, b in covered:                      # text outside the objects carved from this slack
                rest[a - off:b - off] = bytes(b - a)
            frags = slack_strings(bytes(rest), oo["slack_min"])
            if frags:
                preview = " | ".join(frags)[:300]
                out.append({"type": "slack_text", "ext": "slack", "mime": "application/octet-stream",
                            "length": len(data), "offset": off, "validation": "valid",
                            "method": "file slack: readable strings",
                            "detail": f"{len(frags)} text fragment(s) in the file slack of {path}: {preview}",
                            "source": "slack", "slack_of": path, "slack_offset": off, "slack_length": len(data),
                            "strings": frags[:50], "sha256": hashlib.sha256(data).hexdigest()})
                st["text"] += 1
    return out, st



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
    for r in sorted(results, key=lambda x: (x["offset"], -x["length"], x["type"])):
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
            end = max(end, r["offset"] + first_run_len(r))
    return kept
