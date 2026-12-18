"""Data export (docs/validation/data-export.md): copy case data out of the case in four layouts, with a manifest.

  POST /api/cases/{c}/data-export/plan        request -> plan summary (counts per category / status, bytes, files,
                                              app-data jobs, skipped with reasons, free space, warnings, 20 sample
                                              paths); nothing is written
  POST /api/cases/{c}/data-export/start       request -> {job_id, history_id}
  GET  /api/cases/{c}/data-export/jobs/{id}   job progress (+ history row)
  POST /api/cases/{c}/data-export/jobs/{id}/cancel
  POST /api/cases/{c}/data-export/jobs/{id}/resume   {password?} -> {job_id}   (interrupted / cancelled / failed)
  GET  /api/cases/{c}/data-export/history     past exports (title, mode, destination, counts, manifest SHA-256, by,
                                              at, status)
  GET  /api/cases/{c}/data-export/defaults?mode=   default options, modes, categories (for the dialog)

Request: {mode: tree|category|deleted|carved, scope, filters, options, output: {kind: folder|zip, dest, split_gb,
password}, title} - see request.py. Modes:
  tree      <Evidence>/<Partition>/<original path>; [Deleted]/, [Recovered by metadata carving]/, [Carved files]/,
            [File slack]/ and '<container> [expanded]/' folders mark what is not a live file
  category  <Group>/<Category>/<name> (or the original sub-path); app data (chats, calls, ...) as CSV / XLSX / HTML
  deleted   Deleted/<Group>/<Category>/...; Deleted/Database records/<db>/<table>.csv|xlsx
  carved    Carved/<Group>/<Category>/<TYPE>/Carved_<sector>[_<byte>].<ext>; [File slack]/, [Partial]/
Overwritten deleted files are never exported as content (manifest-only rows). Every written file is hashed while
written and re-hashed from the written copy (folder) or read back from the ZIP, and compared with the case hash.

Edition / read-only: allowed in the reader edition and for read-only portable cases (the export is written outside
the case; only the job, history and audit rows are stored) - analyser/edition.py READ_ONLY_ALLOWED.
"""
from __future__ import annotations

import os
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, jloads

from .request import RequestError, default_options, normalise, public, request_hash

router = APIRouter()
ACTIVE = ("queued", "running")


def _req(body, need_dest: bool) -> dict:
    try:
        return normalise(body, need_dest=need_dest)
    except RequestError as e:
        raise HTTPException(400, str(e))


@router.get("/cases/{c}/data-export/defaults")
def defaults(c: str, request: Request, mode: str = "tree"):
    from analyser.core.categories import GROUPS

    from .request import MODES
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
    with state_of(request).ro(c) as case:
        evs = [{"id": r[0], "label": r[1]} for r in case.db.execute("SELECT id, label FROM evidence ORDER BY id")]
    return {"modes": list(MODES), "options": default_options(mode), "groups": [{"group": g, "categories": cs}
                                                                               for g, cs in GROUPS],
            "evidence": evs, "output": {"kind": "folder", "dest": None, "split_gb": None, "password": None},
            "split_gb_suggested": 4}


@router.post("/cases/{c}/data-export/plan")
def plan(c: str, request: Request, body: dict = Body(...)):
    from .plan import plan_summary
    from .writer import ExportError, check_dest, export_root_for
    req = _req(body, need_dest=False)
    st = state_of(request)
    with st.ro(c) as case:
        if req["output"].get("dest"):
            try:
                check_dest(case.db, case.path, req["output"]["dest"])
            except ExportError as e:
                raise HTTPException(400, str(e))
        try:
            out = plan_summary(case.db, case.path, req)
        except RequestError as e:
            raise HTTPException(400, str(e))
        finally:
            try:
                case.db.execute("DROP TABLE IF EXISTS temp.dx_scope")
            except Exception:  # noqa: BLE001
                pass
    out["request"] = public(req)
    if req["output"].get("dest"):
        out["export_root"] = export_root_for(req["output"]["dest"], req["title"])
    return out


@router.post("/cases/{c}/data-export/start")
def start(c: str, request: Request, body: dict = Body(...)):
    from .writer import ExportError, check_dest, run_job
    req = _req(body, need_dest=True)
    st = state_of(request)
    actor = actor_of(request)
    path = st.case_path(c)
    with st.ro(c) as case:
        try:
            check_dest(case.db, case.path, req["output"]["dest"])
        except ExportError as e:
            raise HTTPException(400, str(e))
    try:
        os.makedirs(req["output"]["dest"], exist_ok=True)
    except OSError as e:
        raise HTTPException(400, f"Cannot create the destination folder: {e}")
    if not os.access(req["output"]["dest"], os.W_OK):
        raise HTTPException(400, "The destination folder is not writable")
    with st.rw(path=path) as case:
        job_id = case.job_create("data_export", {"request": public(req)})
        cur = case.db.execute(
            "INSERT INTO data_exports(job_id, first_job_id, title, mode, dest, output_kind, encrypted, request, "
            "request_sha256, status, by_user, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, job_id, req["title"], req["mode"], req["output"]["dest"], req["output"]["kind"],
             1 if req["output"].get("password") else 0, _dumps(public(req)), request_hash(req), "queued", actor,
             time.time()))
        hid = cur.lastrowid
    st.start_job_thread(path, job_id, run_job, path, job_id, req, actor, None, hid)
    return {"job_id": job_id, "history_id": hid}


