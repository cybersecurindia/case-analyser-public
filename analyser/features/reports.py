"""Report builder (docs/FEATURES_B1.md §8): the examiner's findings -> court report in HTML, PDF and DOCX.

  POST /api/cases/{c}/reports                       {title, folders?, include, formats, examiner?,
                                                     confidentiality?, timezone?, layout?, summary_text?,
                                                     include_glossary?} -> {job_id}
  GET  /api/cases/{c}/reports                       -> {total, items: Report[]}
  GET  /api/cases/{c}/reports/{id}                  -> Report
  GET  /api/cases/{c}/reports/{id}/files/{format}   download (re-verified against the recorded SHA-256)

A background job builds one report model (analyser.features.report_render.model) and renders every requested
format from it, writes `<case>/exports/report-<id>-<slug>.<ext>`, records sha256 + bytes in `reports.files` and
audits `report.create` with the file hashes. Job phases: collect -> render-<format> ... -> done.

Additive options: layout 'readable' (default: short main body, full provenance and linked data in annexes under
the same reference numbers F-001 ...) | 'detailed' (provenance tables inline with each finding); timezone = display
zone of the main body (default: the case time zone, else UTC; the zone is always printed); summary_text = the
examiner's own executive-summary paragraph(s); include_glossary (default true).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, jloads
from analyser.core.case import TOOL_VERSION, Case

from .report_render import (EXTENSIONS, MEDIA_TYPES, SettingsError, build_model, normalise_settings, render,
                            validate_against_case)
from .report_render.common import report_code, slug

router = APIRouter()
_FILE_RE = re.compile(r"^report-\d+-[a-z0-9-]{1,60}\.(html|pdf|docx)$")


class _Cancelled(Exception):
    pass


def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _cancelled(case: Case, job_id: int) -> bool:
    r = case.db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    return bool(r and r[0] == "cancelled")


def generate(case: Case, settings: dict, actor: str | None = None, job_id: int | None = None,
             generated_at: float | None = None) -> dict:
    """Create the reports row, build the model once, render + write each format, record hashes and audit.
    Returns {report_id, files}. On failure the row and any written files are removed."""
    con = case.db
    gen = time.time() if generated_at is None else float(generated_at)
    formats = settings["formats"]
    total = len(formats) + 2
    report_id = None
    written: list[str] = []
    last = [0.0]

    def step(phase, done, message, force=False):
        if job_id is None:
            return
        now = time.monotonic()
        if force or now - last[0] > 0.5:
            last[0] = now
            case.job_update(job_id, phase=phase, done=done, total=total, message=message)

    try:
        cur = con.execute("INSERT INTO reports(title, settings, created_at, created_by, files) VALUES (?,?,?,?,NULL)",
                          (settings["title"], json.dumps(settings, sort_keys=True, ensure_ascii=False), gen, actor))
        report_id = cur.lastrowid
        con.commit()
        if job_id is not None:
            case.job_update(job_id, result={"report_id": report_id, "files": []})
        step("collect", 0, "Collecting findings, provenance and linked data", force=True)

        def progress(phase, done, n):
            if n:
                step("collect", 0, f"Collecting findings ({done}/{n})")
        model = build_model(case, settings, report_id, gen, actor, progress)
        out_dir = os.path.join(case.path, "exports")
        os.makedirs(out_dir, exist_ok=True)
        base = f"report-{report_id}-{slug(settings['title'])}"
        files = []
        for i, fmt in enumerate(formats):
            if job_id is not None and _cancelled(case, job_id):
                raise _Cancelled()
            step(f"render-{fmt}", i + 1, f"Rendering {fmt.upper()}", force=True)
            data = render(model, fmt)
            name = f"{base}.{EXTENSIONS[fmt]}"
            path = os.path.join(out_dir, name)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            written.append(path)
            files.append({"format": fmt, "file": name, "sha256": hashlib.sha256(data).hexdigest(),
                          "bytes": len(data)})
        step("finalise", total - 1, "Recording file hashes", force=True)
        con.execute("UPDATE reports SET files=? WHERE id=?", (json.dumps(files), report_id))
        meta = model["meta"]
        case.audit("report.create", actor=actor, target=str(report_id), detail={
            "report_id": report_id, "report_code": meta["report_code"], "title": settings["title"],
            "generated_at": iso(gen), "tool_version": TOOL_VERSION, "settings_sha256": meta["settings_sha256"],
            "folders": settings.get("folders"), "formats": formats, "files": files})
        con.commit()
        return {"report_id": report_id, "files": files}
    except BaseException:
        try:
            con.rollback()
        except Exception:  # noqa: BLE001
            pass
        for p in written:
            try:
                os.remove(p)
            except OSError:
                pass
        if report_id is not None:
            try:
                con.execute("DELETE FROM reports WHERE id=?", (report_id,))
                con.commit()
            except Exception:  # noqa: BLE001
                pass
        raise


def run_report_job(case_path: str, job_id: int, settings: dict, actor: str | None = None):
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="collect", started_at=time.time(), pid=os.getpid(),
                        done=0, total=len(settings["formats"]) + 2, message="Starting")
        res = generate(case, settings, actor, job_id)
        case.job_update(job_id, status="done", phase="done", done=len(settings["formats"]) + 2, result=res,
                        finished_at=time.time(),
                        message=f"Report {report_code(res['report_id'])}: {', '.join(f['file'] for f in res['files'])}")
    except BaseException as exc:  # noqa: BLE001
        try:
            if isinstance(exc, _Cancelled):
                case.job_update(job_id, phase="cancelled", message="Cancelled by user", finished_at=time.time())
            else:
                case.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                                finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()


def _report_out(c: str, r, con) -> dict:
    files = jloads(r["files"], None)
    status = "ready"
    if files is None:
        running = con.execute(
            "SELECT 1 FROM jobs WHERE kind='report' AND status IN ('queued','running') "
            "AND json_extract(result, '$.report_id')=?", (r["id"],)).fetchone()
        status = "running" if running else "incomplete"
        files = []
    return {"id": r["id"], "code": report_code(r["id"]), "title": r["title"], "created_at": iso(r["created_at"]),
            "created_by": r["created_by"], "status": status, "settings": jloads(r["settings"], {}) or {},
            "files": [dict(f, url=f"/api/cases/{c}/reports/{r['id']}/files/{f['format']}") for f in files]}


# ===================================================================== endpoints
@router.post("/cases/{c}/reports")
def create_report(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    try:
        settings = normalise_settings(body)
    except SettingsError as e:
        raise HTTPException(400, str(e))
    actor = actor_of(request)
    with st.ro(c) as case:
        try:
            validate_against_case(case.db, settings)
        except SettingsError as e:
            raise HTTPException(404 if "not found" in str(e) else 400, str(e))
        path = case.path
    with st.rw(path=path) as case:
        job_id = case.job_create("report", {"title": settings["title"], "formats": settings["formats"],
                                            "folders": settings["folders"]})
    st.start_job_thread(path, job_id, run_report_job, path, job_id, settings, actor)
    return {"job_id": job_id}


@router.get("/cases/{c}/reports")
def list_reports(c: str, request: Request):
    with state_of(request).ro(c) as case:
        rows = case.db.execute("SELECT * FROM reports ORDER BY id DESC").fetchall()
        items = [_report_out(c, r, case.db) for r in rows]
    return {"total": len(items), "items": items}


@router.get("/cases/{c}/reports/{report_id:int}")
def get_report(c: str, report_id: int, request: Request):
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Report not found: {report_id}")
        return _report_out(c, r, case.db)


@router.get("/cases/{c}/reports/{report_id:int}/files/{fmt}")
def report_file(c: str, report_id: int, fmt: str, request: Request, inline: bool = False):
    st = state_of(request)
    with st.ro(c) as case:
        r = case.db.execute("SELECT files FROM reports WHERE id=?", (report_id,)).fetchone()
        path = case.path
    if r is None:
        raise HTTPException(404, f"Report not found: {report_id}")
    files = jloads(r["files"], []) or []
    f = next((x for x in files if x.get("format") == fmt), None)
    if f is None:
        raise HTTPException(404, f"Report {report_id} has no {fmt} file")
    name = str(f.get("file") or "")
    if not _FILE_RE.match(name):
        raise HTTPException(404, "Report file not found")
    fp = os.path.join(path, "exports", name)
    if not os.path.isfile(fp):
        raise HTTPException(404, f"Report file is missing from the case exports folder: {name}")
    sha = _sha_file(fp)
    if sha != f.get("sha256"):
        st.audit(path, "report.integrity_failed", actor_of(request), report_id,
                 {"format": fmt, "file": name, "expected": f.get("sha256"), "actual": sha})
        raise HTTPException(409, f"Report file {name} does not match the SHA-256 recorded when it was generated")
    st.audit(path, "report.download", actor_of(request), report_id, {"format": fmt, "file": name, "sha256": sha})
    return FileResponse(fp, media_type=MEDIA_TYPES[fmt], filename=name,
                        content_disposition_type="inline" if inline else "attachment",
                        headers={"X-Content-SHA256": sha})
