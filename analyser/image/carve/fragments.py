"""Fragmented-file recovery: bifragment gap carving for JPEG (Garfinkel 2007 style), bounded and deterministic.

When a carved JPEG is only *partial* (its scan data stops decoding at some point X), the file may be split in two
fragments: [header .. B) and [S .. EOI], with a gap of clusters belonging to other files in between. We:

1. parse the JPEG headers (baseline / extended sequential Huffman only: SOF0/SOF1, DHT, DRI, SOS),
2. Huffman-decode the scan data from the header (entropy decoding only - no IDCT) to find the exact point where the
   bit stream stops being valid (invalid code, coefficient index past 63, wrong restart marker, marker before the
   last MCU),
3. try split points B = cluster boundaries at or before that point (nearest first) and continuation starts S =
   cluster boundaries after B inside a bounded window (unallocated space only, when the ranges are known), cheaply
   pre-filtered (a JPEG scan cluster never contains 0xFF followed by anything but 00 / RSTn / EOI),
4. accept the first (B, S) whose concatenation decodes EVERY MCU, follows the restart-marker sequence and ends with
   EOI exactly - then confirm with a full Pillow decode of the reassembled bytes.

All limits are operation counts (never wall-clock), so the same image always gives the same result. The result
keeps the exact media ranges: ``runs = [(off, B - off), (S, end - S)]`` (volume offsets).
"""
from __future__ import annotations

import bisect
import struct

DEFAULT_WINDOW = 8 << 20          # how far after the split point the 2nd fragment may start
MAX_PAIRS = 6000                  # (B, S) decode attempts per file
MAX_SYMBOLS = 2_000_000           # Huffman symbols decoded per file (all attempts together, ~2 s)
BACKTRACK = 32 * 1024             # split points are searched up to this far before the decode failure


class _Fail(Exception):
    pass


class _Budget(Exception):
    pass


