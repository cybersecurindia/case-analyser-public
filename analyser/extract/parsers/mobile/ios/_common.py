"""Shared helpers for the iOS decoders (not a decoder module: the leading underscore keeps load_all from importing
it as one).

Times: iOS stores Core Data / Foundation dates as Cocoa ("Mac absolute") time, seconds since 2001-01-01T00:00:00Z
(a REAL, sometimes nanoseconds since iOS 11 in a few stores). Those are UTC by definition, so every artifact
carries ``time_basis: 'utc'`` with the stored value in ``ts_raw`` (analyser/core/timezones.py). ``ts`` is the UTC
epoch (float) like every other parser of the analyser.
"""
from __future__ import annotations

import plistlib
import sqlite3
from typing import Iterable, Optional

from .....core import timezones as tzs
from ... import art as _common_art
from ...chats import normalise_party

PLATFORM = "ios"
ME = "(device owner)"
COCOA_EPOCH = 978307200            # 2001-01-01T00:00:00Z as Unix epoch
COCOA_DISTANT_FUTURE = 63113904000.0   # NSDate.distantFuture (4001-01-01) - "no end"


def cocoa(v) -> Optional[float]:
    """Cocoa absolute time (seconds, or nanoseconds when > 1e14) -> Unix epoch; None for 0/NULL/sentinels."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0:                     # NaN, unset
        return None
    if v > 1e14:                             # nanoseconds
        v /= 1e9
    elif v >= COCOA_DISTANT_FUTURE - 1:      # NSDate.distantFuture = "no end"
        return None
    return v + COCOA_EPOCH


def unix(v) -> Optional[float]:
    """Unix epoch in seconds or milliseconds -> seconds; None for 0/NULL."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0:
        return None
    return v / 1000.0 if v > 1e11 else v


def utc_keys(raw, ts) -> dict:
    """Time-basis keys (raw value kept) for a stored UTC instant."""
    return tzs.stamp(raw, None, tzs.UTC) if ts is not None else {}


def cols(conn: sqlite3.Connection, table: str) -> set:
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()


def pick(have: set, alias: str, *names: str) -> str:
    """``alias.COL`` for the first of ``names`` present in ``have``, else NULL (schema drift between iOS versions)."""
    for n in names:
        if n in have:
            return f'{alias}."{n}"' if alias else f'"{n}"'
    return "NULL"


def text(v) -> Optional[str]:
    """Stored text or a UTF-8 BLOB as str (CallHistory keeps ZADDRESS as a BLOB)."""
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            return b.decode("utf-8").rstrip("\x00") or None
        except UnicodeDecodeError:
            return b.hex()
    s = str(v)
    return s if s != "" else None


def party(v) -> str:
    """Phone number / e-mail / handle as a comms party key (phone numbers normalised, e-mails lower-cased)."""
    s = (text(v) or "").strip()
    if not s:
        return ""
    if "@" in s and " " not in s and not s.endswith("@s.whatsapp.net") and not s.endswith("@g.us"):
        return s.lower()
    return normalise_party(s)


def wa_jid(j) -> str:
    """WhatsApp JID -> +<digits> for personal chats, else the JID as stored."""
    j = text(j) or ""
    user, _, dom = j.partition("@")
    if dom in ("s.whatsapp.net", "c.us") and user.isdigit():
        return "+" + user
    return j


def mk(type_: str, ts, title: str, data: dict, app: str, tail: str, slug: Optional[str] = None) -> dict:
    """Artifact with ``app`` / ``platform`` and the ``mobile:ios:<slug>:<tail>`` locator (slug = the decoder / store,
    default the app name); empty values dropped. ``data.app`` may be more specific than the store (a CallKit
    WhatsApp call recorded in CallHistory.storedata keeps app WhatsApp, slug callhistory)."""
    d = {"app": app, "platform": PLATFORM}
    d.update({k: v for k, v in data.items() if v not in (None, "", [], {})})
    slug = (slug or app).lower().replace(" ", "_")
    return _common_art(type_, ts, title, d, f"mobile:{PLATFORM}:{slug}:{tail}")


def result(arts: list, comms: list, app: str, **meta):
    if not arts:
        return None
    m = {"app": app, "platform": PLATFORM, "records": len(arts)}
    m.update({k: v for k, v in meta.items() if v is not None})
    return arts, comms, m


def bplist(b) -> object:
    """A plist BLOB (binary or XML) -> Python value; NSKeyedArchiver archives are resolved to plain values."""
    if not isinstance(b, (bytes, bytearray)):
        return None
    try:
        v = plistlib.loads(bytes(b))
    except Exception:  # noqa: BLE001 - malformed blob
        return None
    if isinstance(v, dict) and v.get("$archiver") == "NSKeyedArchiver":
        return unarchive(v)
    return v


def unarchive(p: dict):
    """Minimal NSKeyedArchiver resolver: dictionaries, arrays, strings, numbers, dates, data (no custom classes
    beyond their stored keys). Cycles are cut at depth 30."""
    objs = p.get("$objects") or []
    top = p.get("$top") or {}

    def res(v, depth=0):
        if depth > 30:
            return None
        if isinstance(v, plistlib.UID):
            i = v.data
            if i >= len(objs):
                return None
            return res(objs[i], depth + 1)
        if isinstance(v, str):
            return None if v == "$null" else v
        if isinstance(v, dict):
            if "NS.keys" in v and "NS.objects" in v:
                ks = [res(k, depth + 1) for k in v["NS.keys"]]
                vs = [res(o, depth + 1) for o in v["NS.objects"]]
                return {str(k): x for k, x in zip(ks, vs)}
            if "NS.objects" in v:
                return [res(o, depth + 1) for o in v["NS.objects"]]
            if "NS.string" in v:
                return v["NS.string"]
            if "NS.bytes" in v:
                return v["NS.bytes"]
            if "NS.time" in v:
                return cocoa(v["NS.time"])
            if "NS.relative" in v:
                return res(v["NS.relative"], depth + 1)
            return {k: res(x, depth + 1) for k, x in v.items() if k != "$class"}
        if isinstance(v, list):
            return [res(x, depth + 1) for x in v]
        return v

    root = top.get("root", next(iter(top.values()), None)) if isinstance(top, dict) else None
    return res(root)


def first(rows: Iterable, default=None):
    for r in rows:
        return r
    return default
