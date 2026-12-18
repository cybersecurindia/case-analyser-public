"""File carving of disk images - API (analyser/ingest/carve_ingest.py, analyser/image/carve/).

  POST /api/cases/{c}/evidence/{id}/carve   {types?, keep_invalid?, text?, alignment?, sqlite_live?}
                                            queue a carve job (an ingest job with params.carve; existing items are
                                            kept, carved files are added under ev{N}:/{volume}/[Carved files]/ and
                                            processed like any other item). Profile 'full_carve' carves during
                                            the first processing run.
  GET  /api/cases/{c}/evidence/{id}/carve   carving summary of the evidence + the latest carve job
  GET  /api/carve/types                     every carvable type {type, label, group, default} (+ groups) - the UI
                                            picker is built from this, so new carver modules appear automatically
  GET  /api/carve/signatures                global user-defined signature library {signatures, sha256}
  PUT  /api/carve/signatures                {signatures: [...]} replace the global library (validated)
  GET  /api/cases/{c}/carve/signatures      {case: [...], global: [...], effective: [...], sha256}
  PUT  /api/cases/{c}/carve/signatures      {signatures: [...]} replace the case library (validated)
  POST /api/carve/signatures/validate       {signatures | text} -> {signatures, errors} (JSON or CSV text)
  GET  /api/carve/signatures/export?scope=global|case&case=&format=json|csv
"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of

router = APIRouter()


class CarveIn(BaseModel):
    types: list[str] | None = None        # see GET /api/carve/types (default: the default set)
    keep_invalid: bool = False
    text: bool = False                    # plain-text runs (size-capped)
    alignment: int | None = None          # 512 (default), 4096, or 1 (anywhere; slower, more false hits)
    sqlite_live: bool = True              # also recover deleted records of live (allocated) SQLite databases
    scope: str | None = None              # 'unallocated' (default) | 'volume' (whole volume)
    skip_allocated: bool | None = None    # whole volume: ignore headers inside allocated files (default on)
    carve_slack: bool | None = None       # file slack: objects + text fragments (default on)
    slack_strings: bool | None = None
    fragments: bool | None = None         # bifragment JPEG reassembly (default on)
    i30_slack: bool | None = None         # NTFS $I30 index slack names (default on)
    duplicates: str | None = None         # 'mark' (default: keep, marked duplicate of <item>) | 'skip'
    min_sizes: dict[str, int] | None = None
    max_sizes: dict[str, int] | None = None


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
    if opts.get("scope") not in (None, "unallocated", "volume"):
        raise HTTPException(400, "scope must be 'unallocated' or 'volume'")
    if opts.get("duplicates") not in (None, "mark", "skip"):
        raise HTTPException(400, "duplicates must be 'mark' or 'skip'")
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


# ---------------------------------------------------------------------------------------------- types / signatures
@router.get("/carve/types")
def carve_types():
    from analyser.image.carve import type_catalogue
    from analyser.image.carve.usersigs import END_MODES, GROUPS
    cat = type_catalogue()
    return {**cat, "signature_groups": list(GROUPS), "end_modes": list(END_MODES),
            "options": {"scope": ["unallocated", "volume"], "duplicates": ["mark", "skip"], "alignment": [512, 4096, 1]}}


class SigsIn(BaseModel):
    signatures: list[dict] | None = None
    text: str | None = None


def _sigs_of(body: SigsIn) -> tuple[list, list]:
    from analyser.image.carve import usersigs as U
    raw = body.signatures
    if raw is None and body.text is not None:
        try:
            raw = U.parse_text(body.text)
        except (ValueError, json.JSONDecodeError) as e:
            return [], [f"could not read the file: {e}"]
    return U.validate_list(raw or [])


@router.post("/carve/signatures/validate")
def validate_sigs(body: SigsIn):
    sigs, errs = _sigs_of(body)
    return {"signatures": sigs, "errors": errs}


@router.get("/carve/signatures")
def get_global_sigs():
    from analyser.image.carve import usersigs as U
    sigs = U.load_global()
    return {"signatures": sigs, "sha256": U.library_digest(sigs)}


@router.put("/carve/signatures")
def put_global_sigs(body: SigsIn, request: Request):
    from analyser.image.carve import usersigs as U
    sigs, errs = _sigs_of(body)
    if errs:
        raise HTTPException(400, "; ".join(errs[:20]))
    doc = U.save_global(sigs)
    return {"signatures": doc["signatures"], "sha256": doc["sha256"]}


@router.get("/cases/{c}/carve/signatures")
def get_case_sigs(c: str, request: Request):
    from analyser.image.carve import usersigs as U
    with state_of(request).ro(c) as case:
        path = case.path
    cs, gs = U.load_case(path), U.load_global()
    eff = [{k: v for k, v in x.items() if k != "scope"} for x in U.effective(path)]
    return {"case": cs, "global": gs, "effective": U.effective(path), "sha256": U.library_digest(eff) if eff else None}


@router.put("/cases/{c}/carve/signatures")
def put_case_sigs(c: str, body: SigsIn, request: Request):
    from analyser.image.carve import usersigs as U
    sigs, errs = _sigs_of(body)
    if errs:
        raise HTTPException(400, "; ".join(errs[:20]))
    with state_of(request).rw(c) as case:
        doc = U.save_case(case.path, sigs)
        case.audit("image.carve.signatures", actor=actor_of(request), target="case",
                   detail={"count": len(sigs), "sha256": doc["sha256"]})
    return {"signatures": doc["signatures"], "sha256": doc["sha256"]}


@router.get("/carve/signatures/export")
def export_sigs(request: Request, scope: str = "global", case: str | None = None, format: str = "json"):
    from fastapi.responses import Response
    from analyser.image.carve import usersigs as U
    if scope == "case":
        if not case:
            raise HTTPException(400, "case is required for scope=case")
        with state_of(request).ro(case) as cs:
            sigs = U.load_case(cs.path)
    else:
        sigs = U.load_global()
    if format == "csv":
        return Response(U.to_csv(sigs), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="carving_signatures_{scope}.csv"'})
    body = json.dumps({"version": 1, "signatures": sigs, "sha256": U.library_digest(sigs)}, indent=1)
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="carving_signatures_{scope}.json"'})
