"""Helpers shared by the OS artifact parsers (parsers/windows new modules, parsers/macos, parsers/linux).

* ``sqlite_conn``     read-only connection to a private copy of an SQLite item (WAL sidecar applied when the ingest
                      supplied one, exactly as the generic SQLite extractor does)
* ``with_generic``    merges a specialised SQLite result with the generic SQLite extraction (table list, row text,
                      recovered WAL / journal records) so nothing the generic path produces is lost
* ``text_of``         decode a text artifact (UTF-8 / UTF-16 with or without BOM)
* time helpers        Mac absolute time (2001 epoch), unix seconds / ms / us, all returning UTC epoch or None
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import os
import pathlib
import sqlite3
import tempfile
from typing import Optional

TS_MIN, TS_MAX = 315532800.0, 4102444800.0   # 1980 .. 2100
MAC_EPOCH = 978307200


def ok_ts(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if TS_MIN <= x <= TS_MAX else None


def mac_abs(v) -> Optional[float]:
    """Cocoa / Mac absolute time (seconds since 2001-01-01 UTC); tolerates ns values."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x > 1e15:
        x /= 1e9
    return ok_ts(x + MAC_EPOCH)


def unix_any(v) -> Optional[float]:
    """Unix seconds, milliseconds, microseconds or nanoseconds -> seconds."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    for div in (1, 1e3, 1e6, 1e9):
        y = x / div
        if TS_MIN <= y <= TS_MAX:
            return y
    return None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def text_of(b: bytes) -> str:
    if b[:3] == b"\xef\xbb\xbf":
        return b[3:].decode("utf-8", "replace")
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    if len(b) >= 4 and b[1:2] == b"\0" and b[3:4] == b"\0":
        return b.decode("utf-16-le", "replace")
    return b.decode("utf-8", "replace")


def read_all(opener, cap: int = 256 * 1024 * 1024) -> bytes:
    with opener() as f:
        return f.read(cap)


@contextlib.contextmanager
def sqlite_conn(opener, opts=None):
    fd, tmp = tempfile.mkstemp(prefix="ca_os_", suffix=".sqlite")
    conn = None
    try:
        with os.fdopen(fd, "wb") as out, opener() as src:
            while True:
                b = src.read(4 * 1024 * 1024)
                if not b:
                    break
                out.write(b)
        sc = getattr(opts, "sidecars", None) if opts is not None else None
        if sc:
            try:
                from ..sqlite_sidecars import prepare
                prepare(tmp, sc)
            except Exception:  # noqa: BLE001 - the main database is still readable
                pass
        conn = sqlite3.connect(pathlib.Path(tmp).as_uri() + "?mode=ro&immutable=1", uri=True)
        conn.text_factory = lambda b: b.decode("utf-8", "replace")
        yield conn
    finally:
        if conn is not None:
            conn.close()
        for p in (tmp, tmp + "-wal", tmp + "-shm", tmp + ".sidecar-journal"):
            with contextlib.suppress(OSError):
                os.unlink(p)


def tables(conn) -> set:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def cols(conn, t: str) -> set:
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}


def with_generic(opener, size: int, opts, name: str, r: dict) -> dict:
    """Run the generic SQLite extraction too and merge: generic artifacts first, then the specialised ones; the
    specialised text is placed before the generic table dump."""
    try:
        from ..analyse import _sqlite
        from ..model import Analysis, AnalyseOptions
        g = Analysis()
        _sqlite(opener, size or 0, opts or AnalyseOptions(), g, name)
    except Exception:  # noqa: BLE001
        return r
    out = dict(r)
    out["artifacts"] = list(g.artifacts) + list(r.get("artifacts") or [])
    out["text"] = (r.get("text") or "") + ("\n\n" + g.text if g.text else "")
    meta = dict(g.meta)
    meta.update(r.get("meta") or {})
    out["meta"] = meta
    return out


def lz4_block(src: bytes, max_out: int = 64 * 1024 * 1024) -> bytes:
    """Pure-Python LZ4 BLOCK decompressor (no frame header) - used for tracev3 chunksets and journal objects.
    Raises ValueError on malformed input."""
    out = bytearray()
    i, n = 0, len(src)
    while i < n:
        tok = src[i]
        i += 1
        lit = tok >> 4
        if lit == 15:
            while True:
                if i >= n:
                    raise ValueError("lz4: truncated literal length")
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        if i + lit > n:
            raise ValueError("lz4: literal overrun")
        out += src[i:i + lit]
        i += lit
        if i >= n:
            break
        if i + 2 > n:
            raise ValueError("lz4: truncated offset")
        off = src[i] | (src[i + 1] << 8)
        i += 2
        if off == 0 or off > len(out):
            raise ValueError("lz4: bad offset")
        ml = tok & 15
        if ml == 15:
            while True:
                if i >= n:
                    raise ValueError("lz4: truncated match length")
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(out) - off
        if ml <= off:
            out += out[start:start + ml]
        else:
            for k in range(ml):
                out.append(out[start + k])
        if len(out) > max_out:
            raise ValueError("lz4: output too large")
    return bytes(out)


def lz4_block_compress_literal(data: bytes) -> bytes:
    """Valid LZ4 block holding ``data`` as literals only (tests / fixtures; real compressors add matches)."""
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    rest = n - 15
    ext = bytearray()
    while rest >= 255:
        ext.append(255)
        rest -= 255
    ext.append(rest)
    return bytes([0xF0]) + bytes(ext) + data
