"""Web video fragments: group cached video pieces of one media resource and concatenate what is provably contiguous.

Input: segment descriptors ``{"url", "content_range": (start, end, total) | None, "sparse_offset": int | None,
"data": bytes, "source": {...}}``. Grouping key = scheme://host/path plus the query parameters that identify the media
(everything except range-like parameters: range, bytes, rn, rbuf, sq, start, end, ...). Order within a group:
byte offset (Content-Range / range= parameter / Chromium sparse offset) when known, else a segment number (sq= or the
last number in the file name of .ts / .m4s / .cmfv segments).

Concatenation rule (deterministic, conservative):
  * byte-addressed pieces: concatenated only while each piece starts exactly where the previous one ended
    (overlaps are trimmed, a gap ends the run);
  * numbered segments: concatenated only for consecutive numbers (an fMP4 init segment, when present, is put first).
Every assembled run is DERIVED and labelled as such; the original cached pieces remain the evidence.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional
from urllib.parse import parse_qsl, urlsplit

RANGE_PARAMS = {"range", "bytes", "rn", "rbuf", "sq", "start", "end", "byterange", "begin", "ump", "srfvp", "cpn",
                "alr", "pot", "expire", "sig", "lsig", "ei", "ip", "initcwndbps", "mt", "mv", "mvi", "pl", "pcm2cms",
                "fvip", "keepalive", "c", "txp", "n", "sparams", "lsparams", "requiressl", "spc", "vprv", "svpuc"}
SEG_NUM = re.compile(r"(\d+)(?=\.(?:ts|m4s|cmfv|cmfa|m4v|m4a|aac|mp4|webm)$)", re.I)
MAX_ASSEMBLED = 512 * 1024 * 1024


def group_key(url: str) -> str:
    u = urlsplit(url or "")
    keep = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k.lower() not in RANGE_PARAMS)
    path = u.path
    m = SEG_NUM.search(path.rsplit("/", 1)[-1])
    if m and not keep_range(url):
        last = path.rsplit("/", 1)[-1]
        path = path[:len(path) - len(last)] + last[:m.start()] + "#" + last[m.end():]
    q = "&".join(f"{k}={v}" for k, v in keep)
    return f"{u.scheme}://{u.netloc}{path}" + (f"?{q}" if q else "")


def keep_range(url: str) -> Optional[tuple[int, int]]:
    q = dict((k.lower(), v) for k, v in parse_qsl(urlsplit(url or "").query))
    for k in ("range", "bytes", "byterange"):
        m = re.match(r"^(\d+)-(\d+)$", q.get(k, ""))
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def seg_number(url: str) -> Optional[int]:
    q = dict((k.lower(), v) for k, v in parse_qsl(urlsplit(url or "").query))
    if q.get("sq", "").isdigit():
        return int(q["sq"])
    m = SEG_NUM.search(urlsplit(url or "").path.rsplit("/", 1)[-1])
    return int(m.group(1)) if m else None


def is_init_segment(url: str, data: bytes) -> bool:
    return bool(re.search(r"init[^/]*\.(mp4|m4s|m4v|m4a)$", urlsplit(url or "").path, re.I)) or \
        (data[4:8] == b"ftyp" and b"moov" in data[:4096] and b"moof" not in data[:65536])


def _offset_of(seg: dict) -> Optional[int]:
    cr = seg.get("content_range")
    if cr:
        return int(cr[0])
    if seg.get("sparse_offset") is not None:
        return int(seg["sparse_offset"])
    r = keep_range(seg.get("url") or "")
    return r[0] if r else None


def group(segments: list[dict]) -> list[dict]:
    """-> [{key, mode: 'bytes'|'numbered'|'single', pieces: [...ordered], runs: [{first, last, size, sha256,
    contiguous: True}], assembled: [bytes per run], gaps: [...]}] in a deterministic order."""
    by: dict = {}
    for s in segments:
        by.setdefault(group_key(s.get("url") or ""), []).append(s)
    out = []
    for key in sorted(by):
        segs = by[key]
        offs = [_offset_of(s) for s in segs]
        if all(o is not None for o in offs):
            out.append(_bytes_group(key, segs))
        else:
            out.append(_numbered_group(key, segs))
    return out


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _bytes_group(key: str, segs: list[dict]) -> dict:
    order = sorted(segs, key=lambda s: (_offset_of(s), -len(s.get("data") or b""), str(s.get("url"))))
    pieces, runs, assembled, gaps = [], [], [], []
    cur = None
    cur_end = 0
    for i, s in enumerate(order):
        off = _offset_of(s)
        data = s.get("data") or b""
        pieces.append({"index": i, "url": s.get("url"), "offset": off, "size": len(data), "source": s.get("source")})
        if cur is not None and off <= cur_end and off + len(data) > cur_end and len(cur) < MAX_ASSEMBLED:
            cur += data[cur_end - off:]
            cur_end = off + len(data)
            runs[-1]["last"] = i
            continue
        if cur is not None and off + len(data) <= cur_end:
            continue   # fully contained duplicate
        if cur is not None:
            gaps.append([cur_end, off])
        cur = bytearray(data)
        cur_end = off + len(data)
        runs.append({"first": i, "last": i, "start_offset": off})
        assembled.append(cur)
    res = []
    for r, b in zip(runs, assembled):
        r.update({"size": len(b), "sha256": _sha(bytes(b)), "end_offset": r["start_offset"] + len(b),
                  "pieces": r["last"] - r["first"] + 1})
        res.append(bytes(b))
    return {"key": key, "mode": "bytes" if len(order) > 1 else "single", "pieces": pieces, "runs": runs,
            "assembled": res, "gaps": gaps}


def _numbered_group(key: str, segs: list[dict]) -> dict:
    init = [s for s in segs if is_init_segment(s.get("url") or "", s.get("data") or b"")]
    rest = [s for s in segs if s not in init]
    numbered = [(seg_number(s.get("url") or ""), s) for s in rest]
    unknown = [s for n, s in numbered if n is None]
    numbered = sorted([(n, s) for n, s in numbered if n is not None], key=lambda x: (x[0], str(x[1].get("url"))))
    pieces, runs, assembled, gaps = [], [], [], []
    idx = 0
    for s in init:
        pieces.append({"index": idx, "url": s.get("url"), "init_segment": True, "size": len(s.get("data") or b""),
                       "source": s.get("source")})
        idx += 1
    head = (init[0].get("data") or b"") if init else b""
    prev = None
    for n, s in numbered:
        data = s.get("data") or b""
        pieces.append({"index": idx, "url": s.get("url"), "segment_number": n, "size": len(data),
                       "source": s.get("source")})
        if prev is not None and n == prev:
            idx += 1
            continue   # same segment cached twice
        if prev is not None and n == prev + 1 and len(assembled[-1]) < MAX_ASSEMBLED:
            assembled[-1] += data
            runs[-1]["last"] = idx
            runs[-1]["last_number"] = n
        else:
            if prev is not None:
                gaps.append([prev, n])
            assembled.append(bytearray(head + data))
            runs.append({"first": idx, "last": idx, "first_number": n, "last_number": n,
                         "with_init_segment": bool(head)})
        prev = n
        idx += 1
    for s in unknown:
        pieces.append({"index": idx, "url": s.get("url"), "size": len(s.get("data") or b""), "source": s.get("source"),
                       "order_unknown": True})
        idx += 1
    res = []
    for r, b in zip(runs, assembled):
        r.update({"size": len(b), "sha256": _sha(bytes(b)), "pieces": r["last_number"] - r["first_number"] + 1})
        res.append(bytes(b))
    mode = "numbered" if numbered else "single"
    if not numbered and len(segs) == 1:
        d = segs[0].get("data") or b""
        res = [d]
        runs = [{"first": 0, "last": 0, "size": len(d), "sha256": _sha(d), "pieces": 1}]
    return {"key": key, "mode": mode, "pieces": pieces, "runs": runs, "assembled": res, "gaps": gaps}