# ---------------------------------------------------------------------------------------------- JPEG headers
def parse_headers(r, off: int, limit: int) -> dict | None:
    """Tables + scan start of a sequential Huffman JPEG at ``off`` or None (progressive / arithmetic / damaged)."""
    pos = off + 2
    dht: dict = {}
    frame = None
    ri = 0
    while pos + 4 <= limit:
        b = r.read(pos, 4)
        if len(b) < 4 or b[0] != 0xFF:
            return None
        m = b[1]
        if m == 0xFF:
            pos += 1
            continue
        seg = struct.unpack(">H", b[2:4])[0]
        if seg < 2:
            return None
        body = r.read(pos + 4, seg - 2)
        if len(body) < seg - 2:
            return None
        if m in (0xC0, 0xC1):
            if len(body) < 6:
                return None
            _p, h, w, nc = struct.unpack(">BHHB", body[:6])
            comps = []
            for i in range(nc):
                cid, hv, _tq = body[6 + 3 * i: 9 + 3 * i]
                comps.append((cid, hv >> 4, hv & 15))
            if not h or not w or not comps or any(not hh or not vv for _c, hh, vv in comps):
                return None
            frame = {"h": h, "w": w, "comps": comps}
        elif m in (0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return None                                  # progressive / lossless / arithmetic: not supported
        elif m == 0xC4:
            p = 0
            while p + 17 <= len(body):
                tc, th = body[p] >> 4, body[p] & 15
                counts = body[p + 1:p + 17]
                n = sum(counts)
                syms = body[p + 17:p + 17 + n]
                if len(syms) < n:
                    return None
                dht[(tc, th)] = _table(counts, syms)
                p += 17 + n
        elif m == 0xDD:
            ri = struct.unpack(">H", body[:2])[0] if len(body) >= 2 else 0
        elif m == 0xDA:
            if frame is None:
                return None
            ns = body[0]
            sel = []
            for i in range(ns):
                cid, t = body[1 + 2 * i: 3 + 2 * i]
                sel.append((cid, t >> 4, t & 15))
            if ns != len(frame["comps"]):
                return None                              # non-interleaved multi-scan sequential: not supported
            byid = {c[0]: c for c in frame["comps"]}
            blocks = []
            for cid, td, ta in sel:
                if cid not in byid or (0, td) not in dht or (1, ta) not in dht:
                    return None
                _c, hh, vv = byid[cid]
                if ns == 1:
                    hh = vv = 1
                blocks += [(cid, dht[(0, td)], dht[(1, ta)])] * (hh * vv)
            hmax = max(c[1] for c in frame["comps"])
            vmax = max(c[2] for c in frame["comps"])
            if ns == 1:
                c = frame["comps"][0]
                mx = -(-frame["w"] * c[1] // hmax // 8)
                my = -(-frame["h"] * c[2] // vmax // 8)
            else:
                mx = -(-frame["w"] // (8 * hmax))
                my = -(-frame["h"] // (8 * vmax))
            comp_ids = [s[0] for s in sel]
            return {"scan": pos + 2 + seg, "blocks": blocks, "mcus": mx * my, "ri": ri, "comp_ids": comp_ids,
                    "w": frame["w"], "h": frame["h"]}
        elif m in (0xD8, 0xD9, 0x01) or 0xD0 <= m <= 0xD7:
            return None
        pos += 2 + seg
    return None


def _table(counts: bytes, syms: bytes):
    """16-bit lookup table: peek16 -> (symbol << 5) | code length (0 = invalid code)."""
    tbl = [0] * 65536
    code = 0
    k = 0
    for ln in range(1, 17):
        for _ in range(counts[ln - 1]):
            if code >= (1 << ln):
                return tbl
            a = code << (16 - ln)
            b = (code + 1) << (16 - ln)
            tbl[a:b] = [(syms[k] << 5) | ln] * (b - a)
            k += 1
            code += 1
        code <<= 1
    return tbl


# ---------------------------------------------------------------------------------------------- byte source
class _Virtual:
    """Bytes of [scan .. B) followed by [S ..) (S = None: contiguous), read through the carving Reader."""

    __slots__ = ("r", "B", "S", "size", "_base", "_buf")

    def __init__(self, r, B: int | None = None, S: int | None = None):
        self.r, self.B, self.S, self.size = r, B, S, r.size
        self._base = -1
        self._buf = b""

    def media(self, vpos: int) -> int:
        if self.B is not None and vpos >= self.B:
            return self.S + (vpos - self.B)
        return vpos

    def byte(self, vpos: int) -> int:
        i = vpos - self._base
        if 0 <= i < len(self._buf):
            return self._buf[i]
        mp = self.media(vpos)
        n = 65536
        if self.B is not None and vpos < self.B:
            n = min(n, self.B - vpos)
        self._buf = self.r.read(mp, n)
        self._base = vpos
        if not self._buf:
            raise _Fail("end of media")
        return self._buf[0]


# ---------------------------------------------------------------------------------------------- entropy decoder
class Decoder:
    """Entropy decoding of one sequential Huffman scan; ``run`` raises _Fail at the first invalid bit."""

    def __init__(self, hdr: dict, budget: list):
        self.h = hdr
        self.budget = budget            # [symbols left]
        self.snaps: list = []           # (fetch pos, state) at MCU starts (contiguous pass only)

    def run(self, src: _Virtual, state=None, snap: bool = False):
        """('ok', virtual end offset after EOI); raises _Fail (self.fail_pos = virtual position) or _Budget."""
        h = self.h
        blocks = h["blocks"]
        total = h["mcus"]
        ri = h["ri"]
        if state is None:
            pos, acc, nb, mk, mcu, preds, rst = h["scan"], 0, 0, None, 0, None, 0
        else:
            pos, acc, nb, mk, mcu, preds, rst = state
        sym_left = self.budget[0]
        snaps = self.snaps

        def fill(pos, acc, nb, mk):
            while nb <= 40:
                if mk is not None:
                    acc = (acc << 8) | 0xFF          # past a marker: 1-bits, counted as missing data in mk[1]
                    nb += 8
                    mk = (mk[0], mk[1] + 8)
                    continue
                b = src.byte(pos)
                if b == 0xFF:
                    b2 = src.byte(pos + 1)
                    if b2 == 0:
                        pos += 2
                    elif b2 == 0xFF:
                        pos += 1                       # fill byte
                        continue
                    else:
                        mk = (pos, 0)                  # marker: no more data bits
                        continue
                else:
                    pos += 1
                acc = ((acc << 8) | b) & 0xFFFFFFFFFFFFFFFF
                nb += 8
            return pos, acc, nb, mk

        def marker_check(expect: int):
            real_left = nb - (mk[1] if mk else 0)
            mp = mk[0] if mk else pos
            if real_left >= 8:
                self.fail_pos = mp
                raise _Fail("data left before marker")
            if src.byte(mp) != 0xFF or src.byte(mp + 1) != expect:
                self.fail_pos = mp
                raise _Fail(f"marker 0x{expect:02x} expected")
            return mp

        try:
            while mcu < total:
                if ri and mcu and mcu % ri == 0 and (state is None or mcu != state[4] or mk is not None or nb):
                    mp = marker_check(0xD0 + (rst & 7))
                    rst += 1
                    pos, acc, nb, mk = mp + 2, 0, 0, None
                if snap:
                    snaps.append((pos, (pos, acc, nb, mk, mcu, None, rst)))
                for _cid, dct, act in blocks:
                    if nb < 32:
                        pos, acc, nb, mk = fill(pos, acc, nb, mk)
                    v = dct[(acc >> (nb - 16)) & 0xFFFF]
                    if not v:
                        raise _Fail("invalid DC code")
                    nb -= v & 31
                    s = v >> 5
                    if s > 11:
                        raise _Fail("DC category > 11")
                    if s:
                        if nb < 16:
                            pos, acc, nb, mk = fill(pos, acc, nb, mk)
                        nb -= s
                    k = 1
                    while k < 64:
                        if nb < 32:
                            pos, acc, nb, mk = fill(pos, acc, nb, mk)
                        v = act[(acc >> (nb - 16)) & 0xFFFF]
                        if not v:
                            raise _Fail("invalid AC code")
                        nb -= v & 31
                        rs = v >> 5
                        rr, s = rs >> 4, rs & 15
                        if s == 0:
                            if rr == 15:
                                k += 16
                                if k > 64:
                                    raise _Fail("zero run past the block end")
                                continue
                            break
                        k += rr
                        if k > 63 or s > 10:
                            raise _Fail("coefficient index past 63")
                        nb -= s
                        k += 1
                    if mk is not None and mk[1] > nb:
                        raise _Fail("marker inside scan data before the last MCU")
                sym_left -= len(blocks) * 8
                if sym_left <= 0:
                    raise _Budget()
                mcu += 1
            mp = marker_check(0xD9)
            return ("ok", mp + 2)
        except _Fail:
            if getattr(self, "fail_pos", None) is None or self.fail_pos < pos - 16 or self.fail_pos > pos + 16:
                self.fail_pos = pos
            raise
        finally:
            self.budget[0] = sym_left


# ---------------------------------------------------------------------------------------------- cluster filter
def _scan_like(chunk: bytes) -> bool:
    """A cluster of JPEG scan data: not empty, and every 0xFF is followed by 00 / FF / RSTn, up to an EOI."""
    if not chunk or not chunk.strip(b"\x00"):
        return False
    i = chunk.find(b"\xff")
    while 0 <= i < len(chunk) - 1:
        n = chunk[i + 1]
        if n == 0xD9:
            return True
        if not (n == 0 or n == 0xFF or 0xD0 <= n <= 0xD7):
            return False
        i = chunk.find(b"\xff", i + 2)
    return True


def _in_ranges(ranges, a: int, b: int) -> bool:
    if ranges is None:
        return True
    i = bisect.bisect_right(ranges, (a, 1 << 62)) - 1
    return i >= 0 and ranges[i][0] <= a and b <= ranges[i][0] + ranges[i][1]


# ---------------------------------------------------------------------------------------------- driver
def bifragment_jpeg(r, off: int, opts: dict, hint_end: int | None = None) -> dict | None:
    """Try to reassemble a fragmented JPEG whose header is at ``off``. Returns a carver result with ``runs`` or
    None. ``hint_end`` = where contiguous carving stopped (cheap pre-check: no scan-like cluster after it within the
    window -> nothing to try). Deterministic; bounded by MAX_PAIRS / MAX_SYMBOLS."""
    cs = int(opts.get("cluster_size") or 4096)
    base = int(opts.get("cluster_base") or 0) % cs
    window = int(opts.get("frag_window") or DEFAULT_WINDOW)
    ranges = opts.get("_unalloc")
    if hint_end is not None:
        p = ((hint_end - base) // cs) * cs + base + cs
        hi = min(r.size, p + window)
        while p < hi:
            if _scan_like(r.read(p, min(cs, 4096))) and _in_ranges(ranges, p, p + min(cs, 4096)):
                break
            p += cs
        else:
            return None
    hdr = parse_headers(r, off, min(r.size, off + (4 << 20)))
    if hdr is None or hdr["mcus"] <= 0 or hdr["mcus"] > 4_000_000:
        return None
    budget = [int(opts.get("frag_symbols") or MAX_SYMBOLS)]
    dec = Decoder(hdr, budget)
    try:
        dec.fail_pos = None
        dec.run(_Virtual(r), snap=True)
        return None                                     # decodes contiguously: not fragmented
    except _Budget:
        return None
    except _Fail:
        fail = dec.fail_pos
    snaps = dec.snaps
    keys = [s[0] for s in snaps]
    scan = hdr["scan"]
    first_b = ((fail - base) // cs) * cs + base
    cands_b = []
    b = first_b
    while b > scan and fail - b <= max(BACKTRACK, 4 * cs) and len(cands_b) < 64:
        cands_b.append(b)
        b -= cs
    if not cands_b:
        return None
    # continuation candidates: cluster starts after the split, scan-like content, in unallocated space
    lo = cands_b[-1] + cs
    hi = min(r.size, first_b + cs + window)
    starts = []
    p = lo
    while p < hi:
        chunk = r.read(p, min(cs, 4096))
        if _scan_like(chunk) and _in_ranges(ranges, p, p + len(chunk)):
            starts.append(p)
        p += cs
    pairs = 0
    max_pairs = int(opts.get("frag_pairs") or MAX_PAIRS)
    for B in cands_b:
        i = bisect.bisect_right(keys, B) - 1
        if i < 0:
            continue
        state = snaps[i][1]
        for S in starts:
            if S < B + cs:
                continue
            pairs += 1
            if pairs > max_pairs:
                return None
            try:
                dec.fail_pos = None
                _st, vend = dec.run(_Virtual(r, B, S), state=state)
            except _Fail:
                continue
            except _Budget:
                return None
            end = S + (vend - B)
            if end > r.size:
                continue
            runs = [(off, B - off), (S, end - S)]
            data = r.read(off, B - off) + r.read(S, end - S)
            from .carvers import _pil_check
            v, d = _pil_check(data, "jpeg")
            if v != "valid":
                continue
            return {"type": "jpeg", "ext": "jpg", "mime": "image/jpeg", "length": len(data), "validation": "valid",
                    "method": "bifragment",
                    "detail": (f"bifragment gap carving: fragment 1 = {B - off} bytes at +0, gap {S - B} bytes, "
                               f"fragment 2 = {end - S} bytes at +{S - off}; every MCU ({hdr['mcus']}) "
                               f"entropy-decoded{' with restart markers in sequence' if hdr['ri'] else ''}, ends "
                               f"with EOI; {d}"),
                    "runs": runs}
    return None
