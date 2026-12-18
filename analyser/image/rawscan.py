"""RAW (physical / logical) byte search over disk images - X-Ways / EnCase style, independent of the file index.

    from analyser.image import open_image
    from analyser.image.rawscan import compile_terms, plan_ranges, scan
    img = open_image("disk.E01")
    plans = compile_terms([{"term": "invoice", "encodings": ["latin1", "utf16le"]}])
    ranges = plan_ranges(img, {"mode": "physical"})
    rep = scan(img, ranges, plans, workers=4, progress=cb, cancel=is_cancelled)
    rep["hits"]: [{"source": "media"|<volume id>, "offset", "length", "variant", ...}]

Terms
-----
``{"term", "type": "literal"|"regex"|"hex", "encodings": [...], "case_sensitive": False, "whole_word": False}``

* literal - encoded once per encoding (``latin1`` = ASCII / ISO-8859-1, ``utf8``, ``utf16le``, ``utf16be``);
  a term that cannot be represented in an encoding is skipped for it (reported in ``skipped``). Case-insensitive
  search lowers ASCII letters of the buffer and of the needle (``bytes.lower``) and verifies each candidate with an
  exact per-character pattern, so non-letter bytes never match loosely; terms with non-ASCII cased letters (e.g.
  ``É``) use a per-character alternation pattern instead. Scripts without case (Devanagari ...) are matched
  byte-exactly.
* hex - ``4D 5A ?? 00`` (``??`` = any byte). Encodings / case do not apply.
* regex - Python ``re`` syntax plus POSIX bracket classes (``[[:alpha:]]`` ...). Safety: back-references and
  nested unbounded quantifiers (``(a+)+``) are refused (catastrophic backtracking), every match is limited to
  ``max_len`` bytes (default 256) and the job runs in worker processes that can be terminated. ``latin1`` searches
  the raw bytes (fast; ``\\w`` / classes are ASCII); ``utf8`` / ``utf16*`` decode the buffer and search the text, so
  Unicode classes such as ``[\\u0900-\\u097F]+`` (Devanagari) work.

Ranges are ``(source, start, end)`` where source is ``"media"`` (the image's media bytes) or a volume id (the
volume's decrypted content). A hit is reported when it STARTS inside a range; bytes after the range end are read so a
term that runs from a file into its slack (or across a cluster boundary) is found. Chunks overlap by the longest
possible match, so hits spanning chunk boundaries are found exactly once. Nothing is ever written to the image.
"""
from __future__ import annotations

import concurrent.futures as cf
import multiprocessing
import re
import time
import unicodedata
from typing import Callable, Iterable

from .errors import OperationCancelled

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

RAWSCAN_VERSION = "1.0"
ENCODINGS = {"latin1": ("latin-1", 1, "ASCII/Latin-1"), "utf8": ("utf-8", 1, "UTF-8"),
             "utf16le": ("utf-16-le", 2, "UTF-16LE"), "utf16be": ("utf-16-be", 2, "UTF-16BE")}
DEFAULT_ENCODINGS = ("latin1", "utf8", "utf16le")
CHUNK = 16 << 20
PIECE = 64 << 20
MAX_TERMS = 200
MAX_TERM_BYTES = 4096
REGEX_MAX_LEN = 256
PER_CHUNK_CAP = 20000          # hits per variant per chunk (zero-filled / repetitive areas)
PRE = 8                        # bytes read before a chunk (whole-word check)

POSIX = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z",
         "space": r" \t\n\r\f\v", "xdigit": "0-9A-Fa-f", "punct": r"!-/:-@\[-`{-~", "blank": r" \t",
         "cntrl": r"\x00-\x1f\x7f", "print": r" -~", "graph": r"!-~", "word": r"\w"}


class TermError(ValueError):
    pass


