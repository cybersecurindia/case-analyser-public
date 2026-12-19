"""Document artifacts (docs/validation/document-artifacts.md): notes, unsaved buffers, recovered Office documents,
recent-document lists and cloud-document caches.

  sticky.py      Microsoft Sticky Notes: plum.sqlite (Win10/11), StickyNotes.snt (Win7/8)
  notepad.py     Windows 11 Notepad TabState / WindowState (unsaved buffers); Notepad++ session.xml, config.xml
                 history and backup\\ (unsaved buffers)
  office.py      Office owner files (~$), AutoRecover (.asd / .wbk / .xar) + UnsavedFiles, OfficeFileCache (ODFC),
                 LibreOffice / OpenOffice registrymodifications.xcu
  gdocs.py       Google Docs offline (Chromium IndexedDB LevelDB, best effort), Google Drive for desktop metadata
  (registry lists - WordPad / Paint / Acrobat / Foxit / Office Reading Locations - are in parsers/windows/docmru.py)

``candidate`` is a cheap name / path pre-filter (no I/O); ``run`` returns an analyse-result dict or None (the item is
then handled exactly as before). Called first from parsers/windows/__init__.run (the per-item OS-artifact hook).
"""
from __future__ import annotations

from typing import Optional

from ._common import base

SQLITE = b"SQLite format 3\x00"


def _path(opts) -> str:
    return (getattr(opts, "logical_path", None) or "").replace("\\", "/")


def candidate(name: str, ti, opts) -> bool:
    from . import gdocs, notepad, office
    low = base(name).lower()
    plow = _path(opts).lower()
    if low in ("plum.sqlite", "registrymodifications.xcu") or low.endswith(".snt") or low.startswith("~$"):
        return True
    if gdocs.is_drivefs_name(low) or office.recover_kind(low, plow) or office.is_odfc(low, plow):
        return True
    if notepad.GUID_BIN.match(low) or "/tabstate/" in plow or "/windowstate/" in plow or "/notepad++/" in plow:
        return True
    return bool(gdocs.DOCS_PATH.search(plow)) and low.endswith((".log", ".ldb", ".sst"))


def run(opener, name: str, size: int, ti, opts, head: bytes) -> Optional[dict]:
    from ..os_common import read_all
    from . import gdocs, notepad, office, sticky
    nm = base(name)
    low = nm.lower()
    path = _path(opts)
    plow = path.lower()
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    max_text = int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000)
    r = None
    if head[:16] == SQLITE:
        if low == "plum.sqlite" or gdocs.is_drivefs_name(low):
            r = _sqlite(opener, nm, low, path, size, limit, opts)
    elif sticky.is_snt(low, head):
        r = sticky.parse_snt(opener, nm, path, limit)
    elif notepad.is_tabstate(low, plow, head):
        r = notepad.tabstate(read_all(opener, 256 * 1024 * 1024), nm, path)
    elif notepad.is_npp(low, plow):
        k = notepad.is_npp(low, plow)
        data = read_all(opener, 256 * 1024 * 1024)
        r = notepad.npp_backup(data, nm, path) if k == "backup" else notepad.npp_session(data, nm, path, k)
    elif office.is_owner_file(low, size, head):
        r = office.owner_file(read_all(opener, 4096), nm, path)
    elif office.recover_kind(low, plow) and (head[:8] == office.OLE or head[:2] == b"PK"):
        r = office.recovered(opener, nm, size, opts, head, office.recover_kind(low, plow), path)
    elif office.is_odfc(low, plow):
        r = office.odfc(read_all(opener, 256 * 1024 * 1024), nm, path)
    elif office.is_xcu(low) and b"<oor:items" in head[:4096]:
        r = office.xcu(read_all(opener, 256 * 1024 * 1024), nm, path)
    elif gdocs.DOCS_PATH.search(plow):
        r = gdocs.indexeddb(read_all(opener, 512 * 1024 * 1024), nm, path, limit)
    if r is None:
        return None
    if r.get("text") and len(r["text"]) > max_text:
        r["text"] = r["text"][:max_text]
        r.setdefault("meta", {})["text_truncated"] = True
    r.setdefault("meta", {}).setdefault("os_artifact", "document")
    return r


def _sqlite(opener, nm: str, low: str, path: str, size: int, limit: int, opts) -> Optional[dict]:
    from ..os_common import sqlite_conn, tables, with_generic
    from . import gdocs, sticky
    with sqlite_conn(opener, opts) as conn:
        t = tables(conn)
        if low == "plum.sqlite" and sticky.is_plum(t):
            r = sticky.parse_plum(conn, nm, path, limit)
        elif gdocs.is_drivefs_name(low):
            r = gdocs.drivefs(conn, nm, path, limit)
        else:
            r = None
    return with_generic(opener, size, opts, nm, r) if r else None

