"""Microsoft Sticky Notes.

plum.sqlite (Windows 10 1607+ / Windows 11; %LOCALAPPDATA%\\Packages\\Microsoft.MicrosoftStickyNotes_8wekyb3d8bbwe\\
LocalState\\plum.sqlite):
  Note(Text, Theme, IsOpen, CreatedAt, UpdatedAt, DeletedAt, Id, ParentId, RemoteId, Type, ...)
  * Text: one line per paragraph, each prefixed with a formatting token ``\\id=<guid> `` (and, depending on the app
    version, inline tokens such as ``\\b`` / ``\\i`` / ``\\ul`` / ``\\strike`` / ``\\b0``). The tokens are removed for the
    indexed plain text; the raw value is kept in the artifact.
  * CreatedAt / UpdatedAt / DeletedAt: .NET DateTime ticks (100 ns since 0001-01-01, UTC). DeletedAt set = the note
    was deleted in the app (row kept until sync / compaction) -> flagged ``deleted``.
  * Theme: Yellow / Green / Pink / Purple / Blue / Gray / Charcoal.
  The WAL sidecar (plum.sqlite-wal) is applied when the ingest supplied it, as for any SQLite database.

StickyNotes.snt (Windows 7 / 8.x; %APPDATA%\\Microsoft\\Sticky Notes\\StickyNotes.snt): OLE compound file, one
storage per note; the note body is an RTF stream (stream '0') and, in some versions, a UTF-16 plain-text copy
(stream '3'). Created / modified times are the storage directory-entry FILETIMEs (UTC).
"""
from __future__ import annotations

import datetime as _dt
import re

from ._common import art, clip, iso, result, ticks, user_of

_TOKEN = re.compile(r"\\id=[0-9a-fA-F-]{8,40}\s?|\\(?:b|i|ul|strike|bullet|ol)0?\b ?")


def plain(text: str) -> str:
    lines = [_TOKEN.sub("", ln) for ln in (text or "").replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip()


def is_plum(tables: set) -> bool:
    return "Note" in tables and ("User" in tables or "Stroke" in tables or "Media" in tables or "SyncState" in tables)


def parse_plum(conn, name: str, path: str, limit: int) -> dict:
    from ..os_common import cols
    c = cols(conn, "Note")
    want = ["Id", "Text", "Theme", "IsOpen", "CreatedAt", "UpdatedAt", "DeletedAt", "ParentId", "RemoteId", "Type"]
    sel = ", ".join(f'"{x}"' if x in c else "NULL" for x in want)
    arts, lines = [], []
    user = user_of(path)
    for row in conn.execute(f'SELECT {sel} FROM "Note" ORDER BY "CreatedAt"'):
        if len(arts) >= limit:
            break
        nid, raw, theme, is_open, cr, up, de, parent, remote, typ = row
        raw = raw if isinstance(raw, str) else (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else "")
        txt = plain(raw)
        cts, uts, dts = ticks(cr), ticks(up), ticks(de)
        deleted = bool(de) and de not in ("0", 0)
        first = (txt.split("\n", 1)[0] or "(empty note)")[:120]
        title = f"Sticky note: {first}" + (" [deleted]" if deleted else "")
        arts.append(art("document.note", cts or uts, title,
                        {"application": "Microsoft Sticky Notes", "kind": "sticky_note", "note_id": nid,
                         "text": clip(txt), "raw_text": clip(raw) if raw != txt else None, "theme": theme,
                         "is_open": bool(is_open) if is_open is not None else None, "created": iso(cts),
                         "modified": iso(uts), "deleted": deleted or None, "deleted_at": iso(dts),
                         "parent_id": parent, "remote_id": remote, "note_type": typ, "user": user,
                         "ts_basis": "CreatedAt (.NET ticks, UTC)" if cts else ("UpdatedAt" if uts else None)},
                        f"plum:{name}:Note:{nid}", "sticky_notes"))
        lines.append(f"--- Sticky note ({theme or 'note'}{', DELETED' if deleted else ''}) "
                     f"created {iso(cts) or '?'} modified {iso(uts) or '?'} ---\n{txt}")
    return result(arts, "\n\n".join(lines), {"document_artifact": "sticky_notes_plum", "notes": len(arts),
                                              "deleted_notes": sum(1 for a in arts if a["data"].get("deleted"))},
                  note="Microsoft Sticky Notes (plum.sqlite): notes decoded (formatting tokens removed for the "
                       "index; raw text kept); times UTC.")


def is_snt(low: str, head: bytes) -> bool:
    return low.endswith(".snt") and head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def parse_snt(opener, name: str, path: str, limit: int) -> dict | None:
    import olefile
    from ...formats import rtf
    with opener() as f:
        data = f.read(256 * 1024 * 1024)
    ole = olefile.OleFileIO(data)
    try:
        notes: dict = {}
        for p in ole.listdir(streams=True, storages=False):
            if len(p) != 2:
                continue
            notes.setdefault(p[0], {})[p[1]] = ole.openstream(p).read()
        arts, lines = [], []
        user = user_of(path)
        for sid in sorted(notes):
            if len(arts) >= limit:
                break
            streams = notes[sid]
            txt, raw_rtf = "", None
            for k, v in sorted(streams.items()):
                if v[:5] == b"{\\rtf":
                    raw_rtf = v
                    try:
                        txt = rtf.to_text(rtf.parse(v)).strip()
                    except Exception:  # noqa: BLE001
                        txt = ""
                    break
            if not txt:
                for k, v in sorted(streams.items()):
                    if len(v) >= 2 and v[1:2] == b"\0":
                        t = v.decode("utf-16-le", "replace").split("\0", 1)[0].strip()
                        if t:
                            txt = t
                            break
            if not txt and raw_rtf is None:
                continue
            ct, mt = ole.getctime([sid]), ole.getmtime([sid])
            cts = ct.replace(tzinfo=_dt.timezone.utc).timestamp() if ct else None
            mts = mt.replace(tzinfo=_dt.timezone.utc).timestamp() if mt else None
            first = (txt.split("\n", 1)[0] or "(empty note)")[:120]
            arts.append(art("document.note", cts or mts, f"Sticky note: {first}",
                            {"application": "Sticky Notes (Windows 7/8)", "kind": "sticky_note", "note_id": sid,
                             "text": clip(txt), "created": iso(cts), "modified": iso(mts), "user": user,
                             "streams": sorted(streams), "ts_basis": "OLE storage created time (UTC)" if cts else
                             ("OLE storage modified time (UTC)" if mts else None)},
                            f"snt:{name}:{sid}", "sticky_notes"))
            lines.append(f"--- Sticky note created {iso(cts) or '?'} modified {iso(mts) or '?'} ---\n{txt}")
    finally:
        ole.close()
    return result(arts, "\n\n".join(lines), {"document_artifact": "sticky_notes_snt", "notes": len(arts)},
                  note="Legacy Sticky Notes (StickyNotes.snt, OLE): note RTF converted to text; times are the OLE "
                       "storage times (UTC).")