# =========================================================================================== term compilation
class Variant:
    """One searchable form of a term: (term, encoding) -> a byte needle (``find``), a byte regex (``brx``) or a
    text regex over the decoded buffer (``trx``)."""

    __slots__ = ("idx", "term_idx", "encoding", "label", "kind", "needle", "lower", "verify", "rx", "max_len",
                 "whole_word", "codec", "unit", "aligns")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def to_dict(self) -> dict:
        return {"idx": self.idx, "term_idx": self.term_idx, "encoding": self.encoding, "label": self.label,
                "kind": self.kind, "needle_hex": self.needle.hex() if self.needle else None,
                "case_insensitive": bool(self.lower) or bool(self.rx is not None and self.rx.flags & re.I),
                "whole_word": bool(self.whole_word), "max_len": self.max_len}


def _enc(s: str, enc: str) -> bytes:
    return s.encode(ENCODINGS[enc][0])


def _ci_alt(ch: str, enc: str) -> bytes:
    forms = []
    for f in (ch, ch.lower(), ch.upper()):
        if len(f) == 1 and f not in forms:
            forms.append(f)
    enc_forms = []
    for f in forms:
        try:
            enc_forms.append(_enc(f, enc))
        except UnicodeEncodeError:
            continue
    if len(enc_forms) == 1:
        return re.escape(enc_forms[0])
    return b"(?:" + b"|".join(re.escape(x) for x in enc_forms) + b")"


def parse_hex(s: str) -> tuple[bytes | None, bytes]:
    """('needle', b'') for plain hex or (None, regex bytes) when ``??`` wildcards are used."""
    t = re.sub(r"[\s,:]|0x", "", s.strip(), flags=re.I)
    if not t or len(t) % 2:
        raise TermError(f"hex pattern {s!r}: need an even number of hex digits (use ?? for any byte)")
    toks = [t[i:i + 2] for i in range(0, len(t), 2)]
    if any(not re.fullmatch(r"[0-9A-Fa-f]{2}|\?\?", x) for x in toks):
        raise TermError(f"hex pattern {s!r}: only hex digit pairs and ?? are allowed")
    if toks[0] == "??" or toks[-1] == "??":
        raise TermError(f"hex pattern {s!r}: may not start or end with ??")
    if "??" not in toks:
        return bytes.fromhex(t), b""
    return None, b"".join(b"." if x == "??" else re.escape(bytes.fromhex(x)) for x in toks)


def translate_posix(p: str) -> str:
    """``[[:alpha:]]`` -> ``[a-zA-Z]`` (POSIX classes inside brackets, as in grep / the DFTT test patterns)."""
    def rep(m):
        cls = m.group(1)
        if cls not in POSIX:
            raise TermError(f"unknown POSIX class [:{cls}:]")
        return POSIX[cls]
    return re.sub(r"\[:([a-z]+):\]", rep, p)


def check_regex_safety(p: str) -> None:
    """Refuse constructs that can backtrack catastrophically or are not bounded: back-references, look-behind
    with variable width, and a repeat with an unbounded maximum nested inside another unbounded repeat."""
    try:
        from re import _parser as sp  # type: ignore[attr-defined]
        from re import _constants as sc  # type: ignore[attr-defined]
    except ImportError:  # pragma: no cover - very old / very new Python: rely on the time budget only
        return
    try:
        tree = sp.parse(p)
    except re.error as e:
        raise TermError(f"invalid regular expression {p!r}: {e}") from e
    MAXR = sc.MAXREPEAT

    def walk(seq, inside_unbounded: bool):
        for op, av in seq:
            name = str(op)
            if name in ("GROUPREF", "GROUPREF_EXISTS"):
                raise TermError(f"regular expression {p!r}: back-references are not supported in raw search")
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                lo, hi, sub = av
                unb = hi == MAXR or hi > 1000
                if unb and _has_repeat(sub):
                    raise TermError(f"regular expression {p!r}: nested unbounded repetition (e.g. (a+)+) can take "
                                    f"exponential time - rewrite it without nesting")
                walk(sub, inside_unbounded or unb)
            elif name == "SUBPATTERN":
                walk(av[-1], inside_unbounded)
            elif name == "BRANCH":
                for b in av[1]:
                    walk(b, inside_unbounded)
            elif name in ("ASSERT", "ASSERT_NOT"):
                walk(av[1], inside_unbounded)

    def _has_repeat(seq) -> bool:
        for op, av in seq:
            name = str(op)
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                if av[1] == MAXR or av[1] > 1000 or _has_repeat(av[2]):
                    return True
                continue
            if name == "SUBPATTERN" and _has_repeat(av[-1]):
                return True
            if name == "BRANCH" and any(_has_repeat(b) for b in av[1]):
                return True
        return False
    walk(tree, False)


