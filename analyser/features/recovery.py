"""Deleted-data recovery parity: signature analysis, deleted-file status, metadata carving, "Refine volume
snapshot" (docs/validation/recovery-parity.md).

  GET  /api/cases/{c}/refine/steps                     the steps and their settings (+ evidence applicability)
  POST /api/cases/{c}/refine {evidence_id, steps, options?, item_ids?}
                                                       run processing steps later on an evidence item or a selection
                                                       (disk images: queued ingest job; other evidence: signature
                                                       analysis / known-file matching run directly)
  GET  /api/cases/{c}/refine/runs?evidence_id=         refine runs (steps, settings, job state, results)
  GET  /api/cases/{c}/recovery/summary                 counts by signature status / deleted-file status / metacarved
  GET  /api/cases/{c}/items/{id}/recovery              signature analysis, deleted-file status, metadata-carving
                                                       provenance of one item

Hooks: on_ingest_finalise (signature analysis of items not analysed yet + refine-run bookkeeping),
recovery_insights(con, add) (Overview), recovery_overview(con) (Overview counts), exception_summary(con) /
exception_blocks(summary) (processing exception report), report_lines(con) (court report processing record).
"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso
from analyser.extract.sigstatus import LABELS as SIG_LABELS
from analyser.extract.sigstatus import SHORT as SIG_SHORT
from analyser.extract.sigstatus import STATUSES as SIG_STATUSES
from analyser.extract.sigstatus import signature_status
from analyser.image.overwrite import STATUS_LABELS as DEL_LABELS
from analyser.image.overwrite import STATUSES as DEL_STATUSES
from analyser.ingest.recovery_ingest import IMAGE_ONLY, STEP_LABELS, STEPS

router = APIRouter()
HEAD_CHECK_MAX = 5000


def _jl(v, default=None):
    if v is None or v == "":
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _has(con, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# ============================================================================== signature analysis
def _head(case, iid: int, sha: str | None, loc: str | None, n: int = 4096) -> bytes | None:
    try:
        if sha and case is not None and case.cas.has(sha):
            return case.cas.read(sha, 0, n)
    except Exception:  # noqa: BLE001
        pass
    if loc:
        try:
            from analyser.ingest import image_ingest as ii
            with ii.open_locator(json.loads(loc)) as fh:
                return fh.read(n)
        except Exception:  # noqa: BLE001
            return None
    return None


def run_signature_analysis(con, case=None, *, evidence_id: int | None = None, item_ids: list[int] | None = None,
                           force: bool = False, head_check: bool = True) -> dict:
    """Compute sig_analysis rows (missing / stale ones, or all in scope with ``force``). Returns counts."""
    w = ["i.is_dir=0", "(i.category IS NOT NULL OR i.mime IS NOT NULL)"]
    args: list = []
    if evidence_id is not None:
        w.append("i.evidence_id=?")
        args.append(evidence_id)
    if item_ids:
        w.append(f"i.id IN ({','.join('?' * len(item_ids))})")
        args += list(item_ids)
    if not force:
        w.append("(s.item_id IS NULL OR s.true_mime IS NOT i.mime OR s.name_ext IS NOT COALESCE(i.ext, ''))")
    fsj = "LEFT JOIN fs_meta f ON f.item_id=i.id" if _has(con, "fs_meta") else ""
    locc = "f.locator" if fsj else "NULL"
    rows = con.execute(f"SELECT i.id, i.ext, i.mime, i.category, i.ext_mismatch, i.size, i.status, i.sha256, "
                       f"{locc} FROM items i LEFT JOIN sig_analysis s ON s.item_id=i.id {fsj} WHERE "
                       + " AND ".join(w), args).fetchall()
    now = time.time()
    counts: dict[str, int] = {}
    checked = 0
    batch = []
    for iid, ext, mime, cat, mm, size, status, sha, loc in rows:
        st = signature_status(ext, mime, cat, mm, size, status)
        if st is None:
            continue
        if head_check and st["status"] in ("unknown_signature", "unknown") and checked < HEAD_CHECK_MAX:
            checked += 1
            h = _head(case, iid, sha, loc)
            if h is not None and h and not h.strip(b"\0"):
                st = signature_status(ext, mime, cat, mm, size, status, zero_filled=True)
        counts[st["status"]] = counts.get(st["status"], 0) + 1
        batch.append((iid, st["status"], (ext or "").lower(), st["true_ext"], mime, st["true_category"],
                      st["detail"], now))
        if len(batch) >= 2000:
            _write_sig(con, batch)
            batch = []
    _write_sig(con, batch)
    return {"analysed": sum(counts.values()), "by_status": counts, "content_checked": checked}


def _write_sig(con, batch):
    if batch:
        con.executemany("INSERT OR REPLACE INTO sig_analysis(item_id, status, name_ext, true_ext, true_mime, "
                        "true_category, detail, analysed_at) VALUES (?,?,?,?,?,?,?,?)", batch)


def sig_status_of(con, ids: list[int]) -> dict[int, str]:
    """item id -> signature status (for result rows)."""
    out: dict[int, str] = {}
    if not ids:
        return out
    try:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for iid, st in con.execute(f"SELECT item_id, status FROM sig_analysis WHERE item_id IN "
                                       f"({','.join('?' * len(part))})", part):
                out[iid] = st
    except Exception:  # noqa: BLE001 - older case without the table
        return {}
    return out


def deleted_status_of(con, ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    if not ids:
        return out
    try:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for iid, st in con.execute(f"SELECT item_id, status FROM recovery_status WHERE item_id IN "
                                       f"({','.join('?' * len(part))})", part):
                out[iid] = st
    except Exception:  # noqa: BLE001
        return {}
    return out


def search_filters(f: dict, w: list, p: list) -> None:
    """Search filters (analyser/api/search.py): sig_status [list], deleted_status [list], metacarved bool."""
    from analyser.api.util import str_list
    sig = [s for s in str_list(f.get("sig_status")) if s in SIG_STATUSES]
    if f.get("sig_status") is not None and str_list(f.get("sig_status")):
        if sig:
            w.append(f"i.id IN (SELECT item_id FROM sig_analysis WHERE status IN ({','.join('?' * len(sig))}))")
            p.extend(sig)
        else:
            w.append("0")
    ds = [s for s in str_list(f.get("deleted_status")) if s in DEL_STATUSES]
    if f.get("deleted_status") is not None and str_list(f.get("deleted_status")):
        if ds:
            w.append(f"i.id IN (SELECT item_id FROM recovery_status WHERE status IN ({','.join('?' * len(ds))}))")
            p.extend(ds)
        else:
            w.append("0")
    if f.get("metacarved") is not None:
        cond = "json_extract(i.meta, '$.metacarved') IS NOT NULL"
        w.append(f"CASE WHEN json_valid(i.meta) THEN {cond} ELSE 0 END" if f["metacarved"] else
                 f"NOT (CASE WHEN json_valid(i.meta) THEN {cond} ELSE 0 END)")


def search_facets(con) -> dict:
    """Facets over the current result (temp._m): sig_status, deleted_status - only when present."""
    out: dict = {}
    sig = con.execute("SELECT s.status, COUNT(*) FROM temp._m m JOIN sig_analysis s ON s.item_id=m.id "
                      "GROUP BY s.status").fetchall() \
        if con.execute("SELECT 1 FROM sig_analysis LIMIT 1").fetchone() else []
    if sig:
        order = {k: i for i, k in enumerate(SIG_STATUSES)}
        out["sig_status"] = [{"value": k, "label": SIG_SHORT.get(k, k), "count": n}
                             for k, n in sorted(sig, key=lambda r: order.get(r[0], 99))]
    ds = con.execute("SELECT r.status, COUNT(*) FROM recovery_status r JOIN temp._m m ON m.id=r.item_id "
                     "GROUP BY r.status").fetchall() \
        if con.execute("SELECT 1 FROM recovery_status LIMIT 1").fetchone() else []
    if ds:
        order = {k: i for i, k in enumerate(DEL_STATUSES)}
        out["deleted_status"] = [{"value": k, "label": DEL_LABELS.get(k, k).replace("Deleted - ", "").capitalize(),
                                  "count": n} for k, n in sorted(ds, key=lambda r: order.get(r[0], 99))]
    return out


# ============================================================================== finalise hook
def on_ingest_finalise(case, actor):
    con = case.db
    if not _has(con, "sig_analysis"):
        return None
    res = run_signature_analysis(con, case)
    runs = con.execute("SELECT id, evidence_id, steps, options, item_ids, result FROM refine_runs "
                       "WHERE status='running'").fetchall() if _has(con, "refine_runs") else []
    for rid, ev_id, steps_j, opts_j, ids_j, result_j in runs:
        steps = set(_jl(steps_j, []) or [])
        result = _jl(result_j, {}) or {}
        ids = _jl(ids_j, None)
        if "signature_analysis" in steps:
            r = con.execute("SELECT status, COUNT(*) FROM sig_analysis WHERE item_id IN (SELECT id FROM items WHERE "
                            "evidence_id=?)" + (f" AND item_id IN ({','.join('?' * len(ids))})" if ids else "")
                            + " GROUP BY status", [ev_id] + (list(ids) if ids else [])).fetchall()
            result["signature_analysis"] = {k: v for k, v in r}
        if "known_files" in steps:
            result["known_files"] = _match_hashsets(case, actor)
        if "hashing" in steps:
            result["hashing"] = {"hashed_items": con.execute(
                "SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND sha256 IS NOT NULL",
                (ev_id,)).fetchone()[0], "not_hashed": con.execute(
                "SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND sha256 IS NULL",
                (ev_id,)).fetchone()[0]}
        if "windows_artifacts" in steps:
            result["windows_artifacts"] = _queue_windows(case, ev_id, actor)
        con.execute("UPDATE refine_runs SET status='done', finished_at=?, result=? WHERE id=?",
                    (time.time(), json.dumps(result, default=str), rid))
        case.audit("refine.done", actor=actor, target=f"ev{ev_id}", detail={"run_id": rid, "steps": sorted(steps),
                                                                          "result": result})
    return {"signature_analysis": res, "refine_runs": len(runs)} if (res["analysed"] or runs) else None


def _match_hashsets(case, actor) -> dict:
    try:
        from analyser.features import hashlib_store as lib
        from analyser.features.hashsets import match_case, open_case_conn
        sets = [s["uid"] for s in lib.list_sets()] if hasattr(lib, "list_sets") else []
        if not sets:
            return {"sets": 0, "note": "no hash sets in the library"}
        case.db.commit()
        con = open_case_conn(case.path)
        try:
            r = match_case(con, sets, actor=actor, trigger="refine")
        finally:
            con.close()
        return {"sets": len(r.get("sets") or []), "items": r.get("items"), "hits": r.get("hits")}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _queue_windows(case, ev_id: int, actor) -> dict:
    try:
        from analyser.ingest.reprocess import create_reparse_job
        return create_reparse_job(case, ["windows"], ev_id, actor)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


# ============================================================================== overview / reports
def recovery_overview(con) -> dict | None:
    if not _has(con, "sig_analysis"):
        return None
    sig = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM sig_analysis GROUP BY status")}
    dels = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM recovery_status GROUP BY status")}
    mc = con.execute("SELECT COUNT(*) FROM items WHERE json_valid(meta) AND json_extract(meta, '$.metacarved') "
                     "IS NOT NULL AND is_dir=0").fetchone()[0]
    if not sig and not dels and not mc:
        return None
    return {"signature": [{"status": s, "label": SIG_LABELS[s], "short": SIG_SHORT[s], "count": sig.get(s, 0)}
                          for s in SIG_STATUSES],
            "deleted": [{"status": s, "label": DEL_LABELS[s], "count": dels.get(s, 0)} for s in DEL_STATUSES],
            "metacarved": mc}


def recovery_insights(con, add) -> None:
    ov = recovery_overview(con)
    if not ov:
        return
    by = {x["status"]: x["count"] for x in ov["signature"]}
    if by.get("unknown_signature"):
        n = by["unknown_signature"]
        add("warn", f"{n} file{'s' if n != 1 else ''} with an unknown signature for the type the extension claims",
            "The extension names a binary format but the content does not start with that format's signature "
            "(damaged, encrypted, wiped or disguised content).",
            {"view": "search", "params": {"filters": {"sig_status": ["unknown_signature"]}}})
    d = {x["status"]: x["count"] for x in ov["deleted"]}
    if d.get("overwritten") or d.get("partially_overwritten"):
        n = d.get("overwritten", 0) + d.get("partially_overwritten", 0)
        add("info", f"{n} deleted file{'s are' if n != 1 else ' is'} fully or partly overwritten",
            f"{d.get('overwritten', 0)} fully, {d.get('partially_overwritten', 0)} partly: their clusters are now "
            "allocated to other files. Overwritten bytes are not presented as the deleted files' content.",
            {"view": "search", "params": {"filters": {"deleted_status": ["overwritten", "partially_overwritten"]}}})
    if ov["metacarved"]:
        add("info", f"{ov['metacarved']} file{'s' if ov['metacarved'] != 1 else ''} recovered by metadata carving",
            "Names, sizes and times recovered from orphaned file-system records (MFT / index / directory entries, "
            "journal).", {"view": "search", "params": {"filters": {"metacarved": True}}})


def exception_summary(con) -> dict | None:
    ov = recovery_overview(con)
    if not ov:
        return None
    runs = []
    if _has(con, "refine_runs"):
        for r in con.execute("SELECT id, evidence_id, actor, steps, options, item_ids, status, created_at, "
                             "finished_at, result FROM refine_runs ORDER BY id"):
            runs.append({"id": r[0], "evidence_id": r[1], "actor": r[2], "steps": _jl(r[3], []),
                         "options": _jl(r[4], {}), "items": len(_jl(r[5], []) or []) or None, "status": r[6],
                         "created_at": r[7], "finished_at": r[8], "result": _jl(r[9], {})})
    ov["refine_runs"] = runs
    return ov


def _n(v) -> str:
    return f"{v:,}" if isinstance(v, int) else ("\u2014" if v is None else str(v))


def exception_blocks(rec: dict | None) -> list:
    """Report blocks for the exception report / annex (neutral wording)."""
    if not rec:
        return []
    out: list = [{"t": "subhead", "text": "File signature analysis and deleted-file status"}]
    out.append({"t": "p", "text": (
        "Each file's content type, identified from its internal signature and structure, was compared with the "
        "type its file-name extension claims. For deleted entries read from disk images, the clusters recorded for "
        "the entry were checked against the volume's current allocation structures; bytes in clusters that are "
        "now allocated to other files are not presented as the deleted file's content.")})
    out.append({"t": "table", "columns": [{"label": "Signature status", "w": 70},
                                          {"label": "Items", "w": 30, "align": "right"}],
                "rows": [[x["label"], _n(x["count"])] for x in rec["signature"] if x["count"]],
                "empty": "No signature analysis results are recorded."})
    if any(x["count"] for x in rec["deleted"]):
        out.append({"t": "table", "columns": [{"label": "Deleted-file status", "w": 70},
                                              {"label": "Items", "w": 30, "align": "right"}],
                    "rows": [[x["label"], _n(x["count"])] for x in rec["deleted"] if x["count"]], "empty": ""})
    if rec.get("metacarved"):
        out.append({"t": "p", "text": f"Files recovered by metadata carving (orphaned file-system records): "
                                      f"{_n(rec['metacarved'])}."})
    if rec.get("refine_runs"):
        out.append({"t": "p", "text": "Processing steps run later (Refine volume snapshot)", "style": "strong"})
        out.append({"t": "table", "columns": [
            {"label": "Run", "w": 7, "align": "right"}, {"label": "Evidence", "w": 10},
            {"label": "Steps", "w": 38}, {"label": "Settings", "w": 25}, {"label": "Status", "w": 20}],
            "rows": [[str(r["id"]), f"#{r['evidence_id']}", ", ".join(STEP_LABELS.get(s, s) for s in r["steps"]),
                      json.dumps(r["options"], sort_keys=True)[:300] if r["options"] else "defaults",
                      f"{r['status']}" + (f", {_n(r['items'])} selected items" if r["items"] else "")
                      + (f", {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(r['finished_at']))}"
                         if r.get("finished_at") else "")] for r in rec["refine_runs"]], "empty": ""})
    return out


# ============================================================================== API
class RefineIn(BaseModel):
    evidence_id: int
    steps: list[str]
    options: dict | None = None
    item_ids: list[int] | None = None


STEP_INFO = [
    {"id": s, "label": STEP_LABELS[s], "image_only": s in IMAGE_ONLY,
     "selection": s not in ("metadata_carving", "file_carving"),
     "settings": {"metadata_carving": {"scope": ["unallocated", "all"], "indx_slack": True, "journal": True},
                  "file_carving": {"types": None, "alignment": [512, 4096, 1], "keep_invalid": False},
                  "signature_analysis": {}, "hashing": {"algorithms": ["md5", "sha1", "sha256"]},
                  "known_files": {}, "deleted_status": {}, "windows_artifacts": {}}.get(s, {})}
    for s in STEPS]


@router.get("/cases/{c}/refine/steps")
def refine_steps(c: str, request: Request):
    with state_of(request).ro(c) as case:
        evs = []
        for r in case.db.execute("SELECT e.id, e.label FROM evidence e ORDER BY e.id"):
            img = False
            try:
                img = case.db.execute("SELECT 1 FROM evidence_image WHERE evidence_id=?", (r[0],)).fetchone() \
                    is not None
            except Exception:  # noqa: BLE001
                pass
            evs.append({"id": r[0], "label": r[1], "image": img})
    return {"steps": STEP_INFO, "evidence": evs}


@router.post("/cases/{c}/refine")
def start_refine(c: str, body: RefineIn, request: Request):
    from analyser.ingest.recovery_ingest import create_refine_job
    st = state_of(request)
    actor = actor_of(request)
    steps = [s for s in STEPS if s in set(body.steps)]
    if not steps or len(steps) != len(set(body.steps)):
        raise HTTPException(400, f"Unknown or no steps: {body.steps}; known: {list(STEPS)}")
    with st.rw(c) as case:
        con = case.db
        if con.execute("SELECT 1 FROM evidence WHERE id=?", (body.evidence_id,)).fetchone() is None:
            raise HTTPException(404, f"Evidence not found: {body.evidence_id}")
        is_img = False
        try:
            is_img = con.execute("SELECT 1 FROM evidence_image WHERE evidence_id=?",
                                 (body.evidence_id,)).fetchone() is not None
        except Exception:  # noqa: BLE001
            pass
        ids = None
        if body.item_ids:
            ids = [r[0] for r in con.execute(
                f"SELECT id FROM items WHERE evidence_id=? AND id IN ({','.join('?' * len(body.item_ids))})",
                [body.evidence_id] + list(body.item_ids))]
            if not ids:
                raise HTTPException(400, "None of the selected items belongs to this evidence")
        if not is_img:
            bad = [s for s in steps if s in IMAGE_ONLY or s == "windows_artifacts"]
            if bad:
                raise HTTPException(400, f"Step(s) {', '.join(bad)} need a disk-image evidence")
            return _refine_direct(case, body.evidence_id, steps, body.options or {}, ids, actor)
        try:
            out = create_refine_job(case, body.evidence_id, steps, body.options or {}, ids, actor, commit=False)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        job_id = out["job_id"]
        busy = [x["pid"] for x in con.execute(
            "SELECT pid FROM jobs WHERE kind='ingest' AND id<>? AND pid IS NOT NULL AND status IN ('running','queued')",
            (job_id,))]
        case_path = case.path
    from analyser.api.routes.cases import spawn_ingest
    from analyser.api.state import pid_alive
    if not any(pid_alive(p) for p in busy):
        try:
            pid = spawn_ingest(case_path, job_id)
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, job_id))
        except Exception as e:  # noqa: BLE001
            with st.rw(path=case_path) as case:
                case.job_update(job_id, status="failed", message=f"Could not start refine job: {e}",
                                finished_at=time.time())
                case.db.execute("UPDATE refine_runs SET status='failed' WHERE id=?", (out["run_id"],))
            raise HTTPException(500, f"Could not start refine job: {e}")
    with st.ro(c) as case:
        return _run_out(case.db, out["run_id"])


def _refine_direct(case, ev_id: int, steps: list[str], options: dict, ids, actor) -> dict:
    """Non-image evidence: DB-level steps run now (recorded like a job)."""
    con = case.db
    now = time.time()
    cur = con.execute("INSERT INTO refine_runs(evidence_id, actor, steps, options, item_ids, status, created_at, "
                      "started_at) VALUES (?,?,?,?,?,?,?,?)", (ev_id, actor, json.dumps(steps), json.dumps(options),
                                                                 json.dumps(ids) if ids else None, "running", now,
                                                                 now))
    rid = cur.lastrowid
    result: dict = {}
    if "signature_analysis" in steps:
        result["signature_analysis"] = run_signature_analysis(con, case, evidence_id=ev_id, item_ids=ids,
                                                              force=True)
    if "known_files" in steps:
        result["known_files"] = _match_hashsets(case, actor)
    con.execute("UPDATE refine_runs SET status='done', finished_at=?, result=? WHERE id=?",
                (time.time(), json.dumps(result, default=str), rid))
    case.audit("refine.done", actor=actor, target=f"ev{ev_id}", detail={"run_id": rid, "steps": steps,
                                                                      "options": options, "result": result})
    con.commit()
    return _run_out(con, rid)


def _run_out(con, rid: int) -> dict:
    r = con.execute("SELECT * FROM refine_runs WHERE id=?", (rid,)).fetchone()
    job = None
    if r["job_id"]:
        j = con.execute("SELECT id, status, message, done, total, phase FROM jobs WHERE id=?",
                        (r["job_id"],)).fetchone()
        if j:
            job = {"id": j[0], "status": j[1], "message": j[2], "done": j[3] or 0, "total": j[4] or 0, "phase": j[5]}
    status = r["status"]
    if job and job["status"] in ("failed", "cancelled") and status in ("queued", "running"):
        status = job["status"]
    return {"id": r["id"], "evidence_id": r["evidence_id"], "actor": r["actor"], "steps": _jl(r["steps"], []),
            "step_labels": [STEP_LABELS.get(s, s) for s in _jl(r["steps"], [])], "options": _jl(r["options"], {}),
            "items": len(_jl(r["item_ids"], []) or []) or None, "status": status, "created_at": iso(r["created_at"]),
            "started_at": iso(r["started_at"]), "finished_at": iso(r["finished_at"]), "result": _jl(r["result"], {}),
            "job": job}


@router.get("/cases/{c}/refine/runs")
def refine_runs(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        if not _has(con, "refine_runs"):
            return {"runs": []}
        q = "SELECT id FROM refine_runs" + (" WHERE evidence_id=?" if evidence_id is not None else "") + \
            " ORDER BY id DESC LIMIT 100"
        ids = [r[0] for r in con.execute(q, (evidence_id,) if evidence_id is not None else ())]
        return {"runs": [_run_out(con, i) for i in ids]}


@router.get("/cases/{c}/recovery/summary")
def recovery_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return recovery_overview(case.db) or {"signature": [], "deleted": [], "metacarved": 0}


@router.get("/cases/{c}/items/{item_id}/recovery")
def item_recovery(c: str, item_id: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        it = con.execute("SELECT id, name, ext, mime, category, ext_mismatch, meta FROM items WHERE id=?",
                         (item_id,)).fetchone()
        if it is None:
            raise HTTPException(404, f"Item not found: {item_id}")
        out: dict = {"item_id": item_id, "signature": None, "deleted": None, "metacarved": None}
        if _has(con, "sig_analysis"):
            s = con.execute("SELECT * FROM sig_analysis WHERE item_id=?", (item_id,)).fetchone()
            if s:
                out["signature"] = {"status": s["status"], "label": SIG_LABELS.get(s["status"], s["status"]),
                                    "short": SIG_SHORT.get(s["status"], s["status"]), "name_ext": s["name_ext"],
                                    "true_ext": s["true_ext"], "true_mime": s["true_mime"],
                                    "true_category": s["true_category"], "detail": s["detail"],
                                    "analysed_at": iso(s["analysed_at"])}
            else:
                st = signature_status(it["ext"], it["mime"], it["category"], it["ext_mismatch"], None)
                if st:
                    out["signature"] = {**st, "label": SIG_LABELS[st["status"]], "short": SIG_SHORT[st["status"]],
                                        "name_ext": it["ext"], "analysed_at": None, "computed": True}
        if _has(con, "recovery_status"):
            d = con.execute("SELECT * FROM recovery_status WHERE item_id=?", (item_id,)).fetchone()
            if d:
                out["deleted"] = {"status": d["status"], "label": DEL_LABELS.get(d["status"], d["status"]),
                                  "overwritten_pct": d["overwritten_pct"], "ranges": _jl(d["ranges"], []),
                                  "units": d["units"], "allocated_units": d["allocated_units"],
                                  "unit_size": d["unit_size"], "method": d["method"],
                                  "allocation_source": d["allocation_source"], "content": d["content"],
                                  "checked_at": iso(d["checked_at"])}
        m = _jl(it["meta"], {}) or {}
        if isinstance(m, dict):
            out["metacarved"] = m.get("metacarved")
            if isinstance(m.get("recovery"), dict):
                out["content_note"] = m["recovery"].get("note")
        if out["deleted"] and out["deleted"]["status"] == "fragmentation_suspected" and not out.get("content_note"):
            f = con.execute("SELECT note FROM fs_meta WHERE item_id=?", (item_id,)).fetchone()
            parts = [x for x in (f[0] if f and f[0] else "").split("; ") if x.startswith("fragmentation suspected")]
            out["content_note"] = parts[0] if parts else None
        return out
