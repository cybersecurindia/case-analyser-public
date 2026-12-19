"""Documents activity (docs/validation/document-artifacts.md): one read-only list of recent / opened documents across
applications, unsaved buffers, recovered documents and notes.

  GET /api/cases/{c}/documents/activity   q, source, app, unsaved (bool), evidence_id, sort (-ts | ts), page, page_size

Sources (artifact types written by the parsers; nothing is re-parsed here):
  document.*        analyser/extract/parsers/documents + parsers/windows/docmru.py (Sticky Notes, Notepad / Notepad++
                    unsaved buffers, Office AutoRecover / UnsavedFiles / owner files, WordPad, Paint, Acrobat, Foxit,
                    LibreOffice, Office Reading Locations, Google Docs offline / Drive for desktop)
  win.mru           Office File / Place MRU, Trusted Documents, RecentDocs, Open/Save dialogs (registry)
  win.lnk           shortcut files whose target is a document (incl. the Office 'Recent' folder)
  win.jumplist      Jump List entries whose target is a document
  user.recent_item  macOS recent items (shared file lists)
  note              Apple Notes (iOS / macOS NoteStore)
Each row names its source artifact (artifact_id, item, evidence) so the examiner can open the record it came from;
'ts_basis' says what the time means. Times without a zone stay as recorded (*_local fields), never silently UTC.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import state_of

router = APIRouter()

DOC_EXTS = ("doc", "docx", "docm", "dot", "dotx", "rtf", "odt", "ott", "xls", "xlsx", "xlsm", "xlsb", "csv", "ods",
            "ppt", "pptx", "pptm", "pps", "ppsx", "odp", "pdf", "txt", "md", "hwp", "hwpx", "pages", "numbers", "key",
            "one", "vsd", "vsdx", "xps", "epub", "wpd", "wps")
SOURCES = {
    "Notes": ["document.note", "note"],
    "Unsaved / recovered": ["document.unsaved"],
    "Recent documents": ["document.recent"],
    "Owner files": ["document.owner_file"],
    "Cloud documents": ["document.cloud"],
    "Office / registry MRU": ["win.mru"],
    "LNK": ["win.lnk"],
    "Jump List": ["win.jumplist"],
    "macOS recent items": ["user.recent_item"],
}
LABEL_OF = {t: s for s, ts in SOURCES.items() for t in ts}
MRU_KINDS = ("OfficeMRU", "TrustRecords", "RecentDocs", "OpenSaveMRU", "OpenSavePidlMRU", "LastVisitedMRU")
MAX_PAGE = 1000
COLS = "a.id, a.item_id, a.type, a.ts, a.title, a.data, i.name, i.evidence_id, i.vpath"


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _iso(ts):
    if ts is None:
        return None
    import datetime as _dt
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _scope(types: list[str]) -> tuple[str, list]:
    """WHERE clause: the selected types; LNK / Jump List limited to document targets; MRU limited to file kinds."""
    parts, params = [], []
    plain = [t for t in types if t not in ("win.lnk", "win.jumplist", "win.mru")]
    if plain:
        parts.append("a.type IN (%s)" % ",".join("?" * len(plain)))
        params += plain
    lj = [t for t in types if t in ("win.lnk", "win.jumplist")]
    if lj:
        ext = " OR ".join("lower(json_extract(a.data, '$.target_path')) LIKE ?" for _ in DOC_EXTS)
        parts.append("(a.type IN (%s) AND (%s))" % (",".join("?" * len(lj)), ext))
        params += lj + [f"%.{e}" for e in DOC_EXTS]
    if "win.mru" in types:
        parts.append("(a.type = 'win.mru' AND json_extract(a.data, '$.kind') IN (%s))" % ",".join("?" * len(MRU_KINDS)))
        params += list(MRU_KINDS)
    return "(" + " OR ".join(parts) + ")", params


def _app(t: str, d: dict, vpath: str) -> str:
    if d.get("application"):
        return str(d["application"])
    if t == "win.mru":
        return {"RecentDocs": "Windows Explorer", "TrustRecords": "Microsoft Office"}.get(d.get("kind"), "Windows")
    if t == "win.lnk":
        tp = (d.get("lnk_path") or vpath or "").lower()
        return "Microsoft Office (Recent folder)" if "/office/recent/" in tp.replace("\\", "/") else "Windows (LNK)"
    if t == "note":
        return "Apple Notes"
    if t == "user.recent_item":
        return "macOS"
    return ""


def _row(r) -> dict:
    aid, iid, t, ts, title, data, iname, ev, vpath = r
    d = _d(data)
    path = (d.get("path") or d.get("file_path") or d.get("target_path") or d.get("target") or d.get("name") or
            d.get("title") or d.get("document_name") or d.get("original_name") or "")
    text = d.get("text") or d.get("recovered_text") or ""
    unsaved = t == "document.unsaved"
    local = {k: d[k] for k in ("time_local", "last_read_local", "backup_time_local", "date_recorded") if d.get(k)}
    return {"artifact_id": aid, "item_id": iid, "type": t, "source": LABEL_OF.get(t, t), "app": _app(t, d, vpath),
            "kind": d.get("kind"), "path": str(path), "title": title, "ts": _iso(ts), "ts_basis": d.get("ts_basis"),
            "local_times": local or None, "label": d.get("label") if unsaved else None, "unsaved": unsaved,
            "deleted": bool(d.get("deleted")) or None, "user": d.get("user") or d.get("user_name"),
            "preview": (str(text)[:300] or None), "item_name": iname, "evidence_id": ev, "vpath": vpath}


@router.get("/cases/{c}/documents/activity")
def get_activity(c: str, request: Request, q: str | None = None, source: str | None = None, app: str | None = None,
                 unsaved: bool = False, evidence_id: int | None = None, sort: str = "-ts", page: int = 1,
                 page_size: int = 200):
    page, page_size = max(1, page or 1), min(MAX_PAGE, max(1, page_size or 200))
    if source and source not in SOURCES:
        raise HTTPException(400, f"unknown source: {source}")
    types = ["document.unsaved"] if unsaved else (SOURCES[source] if source else [t for v in SOURCES.values()
                                                                                   for t in v])
    where, params = _scope(types)
    if evidence_id is not None:
        where += " AND i.evidence_id = ?"
        params.append(evidence_id)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where += " AND (a.title LIKE ? ESCAPE '\\' OR a.data LIKE ? ESCAPE '\\')"
        params += [like, like]
    if app:
        like = "%" + app.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where += " AND json_extract(a.data, '$.application') LIKE ? ESCAPE '\\'"
        params.append(like)
    order = "a.ts IS NULL, a.ts DESC" if sort != "ts" else "a.ts IS NULL, a.ts"
    with state_of(request).ro(c) as case:
        con = case.db
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where}",
                            params).fetchone()[0]
        rows = con.execute(f"SELECT {COLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where} "
                           f"ORDER BY {order}, a.id LIMIT ? OFFSET ?",
                           params + [page_size, (page - 1) * page_size]).fetchall()
        aw, ap = _scope([t for v in SOURCES.values() for t in v])
        if evidence_id is not None:
            aw += " AND i.evidence_id = ?"
            ap.append(evidence_id)
        counts: dict = {}
        for t, n in con.execute(f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id "
                                f"WHERE {aw} GROUP BY 1", ap):
            counts[LABEL_OF.get(t, t)] = counts.get(LABEL_OF.get(t, t), 0) + n
    return {"rows": [_row(r) for r in rows], "total": total, "page": page, "page_size": page_size,
            "facets": {"source": [{"value": k, "count": counts[k]} for k in SOURCES if counts.get(k)]},
            "note": "Recent / opened documents, unsaved buffers, recovered documents and notes from the parsed "
                    "artifacts. Each row links to its source record; 'ts_basis' says what the time means. LNK / "
                    "Jump List rows are limited to document targets."}