def normalise_term(t: dict | str, default_encodings: Iterable[str] = DEFAULT_ENCODINGS) -> dict:
    if isinstance(t, str):
        t = {"term": t}
    term = str(t.get("term") or "")
    if not term.strip():
        raise TermError("empty search term")
    kind = (t.get("type") or "literal").lower()
    if kind not in ("literal", "regex", "hex"):
        raise TermError(f"term type must be literal, regex or hex (got {kind!r})")
    encs = [e for e in (t.get("encodings") or default_encodings) if e in ENCODINGS]
    if not encs and kind != "hex":
        raise TermError(f"term {term!r}: choose at least one encoding ({', '.join(ENCODINGS)})")
    ml = int(t.get("max_len") or REGEX_MAX_LEN)
    return {"term": term, "type": kind, "encodings": sorted(set(encs), key=list(ENCODINGS).index),
            "case_sensitive": bool(t.get("case_sensitive")), "whole_word": bool(t.get("whole_word")),
            "max_len": max(8, min(ml, 4096))}


def compile_terms(terms: list, default_encodings: Iterable[str] = DEFAULT_ENCODINGS) -> dict:
    """{"terms": [normalised], "variants": [Variant], "skipped": [{term_idx, encoding, reason}], "overlap": n}"""
    if not terms:
        raise TermError("no search terms")
    if len(terms) > MAX_TERMS:
        raise TermError(f"at most {MAX_TERMS} terms per search")
    norm = [normalise_term(t, default_encodings) for t in terms]
    variants: list[Variant] = []
    skipped = []
    for ti, t in enumerate(norm):
        term, ci, ww = t["term"], not t["case_sensitive"], t["whole_word"]
        if t["type"] == "hex":
            needle, rxb = parse_hex(term)
            if needle is not None:
                variants.append(Variant(term_idx=ti, encoding="hex", label="Hex", kind="find", needle=needle,
                                        max_len=len(needle), whole_word=False, codec=None, unit=1))
            else:
                variants.append(Variant(term_idx=ti, encoding="hex", label="Hex", kind="brx",
                                        rx=re.compile(rxb, re.S), max_len=rxb.count(b".") + len(term), unit=1,
                                        whole_word=False))
            continue
        if t["type"] == "regex":
            p = translate_posix(term)
            check_regex_safety(p)
            for enc in t["encodings"]:
                codec, unit, label = ENCODINGS[enc]
                flags = re.I if ci else 0
                if enc == "latin1":
                    try:
                        pb = p.encode("latin-1")
                    except UnicodeEncodeError:
                        skipped.append({"term_idx": ti, "encoding": enc, "reason": "pattern has characters outside "
                                        "Latin-1; use UTF-8 / UTF-16"})
                        continue
                    try:
                        rx = re.compile(pb, flags)
                    except re.error as e:
                        raise TermError(f"invalid regular expression {term!r}: {e}") from e
                    variants.append(Variant(term_idx=ti, encoding=enc, label=label, kind="brx", rx=rx,
                                            max_len=t["max_len"], whole_word=ww, codec=codec, unit=1))
                else:
                    try:
                        rx = re.compile(p, flags)
                    except re.error as e:
                        raise TermError(f"invalid regular expression {term!r}: {e}") from e
                    variants.append(Variant(term_idx=ti, encoding=enc, label=label, kind="trx", rx=rx,
                                            max_len=t["max_len"] * unit * (1 if unit == 2 else 3), whole_word=ww,
                                            codec=codec, unit=unit))
            continue
        seen: dict[bytes, Variant] = {}
        for enc in t["encodings"]:
            codec, unit, label = ENCODINGS[enc]
            try:
                needle = _enc(term, enc)
            except UnicodeEncodeError:
                skipped.append({"term_idx": ti, "encoding": enc, "reason": "not representable in this encoding"})
                continue
            if len(needle) > MAX_TERM_BYTES:
                raise TermError(f"term {term[:40]!r} is longer than {MAX_TERM_BYTES} bytes")
            if needle in seen:            # e.g. an ASCII term: Latin-1 and UTF-8 bytes are identical
                continue
            if term.isascii() and enc in ("latin1", "utf8"):
                label = "ASCII"
            elif enc == "latin1":
                label = "Latin-1"
            v = Variant(term_idx=ti, encoding=enc, label=label, whole_word=ww, codec=codec, unit=unit,
                        max_len=len(needle))
            cased = [c for c in term if c.lower() != c.upper()]
            if not ci or not cased:
                v.kind, v.needle = "find", needle
            elif all(c.isascii() for c in cased):
                v.kind, v.needle, v.lower = "find", _enc(term.lower(), enc).lower(), True
                v.verify = re.compile(b"".join(_ci_alt(c, enc) if (c.isascii() and c.isalpha())
                                               else re.escape(_enc(c, enc)) for c in term))
            else:
                v.kind = "brx"
                v.rx = re.compile(b"".join(_ci_alt(c, enc) for c in term))
            seen[needle] = v
            variants.append(v)
    for i, v in enumerate(variants):
        v.idx = i
    if not variants:
        raise TermError("none of the terms can be searched in the chosen encodings")
    overlap = max(v.max_len for v in variants) + 8
    return {"terms": norm, "variants": variants, "skipped": skipped, "overlap": overlap}


