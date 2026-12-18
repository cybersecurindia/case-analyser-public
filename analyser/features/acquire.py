"""Forensic imaging (Case Processor only) - docs/validation/acquisition.md, engine in analyser/acquire/.

  GET  /api/acquire/sources            drives + volumes on this computer, privilege status (elevated?)
  POST /api/acquire/check              request -> {source size, warnings, blocking problems}; nothing is written
  POST /api/acquire/start              request -> {job_id}
  GET  /api/acquire/jobs               acquisitions run by this server process (newest first)
  GET  /api/acquire/jobs/{id}          progress / result (record, log paths, verification)
  POST /api/acquire/jobs/{id}/cancel

Request: {source: {kind: device|volume|file|image|logical, path, paths?}, format: e01|raw|zip, dest_dir, name,
segment_size_mb, compression_level (0-9, E01), sector_size (file sources), retries, verify,
metadata: {case_number, evidence_number, examiner, description, notes},
case: {id, add_as_evidence, label}, acknowledge_warnings}.

Jobs are not tied to a case (an image is usually made before the case is processed): they live in this server
process; the durable records are the acquisition log (TXT + PDF) and JSON record next to the image, an entry in
the workspace register ``<workspace>/acquisitions/register.jsonl`` (hash-chained) and, when a case is chosen,
audit rows ``acquire.start`` / ``acquire.<status>`` in that case (and optionally the image added as evidence).
Reader edition: every endpoint answers 403 (analyser/edition.py READER_BLOCKED + check here for GETs).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of

router = APIRouter()

_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
SOURCE_KINDS = ("device", "volume", "file", "image", "logical")


def _guard():
    from analyser.edition import READER_MESSAGE, is_reader
    if is_reader():
        raise HTTPException(403, READER_MESSAGE)


def normalise(body: dict) -> dict:
    b = dict(body or {})
    src = dict(b.get("source") or {})
    kind = (src.get("kind") or "").lower()
    if kind not in SOURCE_KINDS:
        raise ValueError(f"source.kind must be one of {', '.join(SOURCE_KINDS)}")
    paths = [p for p in (src.get("paths") or ([src.get("path")] if src.get("path") else [])) if p]
    paths = [os.path.expanduser(str(p).strip().strip('"')) for p in paths]
    if not paths:
        raise ValueError("choose a source")
    fmt = (b.get("format") or ("zip" if kind == "logical" else "e01")).lower()
    if kind == "logical" and fmt != "zip":
        raise ValueError("files and folders are imaged into a logical ZIP container (format 'zip')")
    if kind != "logical" and fmt not in ("e01", "raw"):
        raise ValueError("format must be 'e01' or 'raw' for disks, volumes, files and images")
    if kind != "logical" and len(paths) != 1:
        raise ValueError("a disk, volume or image source is a single path")
    dest = os.path.expanduser(str(b.get("dest_dir") or "").strip().strip('"'))
    if not dest:
        raise ValueError("choose a destination folder")
    name = str(b.get("name") or "").strip()
    if not name:
        raise ValueError("give the image a file name")
    seg_mb = float(b.get("segment_size_mb") or 0)
    if seg_mb < 0:
        raise ValueError("segment size cannot be negative")
    if fmt == "e01" and 0 < seg_mb < 1:
        raise ValueError("E01 segments must be at least 1 MB")
    lvl = int(b.get("compression_level", 6))
    if not 0 <= lvl <= 9:
        raise ValueError("compression level must be 0-9")
    retries = int(b.get("retries", 2))
    if not 0 <= retries <= 20:
        raise ValueError("retries must be 0-20")
    ss = int(b.get("sector_size") or 0)
    if ss and (ss < 512 or ss % 512 or ss > 65536):
        raise ValueError("sector size must be a multiple of 512 (512, 4096 ...)")
    spc = int(b.get("sectors_per_chunk") or 64)
    md = b.get("metadata") or {}
    meta = {k: str(md.get(k) or "")[:2000] for k in ("case_number", "evidence_number", "examiner", "description",
                                                     "notes")}
    case = b.get("case") or {}
    return {"source": {"kind": kind, "path": paths[0], "paths": paths, "info": src.get("info") or {}},
            "format": fmt, "dest_dir": os.path.abspath(dest), "name": name,
            "segment_size": int(seg_mb * 1024 * 1024), "compression_level": lvl, "retries": retries,
            "sector_size": ss or None, "sectors_per_chunk": spc, "verify": bool(b.get("verify", True)),
            "zip_compression": (b.get("zip_compression") or "stored"), "metadata": meta,
            "case": {"id": case.get("id") or None, "add_as_evidence": bool(case.get("add_as_evidence")),
                     "label": case.get("label") or None},
            "acknowledge_warnings": bool(b.get("acknowledge_warnings"))}


def _source_size(req: dict) -> int | None:
    k, p = req["source"]["kind"], req["source"]["path"]
    try:
        if k == "logical":
            from analyser.acquire.logical import _walk
            t = 0
            for ap, _r, kind in _walk(req["source"]["paths"]):
                if kind == "file":
                    t += os.lstat(ap).st_size
            return t
        from analyser.acquire.sources import open_source
        s = open_source(k, p, sector_size=req.get("sector_size"))
        try:
            return s.size
        finally:
            s.close()
    except Exception:  # noqa: BLE001
        return None


def check(req: dict) -> dict:
    """Problems (block the start) and warnings (need acknowledgement) for a request."""
    from analyser.acquire import drives
    from analyser.acquire.engine import clean_name, output_files
    problems: list[str] = []
    warnings: list[str] = []
    k, p = req["source"]["kind"], req["source"]["path"]
    if k in ("device", "volume"):
        if os.name != "nt" and not os.path.exists(p):
            problems.append(f"device not found: {p}")
        el = drives.elevation()
        if not el["elevated"] and (os.name == "nt" or not os.access(p, os.R_OK)):
            problems.append(el["note"])
        warnings += drives.source_warnings(k, p)
        if os.path.isdir(req["dest_dir"]) and drives.same_device(req["dest_dir"], k, p):
            problems.append("the destination folder is on the disk being imaged - write the image to a different "
                            "disk (writing to the source would change the evidence)")
        warnings.append("Write-blocker: connect evidence media through a hardware write-blocker. This tool opens "
                        "the source read-only, but the operating system itself may write to a mounted file system.")
    else:
        for x in req["source"]["paths"]:
            if not os.path.exists(x):
                problems.append(f"source not found: {x}")
    try:
        name = clean_name(req["name"])
    except Exception as e:  # noqa: BLE001
        problems.append(str(e))
        name = None
    if not os.path.isdir(req["dest_dir"]):
        problems.append(f"destination folder does not exist: {req['dest_dir']}")
    elif not os.access(req["dest_dir"], os.W_OK):
        problems.append("the destination folder is not writable")
    elif name:
        base = os.path.join(req["dest_dir"], name)
        outs = [base + ".zip", base + ".zip.txt"] if req["format"] == "zip" else output_files(req["format"], base)
        for o in outs:
            if os.path.exists(o):
                problems.append(f"{o} already exists - images and logs are never overwritten")
    size = _source_size(req) if not problems or k not in ("device", "volume") else None
    if size is not None and os.path.isdir(req["dest_dir"]):
        try:
            free = shutil.disk_usage(req["dest_dir"]).free
            if free < size and (req["format"] != "e01" or req["compression_level"] == 0):
                problems.append(f"not enough free space at the destination ({free:,} bytes free, the image needs "
                                f"up to {size:,} bytes)")
            elif free < size:
                warnings.append(f"the destination has {free:,} bytes free and the source is {size:,} bytes - E01 "
                                "compression may make it fit, but it may also run out of space")
        except OSError:
            pass
    if req["format"] == "raw" and req["segment_size"] == 0 and size and size > 4 * 1024 ** 3:
        warnings.append("a raw image larger than 4 GiB as one file cannot be stored on FAT32 media - consider a "
                        "segment size (e.g. 2048 MB)")
    if k == "file":
        warnings.append("Imaging a file treats it as a device (byte-for-byte). To image files and folders with "
                        "their names and timestamps, use 'Files and folders (logical)'.")
    return {"source_size": size, "problems": problems, "warnings": warnings}


# ------------------------------------------------------------------------------------------ register
def _register(workspace: str, entry: dict) -> None:
    d = os.path.join(workspace, "acquisitions")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "register.jsonl")
    prev = "0" * 64
    try:
        with open(p, "rb") as f:
            lines = f.read().splitlines()
            if lines:
                prev = json.loads(lines[-1]).get("entry_sha256", prev)
    except (OSError, ValueError):
        pass
    e = dict(entry, prev_sha256=prev)
    e["entry_sha256"] = hashlib.sha256(json.dumps(e, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, sort_keys=True, default=str) + "\n")


class _ShimRequest:
    """Minimal stand-in for a FastAPI Request so the image can be added through the normal evidence endpoint."""

    def __init__(self, app, actor):
        self.app = app
        self.headers = {"X-Examiner": actor} if actor else {}


def _summary(rec: dict) -> dict:
    keys = ("status", "format", "image_path", "segments", "acquisition_hashes", "source_hashes", "verification",
            "bad_sector_count", "bad_sector_ranges", "warnings", "error", "log_txt", "log_pdf", "log_json",
            "log_sha256", "started_at", "finished_at", "source_size", "media_size", "logical", "partial_files",
            "image_name", "dest_dir", "source", "metadata", "options")
    return {k: rec.get(k) for k in keys if k in rec}


def _run(st, app, job: dict, req: dict, actor):
    from analyser.acquire.engine import acquire, write_record
    from analyser.acquire.logical import acquire_logical
    from analyser.acquire.sources import open_source

    def prog(p):
        job["progress"] = p

    cid = req["case"]["id"]
    audit_base = {"job": job["id"], "source": req["source"]["paths"], "format": req["format"],
                  "dest": req["dest_dir"], "name": req["name"]}
    if cid:
        try:
            st.audit(st.case_path(cid), "acquire.start", actor, req["source"]["path"], audit_base)
        except Exception:  # noqa: BLE001
            pass
    rec: dict = {}
    try:
        job["status"] = "running"
        if req["source"]["kind"] == "logical":
            rec = acquire_logical(req["source"]["paths"], req, progress=prog, cancel=job["cancel"])
        else:
            src = open_source(req["source"]["kind"], req["source"]["path"], info=req["source"].get("info"),
                              sector_size=req.get("sector_size"))
            try:
                rec = acquire(src, {**req, "warnings": job.get("warnings") or []}, progress=prog,
                              cancel=job["cancel"])
            finally:
                src.close()
        rec["job_id"] = job["id"]
        rec["actor"] = actor
        write_record(rec)
    except Exception as e:  # noqa: BLE001
        rec.setdefault("status", "failed")
        rec["status"] = "failed" if rec.get("status") not in ("verified", "acquired") else rec["status"]
        rec["error"] = rec.get("error") or f"{type(e).__name__}: {e}"
    job["record"] = _summary(rec)
    # the final status is published LAST (after register / audit / add-as-evidence): clients poll the status, so
    # a terminal status must never be visible before those steps are done
    final = rec.get("status") or "failed"
    job["status"] = "finalising"
    detail = {**audit_base, "status": final, "image": rec.get("image_path"),
              "hashes": rec.get("acquisition_hashes"),
              "verification": (rec.get("verification") or {}).get("result"),
              "bad_sectors": rec.get("bad_sector_count"), "log": rec.get("log_txt"),
              "log_sha256": rec.get("log_sha256"), "error": rec.get("error")}
    try:
        _register(st.workspace, {"at": time.time(), "actor": actor, "case_id": cid, **detail})
    except Exception:  # noqa: BLE001
        pass
    if cid:
        try:
            st.audit(st.case_path(cid), f"acquire.{final}", actor, rec.get("image_path"), detail)
        except Exception:  # noqa: BLE001
            pass
    want_add = req["case"]["add_as_evidence"] and cid and final in ("verified", "acquired")
    if want_add and final == "acquired" and req["verify"]:
        want_add = False
    if want_add:
        try:
            from analyser.api.routes.cases import EvidenceIn, add_evidence_ep
            kind = "file" if req["format"] == "zip" else "image"
            label = req["case"]["label"] or req["metadata"].get("evidence_number") or req["name"]
            out = add_evidence_ep(cid, EvidenceIn(path=rec["image_path"], kind=kind, label=label),
                                  _ShimRequest(app, actor))
            job["evidence"] = out
        except HTTPException as e:
            job["evidence_error"] = str(e.detail)
        except Exception as e:  # noqa: BLE001
            job["evidence_error"] = f"{type(e).__name__}: {e}"
    job["finished_at"] = time.time()
    job["status"] = final


def _job_out(j: dict) -> dict:
    return {k: v for k, v in j.items() if k not in ("cancel",)}


# ------------------------------------------------------------------------------------------ endpoints
@router.get("/acquire/sources")
def sources(request: Request):
    _guard()
    from analyser.acquire.drives import list_sources
    return list_sources()


@router.post("/acquire/check")
def check_ep(request: Request, body: dict = Body(...)):
    _guard()
    try:
        req = normalise(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return check(req)


@router.post("/acquire/start")
def start(request: Request, body: dict = Body(...)):
    _guard()
    from analyser.edition import LICENCE_MESSAGE, licence_ok
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    try:
        req = normalise(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    st = state_of(request)
    if req["case"]["id"]:
        try:
            st.case_path(req["case"]["id"])
        except Exception:  # noqa: BLE001
            raise HTTPException(404, f"case not found: {req['case']['id']}")
    chk = check(req)
    if chk["problems"]:
        raise HTTPException(400, "; ".join(chk["problems"]))
    if chk["warnings"] and not req["acknowledge_warnings"]:
        raise HTTPException(409, "Confirm these warnings to start (acknowledge_warnings): " + " | ".join(chk["warnings"]))
    with _LOCK:
        busy = [j for j in _JOBS.values() if j["status"] in ("queued", "running", "finalising")
                and j["request"]["source"]["path"] == req["source"]["path"]]
        if busy:
            raise HTTPException(409, "this source is already being imaged")
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "status": "queued", "created_at": time.time(), "request": req, "progress": None,
               "warnings": chk["warnings"], "source_size": chk["source_size"], "cancel": threading.Event(),
               "actor": actor_of(request)}
        _JOBS[jid] = job
    t = threading.Thread(target=_run, args=(st, request.app, job, req, actor_of(request)), daemon=True,
                         name=f"acquire-{jid}")
    t.start()
    return {"job_id": jid, "warnings": chk["warnings"]}


@router.get("/acquire/jobs")
def jobs(request: Request):
    _guard()
    with _LOCK:
        return {"jobs": [_job_out(j) for j in sorted(_JOBS.values(), key=lambda j: -j["created_at"])]}


@router.get("/acquire/jobs/{jid}")
def job(jid: str, request: Request):
    _guard()
    j = _JOBS.get(jid)
    if j is None:
        raise HTTPException(404, "acquisition job not found")
    return _job_out(j)


@router.post("/acquire/jobs/{jid}/cancel")
def cancel(jid: str, request: Request):
    _guard()
    j = _JOBS.get(jid)
    if j is None:
        raise HTTPException(404, "acquisition job not found")
    if j["status"] in ("queued", "running", "finalising"):
        j["cancel"].set()
        j["cancel_requested_by"] = actor_of(request)
    return {"job_id": jid, "status": j["status"], "cancel_requested": j["cancel"].is_set()}
