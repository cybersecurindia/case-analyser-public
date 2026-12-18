"""Cases, evidence, jobs, browse tree, categories."""
from __future__ import annotations

import os
import subprocess
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser import runtime
from analyser.core.case import Case, list_cases
from analyser.core.categories import GROUPS
from analyser.edition import LICENCE_MESSAGE, case_flags, licence_ok

from ..insights import overview
from ..state import actor_of, pid_alive, state_of
from ..util import chunks, iso, jloads, qmarks

router = APIRouter()
ACTIVE = ("queued", "running")


def job_out(r) -> dict:
    return {"id": r["id"], "kind": r["kind"], "status": r["status"], "phase": r["phase"], "done": r["done"] or 0,
            "total": r["total"] or 0, "message": r["message"], "params": jloads(r["params"], {}) or {},
            "result": jloads(r["result"]), "started_at": iso(r["started_at"]), "finished_at": iso(r["finished_at"])}


def case_summary(c: Case, cid: str | None = None) -> dict:
    info = c.info()
    n, b = c.db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0").fetchone()
    return {"id": cid or c.id, "path": c.path, "name": info.get("name", c.id), "description": info.get("description", ""),
            "examiner": info.get("examiner", ""), "created_at": iso(info.get("created_at")), "items": n, "bytes": b,
            **case_flags(c.db)}   # read_only, portable_of, self_contained (analyser/edition.py)


@router.get("/cases")
def get_cases(request: Request):
    st = state_of(request)
    out = []
    for c in list_cases(st.workspace):
        d = {k: c.get(k) for k in ("id", "name", "description", "examiner", "items", "bytes")}
        d["created_at"] = iso(c.get("created_at"))
        if c.get("error"):
            d["error"] = c["error"]
        d["path"] = c.get("path")
        if not c.get("error"):
            try:
                cc = Case(c["path"], readonly=True)
                try:
                    d.update(case_flags(cc.db))
                finally:
                    cc.close()
            except Exception:  # noqa: BLE001
                pass
        out.append(d)
    for cid, path in list(st.registered.items()):
        try:
            c = Case(path, readonly=True)
            try:
                out.append(case_summary(c, cid))
            finally:
                c.close()
        except Exception as e:  # noqa: BLE001
            out.append({"id": cid, "name": os.path.basename(path), "path": path, "error": str(e)})
    out.sort(key=lambda d: d.get("created_at") or "", reverse=True)
    return out


class CaseIn(BaseModel):
    name: str
    description: str | None = ""
    examiner: str | None = ""
    location: str | None = None   # parent folder to create the case in (default: workspace)


class OpenIn(BaseModel):
    path: str                     # a .case folder, or its case.db file


@router.post("/cases/open")
def open_case(body: OpenIn, request: Request):
    st = state_of(request)
    path = os.path.abspath(body.path)
    if os.path.basename(path).lower() == "case.db":
        path = os.path.dirname(path)
    cid = st.register(path)
    c = Case(path, readonly=True)
    try:
        return case_summary(c, cid)
    finally:
        c.close()