# =========================================================================================== buffer scanning
def _is_word(c: str) -> bool:
    return c.isalnum() or c == "_" or unicodedata.category(c)[0] == "M"


def _char_before(buf: bytes, i: int, v: Variant) -> str:
    if i <= 0:
        return ""
    if v.unit == 2:
        return buf[max(0, i - 2):i].decode(v.codec, "replace") if i >= 2 else ""
    if v.codec == "utf-8":
        j = i - 1
        while j > max(0, i - 4) and (buf[j] & 0xC0) == 0x80:
            j -= 1
        s = buf[j:i].decode("utf-8", "replace")
        return s[-1:] if s else ""
    return chr(buf[i - 1])


def _char_after(buf: bytes, j: int, v: Variant) -> str:
    if j >= len(buf):
        return ""
    if v.unit == 2:
        return buf[j:j + 2].decode(v.codec, "replace")[:1]
    if v.codec == "utf-8":
        return buf[j:j + 4].decode("utf-8", "replace")[:1]
    return chr(buf[j])


def _word_ok(buf: bytes, i: int, j: int, v: Variant) -> bool:
    a, b = _char_before(buf, i, v), _char_after(buf, j, v)
    return not (a and _is_word(a)) and not (b and _is_word(b))


def _ucs2(b: bytes, codec: str) -> str:
    """Decode UTF-16 code units one char per unit (surrogates kept as lone code points) so char index * 2 is the
    byte offset - a pair is still matched by literal patterns since both halves are present in order."""
    if _np is not None:
        arr = _np.frombuffer(b, dtype="<u2" if codec.endswith("le") else ">u2").astype("<u4")
        return arr.tobytes().decode("utf-32-le", "surrogatepass")
    import struct
    n = len(b) // 2
    units = struct.unpack(("<" if codec.endswith("le") else ">") + f"{n}H", b[:2 * n])
    return "".join(map(chr, units))


