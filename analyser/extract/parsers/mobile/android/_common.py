"""Shared helpers for the Android decoders (not a decoder module: the leading underscore keeps load_all from
importing it as one).

Times: Android providers and apps store Unix epoch milliseconds (sometimes seconds or microseconds). Those are UTC
by definition, so every artifact carries ``time_basis: 'utc'`` with the stored value in ``ts_raw``
(analyser/core/timezones.py); ``ts`` is the UTC epoch (float) like every other parser of the analyser.

Artifacts: ``mk(type, ts, title, data, app, tail, slug)`` -> locator ``mobile:android:<slug>:<tail>``, data carries
``app`` and ``platform: 'android'``; empty values are dropped. Schema drift between app versions is handled by
reading PRAGMA table_info first (``cols`` / ``pick``) and never selecting a column that is not there.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Iterable, Optional

from .....core import timezones as tzs
from ... import art as _common_art
from ...chats import normalise_party

PLATFORM = "android"
ME = "(device owner)"


# ------------------------------------------------------------------ time
def unix(v) -> Optional[float]:
    """Unix epoch in seconds, milliseconds or microseconds -> seconds; None for 0/NULL/garbage."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0:
        return None
    if v > 1e17:          # nanoseconds
        v /= 1e9
    elif v > 1e14:        # microseconds
        v /= 1e6
    elif v > 1e11:        # milliseconds
        v /= 1000.0
    if v > 4102444800:    # after 2100-01-01: not a plausible record time
        return None
    return v


def ms(v) -> Optional[float]:
    """Epoch milliseconds (the Android norm) -> seconds; values that are clearly seconds are accepted too."""
    return unix(v)


def utc_keys(raw, ts) -> dict:
    """Time-basis keys (raw value kept) for a stored UTC instant."""
    return tzs.stamp(raw, None, tzs.UTC) if ts is not None else {}


def iso(ts) -> Optional[str]:
    if ts is None:
        return None
    import datetime as _dt
    try:
        return _dt.datetime.fromtimestamp(float(ts), _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


# ------------------------------------------------------------------ schema
def cols(conn: sqlite3.Connection, table: str) -> set:
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()


def pick(have: set, alias: str, *names: str) -> str:
    """``alias."COL"`` for the first of ``names`` present in ``have``, else NULL (schema drift between versions)."""
    for n in names:
        if n in have:
            return f'{alias}."{n}"' if alias else f'"{n}"'
    return "NULL"


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> Iterable[tuple]:
    """Rows of a query; nothing (not an exception) when the schema does not fit."""
    try:
        cur = conn.execute(sql, params)
    except sqlite3.Error:
        return
    while True:
        try:
            r = cur.fetchone()
        except sqlite3.Error:
            return
        if r is None:
            return
        yield r


def table_rows(conn, table: str, want: Iterable[str], where: str = "", order: str = "") -> Iterable[dict]:
    """Rows of ``table`` as dicts holding only the wanted columns that exist (missing columns -> None)."""
    have = cols(conn, table)
    if not have:
        return
    want = list(dict.fromkeys(want))
    present = [c for c in want if c in have]
    sel = ", ".join(f'"{c}"' for c in present) or "rowid"
    q = f'SELECT {sel} FROM "{table}"' + (f" WHERE {where}" if where else "") + (f" ORDER BY {order}" if order else "")
    for r in rows(conn, q):
        d = dict.fromkeys(want)
        if present:
            d.update(zip(present, r))
        yield d


# ------------------------------------------------------------------ values
def text(v) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            return b.decode("utf-8").rstrip("\x00") or None
        except UnicodeDecodeError:
            return None
    s = str(v)
    return s if s.strip() != "" else None


def jload(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        try:
            v = bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(v, str) or not v.strip() or v.strip()[0] not in "{[":
        return None
    try:
        return json.loads(v)
    except ValueError:
        return None


def to_int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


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


_BAD_PATH = re.compile(r"[\x00-\x1f]")


def clean_path(p) -> Optional[str]:
    p = text(p)
    if not p:
        return None
    return _BAD_PATH.sub("", p)


# ------------------------------------------------------------------ artifacts
def mk(type_: str, ts, title: str, data: dict, app: str, tail: str, slug: Optional[str] = None) -> dict:
    """Artifact with ``app`` / ``platform`` and the ``mobile:android:<slug>:<tail>`` locator; empty values dropped."""
    d = {"app": app, "platform": PLATFORM}
    d.update({k: v for k, v in data.items() if v not in (None, "", [], {})})
    slug = (slug or app).lower().replace(" ", "_")
    return _common_art(type_, ts, title, d, f"mobile:{PLATFORM}:{slug}:{tail}")


def msg(app: str, slug: str, tail: str, chat: str, sender: str, body, ts, raw, direction: Optional[str],
        **extra) -> dict:
    """chat.message artifact in the shape the Conversations view reads (chat / sender / text / direction)."""
    body = body if body is not None else ""
    shown = (body or "").replace("\n", " ")
    if not shown:
        att = extra.get("attachment")
        if att:
            shown = f"[attachment] {att if isinstance(att, str) else ', '.join(map(str, att[:3]))}"
        elif extra.get("media_type"):
            shown = f"[{extra['media_type']}]"
    title = f"{sender or '?'}: {shown[:120]}"
    if extra.get("deleted"):
        title = "[Deleted] " + title
    data = {"chat": chat, "sender": sender or "(unknown)", "text": body, "ts": ts, "direction": direction,
            **extra, **utc_keys(raw, ts)}
    a = mk("chat.message", ts, title, data, app, tail, slug)
    a["data"].setdefault("text", body)     # keep "" (mk drops empties) so the conversation view shows the row
    return a


def result(arts: list, comms: list, app: str, **meta):
    if not arts and not meta.get("note") and not meta.get("status_note"):
        return None
    m = {"app": app, "platform": PLATFORM, "records": len(arts),
         "messages": sum(1 for a in arts if a.get("type") == "chat.message")}
    m.update({k: v for k, v in meta.items() if v is not None})
    return arts, comms, m


def add_comm(comms: list, channel: str, sender: str, recipient: str, ts, idx: int) -> None:
    if sender and recipient and sender != recipient:
        comms.append({"channel": channel, "sender": sender, "recipient": recipient, "ts": ts, "artifact_index": idx})


def path_has(ctx, *needles: str) -> bool:
    """Path / name hint (never the only evidence a decoder uses)."""
    p = ((getattr(ctx, "path", None) or "") + "/" + (getattr(ctx, "name", None) or "")).replace("\\", "/").lower()
    return any(n.lower() in p for n in needles)
