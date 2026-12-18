"""Court readiness (docs/validation/): case integrity check, Section 63 BSA certificate template, validation runner,
version info.

  GET  /api/version                                   build / version info (About boxes)
  GET  /api/cases/{c}/integrity/status                cheap: integrity flags + last chain verification (banner)
  GET  /api/cases/{c}/integrity?full=0|1&sample=N&anchor_id=&anchor_hash=
                                                      Integrity panel: schema, audit chain, CAS sample, manifest vs
                                                      packs, evidence source manifests; any break is flagged + audited
  POST /api/cases/{c}/court/certificate               {evidence_ids?, outputs?, formats?} -> files (exports/)
  GET  /api/cases/{c}/court/files                     certificates / validation reports produced for this case
  GET  /api/cases/{c}/court/files/{name}              download (re-verified against the recorded SHA-256)
  GET  /api/cases/{c}/court/outputs                   produced outputs that a certificate can list
  POST /api/cases/{c}/court/validation                {suites?, ocr?, corpus_only?} -> {job_id} (kind 'validation')
  GET  /api/cases/{c}/court/validation                validation runs (jobs) with their results
  GET  /api/court/docs, /api/court/docs/{name}        validation documents (markdown) shipped with the tool
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse

from analyser.api.state import actor_of, state_of
from analyser.core import audit_chain
from analyser.core.case import SCHEMA_VERSION, Case, _schema_text
from analyser.core.version import TOOL_NAME, TOOL_VERSION, describe

router = APIRouter()
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOC_DIRS = [os.path.join(ROOT, "docs", "validation"), os.path.join(ROOT, "docs")]
DOC_NAMES = {"validation-plan", "known-limitations", "user-manual", "sop", "third-party-components",
             "release-policy", "section63-notes", "RELEASE", "README"}
_FILE_RE = re.compile(r"^(section63-\d{8}-\d{6}(-hashes)?\.(docx|pdf|csv)|validation-report-\d{8}-\d{6}\.(json|pdf))$")
CAS_SAMPLE = 64
CAS_SAMPLE_MAX_BYTES = 256 * 1024 * 1024
QUICK_PACK_SEGMENT_MAX = 512 * 1024 * 1024


# ------------------------------------------------------------------------------------------------ version
@router.get("/version")
def version():
    return describe()


# ------------------------------------------------------------------------------------------------ integrity
def _info(con, key):
    r = con.execute("SELECT value FROM case_info WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


@router.get("/cases/{c}/integrity/status")
def integrity_status(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        last = None
        try:
            last = json.loads(_info(case.db, "audit_chain_last_verified") or "null")
        except ValueError:
            pass
        return {"flags": audit_chain.flags(case.db), "last_verified": last,
                "chain_started_at": audit_chain._float(_info(case.db, "audit_chain_started_at")),
                "backfill_note": _info(case.db, "audit_chain_note")}


def _check(name, status, summary, detail=None):
    return {"name": name, "status": status, "summary": summary, "detail": detail or {}}


def check_schema(con) -> dict:
    ver = _info(con, "schema_version")
    stamp = _info(con, "schema_stamp")
    cur = _schema_text()[1]
    ok = str(ver) == str(SCHEMA_VERSION) and stamp == cur
    return _check("schema", "ok" if ok else "warn",
                  f"Schema version {ver} (tool {SCHEMA_VERSION})" + ("" if stamp == cur else
                                                                     " \u2014 schema stamp differs; reopen read-write to upgrade"),
                  {"case_schema_version": ver, "tool_schema_version": SCHEMA_VERSION, "case_stamp": stamp,
                   "tool_stamp": cur, "created_with": f"{_info(con, 'tool') or ''} {_info(con, 'tool_version') or ''}".strip()})


def check_chain(con, full: bool) -> tuple[dict, dict]:
    v = audit_chain.verify(con, mode="full" if full else "quick")
    if v["status"] == "ok":
        status = "warn" if v["pending"] else "ok"
        summ = (f"Hash chain intact ({v['checked']:,} rows re-hashed, {v['mode']} check)"
                + (f"; {v['pending']} newest rows not sealed yet" if v["pending"] else ""))
    elif v["status"] == "not_started":
        status, summ = "warn", "Hash chain not started yet (the case has not been opened read-write by this version)"
    else:
        b = v["breaks"][0]
        status, summ = "fail", f"Hash chain BROKEN at audit row {b['audit_id']}: {b['reason']}"
    return _check("audit_chain", status, summ, v), v


def check_cas(case, sample: int) -> dict:
    con = case.db
    total, total_bytes = con.execute("SELECT COUNT(*), COALESCE(SUM(orig_len),0) FROM blobs").fetchone()
    rows = con.execute("SELECT sha256, orig_len FROM blobs ORDER BY RANDOM() LIMIT ?", (max(0, sample) * 4,)).fetchall()
    picked, budget = [], CAS_SAMPLE_MAX_BYTES
    for sha, n in rows:
        if len(picked) >= sample:
            break
        if n <= budget or not picked:
            picked.append(sha)
            budget -= n
    bad = []
    for sha in picked:
        try:
            if not case.cas.verify(sha):
                bad.append(sha)
        except Exception as e:  # noqa: BLE001
            bad.append(f"{sha} ({type(e).__name__})")
    job = con.execute("SELECT id, status, result, finished_at FROM jobs WHERE kind='verify' ORDER BY id DESC LIMIT 1"
                      ).fetchone()
    last = None
    if job:
        try:
            res = json.loads(job[2] or "{}") or {}
        except ValueError:
            res = {}
        last = {"job_id": job[0], "status": job[1], "finished_at": job[3], "checked": res.get("checked"),
                "failed": len(res.get("failed") or [])}
    status = "fail" if bad or (last and last["failed"]) else "ok"
    summ = f"{len(picked) - len(bad)}/{len(picked)} sampled natives re-hash correctly (of {total:,} stored)"
    if last:
        summ += (f"; last full verification: {last['checked'] or 0:,} checked, {last['failed']} failed"
                 if last["status"] == "done" else f"; last full verification job {last['status']}")
    else:
        summ += "; no full verification run yet"
    return _check("cas", status, summ, {"sampled": len(picked), "failed": bad, "stored_blobs": total,
                                         "stored_bytes": total_bytes, "last_full_verify": last})


def check_manifest(case, full: bool) -> dict:
    m = audit_chain.previous_manifest(case.path)
    if not m:
        return _check("manifest", "warn", "manifest.json missing or unreadable", {})
    problems, notes = [], []
    store = os.path.join(case.path, "store")
    on_disk = {f: os.path.getsize(os.path.join(store, f)) for f in os.listdir(store) if f.endswith(".dat")} \
        if os.path.isdir(store) else {}
    listed = m.get("packs") or {}
    for f, size in sorted(on_disk.items()):
        if f not in listed:
            notes.append(f"{f}: not in manifest yet (written after the last manifest update)")
        elif size < listed[f]:
            problems.append(f"{f}: smaller than recorded ({size:,} < {listed[f]:,} bytes)")
        elif size > listed[f]:
            notes.append(f"{f}: grew by {size - listed[f]:,} bytes since the last manifest update")
    for f in listed:
        if f not in on_disk:
            problems.append(f"{f}: listed in manifest.json but missing from store/")
    seg_checked = 0
    for f, ph in sorted((m.get("pack_hashes") or {}).items()):
        p = os.path.join(store, f)
        if not os.path.exists(p):
            continue
        segs = ph.get("segments") or []
        todo = segs if full else [s for s in segs[-1:] if s[1] - s[0] <= QUICK_PACK_SEGMENT_MAX]
        for a, b, h in todo:
            if os.path.getsize(p) < b:
                problems.append(f"{f}: shorter than recorded segment {a}-{b}")
                continue
            seg_checked += 1
            if audit_chain._sha_range(p, a, b) != h:
                problems.append(f"{f}: bytes {a:,}-{b:,} changed (SHA-256 differs from manifest.json)")
    anc = m.get("audit_chain") or {}
    if anc.get("head_id"):
        r = audit_chain.check_anchor(case.db, anc["head_id"], anc.get("head_hash") or "")
        if not r["ok"]:
            problems.append(f"audit chain anchor in manifest.json: {r['reason']}")
    elif "audit_chain" not in m:
        notes.append("manifest.json predates chain anchoring (written by an earlier version)")
    if "pack_hashes" not in m:
        notes.append("manifest.json has no pack hashes yet (written by an earlier version)")
    status = "fail" if problems else ("warn" if notes else "ok")
    summ = (f"manifest.json written {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(m.get('written_at') or 0))} by "
            f"{m.get('tool_version') or '?'}; {len(on_disk)} pack(s), {seg_checked} hashed segment(s) re-checked")
    if problems:
        summ = f"{len(problems)} problem(s): {problems[0]}"
    return _check("manifest", status, summ, {"problems": problems, "notes": notes, "segments_checked": seg_checked,
                                             "anchor": anc})


def check_evidence(con) -> dict:
    rows = []
    bad = 0
    for ev_id, label, status, stored in con.execute("SELECT id, label, status, manifest_sha256 FROM evidence ORDER BY id"
                                                    ).fetchall():
        if status != "done" or not stored:
            rows.append({"id": ev_id, "label": label, "status": status, "stored": stored, "result": "not checked"})
            continue
        h = hashlib.sha256()
        pre = f"ev{ev_id}:/"
        for vp, size, sha in con.execute("SELECT vpath, size, sha256 FROM items WHERE evidence_id=? AND archive_depth=0 "
                                         "AND is_dir=0 ORDER BY vpath", (ev_id,)):
            h.update(f"{vp[len(pre):]}\t{size if size is not None else ''}\t{sha or ''}\n".encode("utf-8"))
        ok = h.hexdigest() == stored
        acq = None
        try:   # single-file evidence: recorded acquisition hashes vs the item table (analyser/ingest/file_evidence.py)
            from analyser.ingest.file_evidence import verify_acquisition
            acq = verify_acquisition(con, ev_id)
        except Exception:  # noqa: BLE001
            acq = None
        if acq is not None and acq["mismatch"]:
            ok = False
        bad += not ok
        rows.append({"id": ev_id, "label": label, "status": status, "stored": stored, "recomputed": h.hexdigest(),
                     "result": "match" if ok else "DIFFERS", **({"acquisition": acq} if acq is not None else {})})
    n = sum(1 for r in rows if r["result"] != "not checked")
    return _check("evidence", "fail" if bad else "ok",
                  f"{n - bad}/{n} evidence source manifest hashes recompute from the item table"
                  + (f"; {len(rows) - n} not checked (processing not finished)" if len(rows) > n else ""),
                  {"sources": rows})


def integrity_report(case, full: bool = False, sample: int = CAS_SAMPLE, anchor: tuple | None = None) -> dict:
    t0 = time.time()
    checks = [check_schema(case.db)]
    chain_check, chain = check_chain(case.db, full)
    checks.append(chain_check)
    checks.append(check_cas(case, sample))
    checks.append(check_manifest(case, full))
    checks.append(check_evidence(case.db))
    out = {"checked_at": time.time(), "mode": "full" if full else "quick", "tool_version": TOOL_VERSION,
           "checks": checks, "anchor": audit_chain.anchor(case.db), "flags": audit_chain.flags(case.db)}
    if anchor:
        out["anchor_check"] = audit_chain.check_anchor(case.db, anchor[0], anchor[1])
        checks.append(_check("published_anchor", "ok" if out["anchor_check"]["ok"] else "fail",
                             out["anchor_check"]["reason"], {"head_id": anchor[0], "head_hash": anchor[1]}))
    st = [c["status"] for c in checks]
    out["status"] = "fail" if "fail" in st else ("warn" if "warn" in st else "ok")
    out["secs"] = round(time.time() - t0, 2)
    return out


def _record_failures(path: str, rep: dict, actor):
    """Flag + audit every failed check (needs a write connection; read-only cases only report)."""
    fails = [c for c in rep["checks"] if c["status"] == "fail"]
    if not fails:
        return
    try:
        con = sqlite3.connect(os.path.join(path, "case.db"), timeout=30)
        try:
            if (_info(con, "read_only") or "").lower() in ("1", "true", "yes"):
                return
            for c in fails:
                d = {k: v for k, v in c["detail"].items() if k in ("breaks", "failed", "problems", "sources",
                                                                   "head_id", "head_hash")}
                if c["name"] == "audit_chain":
                    d = {"first_break": (c["detail"].get("breaks") or [None])[0], "breaks": len(c["detail"].get("breaks") or [])}
                raise_ok = audit_chain.raise_flag(con, c["name"], c["summary"], json.loads(json.dumps(d, default=str)),
                                                  actor)
                del raise_ok
            con.commit()
        finally:
            con.close()
    except sqlite3.Error:
        pass


@router.get("/cases/{c}/integrity")
def integrity(c: str, request: Request, full: bool = False, sample: int = CAS_SAMPLE, anchor_id: int | None = None,
              anchor_hash: str | None = None):
    st = state_of(request)
    path = st.case_path(c)
    st.audit_flush(5)
    sample = max(0, min(int(sample), 5000))
    with st.ro(c) as case:
        rep = integrity_report(case, full=full, sample=sample,
                               anchor=(anchor_id, anchor_hash.strip().lower()) if anchor_id and anchor_hash else None)
    _record_failures(path, rep, actor_of(request))
    with st.ro(c) as case:
        rep["flags"] = audit_chain.flags(case.db)
    st.audit(path, "integrity.check", actor_of(request), None, {
        "mode": rep["mode"], "status": rep["status"], "checks": {x["name"]: x["status"] for x in rep["checks"]},
        "chain_head": rep["anchor"].get("head_id")})
    return rep


# ------------------------------------------------------------------------------------------------ insights
def court_insights(con, add) -> None:
    """Overview insight (called from analyser/api/insights.py)."""
    try:
        fl = audit_chain.flags(con)
    except sqlite3.Error:
        return
    for kind, f in sorted(fl.items()):
        add("alert", "Case integrity problem detected",
            f"{f.get('summary') or kind}. Recorded in the audit log; see Tools \u203a Court readiness \u203a Integrity.",
            {"view": "court", "params": {}})


# ------------------------------------------------------------------------------------------------ certificate
def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write(path: str, data: bytes):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def generate_certificate(case, *, evidence_ids=None, outputs=None, formats=("docx", "pdf"), actor=None,
                         generated_at: float | None = None) -> dict:
    from .certificate_render import render
    from .certificate_render import section63 as S
    gen = time.time() if generated_at is None else float(generated_at)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    base = f"section63-{stamp}"
    ev_ids = [int(x) for x in evidence_ids] if evidence_ids else None
    csv_data = S.hash_list_csv(case.db, ev_ids)
    csv_name = base + "-hashes.csv"
    rows = csv_data.count(b"\n") - 1
    hash_list = {"name": csv_name, "sha256": _sha(csv_data), "rows": max(0, rows)}
    names = {f"{base}.{f}" for f in formats} | {csv_name}
    doc, facts = S.build(case, generated_at=gen, evidence_ids=ev_ids, selected_outputs=outputs,
                         exclude_outputs=names, hash_list=hash_list, actor=actor)
    files = []
    _write(os.path.join(out_dir, csv_name), csv_data)
    files.append({"format": "csv", "file": csv_name, "sha256": hash_list["sha256"], "bytes": len(csv_data)})
    for fmt in formats:
        data = render(doc, fmt)
        name = f"{base}.{fmt}"
        _write(os.path.join(out_dir, name), data)
        files.append({"format": fmt, "file": name, "sha256": _sha(data), "bytes": len(data)})
    case.audit("court.certificate", actor=actor, target=base, detail={
        "doc_id": facts["doc_id"], "tool_version": TOOL_VERSION, "files": files,
        "evidence_ids": ev_ids, "outputs": [o["name"] for o in facts["outputs"]],
        "audit_chain_head": facts["audit_chain"], "note": "draft template - not a certificate"})
    case.db.commit()
    return {"doc_id": facts["doc_id"], "files": files, "facts": facts}


@router.post("/cases/{c}/court/certificate")
def certificate(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    formats = [f for f in (body.get("formats") or ["docx", "pdf"]) if f in ("docx", "pdf")]
    if not formats:
        raise HTTPException(400, "formats must include docx and/or pdf")
    ev = body.get("evidence_ids")
    if ev is not None and (not isinstance(ev, list) or not all(isinstance(x, int) for x in ev)):
        raise HTTPException(400, "evidence_ids must be a list of integers")
    outs = body.get("outputs")
    if outs is not None and (not isinstance(outs, list) or not all(isinstance(x, str) for x in outs)):
        raise HTTPException(400, "outputs must be a list of file names")
    st.audit_flush(5)
    with st.rw(c) as case:
        res = generate_certificate(case, evidence_ids=ev, outputs=outs, formats=formats, actor=actor_of(request))
    res.pop("facts", None)
    return res


@router.get("/cases/{c}/court/outputs")
def list_outputs(c: str, request: Request):
    from .certificate_render.section63 import outputs
    st = state_of(request)
    with st.ro(c) as case:
        return {"items": outputs(case.path, case.db)}


def _recorded(con) -> dict:
    rec = {}
    for action, detail in con.execute("SELECT action, detail FROM audit WHERE action IN "
                                      "('court.certificate', 'court.validation') ORDER BY id"):
        try:
            d = json.loads(detail or "{}")
        except ValueError:
            continue
        for f in d.get("files") or []:
            rec[f["file"]] = {"sha256": f["sha256"], "bytes": f.get("bytes"), "kind": action.split(".", 1)[1],
                              "doc_id": d.get("doc_id") or d.get("report_id")}
    return rec


@router.get("/cases/{c}/court/files")
def court_files(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        rec = _recorded(case.db)
        d = os.path.join(case.path, "exports")
        out = []
        for name, r in rec.items():
            p = os.path.join(d, name)
            out.append({"file": name, **r, "exists": os.path.isfile(p),
                        "modified": os.path.getmtime(p) if os.path.isfile(p) else None})
        out.sort(key=lambda x: x["file"], reverse=True)
        return {"items": out}


@router.get("/cases/{c}/court/files/{name}")
def court_file(c: str, name: str, request: Request):
    st = state_of(request)
    if not _FILE_RE.match(name):
        raise HTTPException(404, "File not found")
    with st.ro(c) as case:
        rec = _recorded(case.db).get(name)
        p = os.path.join(case.path, "exports", name)
    if not rec or not os.path.isfile(p):
        raise HTTPException(404, "File not found")
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != rec["sha256"]:
        raise HTTPException(409, f"{name} no longer matches the SHA-256 recorded when it was generated")
    st.audit(st.case_path(c), "court.download", actor_of(request), name, {"sha256": rec["sha256"]})
    from .certificate_render import MEDIA
    return FileResponse(p, filename=name, media_type=MEDIA.get(name.rsplit(".", 1)[-1], "application/octet-stream"))


# ------------------------------------------------------------------------------------------------ validation
def load_engine():
    p = os.path.join(ROOT, "validation", "engine.py")
    if not os.path.exists(p):
        return None
    mod = sys.modules.get("ca_validation_engine")
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location("ca_validation_engine", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ca_validation_engine"] = mod
    spec.loader.exec_module(mod)
    return mod


def run_validation_job(case_path: str, job_id: int, opts: dict, actor=None):
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="validate", started_at=time.time(), pid=os.getpid(),
                        message="Starting validation suite")
        eng = load_engine()
        if eng is None:
            raise RuntimeError("the validation suite (validation/engine.py) is not part of this installation")
        steps = [0]

        def progress(phase, msg):
            steps[0] += 1
            try:
                case.job_update(job_id, phase=phase, message=msg[:300], done=steps[0], total=max(steps[0] + 1, 12))
            except sqlite3.Error:
                pass
        suites = tuple(s for s in (opts.get("suites") or eng.ALL_SUITES) if s in eng.ALL_SUITES)
        rep = eng.run(os.path.join(case_path, "exports"), suites=suites, ocr=bool(opts.get("ocr")),
                      corpus_only=opts.get("corpus_only"), progress=progress, examiner=actor,
                      dataset=opts.get("dataset"))
        result = {"report_id": rep["report_id"], "verdict": rep["summary"]["verdict"],
                  "counts": rep["summary"]["counts"], "files": rep.get("files", []),
                  "failed": [{"id": t["id"], "title": t["title"], "expected": t["expected"], "actual": t["actual"]}
                             for t in rep["test_cases"] if t["result"] == "FAIL"][:50],
                  "duration_secs": rep["summary"]["duration_secs"]}
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(),
                        message=f"Validation {result['verdict']}: " + ", ".join(
                            f"{k} {v}" for k, v in sorted(result["counts"].items())))
        case.audit("court.validation", actor=actor, target=rep["report_id"], detail={
            "report_id": rep["report_id"], "verdict": result["verdict"], "counts": result["counts"],
            "files": rep.get("files", []), "tool_version": TOOL_VERSION, "suites": list(suites)})
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
            case.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                            finished_at=time.time())
        except sqlite3.Error:
            pass
    finally:
        case.close()


@router.post("/cases/{c}/court/validation")
def start_validation(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    path = st.case_path(c)
    if load_engine() is None:
        raise HTTPException(503, "The validation suite (validation/engine.py) is not part of this installation")
    opts = {"suites": [s for s in (body.get("suites") or []) if isinstance(s, str)] or None,
            "ocr": bool(body.get("ocr")), "corpus_only": body.get("corpus_only") or None}
    with st.rw(c) as case:
        running = case.db.execute("SELECT id FROM jobs WHERE kind='validation' AND status IN ('queued','running')"
                                  ).fetchone()
        if running:
            raise HTTPException(409, f"A validation run is already in progress (job {running[0]})")
        job_id = case.job_create("validation", opts)
    st.audit(path, "court.validation.start", actor_of(request), str(job_id), opts)
    st.start_job_thread(path, job_id, run_validation_job, path, job_id, opts, actor_of(request))
    return {"job_id": job_id}


@router.get("/cases/{c}/court/validation")
def list_validation(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        out = []
        for r in case.db.execute("SELECT id, status, phase, message, params, result, started_at, finished_at FROM jobs "
                                 "WHERE kind='validation' ORDER BY id DESC LIMIT 50"):
            d = dict(r)
            for k in ("params", "result"):
                try:
                    d[k] = json.loads(d[k]) if d[k] else None
                except ValueError:
                    pass
            out.append(d)
        return {"items": out, "available": load_engine() is not None}


# ------------------------------------------------------------------------------------------------ docs
def _doc_path(name: str) -> str | None:
    for d in DOC_DIRS:
        p = os.path.join(d, name + ".md")
        if os.path.isfile(p):
            return p
    return None


@router.get("/court/docs")
def docs_list():
    out = []
    for n in sorted(DOC_NAMES):
        p = _doc_path(n)
        if p:
            with open(p, encoding="utf-8") as f:
                first = next((ln.lstrip("# ").strip() for ln in f if ln.strip()), n)
            out.append({"name": n, "title": first})
    return {"items": out}


@router.get("/court/docs/{name}")
def docs_get(name: str):
    if name not in DOC_NAMES:
        raise HTTPException(404, "Document not found")
    p = _doc_path(name)
    if not p:
        raise HTTPException(404, "Document not included in this installation")
    with open(p, encoding="utf-8") as f:
        return PlainTextResponse(f.read(), media_type="text/markdown; charset=utf-8")


__all__ = ["router", "court_insights", "integrity_report", "generate_certificate", "TOOL_NAME"]