def _text_matches(buf: bytes, v: Variant, lo: int, hi: int):
    """(start, end) byte offsets in buf of text-regex matches starting in [lo, hi)."""
    out = []
    if v.unit == 2:
        for a in (0, 1):
            b = buf[a:a + ((len(buf) - a) // 2) * 2]
            txt = _ucs2(b, v.codec)
            ci0 = max(0, (lo - a) // 2 - 2)
            for m in v.rx.finditer(txt, ci0):
                s = a + 2 * m.start()
                if s >= hi:
                    break
                if s < lo or m.end() == m.start():
                    continue
                out.append((s, a + 2 * m.end()))
                if len(out) >= PER_CHUNK_CAP:
                    break
        out.sort()
        return out
    txt = buf.decode("utf-8", "surrogateescape")
    pc, pb = 0, 0
    for m in v.rx.finditer(txt):
        if m.end() == m.start():
            continue
        pb += len(txt[pc:m.start()].encode("utf-8", "surrogateescape"))
        pc = m.start()
        if pb >= hi:
            break
        if pb < lo:
            continue
        # a match must not start on an escaped (invalid / continuation) byte
        if 0xDC80 <= ord(txt[m.start()]) <= 0xDCFF:
            continue
        e = pb + len(m.group(0).encode("utf-8", "surrogateescape"))
        out.append((pb, e))
        if len(out) >= PER_CHUNK_CAP:
            break
    return out


def scan_buffer(buf: bytes, base: int, lo: int, hi: int, variants: list[Variant]) -> tuple[list, int]:
    """Hits (abs offset, length, variant idx) whose start lies in absolute [lo, hi); ``buf`` holds absolute
    [base, base + len(buf)). Returns (hits, number of variant-chunks that hit the per-chunk cap)."""
    hits = []
    capped = 0
    rlo, rhi = lo - base, hi - base
    low = None
    for v in variants:
        n = 0
        if v.kind == "find":
            if v.lower:
                if low is None:
                    low = buf.lower()
                hay = low
            else:
                hay = buf
            nd = v.needle
            k = len(nd)
            i = hay.find(nd, max(0, rlo))
            while 0 <= i < rhi:
                if (not v.lower or v.verify.fullmatch(buf, i, i + k)) and \
                        (not v.whole_word or _word_ok(buf, i, i + k, v)):
                    hits.append((base + i, k, v.idx))
                    n += 1
                    if n >= PER_CHUNK_CAP:
                        capped += 1
                        break
                i = hay.find(nd, i + 1)
        elif v.kind == "brx":
            lim = v.max_len
            for m in v.rx.finditer(buf, max(0, rlo)):
                s = m.start()
                if s >= rhi:
                    break
                e = m.end()
                if e == s:
                    continue
                e = min(e, s + lim)
                if v.whole_word and not _word_ok(buf, s, e, v):
                    continue
                hits.append((base + s, e - s, v.idx))
                n += 1
                if n >= PER_CHUNK_CAP:
                    capped += 1
                    break
        else:
            for s, e in _text_matches(buf, v, max(0, rlo), rhi):
                e = min(e, s + v.max_len)
                if v.whole_word and not _word_ok(buf, s, e, v):
                    continue
                hits.append((base + s, e - s, v.idx))
                n += 1
                if n >= PER_CHUNK_CAP:
                    capped += 1
                    break
    return hits, capped


def scan_range(read_fn: Callable[[int, int], bytes], size: int, start: int, end: int, variants: list[Variant],
               overlap: int, chunk: int = CHUNK, cancel: Callable[[], bool] | None = None,
               progress: Callable[[int], None] | None = None) -> tuple[list, dict]:
    """Scan absolute [start, end) of a source of ``size`` bytes. Reads ``overlap`` bytes past each chunk (and past
    ``end``) so matches that start in range but cross a chunk / range end are found once."""
    hits: list = []
    st = {"bytes": 0, "read": 0, "capped": 0, "read_errors": []}
    pos = start
    while pos < end:
        if cancel and cancel():
            raise OperationCancelled("raw search cancelled")
        ce = min(end, pos + chunk)
        rs = max(0, pos - PRE)
        re_ = min(size, ce + overlap)
        try:
            buf = read_fn(rs, re_ - rs) or b""
        except Exception as ex:  # noqa: BLE001 - unreadable area (bad sectors in EWF ...): record, continue
            st["read_errors"].append({"offset": pos, "length": ce - pos, "error": str(ex)[:300]})
            buf = b""
        st["read"] += len(buf)
        if buf:
            h, c = scan_buffer(buf, rs, pos, ce, variants)
            hits += h
            st["capped"] += c
        st["bytes"] += ce - pos
        if progress:
            progress(ce - pos)
        pos = ce
    return hits, st


# =========================================================================================== range planning
def merge(ranges: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted((int(a), int(b)) for a, b in ranges if b > a):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(a, b) for a, b in out]


def subtract(base: list[tuple[int, int]], cut: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out = []
    cut = merge(cut)
    for s, e in merge(base):
        cur = s
        for a, b in cut:
            if b <= cur or a >= e:
                continue
            if a > cur:
                out.append((cur, a))
            cur = max(cur, b)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return out


def scan_volumes(img) -> list:
    """Leaf volumes with content (VSS stores excluded)."""
    try:
        return [v for v in img.volumes() if v.scheme != "vss"]
    except Exception:  # noqa: BLE001
        return []


def outside_ranges(img) -> list[tuple[int, int]]:
    """Media byte ranges not covered by any partition / volume (MBR gap, unpartitioned space, after the last)."""
    vols = [(v.offset, v.offset + v.size) for v in scan_volumes(img) if v.offset is not None]
    return subtract([(0, img.size)], vols)


def volume_area_ranges(vol, area: str, cancel=None) -> tuple[list[tuple[int, int]], str]:
    """Volume-relative [start, end) ranges of an area: all | allocated | unallocated | slack."""
    if area == "all":
        return [(0, int(vol.size))], "whole volume"
    fs = None
    try:
        fs = vol.open_fs()
    except Exception:  # noqa: BLE001
        fs = None
    if fs is None:
        if vol.encrypted and not vol.unlocked:
            return [], "locked volume"
        return ([(0, int(vol.size))], "whole volume (no readable file system)") if area == "allocated" else \
            ([], "no readable file system")
    if area == "slack":
        return merge((o, o + n) for o, n, _p in fs.slack_ranges(cancel=cancel)), "file slack"
    un = merge((o, o + n) for o, n in fs.unallocated_ranges())
    if area == "unallocated":
        return un, "unallocated clusters"
    if area == "allocated":
        return subtract([(0, int(vol.size))], un), "allocated clusters (files, slack, file-system metadata)"
    raise ValueError(f"unknown area {area!r}")


def plan_ranges(img, scope: dict, cancel=None) -> dict:
    """{"ranges": [(source, start, end)], "parts": [{source, area, bytes, note}]} for a scope:

    * ``{"mode": "physical"}`` - every byte of the media, plus the decrypted content of unlocked encrypted volumes.
    * ``{"mode": "areas", "volumes": {"p1": ["unallocated", "slack"], ...}, "outside": true}`` - chosen areas of
      chosen volumes (all | allocated | unallocated | slack) and / or the media outside every partition.
    """
    mode = scope.get("mode") or "physical"
    parts = []
    by_src: dict[str, list] = {}
    if mode == "physical":
        by_src["media"] = [(0, int(img.size))]
        parts.append({"source": "media", "area": "physical", "bytes": int(img.size),
                      "note": "entire media (physical search)"})
        for v in scan_volumes(img):
            if v.encrypted and v.unlocked:
                by_src.setdefault(v.id, []).append((0, int(v.size)))
                parts.append({"source": v.id, "area": "all", "bytes": int(v.size),
                              "note": f"decrypted content of {v.encrypted} volume {v.id}"})
            elif v.encrypted:
                parts.append({"source": v.id, "area": "all", "bytes": 0,
                              "note": f"{v.encrypted} volume {v.id} is locked: only its ciphertext is searched"})
    elif mode == "areas":
        vols = {v.id: v for v in scan_volumes(img)}
        for vid, areas in sorted((scope.get("volumes") or {}).items()):
            v = vols.get(vid)
            if v is None:
                raise ValueError(f"volume {vid} not found in the image")
            for a in areas or []:
                rr, note = volume_area_ranges(v, a, cancel=cancel)
                by_src.setdefault(vid, []).extend(rr)
                parts.append({"source": vid, "area": a, "bytes": sum(e - s for s, e in rr), "note": note})
        if scope.get("outside"):
            rr = outside_ranges(img)
            by_src.setdefault("media", []).extend(rr)
            parts.append({"source": "media", "area": "outside", "bytes": sum(e - s for s, e in rr),
                          "note": "media outside every partition"})
    else:
        raise ValueError("scope.mode must be 'physical' or 'areas'")
    ranges = []
    for src in sorted(by_src, key=lambda s: (s != "media", s)):
        ranges += [(src, s, e) for s, e in merge(by_src[src])]
    return {"ranges": ranges, "parts": parts, "bytes": sum(e - s for _x, s, e in ranges)}


def source_of(img, src: str):
    """(read_fn, size) of a source."""
    if src == "media":
        return img.read, int(img.size)
    v = img.volume(src)
    return v.read, int(v.size)


def make_tasks(ranges: list[tuple[str, int, int]], piece: int = PIECE) -> list[list[tuple[str, int, int]]]:
    """Split ranges into pieces of at most ``piece`` bytes; small ranges are grouped into one task."""
    tasks, cur, cur_n = [], [], 0
    for src, s, e in ranges:
        while s < e:
            k = min(e, s + piece - cur_n)
            cur.append((src, s, k))
            cur_n += k - s
            s = k
            if cur_n >= piece:
                tasks.append(cur)
                cur, cur_n = [], 0
    if cur:
        tasks.append(cur)
    return tasks


# =========================================================================================== workers
_W: dict = {}


def _w_image(spec: dict):
    k = (spec["image"], tuple(spec.get("passwords") or ()), tuple(spec.get("bitlocker_keys") or ()))
    img = _W.get(k)
    if img is None:
        from . import open_image
        img = open_image(spec["image"], passwords=k[1], bitlocker_keys=k[2])
        _W.clear()
        _W[k] = img
    return img


def _w_variants(spec: dict) -> tuple[list, int]:
    key = ("variants", spec["terms_key"])
    c = _W.get(key)
    if c is None:
        comp = compile_terms(spec["terms"], spec.get("default_encodings") or DEFAULT_ENCODINGS)
        c = (comp["variants"], comp["overlap"])
        _W[key] = c
    return c


def _run_task(spec: dict) -> dict:
    img = _w_image(spec)
    variants, overlap = _w_variants(spec)
    hits, st = [], {"bytes": 0, "read": 0, "capped": 0, "read_errors": []}
    for src, s, e in spec["pieces"]:
        rf, size = source_of(img, src)
        h, s2 = scan_range(rf, size, s, e, variants, overlap)
        hits += [(src, o, n, vi) for o, n, vi in h]
        for k in ("bytes", "read", "capped"):
            st[k] += s2[k]
        st["read_errors"] += [{"source": src, **x} for x in s2["read_errors"]]
    return {"hits": hits, "stats": st}


def scan(img, ranges: list[tuple[str, int, int]], terms: list, *, workers: int = 0,
         default_encodings: Iterable[str] = DEFAULT_ENCODINGS, passwords: Iterable[str] = (),
         bitlocker_keys: Iterable[str] = (), progress: Callable[[int, int], None] | None = None,
         cancel: Callable[[], bool] | None = None, max_hits: int = 100_000, piece: int = PIECE) -> dict:
    """Search ``ranges`` of ``img`` for ``terms`` (raw dicts, see :func:`compile_terms`).

    Returns {"hits": [(source, offset, length, variant idx)] sorted, "variants", "terms", "skipped", "stats"}.
    Deterministic: hits are de-duplicated and sorted by (source order, offset, variant)."""
    comp = compile_terms(terms, default_encodings)
    variants, overlap = comp["variants"], comp["overlap"]
    tasks = make_tasks(ranges, piece)
    total = sum(e - s for _x, s, e in ranges)
    t0 = time.monotonic()
    raw: list = []
    st = {"bytes": 0, "read": 0, "capped": 0, "read_errors": []}
    done = [0]

    def tick(n: int = 0):
        done[0] += n
        if progress:
            progress(done[0], total)

    def is_cancelled():
        return bool(cancel and cancel())

    nw = min(int(workers or 0), len(tasks))
    used_workers = 0
    if nw > 1 and getattr(img, "path", None) and total >= (32 << 20):
        used_workers = nw
        ctx = multiprocessing.get_context("spawn")
        ex = cf.ProcessPoolExecutor(max_workers=nw, mp_context=ctx)
        spec0 = {"image": img.path, "passwords": list(passwords), "bitlocker_keys": list(bitlocker_keys),
                 "terms": terms, "terms_key": repr(terms), "default_encodings": list(default_encodings)}
        try:
            futs = {ex.submit(_run_task, {**spec0, "pieces": t}): t for t in tasks}
            pending = set(futs)
            while pending:
                fin, pending = cf.wait(pending, timeout=0.3, return_when=cf.FIRST_COMPLETED)
                for f in fin:
                    r = f.result()
                    raw += r["hits"]
                    for k in ("bytes", "read", "capped"):
                        st[k] += r["stats"][k]
                    st["read_errors"] += r["stats"]["read_errors"]
                    tick(r["stats"]["bytes"])
                if is_cancelled():
                    raise OperationCancelled("raw search cancelled")
                if len(raw) > max_hits * 2:
                    break
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            for p in list((getattr(ex, "_processes", None) or {}).values()):
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass
            raise
        ex.shutdown(wait=False, cancel_futures=True)
        for p in list((getattr(ex, "_processes", None) or {}).values()):
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
    else:
        for t in tasks:
            for src, s, e in t:
                rf, size = source_of(img, src)
                h, s2 = scan_range(rf, size, s, e, variants, overlap, cancel=is_cancelled, progress=tick)
                raw += [(src, o, n, vi) for o, n, vi in h]
                for k in ("bytes", "read", "capped"):
                    st[k] += s2[k]
                st["read_errors"] += [{"source": src, **x} for x in s2["read_errors"]]
            if len(raw) > max_hits * 2:
                break
    order = {}
    for src, _s, _e in ranges:
        order.setdefault(src, len(order))
    hits = sorted(set(raw), key=lambda h: (order.get(h[0], 99), h[1], h[3], h[2]))
    truncated = len(hits) > max_hits or st["bytes"] < total
    hits = hits[:max_hits]
    secs = time.monotonic() - t0
    st.update({"bytes_total": total, "seconds": round(secs, 3), "workers": used_workers, "tasks": len(tasks),
               "mb_per_s": round(st["bytes"] / (1 << 20) / secs, 1) if secs > 0 else None,
               "hits": len(hits), "truncated": truncated, "max_hits": max_hits, "overlap": overlap,
               "engine": f"rawscan {RAWSCAN_VERSION}"})
    return {"hits": hits, "variants": variants, "terms": comp["terms"], "skipped": comp["skipped"], "stats": st,
            "overlap": overlap}
