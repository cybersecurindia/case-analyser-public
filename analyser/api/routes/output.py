"""Verify, export, export download, report, audit log."""
from __future__ import annotations

import os
import re

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from .. import jobs
from ..report import build_report
from ..search import QueryError, matching_ids
from ..state import actor_of, state_of
from ..util import int_list, iso, jloads
from .review import _existing, _expand_family

router = APIRouter()
MAX_EXPORT = 500000


@router.post("/cases/{c}/verify")
def verify(c: str, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        job_id = case.job_create("verify", {})
        path = case.path
    st.start_job_thread(path, job_id, jobs.run_verify, path, job_id, actor_of(request))
    return {"job_id": job_id}


@router.post("/cases/{c}/export")
def export(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    fmt = body.get("format") or "zip"
    if fmt != "zip":
        raise HTTPException(400, f"Unsupported export format: {fmt}")
    if body.get("item_ids") is None and not isinstance(body.get("search"), dict) and body.get("tag_id") is None:
        raise HTTPException(400, "Provide item_ids, search or tag_id")
    with st.ro(c) as case:
        con = case.db
        ids = int_list(body.get("item_ids"))
        if isinstance(body.get("search"), dict):
            try:
                ids += matching_ids(con, body["search"], limit=MAX_EXPORT)
            except QueryError as e:
                raise HTTPException(400, str(e))
        if body.get("tag_id") is not None:
            ids += [r[0] for r in con.execute("SELECT item_id FROM item_tags WHERE tag_id=?", (int(body["tag_id"]),))]
        if body.get("include_family"):
            ids = _expand_family(con, ids)
        ids = _existing(con, sorted(set(ids)))[:MAX_EXPORT]
        path = case.path
    if not ids:
        raise HTTPException(400, "Nothing to export: no matching items")
    include_natives = bool(body.get("include_natives", True))
    with st.rw(path=path) as case:
        job_id = case.job_create("export", {"count": len(ids), "include_natives": include_natives,
                                            "include_family": bool(body.get("include_family")),
                                            "tag_id": body.get("tag_id"), "format": "zip"})
    st.start_job_thread(path, job_id, jobs.run_export, path, job_id, ids, include_natives, actor_of(request))
    return {"job_id": job_id}


_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")


@router.get("/cases/{c}/exports/{name}")
def export_download(c: str, name: str, request: Request):
    st = state_of(request)
    path = st.case_path(c)
    if not _NAME_RE.match(name) or ".." in name:
        raise HTTPException(404, "Export not found")
    f = os.path.join(path, "exports", name)
    if not os.path.isfile(f):
        raise HTTPException(404, "Export not found")
    st.audit(path, "export.download", actor_of(request), name)
    return FileResponse(f, filename=name, media_type="application/zip" if name.endswith(".zip")
                        else "application/octet-stream")


@router.post("/cases/{c}/report")
def report(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    body = body or {}
    with st.ro(c) as case:
        tag_id = body.get("tag_id")
        if tag_id is not None and not case.db.execute("SELECT 1 FROM tags WHERE id=?", (int(tag_id),)).fetchone():
            raise HTTPException(404, f"Tag not found: {tag_id}")
        html = build_report(case.db, title=body.get("title"), tag_id=int(tag_id) if tag_id is not None else None,
                            actor=actor_of(request))
        st.audit(case.path, "report", actor_of(request), None, {"tag_id": tag_id, "title": body.get("title")})
    return HTMLResponse(html)


@router.get("/cases/{c}/audit")
def audit(c: str, request: Request, page: int = 1, page_size: int = 100, action: str | None = None):
    page, page_size = max(1, page), min(1000, max(1, page_size))
    st = state_of(request)
    st.audit_flush(timeout=1.0)
    w, p = "", []
    if action:
        w, p = "WHERE action LIKE ?", [action.rstrip("*") + "%"]
    with st.ro(c) as case:
        total = case.db.execute(f"SELECT COUNT(*) FROM audit {w}", p).fetchone()[0]
        rows = case.db.execute(f"SELECT id, at, actor, action, target, detail FROM audit {w} ORDER BY id DESC "
                               f"LIMIT ? OFFSET ?", (*p, page_size, (page - 1) * page_size)).fetchall()
        return {"total": total, "items": [{"id": r[0], "at": iso(r[1]), "actor": r[2], "action": r[3],
                                           "target": r[4], "detail": jloads(r[5], r[5])} for r in rows]}
