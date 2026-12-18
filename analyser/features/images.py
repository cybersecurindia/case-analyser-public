"""Disk images as evidence — API, report hook and insights (docs/IMAGES.md §API).

  POST /api/process/image-probe {path, passwords?, bitlocker_keys?}  format, size, segments, acquisition, volumes
  GET  /api/cases/{c}/evidence/{id}/image                            evidence_image row (+ readable statement)
  POST /api/cases/{c}/evidence/{id}/verify                           start the (optional) full-media verification
  POST /api/cases/{c}/evidence/{id}/resume                           re-run an interrupted image ingest (resumes)
  GET  /api/cases/{c}/items/{id}/fs                                  fs_meta + volume info of an image item

Report hook: evidence_image_info(con, evidence_id) -> dict | None (acquisition metadata + verification result
with a plain-language statement; "not re-verified by this tool" when verification was not run).
Insights hook: image_insights(con, add) - verification mismatch (alert), verification not run (info).
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso

router = APIRouter()

VERIFY_LABEL = {
    "match": "verified - the computed hash matches the acquisition hash",
    "mismatch": "MISMATCH - the computed hash differs from the acquisition hash",
    "no_stored_hash": "re-hashed; the image records no acquisition hash to compare with",
    "error": "verification could not be completed",
    "running": "verification in progress",
    "not_run": "not re-verified by this tool",
}


def _jl(v, default=None):
    if v is None or v == "":
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def evidence_kind(con, evidence_id: int) -> str:
    try:
        r = con.execute("SELECT 1 FROM evidence_image WHERE evidence_id=?", (evidence_id,)).fetchone()
    except sqlite3.OperationalError:
        return "folder"
    return "image" if r else "folder"


def evidence_kinds(con) -> dict[int, str]:
    try:
        ids = {r[0] for r in con.execute("SELECT evidence_id FROM evidence_image")}
    except sqlite3.OperationalError:
        ids = set()
    try:   # single-file evidence, e.g. a mobile extraction file (analyser/ingest/file_evidence.py)
        files = {r[0] for r in con.execute("SELECT evidence_id FROM evidence_source WHERE kind='file'")}
    except sqlite3.OperationalError:
        files = set()
    return {r[0]: ("image" if r[0] in ids else "file" if r[0] in files else "folder")
            for r in con.execute("SELECT id FROM evidence")}


def verification_statement(status: str | None, result: dict | None) -> str:
    st = status or "not_run"
    res = result or {}
    if st in ("match", "mismatch"):
        parts = []
        for a, ok in (res.get("per_algorithm") or {}).items():
            parts.append(f"{a.upper()} {'match' if ok else 'MISMATCH'} (acquisition {(res.get('stored') or {}).get(a)}, "
                         f"computed {(res.get('computed') or {}).get(a)})")
        return f"Image {VERIFY_LABEL[st]}: " + "; ".join(parts)
    if st == "no_stored_hash":
        comp = ", ".join(f"{a.upper()} {h}" for a, h in (res.get("computed") or {}).items())
        return f"Image {VERIFY_LABEL[st]}. Computed: {comp}" if comp else f"Image {VERIFY_LABEL[st]}."
    if st == "error":
        return f"Image {VERIFY_LABEL[st]}: {res.get('error') or 'unknown error'}"
    return f"Image {VERIFY_LABEL.get(st, st)}."


def evidence_image_info(con, evidence_id: int) -> dict | None:
    """Acquisition metadata + verification of a disk-image evidence (None for folder evidence). Used by the API
    and by reports (analyser/features/report_render)."""
    try:
        r = con.execute("SELECT * FROM evidence_image WHERE evidence_id=?", (evidence_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if r is None:
        return None
    keys = r.keys()
    vres = _jl(r["verify_result"], {}) or {}
    acq = _jl(r["acquisition"], {}) or {}
    from analyser.ingest.image_ingest import stored_hashes
    return {
        "evidence_id": evidence_id, "kind": "image", "image_path": r["image_path"],
        "segments": _jl(r["segments"], []) or [], "format": r["format"], "media_size": r["media_size"],
        "acquisition": acq, "stored_hashes": stored_hashes(acq), "profile": r["profile"],
        "volumes": _jl(r["volumes"], []) or [],
        "verify_status": r["verify_status"] or "not_run", "verify_result": vres,
        "verified_at": iso(vres.get("finished_at")) if vres.get("finished_at") else None,
        "verification_statement": verification_statement(r["verify_status"], vres),
        "notes": (_jl(r["notes"], {}) or {}) if "notes" in keys else {},
        "scan_complete": bool(r["scan_complete"]) if "scan_complete" in keys else None,
    }


def image_insights(con, add) -> None:
    """Overview insights for disk images (called from analyser/api/insights.py)."""
    try:
        rows = con.execute("SELECT ei.evidence_id, ei.verify_status, e.label FROM evidence_image ei "
                           "JOIN evidence e ON e.id = ei.evidence_id ORDER BY ei.evidence_id").fetchall()
    except sqlite3.OperationalError:
        return
    for ev_id, st, label in rows:
        if st == "mismatch":
            add("alert", f"Disk image '{label}' failed hash verification",
                "The hash computed over the full media differs from the hash recorded at acquisition. The image may "
                "have been altered or damaged after acquisition; establish integrity before relying on it.")
        elif st == "error":
            add("warn", f"Hash verification of disk image '{label}' could not be completed",
                "Re-run the verification from the Processor.")
    nr = [r for r in rows if (r[1] or "not_run") == "not_run"]
    if nr:
        names = ", ".join(f"'{r[2]}'" for r in nr[:3]) + (" ..." if len(nr) > 3 else "")
        add("info", f"{len(nr)} disk image{'s were' if len(nr) != 1 else ' was'} not re-verified by this tool",
            f"{names}: the acquisition hash was not re-computed (optional, can be run later from the Processor).")


# ------------------------------------------------------------------------- API
class ProbeIn(BaseModel):
    path: str
    passwords: list[str] | None = None
    bitlocker_keys: list[str] | None = None
    include_vss: bool = False         # also list Volume Shadow Copies (slower on large volumes)


@router.post("/process/image-probe")
def image_probe(body: ProbeIn):
    from analyser.ingest import image_ingest as ii
    path = os.path.abspath(os.path.expanduser((body.path or "").strip().strip('"')))
    if not body.path or not os.path.isfile(path):
        raise HTTPException(400, f"Image file not found: {body.path}")
    ok, why = ii.engine_available()
    if not ok:
        raise HTTPException(503, f"Disk-image support is not available: {why}")
    t = time.monotonic()
    try:
        info = ii.probe(path, {"passwords": body.passwords or [], "bitlocker_keys": body.bitlocker_keys or [],
                              "include_vss": body.include_vss})
    except Exception as e:  # noqa: BLE001 - unreadable / unsupported image
        raise HTTPException(400, f"Cannot open image: {type(e).__name__}: {e}")
    info["seconds"] = round(time.monotonic() - t, 3)
    return info


def _require_image(con, ev_id: int) -> dict:
    if con.execute("SELECT 1 FROM evidence WHERE id=?", (ev_id,)).fetchone() is None:
        raise HTTPException(404, f"Evidence not found: {ev_id}")
    info = evidence_image_info(con, ev_id)
    if info is None:
        raise HTTPException(400, f"Evidence {ev_id} is not a disk image")
    return info


@router.get("/cases/{c}/evidence/{ev_id}/image")
def get_evidence_image(c: str, ev_id: int, request: Request):
    with state_of(request).ro(c) as case:
        info = _require_image(case.db, ev_id)
        r = case.db.execute(
            "SELECT id, status, message, done, total FROM jobs WHERE kind='image_verify' AND "
            "json_extract(params, '$.evidence_id')=? ORDER BY id DESC LIMIT 1", (ev_id,)).fetchone()
        info["verify_job"] = ({"id": r[0], "status": r[1], "message": r[2], "done": r[3] or 0, "total": r[4] or 0}
                              if r else None)
        return info


@router.post("/cases/{c}/evidence/{ev_id}/verify")
def verify_evidence_image(c: str, ev_id: int, request: Request):
    from analyser.api.routes.cases import job_out, spawn_ingest
    from analyser.ingest.image_ingest import create_verify_job
    st = state_of(request)
    with st.rw(c) as case:
        _require_image(case.db, ev_id)
        job_id = create_verify_job(case, ev_id, actor_of(request), commit=False)
        r = case.db.execute("SELECT status, pid FROM jobs WHERE id=?", (job_id,)).fetchone()
        case_path = case.path
    if r["status"] == "queued" and r["pid"] is None:
        try:
            pid = spawn_ingest(case_path, job_id)
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, job_id))
        except Exception as e:  # noqa: BLE001
            with st.rw(path=case_path) as case:
                case.job_update(job_id, status="failed", message=f"Could not start verification: {e}",
                                finished_at=time.time())
            raise HTTPException(500, f"Could not start verification: {e}")
    with st.ro(c) as case:
        return job_out(case.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


@router.post("/cases/{c}/evidence/{ev_id}/resume")
def resume_evidence_image(c: str, ev_id: int, request: Request):
    """Re-run an interrupted / failed / cancelled image ingest: completed items are kept (resume, no purge)."""
    from analyser.api.routes.cases import job_out, spawn_ingest
    from analyser.api.state import pid_alive
    st = state_of(request)
    with st.rw(c) as case:
        _require_image(case.db, ev_id)
        r = case.db.execute("SELECT * FROM jobs WHERE kind='ingest' AND json_extract(params, '$.evidence_id')=? "
                            "ORDER BY id DESC LIMIT 1", (ev_id,)).fetchone()
        if r is None:
            raise HTTPException(404, "No ingest job for this evidence")
        if r["status"] in ("queued", "running") and pid_alive(r["pid"]):
            raise HTTPException(409, "Processing of this image is still running")
        if r["status"] == "done":
            raise HTTPException(409, "Processing of this image has finished; nothing to resume")
        job_id = r["id"]
        case.db.execute("UPDATE jobs SET status='queued', pid=NULL, finished_at=NULL, message='Resuming' WHERE id=?",
                        (job_id,))
        case.db.execute("UPDATE evidence SET status='queued' WHERE id=?", (ev_id,))
        case.audit("ingest.resume.request", actor=actor_of(request), target=f"ev{ev_id}", detail={"job_id": job_id})
        busy = [x["pid"] for x in case.db.execute(
            "SELECT pid FROM jobs WHERE kind='ingest' AND id<>? AND pid IS NOT NULL AND status IN ('running','queued')",
            (job_id,))]
        case_path = case.path
    if not any(pid_alive(p) for p in busy):
        try:
            pid = spawn_ingest(case_path, job_id)
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, job_id))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"Could not start processing: {e}")
    with st.ro(c) as case:
        return job_out(case.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


@router.get("/cases/{c}/items/{item_id}/fs")
def get_item_fs(c: str, item_id: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        it = con.execute("SELECT id, evidence_id, vpath, ctime, mtime, atime, meta FROM items WHERE id=?",
                         (item_id,)).fetchone()
        if it is None:
            raise HTTPException(404, f"Item not found: {item_id}")
        try:
            f = con.execute("SELECT * FROM fs_meta WHERE item_id=?", (item_id,)).fetchone()
        except sqlite3.OperationalError:
            f = None
        if f is None:
            raise HTTPException(404, "No file-system metadata for this item (not from a disk image)")
        d = {k: f[k] for k in f.keys() if k != "locator"}
        for k in ("fn_created", "fn_modified", "fn_accessed", "fn_changed", "changed"):
            d[k] = iso(d.get(k))
        for k in ("allocated", "resident"):
            d[k] = None if d.get(k) is None else bool(d[k])
        d["deleted"] = bool(d.get("deleted"))
        if isinstance(d.get("attributes"), str) and d["attributes"].startswith("["):
            d["attributes"] = _jl(d["attributes"], d["attributes"])
        d["si_created"], d["si_modified"], d["si_accessed"] = iso(it["ctime"]), iso(it["mtime"]), iso(it["atime"])
        meta = _jl(it["meta"], {}) or {}
        d["processing"] = meta.get("processing") if isinstance(meta, dict) else None
        d["listed_reason"] = meta.get("listed_reason") if isinstance(meta, dict) else None
        info = evidence_image_info(con, it["evidence_id"]) or {}
        vol = next((v for v in info.get("volumes") or [] if str(v.get("id")) == str(f["volume_id"])), None)
        d["volume"] = vol
        d["image"] = {k: info.get(k) for k in ("image_path", "format", "media_size", "verify_status")} if info else None
        return d