def _dumps(v) -> str:
    import json
    return json.dumps(v, sort_keys=True, default=str)


def _job_row(case, job_id: int):
    r = case.db.execute("SELECT * FROM jobs WHERE id=? AND kind='data_export'", (job_id,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Data export job not found: {job_id}")
    return r


def _hist(r) -> dict:
    d = dict(r)
    for k in ("request", "counts", "volumes"):
        d[k] = jloads(d.get(k), None)
    d["started_at"] = iso(d.get("started_at"))
    d["finished_at"] = iso(d.get("finished_at"))
    d["encrypted"] = bool(d.get("encrypted"))
    return d


@router.get("/cases/{c}/data-export/jobs/{job_id}")
def job(c: str, job_id: int, request: Request):
    from analyser.api.routes.cases import job_out
    with state_of(request).ro(c) as case:
        out = job_out(_job_row(case, job_id))
        h = case.db.execute("SELECT * FROM data_exports WHERE job_id=? OR first_job_id=? ORDER BY id DESC LIMIT 1",
                            (job_id, job_id)).fetchone()
        out["history"] = _hist(h) if h else None
        res = out.get("result") or {}
        root = res.get("export_root") or (h["export_root"] if h else None)
        out["resumable"] = out["status"] in ("failed", "cancelled") and bool(root) and os.path.isfile(
            os.path.join(root, ".dx_state.sqlite"))
        return out


@router.post("/cases/{c}/data-export/jobs/{job_id}/cancel")
def cancel(c: str, job_id: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        r = _job_row(case, job_id)
        if r["status"] in ACTIVE:
            case.db.execute("UPDATE jobs SET status='cancelled', message='Cancellation requested', finished_at=? "
                            "WHERE id=?", (time.time(), job_id))
            case.audit("job.cancel", actor=actor_of(request), target=str(job_id), detail={"kind": "data_export"})
        return {"job_id": job_id, "status": "cancelled" if r["status"] in ACTIVE else r["status"]}


@router.post("/cases/{c}/data-export/jobs/{job_id}/resume")
def resume(c: str, job_id: int, request: Request, body: dict = Body(default={})):
    from .writer import run_job
    st = state_of(request)
    actor = actor_of(request)
    path = st.case_path(c)
    body = body or {}
    with st.rw(path=path) as case:
        r = _job_row(case, job_id)
        if r["status"] in ACTIVE and (path, job_id) in st.live_jobs:
            raise HTTPException(409, "This export is still running")
        h = case.db.execute("SELECT * FROM data_exports WHERE job_id=? OR first_job_id=? ORDER BY id DESC LIMIT 1",
                            (job_id, job_id)).fetchone()
        if h is None or not h["export_root"]:
            raise HTTPException(409, "Nothing to resume: the export folder is not known")
        if h["status"] == "done":
            raise HTTPException(409, "This export has finished")
        root = h["export_root"]
        if not os.path.isfile(os.path.join(root, ".dx_state.sqlite")):
            raise HTTPException(409, f"Cannot resume: the export state file is missing in {root}")
        stored = jloads(h["request"], {}) or {}
        if stored.get("output", {}).get("encrypted") and not body.get("password"):
            raise HTTPException(400, "This export is AES-encrypted: give the ZIP password again to resume")
        stored.setdefault("output", {})
        stored["output"].pop("encrypted", None)
        stored["output"]["password"] = body.get("password") if stored["output"].get("kind") == "zip" else None
        req = _req(stored, need_dest=True)
        if request_hash(req) != h["request_sha256"]:
            raise HTTPException(409, "The stored request does not match this export (or the password changed the "
                                     "encryption setting)")
        if r["status"] in ACTIVE:      # orphaned (server restarted) - mark it
            case.db.execute("UPDATE jobs SET status='failed', message='interrupted', finished_at=? WHERE id=?",
                            (time.time(), job_id))
        new = case.job_create("data_export", {"request": public(req), "resume_of": job_id})
        case.db.execute("UPDATE data_exports SET job_id=?, resumes=resumes+1, status='queued' WHERE id=?",
                        (new, h["id"]))
        hid = h["id"]
    st.start_job_thread(path, new, run_job, path, new, req, actor, root, hid)
    return {"job_id": new, "history_id": hid, "resume_of": job_id}


@router.get("/cases/{c}/data-export/history")
def history(c: str, request: Request, limit: int = 200):
    with state_of(request).ro(c) as case:
        try:
            rows = case.db.execute("SELECT * FROM data_exports ORDER BY id DESC LIMIT ?",
                                   (max(1, min(limit, 2000)),)).fetchall()
        except Exception:  # noqa: BLE001 - table not created yet (read-only case of an older version)
            rows = []
        jobs = {}
        ids = [r["job_id"] for r in rows if r["status"] in ACTIVE and r["job_id"]]
        if ids:
            from analyser.api.util import qmarks
            jobs = {r[0]: (r[1], r[2]) for r in case.db.execute(
                f"SELECT id, status, message FROM jobs WHERE id IN ({qmarks(len(ids))})", ids)}
        out = []
        for r in rows:
            d = _hist(r)
            js = jobs.get(r["job_id"])
            if js and js[0] not in ACTIVE:          # job ended without updating the row (server restart)
                d["status"], d["message"] = js[0], d.get("message") or js[1]
            out.append(d)
        return {"items": out}
