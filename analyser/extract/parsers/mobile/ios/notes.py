"""Apple Notes for iOS: NoteStore.sqlite (group.com.apple.notes container), and the legacy notes.sqlite (iOS <= 8).

NoteStore.sqlite
  ZICCLOUDSYNCINGOBJECT  one table for notes, folders, accounts and attachments (Core Data inheritance);
                         note rows: ZTITLE1, ZSNIPPET, ZCREATIONDATE1 / ZCREATIONDATE3 (iOS-version dependent),
                         ZMODIFICATIONDATE1, ZFOLDER (-> folder row ZTITLE2), ZISPASSWORDPROTECTED, ZMARKEDFORDELETION,
                         ZISPINNED, ZPASSWORDHINT
  ZICNOTEDATA            ZNOTE -> note row, ZDATA = gzip of a protobuf NoteStoreProto:
                         field 2 Document { field 3 Note { field 2 note_text (UTF-8) } }
Password-protected notes are encrypted (ZDATA unreadable without the note password); they are listed with their
title / snippet only and ``encrypted: true``.
notes.sqlite (legacy): ZNOTE (ZTITLE, ZCREATIONDATE, ZMODIFICATIONDATE, ZBODY -> ZNOTEBODY.ZCONTENT HTML).

Schema reference: iLEAPP notes.py (MIT).
"""
from __future__ import annotations

import html as _html
import re
import zlib

from .. import sqlite_decoder
from ._common import cocoa, cols, mk, pick, result, text, utc_keys
from ...socials.protobuf import ProtoError, as_dict


def note_text(blob) -> str | None:
    """ZICNOTEDATA.ZDATA -> plain note text (None when not gzip/protobuf, e.g. encrypted)."""
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return None
    try:
        raw = zlib.decompress(bytes(blob), 15 + 32)
    except zlib.error:
        return None
    try:
        doc = as_dict(raw).get(2, [None])[0]
        note = as_dict(doc).get(3, [None])[0] if isinstance(doc, bytes) else None
        t = as_dict(note).get(2, [None])[0] if isinstance(note, bytes) else None
    except (ProtoError, IndexError, ValueError):
        return None
    if isinstance(t, bytes):
        return t.decode("utf-8", "replace").replace("\ufffc", "[attachment]")
    return None


def _is_notestore(tables: set, conn, ctx) -> bool:
    return {"ZICCLOUDSYNCINGOBJECT", "ZICNOTEDATA"} <= tables and {"ZNOTE", "ZDATA"} <= cols(conn, "ZICNOTEDATA")


def _is_legacy(tables: set, conn, ctx) -> bool:
    return {"ZNOTE", "ZNOTEBODY"} <= tables


@sqlite_decoder("ios.notes", "ios", _is_notestore)
def parse_notestore(conn, tables: set, limit: int, ctx):
    oc = cols(conn, "ZICCLOUDSYNCINGOBJECT")
    created = [c for c in ("ZCREATIONDATE3", "ZCREATIONDATE1", "ZCREATIONDATE") if c in oc]
    # SQLite's COALESCE needs >= 2 arguments: a single creation-date column is used directly
    cexpr = (f"COALESCE({', '.join('n.' + c for c in created)})" if len(created) > 1
             else f"n.{created[0]}" if created else "NULL")
    folder = (f"f.{'ZTITLE2' if 'ZTITLE2' in oc else 'ZTITLE1'}", " LEFT JOIN ZICCLOUDSYNCINGOBJECT f ON f.Z_PK = n.ZFOLDER") \
        if "ZFOLDER" in oc else ("NULL", "")
    q = (f"SELECT d.Z_PK, n.Z_PK, {pick(oc, 'n', 'ZTITLE1', 'ZTITLE')}, {pick(oc, 'n', 'ZSNIPPET')}, {cexpr}, "
         f"{pick(oc, 'n', 'ZMODIFICATIONDATE1', 'ZMODIFICATIONDATE')}, {folder[0]}, "
         f"{pick(oc, 'n', 'ZISPASSWORDPROTECTED')}, {pick(oc, 'n', 'ZPASSWORDHINT')}, "
         f"{pick(oc, 'n', 'ZMARKEDFORDELETION')}, {pick(oc, 'n', 'ZISPINNED')}, d.ZDATA "
         f"FROM ZICNOTEDATA d LEFT JOIN ZICCLOUDSYNCINGOBJECT n ON n.Z_PK = d.ZNOTE{folder[1]} ORDER BY 5, d.Z_PK")
    arts = []
    enc = 0
    for did, nid, title, snippet, cr, mod, fold, locked, hint, deleted, pinned, blob in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(cr)
        body = None if locked else note_text(blob)
        enc += bool(locked)
        data = {"title": text(title), "snippet": text(snippet), "text": body, "folder": text(fold),
                "created_ts": ts, "modified_ts": cocoa(mod), "encrypted": True if locked else None,
                "password_hint": text(hint), "marked_for_deletion": True if deleted else None,
                "pinned": True if pinned else None, "note_id": nid,
                "body_decoded": None if locked else body is not None, **utc_keys(cr, ts)}
        ttl = text(title) or (body or text(snippet) or "(untitled note)").split("\n", 1)[0]
        if locked:
            ttl += " [locked]"
        if deleted:
            ttl += " [recently deleted]"
        arts.append(mk("note", ts, ttl, data, "Notes", f"table=ZICNOTEDATA;pk={did}", slug="notes"))
    return result(arts, [], "Apple Notes (iOS NoteStore)", notes=len(arts), locked=enc)


@sqlite_decoder("ios.notes.legacy", "ios", _is_legacy)
def parse_legacy(conn, tables: set, limit: int, ctx):
    nc = cols(conn, "ZNOTE")
    bc = cols(conn, "ZNOTEBODY")
    if "ZBODY" in nc:
        join = "LEFT JOIN ZNOTEBODY b ON b.Z_PK = n.ZBODY"
    elif "ZOWNER" in bc:
        join = "LEFT JOIN ZNOTEBODY b ON b.ZOWNER = n.Z_PK"
    else:
        return None
    q = (f"SELECT n.Z_PK, {pick(nc, 'n', 'ZTITLE')}, {pick(nc, 'n', 'ZCREATIONDATE')}, "
         f"{pick(nc, 'n', 'ZMODIFICATIONDATE')}, {pick(bc, 'b', 'ZCONTENT')} FROM ZNOTE n {join} ORDER BY 3")
    arts = []
    for pk, title, cr, mod, content in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(cr)
        body = text(content)
        if body and "<" in body:
            body = _html.unescape(re.sub(r"<[^>]+>", "\n", body))
            body = re.sub(r"\n{3,}", "\n\n", body).strip()
        data = {"title": text(title), "text": body, "created_ts": ts, "modified_ts": cocoa(mod), **utc_keys(cr, ts)}
        arts.append(mk("note", ts, text(title) or "(untitled note)", data, "Notes", f"table=ZNOTE;pk={pk}",
                       slug="notes"))
    return result(arts, [], "Apple Notes (iOS legacy notes.sqlite)", notes=len(arts))
