"""File carving of disk images - API (analyser/ingest/carve_ingest.py, analyser/image/carve/).

  POST /api/cases/{c}/evidence/{id}/carve   {types?, keep_invalid?, text?, alignment?, sqlite_live?}
                                            queue a carve job (an ingest job with params.carve; existing items are
                                            kept, carved files are added under ev{N}:/{volume}/[Carved]/ and
                                            processed like any other item). Profile 'full_carve' carves during
                                            the first processing run.
  GET  /api/cases/{c}/evidence/{id}/carve   carving summary of the evidence + the latest carve job
"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of

router = APIRouter()


class CarveIn(BaseModel):
    types: list[str] | None = None        # jpeg png gif pdf zip ole sqlite eml text (default: all but text)
    keep_invalid: bool = False
    text: bool = False                    # plain-text runs (size-capped)
    alignment: int | None = None          # 512 (default), 4096, or 1 (anywhere; slower, more false hits)
    sqlite_live: bool = True              # also recover deleted records of live (allocated) SQLite databases


def _require_image(con, ev_id: int):
    if con.execute("SELECT 1 FROM evidence WHERE id=?", (ev_id,)).fetchone() is None:
        raise HTTPException(404, f"Evidence not found: {ev_id}")
    try:
        r = con.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone()
    except Exception:  # noqa: BLE001
        r = None
    if r is None:
        raise HTTPException(400, f"Evidence {ev_id} is not a disk image")
    try:
        return json.loads(r[0] or "{}") or {}
    except (TypeError, ValueError):
        return {}


def _carve_job(con, ev_id: int):
    r = con.execute("SELECT id, status, message, done, total, phase FROM jobs WHERE kind='ingest' AND "
                    "json_extract(params, '$.evidence_id')=? AND json_extract(params, '$.carve') IS NOT NULL "
                    "ORDER BY id DESC LIMIT 1", (ev_id,)).fetchone()
    return ({"id": r[0], "status": r[1], "message": r[2], "done": r[3] or 0, "total": r[4] or 0, "phase": r[5]}
            if r else None)


@router.get("/cases/{c}/evidence/{ev_id}/carve")
def get_carve(c: str, ev_id: int, request: Request):
    with state_of(request).ro(c) as case:
        notes = _require_image(case.db, ev_id)
        n = case.db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND json_extract(meta, '$.carved') "
                            "IS NOT NULL", (ev_id,)).fetchone()[0]
        return {"evidence_id": ev_id, "summary": notes.get("carve"), "carved_items": n, "job": _carve_job(case.db, ev_id)}


@router.post("/cases/{c}/evidence/{ev_id}/carve")
def start_carve(c: str, ev_id: int, request: Request, body: CarveIn | None = None):
    from analyser.api.routes.cases import job_out, spawn_ingest
    from analyser.api.state import pid_alive
    from analyser.ingest.carve_ingest import create_carve_job
    body = body or CarveIn()
    opts = {k: v for k, v in body.model_dump().items() if v is not None}
    st = state_of(request)
    with st.rw(c) as case:
        _require_image(case.db, ev_id)
        try:
            job_id = create_carve_job(case, ev_id, actor_of(request), opts, commit=False)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        busy = [x["pid"] for x in case.db.execute(
            "SELECT pid FROM jobs WHERE kind='ingest' AND id<>? AND pid IS NOT NULL AND status IN ('running','queued')",
            (job_id,))]
        case_path = case.path
    if not any(pid_alive(p) for p in busy):        # else the running ingest process drains the queue
        try:
            pid = spawn_ingest(case_path, job_id)
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, job_id))
        except Exception as e:  # noqa: BLE001
            with st.rw(path=case_path) as case:
                case.job_update(job_id, status="failed", message=f"Could not start carving: {e}",
                                finished_at=time.time())
            raise HTTPException(500, f"Could not start carving: {e}")
    with st.ro(c) as case:
        return job_out(case.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
