"""Helpers shared by the document-artifact parsers (analyser/extract/parsers/documents).

Artifacts use the ``document.*`` types (analyser/core/categories.py block ``document-artifacts``) and a locator
beginning with ``doc:``. Times are UTC epoch seconds; values the application records in LOCAL time are kept as
``*_local`` strings and never silently treated as UTC.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

from .. import art as _art

TS_MIN, TS_MAX = 315532800.0, 4102444800.0      # 1980 .. 2100
DOTNET_EPOCH_TICKS = 621355968000000000          # 0001-01-01 -> 1970-01-01 in 100 ns ticks
FILETIME_EPOCH = 11644473600
MAX_DATA_TEXT = 100_000                          # recovered text kept inside one artifact (item text holds it all)


def ok(ts) -> Optional[float]:
    try:
        x = float(ts)
    except (TypeError, ValueError):
        return None
    return x if TS_MIN <= x <= TS_MAX else None


def ticks(v) -> Optional[float]:
    """.NET DateTime ticks (100 ns since 0001-01-01 UTC) -> epoch seconds."""
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    return ok((x - DOTNET_EPOCH_TICKS) / 1e7) if x > 0 else None


def filetime(v) -> Optional[float]:
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    return ok(x / 1e7 - FILETIME_EPOCH) if x > 0 else None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def art(type_: str, ts, title: str, data: dict, locator: str, source: str) -> dict:
    data = {"source": source, **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ok(ts) if ts is not None else None, title, data, "doc:" + locator)


def uleb(b: bytes, p: int) -> tuple[int, int]:
    """Unsigned LEB128 at p -> (value, next offset). Raises IndexError when truncated."""
    v, shift = 0, 0
    while True:
        c = b[p]
        p += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return v, p
        if shift > 63:
            raise ValueError("uleb128 too long")


def user_of(path: str) -> Optional[str]:
    m = re.search(r"/(?:Users|home|Documents and Settings)/([^/]+)/", (path or "").replace("\\", "/"), re.I)
    return m.group(1) if m else None


def base(name: str) -> str:
    return re.split(r"[\\/]", name or "")[-1]


def clip(s: Optional[str], n: int = MAX_DATA_TEXT) -> Optional[str]:
    if s is None:
        return None
    return s if len(s) <= n else s[:n] + " …"


def result(arts: list, text: str, meta: dict, level: str = "full", note: str = "") -> dict:
    m = {"document_artifact": meta.pop("document_artifact", None), "support_level": level, **meta}
    if note:
        m["support_note"] = note
    return {"artifacts": arts, "text": text, "meta": {k: v for k, v in m.items() if v is not None}}