@router.post("/cases")
def create_case(body: CaseIn, request: Request):
    st = state_of(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Case name is required")
    parent = os.path.abspath(body.location) if body.location else st.workspace
    if body.location and not os.path.isdir(parent):
        raise HTTPException(400, f"Folder does not exist: {parent}")
    c = Case.create(parent, name, body.description or "", body.examiner or actor_of(request) or "")
    cid = st.register(c.path) if os.path.normcase(parent) != os.path.normcase(st.workspace) else None
    try:
        return case_summary(c, cid)
    finally:
        c.close()


def evidence_list(con) -> list[dict]:
    from analyser.features.images import evidence_kinds
    kinds = evidence_kinds(con)
    return [{"id": r["id"], "label": r["label"], "source_root": r["source_root"], "custodian": r["cust"],
             "added_at": iso(r["added_at"]), "status": r["status"], "item_count": r["item_count"] or 0,
             "total_bytes": r["total_bytes"] or 0, "manifest_sha256": r["manifest_sha256"],
             "kind": kinds.get(r["id"], "folder")}
            for r in con.execute("SELECT ev.*, c.name AS cust FROM evidence ev "
                                 "LEFT JOIN custodians c ON c.id = ev.custodian_id ORDER BY ev.id")]


@router.get("/cases/{c}")
def get_case(c: str, request: Request):
    with state_of(request).ro(c) as case:
        d = case_summary(case)
        d["evidence"] = evidence_list(case.db)
        d["running_jobs"] = [job_out(r) for r in case.db.execute(
            f"SELECT * FROM jobs WHERE status IN ({qmarks(len(ACTIVE))}) ORDER BY id DESC", ACTIVE)]
        return d


@router.get("/cases/{c}/overview")
def get_overview(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return overview(case.db)


# ------------------------------------------------------------------ evidence
class EvidenceIn(BaseModel):
    path: str
    kind: str | None = None          # 'folder' (default) | 'image' (disk image, docs/IMAGES.md)
    label: str | None = None
    custodian: str | None = None
    options: dict | None = None


def repo_root() -> str:
    return runtime.app_dir()


def spawn_ingest(case_path: str, job_id: int) -> int:
    """Start the ingest job as a detached process (source: `python -m analyser ingest-job`, frozen build:
    `<exe> --ingest-job`, see analyser/runtime.py). It keeps running when the window/server closes. Returns pid."""
    logs = os.path.join(case_path, "logs")
    os.makedirs(logs, exist_ok=True)
    log = open(os.path.join(logs, f"ingest-{job_id}.log"), "ab")
    try:
        p = runtime.popen_detached(runtime.ingest_command(case_path, job_id), cwd=repo_root(), env=runtime.child_env(),
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    finally:
        log.close()
    return p.pid


@router.post("/cases/{c}/evidence")
def add_evidence_ep(c: str, body: EvidenceIn, request: Request):
    if not licence_ok():          # licensing hook (analyser/edition.py) - ingest is a Case Processor function
        raise HTTPException(403, LICENCE_MESSAGE)
    st = state_of(request)
    path = os.path.abspath(os.path.expanduser((body.path or "").strip().strip('"')))
    if not body.path or not os.path.exists(path):
        raise HTTPException(400, f"Path not found: {body.path}")
    try:
        from analyser.ingest import add_evidence
    except ImportError as e:
        raise HTTPException(503, f"Ingest module unavailable: {e}")
    label = (body.label or "").strip() or os.path.basename(path.rstrip("\\/")) or path
    kind = (body.kind or (body.options or {}).get("kind") or "folder").lower()
    if kind == "mobile":     # mobile extraction: a single file, or an iTunes / Finder backup folder
        kind = "file" if os.path.isfile(path) and os.path.basename(path).lower() not in ("manifest.plist",
                                                                                           "info.xml") else "folder"
    if kind not in ("folder", "image", "file"):
        raise HTTPException(400, f"Unknown evidence kind: {body.kind}")
    if kind == "folder" and os.path.isfile(path):
        from analyser.ingest.file_evidence import mobile_folder_of
        if mobile_folder_of(path) is None:
            kind = "file"    # a file given as a folder: single-file evidence
    if kind == "file":
        from analyser.ingest.file_evidence import UNSUPPORTED_EXT, UNSUPPORTED_MESSAGE
        if not os.path.isfile(path):
            raise HTTPException(400, f"Evidence file not found: {body.path}")
        if os.path.splitext(path)[1].lower() in UNSUPPORTED_EXT:
            raise HTTPException(400, UNSUPPORTED_MESSAGE)
    if kind == "image":
        from analyser.ingest.image_ingest import engine_available
        if not os.path.isfile(path):
            raise HTTPException(400, f"Image file not found: {body.path}")
        ok, why = engine_available()
        if not ok:
            raise HTTPException(503, f"Disk-image support is not available: {why}")
    verify_jobs: list[int] = []
    with st.rw(c) as case:
        try:
            ev_id, job_id = add_evidence(case, path, label, (body.custodian or "").strip() or None,
                                         body.options or {}, actor_of(request),
                                         kind="image" if kind == "image" else "file" if kind == "file" else None)
        except (ValueError, OSError) as e:
            raise HTTPException(400, f"Cannot add evidence: {type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001 - e.g. ImageError from the image engine
            if kind == "image":
                raise HTTPException(400, f"Cannot open image: {type(e).__name__}: {e}")
            raise
        if kind == "image":
            from analyser.ingest.image_ingest import queued_verify_jobs
            verify_jobs = queued_verify_jobs(case.db, ev_id)
        if (body.options or {}).get("store_natives") is False:
            # advanced "index only" option: the case then depends on the source folder -> NOT self-contained
            case.set_info("self_contained", "0")
            case.audit("case.not_self_contained", actor=actor_of(request), target=f"ev{ev_id}",
                       detail={"reason": "evidence added with store_natives=false (index only)"})
        case_path = case.path
        # One writer per case: if an ingest is already running (or claimed), this job stays queued and the
        # running ingest process picks it up when it finishes (analyser/ingest/job.py run_job).
        busy = [r["pid"] for r in case.db.execute(
            "SELECT pid FROM jobs WHERE kind='ingest' AND id<>? AND pid IS NOT NULL "
            "AND status IN ('running', 'queued')", (job_id,))]
    for vj in verify_jobs:   # optional image verification runs as a separate, parallel job (own process)
        try:
            vpid = spawn_ingest(case_path, vj)
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (vpid, vj))
        except Exception as e:  # noqa: BLE001
            with st.rw(path=case_path) as case:
                case.job_update(vj, status="failed", message=f"Could not start verification: {e}",
                                finished_at=time.time())
    extra = {"verify_job_id": verify_jobs[0]} if verify_jobs else {}
    if any(pid_alive(p) for p in busy):
        return {"evidence_id": ev_id, "job_id": job_id, "queued": True, **extra}
    try:
        pid = spawn_ingest(case_path, job_id)
        with st.rw(path=case_path) as case:
            case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, job_id))
    except Exception as e:  # noqa: BLE001
        with st.rw(path=case_path) as case:
            case.job_update(job_id, status="failed", message=f"Could not start ingest process: {e}",
                            finished_at=time.time())
        raise HTTPException(500, f"Could not start ingest process: {e}")
    return {"evidence_id": ev_id, "job_id": job_id, **extra}


# ---------------------------------------------------------------------- jobs
@router.get("/cases/{c}/jobs")
def get_jobs(c: str, request: Request, limit: int = 200):
    with state_of(request).ro(c) as case:
        return [job_out(r) for r in case.db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]


def _job(case, job_id: int):
    r = case.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Job not found: {job_id}")
    return r


@router.get("/cases/{c}/jobs/{job_id}")
def get_job(c: str, job_id: int, request: Request):
    with state_of(request).ro(c) as case:
        return job_out(_job(case, job_id))


@router.post("/cases/{c}/jobs/{job_id}/cancel")
def cancel_job(c: str, job_id: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        r = _job(case, job_id)
        if r["status"] in ACTIVE:
            case.db.execute("UPDATE jobs SET status='cancelled', message='Cancellation requested', finished_at=? "
                            "WHERE id=?", (time.time(), job_id))
            case.audit("job.cancel", actor=actor_of(request), target=str(job_id), detail={"kind": r["kind"]})
            case.db.commit()
        return job_out(_job(case, job_id))


# -------------------------------------------------------------------- browse
@router.get("/cases/{c}/tree")
def get_tree(c: str, request: Request, parent_id: int | None = None, limit: int = 5000, offset: int = 0):
    with state_of(request).ro(c) as case:
        con = case.db
        where, params = ("parent_id IS NULL", []) if parent_id is None else ("parent_id = ?", [parent_id])
        if parent_id is not None and not con.execute("SELECT 1 FROM items WHERE id=?", (parent_id,)).fetchone():
            raise HTTPException(404, f"Item not found: {parent_id}")
        rows = con.execute(
            f"SELECT id, name, is_dir, is_container, category, size, status FROM items WHERE {where} "
            f"ORDER BY (is_dir=1 OR is_container=1) DESC, name COLLATE NOCASE LIMIT ? OFFSET ?",
            (*params, min(limit, 50000), offset)).fetchall()
        counts: dict[int, int] = {}
        for part in chunks([r[0] for r in rows]):
            for pid, n in con.execute(f"SELECT parent_id, COUNT(*) FROM items WHERE parent_id IN "
                                      f"({qmarks(len(part))}) GROUP BY parent_id", part):
                counts[pid] = n
        from ..items import image_flags
        flags = image_flags(con, [r[0] for r in rows])
        return [{"id": r[0], "name": r[1], "is_dir": bool(r[2]), "is_container": bool(r[3]),
                 "category": r[4], "size": r[5], "child_count": counts.get(r[0], 0), "status": r[6],
                 "deleted": r[0] in flags[0], "listed_only": r[0] in flags[1]} for r in rows]


@router.get("/cases/{c}/categories")
def get_categories(c: str, request: Request):
    with state_of(request).ro(c) as case:
        stats = {r[0]: (r[1], r[2]) for r in case.db.execute(
            "SELECT category, COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0 OR category='Folder' "
            "GROUP BY category")}
        out = []
        for g, cats in GROUPS:
            out.append({"group": g, "categories": [
                {"category": cat, "count": stats.get(cat, (0, 0))[0], "bytes": stats.get(cat, (0, 0))[1]}
                for cat in cats]})
        return out
