"""Desktop (Case Examiner) helpers: write a native item or an HTML report straight to a path the examiner
chose in the native Save dialog. The UI runs inside a pywebview window, where browser downloads are not
available, and natives live in the case store (CAS) rather than as plain files the shell could copy."""
from __future__ import annotations

import hashlib
import os
import tempfile
from typing import Iterable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import content as cm
from ..report import build_report
from ..state import actor_of, state_of
from .items import _item

router = APIRouter()


class SaveIn(BaseModel):
    dst: str


class ReportSaveIn(BaseModel):
    dst: str
    tag_id: int | None = None
    title: str | None = None


def _check_dst(dst: str, case_path: str) -> str:
    """Absolute file path whose folder exists; never inside the case folder (except its exports/)."""
    dst = (dst or "").strip()
    if not dst or not os.path.isabs(dst):
        raise HTTPException(400, "Destination must be an absolute file path")
    p = os.path.abspath(dst)
    if os.path.isdir(p):
        raise HTTPException(400, f"Destination is a folder: {p}")
    parent = os.path.dirname(p)
    if not os.path.isdir(parent):
        raise HTTPException(400, f"Folder does not exist: {parent}")
    case_dir = os.path.normcase(os.path.abspath(case_path)).rstrip("\\/") + os.sep
    exports = case_dir + "exports" + os.sep
    np = os.path.normcase(p)
    if np.startswith(case_dir) and not np.startswith(exports):
        raise HTTPException(400, "Choose a location outside the case folder")
    return p


def _write_atomic(dst: str, chunks: Iterable[bytes]) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    fd, tmp = tempfile.mkstemp(prefix=".ca-", suffix=".part", dir=os.path.dirname(dst))
    try:
        with os.fdopen(fd, "wb") as f:
            for b in chunks:
                f.write(b)
                h.update(b)
                n += len(b)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return n, h.hexdigest()


@router.post("/cases/{c}/items/{iid}/save")
def save_native(c: str, iid: int, body: SaveIn, request: Request):
    """Copy the native of an item to `dst` (verified against the stored SHA-256; audited as item.export)."""
    st = state_of(request)
    with st.ro(c) as case:
        r = _item(case.db, iid)
        src = cm.require(case, r)
        case_path = case.path
        name, sha = r["name"], r["sha256"]
    dst = _check_dst(body.dst, case_path)
    try:
        n, digest = _write_atomic(dst, cm.iter_range(case_path, src, 0, src[2]))
    except OSError as e:
        raise HTTPException(500, f"Could not write {dst}: {e}")
    verified = (digest == sha) if sha else None
    st.audit(case_path, "item.export", actor_of(request), iid,
             {"name": name, "sha256": sha, "bytes": n, "dst": dst, "verified": verified})
    return {"path": dst, "bytes": n, "sha256": digest, "verified": verified}


@router.post("/cases/{c}/report/save")
def save_report(c: str, body: ReportSaveIn, request: Request):
    """Generate the HTML case report (same as POST /report) and write it to `dst`."""
    st = state_of(request)
    with st.ro(c) as case:
        if body.tag_id is not None and not case.db.execute("SELECT 1 FROM tags WHERE id=?", (body.tag_id,)).fetchone():
            raise HTTPException(404, f"Tag not found: {body.tag_id}")
        html = build_report(case.db, title=body.title, tag_id=body.tag_id, actor=actor_of(request))
        case_path = case.path
    dst = _check_dst(body.dst, case_path)
    try:
        n, digest = _write_atomic(dst, [html.encode("utf-8")])
    except OSError as e:
        raise HTTPException(500, f"Could not write {dst}: {e}")
    st.audit(case_path, "report", actor_of(request), None,
             {"tag_id": body.tag_id, "title": body.title, "dst": dst, "sha256": digest})
    return {"path": dst, "bytes": n, "sha256": digest}
