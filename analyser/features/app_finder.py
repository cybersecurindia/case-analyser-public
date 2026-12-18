"""App Finder - decode SQLite databases of apps no built-in parser knows (docs/validation/app-finder.md).

Like Cellebrite PA "App Genie" / AXIOM "Dynamic App Finder": every SQLite database that no built-in parser
claimed (no ``meta.parser`` from the mobile / socials / browser / phone-database parsers, no custom artifact
definition) is profiled and its tables are scored as chat / call / contact / location / web / transaction /
other (notes). Proposals are CANDIDATES - investigative aids with a confidence score and plain-language reasons -
never evidence until the examiner accepts one. Accepting writes ordinary artifacts (chat.message + comms so the
messages appear in Conversations, Timeline, the communications graph and search; phone.call; contact; media.gps;
web.visit; finance.transaction; note) with locator ``appfinder:<candidate_id>:<rowid>`` and data
``{app, heuristic: true, candidate_id, mapping_hash}``; optionally the mapping is saved as a custom artifact
definition (analyser/features/custom_artifacts.py) so the same app decodes automatically in later ingests.

Detection runs (a) in the ingest finalise hook and (b) on demand (job). Evidence is never modified: each database
is copied to a private temporary file (its -wal sibling, when in the case, is applied to the copy - same code as
ingest) and opened read-only / immutable. Recovered records (``db.recovered_record`` artifacts from the WAL /
journal / free pages of the same database) of a candidate's table are decoded with the same mapping and marked.

  GET  /api/cases/{c}/app-finder/candidates?status=&kind=&min_confidence=&item_id=&page=&page_size=
       -> {total, page, page_size, items: [candidate]}
  GET  /api/cases/{c}/app-finder/candidates/{id}         candidate + profile + joins + 50 decoded preview rows
                                                         + decoded recovered rows + tables [{name, columns:
                                                         [{name, type, pk}]}] of the whole database
  POST /api/cases/{c}/app-finder/candidates/{id}/preview {mapping, limit?, offset?} -> {rows, errors?}
                                                         (computes only: allowed on read-only cases)
  POST /api/cases/{c}/app-finder/candidates/{id}/accept  {mapping?, app_name?, save_definition?, include_recovered?}
                                                         -> {artifacts_added, recovered, definition_id?}
  POST /api/cases/{c}/app-finder/candidates/{id}/reject  {reason?}
  POST /api/cases/{c}/app-finder/run                     {item_ids?} -> {job_id}   (re-detect; audited)
  GET  /api/cases/{c}/app-finder/summary                 counts by status / kind, databases scanned, last run

Audit: app_finder.run, app_finder.accept (with ``edited`` + both mapping hashes when the examiner changed the
mapping), app_finder.reject, app_finder.definition_saved. Read-only cases: GETs + preview only (central guard,
analyser/edition.py); reader edition: run and accept are processing and are refused.

Set CASE_ANALYSER_APP_FINDER=0 to skip detection in the ingest finalise hook.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks
from analyser.core.case import Case
from analyser.core.categories import ENTITY_TYPES
from analyser.extract.app_finder import ENGINE_VERSION
from analyser.extract.app_finder import decode as DEC
from analyser.extract.app_finder.detect import detect_db

router = APIRouter()

ENV = "CASE_ANALYSER_APP_FINDER"
MAX_DB = 1024 * 1024 * 1024
MAX_WAL = 256 * 1024 * 1024
FINALISE_BUDGET = 120.0        # seconds for all databases in one ingest finalise (rest: on-demand run)
PREVIEW_ROWS = 50
MAX_PREVIEW = 200
SQLITE_MAGIC = b"SQLite format 3\x00"
SIDECARS = ("-wal", "-journal", "-shm")
STATUSES = ("new", "accepted", "rejected")
_cache_lock = threading.Lock()
CACHE_FILES = 6


# ======================================================================= items
def _items(con, item_ids: list[int] | None = None):
    sql = ("SELECT id, name, vpath, size, sha256, stored, status, meta, mime, is_dir, evidence_id, archive_depth "
           "FROM items WHERE is_dir=0 AND COALESCE(size,0) > 0 AND COALESCE(status,'ok') NOT IN ('encrypted') "
           "AND (mime = 'application/vnd.sqlite3' OR (json_valid(meta) AND json_extract(meta, '$.tables') IS NOT NULL))")
    args: list = []
    if item_ids:
        sql += f" AND id IN ({qmarks(len(item_ids))})"
        args += item_ids
    rows = con.execute(sql + " ORDER BY id", args).fetchall()
    return [r for r in rows if not any((r["name"] or "").lower().endswith(s) for s in SIDECARS)]


def claimed_by(con, row) -> str | None:
    """Why a database is NOT for App Finder: a built-in parser or a custom definition already decodes it."""
    try:
        meta = json.loads(row["meta"] or "{}") or {}
    except ValueError:
        meta = {}
    if meta.get("parser"):
        return f"decoded by the built-in parser {meta['parser']!r}"
    try:
        r = con.execute("SELECT def_key FROM custom_artifact_out WHERE item_id=? LIMIT 1", (row["id"],)).fetchone()
        if r:
            return f"decoded by the custom artifact definition {r[0]}"
    except sqlite3.Error:
        pass
    return None


def materialise(case: Case, row, dst: str) -> dict:
    """Copy the database (and apply its -wal sibling, when the case holds it) to ``dst``. Returns info."""
    from analyser.api import content
    src = content.locate(case, row)
    if src is None:
        raise FileNotFoundError("native content of the database is not available")
    if src[2] > MAX_DB:
        raise OverflowError(f"database larger than {MAX_DB >> 20} MiB")
    with open(dst, "wb") as f:
        for chunk in content.iter_range(case.path, src, 0, src[2]):
            f.write(chunk)
    with open(dst, "rb") as f:
        if f.read(16) != SQLITE_MAGIC:
            raise ValueError("not a SQLite database")
    info = {"wal_applied": False}
    wal = case.db.execute("SELECT id, name, vpath, size, sha256, stored, status, meta, mime, is_dir, evidence_id, "
                          "archive_depth FROM items WHERE vpath=?", ((row["vpath"] or "") + "-wal",)).fetchone()
    if wal is not None:
        wsrc = content.locate(case, wal)
        if wsrc is not None and wsrc[2] <= MAX_WAL:
            from analyser.extract import sqlite_sidecars as SC
            data = b"".join(content.iter_range(case.path, wsrc, 0, wsrc[2]))

            def op(d=data):
                import io
                return io.BytesIO(d)
            op.sidecar_name = wal["name"]          # type: ignore[attr-defined]
            op.sidecar_vpath = wal["vpath"]        # type: ignore[attr-defined]
            p = SC.prepare(dst, {"-wal": op})
            info["wal_applied"] = bool((p.info.get("wal") or {}).get("applied"))
            info["wal"] = {k: v for k, v in (p.info.get("wal") or {}).items() if isinstance(v, (str, int, float, bool))}
    return info


def _cache_dir() -> str:
    d = os.path.join(tempfile.gettempdir(), "case-analyser-appfinder")
    os.makedirs(d, exist_ok=True)
    return d


def cached_db(case: Case, row) -> str:
    """Private read-only working copy of a database for previews (reused, a few kept; never the evidence)."""
    key = hashlib.sha256(f"{case.path}|{row['id']}|{row['sha256']}|{row['vpath']}".encode()).hexdigest()[:32]
    d = _cache_dir()
    p = os.path.join(d, key + ".sqlite")
    with _cache_lock:
        if os.path.exists(p):
            os.utime(p)
            return p
        tmp = p + f".{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            materialise(case, row, tmp)
            os.replace(tmp, p)
        finally:
            for x in (tmp, tmp + "-wal", tmp + "-shm", tmp + ".sidecar-journal"):
                try:
                    os.remove(x)
                except OSError:
                    pass
        files = sorted((os.path.getmtime(os.path.join(d, f)), f) for f in os.listdir(d) if f.endswith(".sqlite"))
        for _m, f in files[:-CACHE_FILES]:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass
    return p


# ======================================================================= detection
def _store(db, row, res: dict, info: dict):
    now = time.time()
    seen = set()
    for c in res["candidates"]:
        seen.add(c["table"])
        old = db.execute("SELECT id, status FROM af_candidates WHERE item_id=? AND db_table=?",
                         (row["id"], c["table"])).fetchone()
        vals = (c["kind"], c["confidence"], json.dumps(c["mapping"], ensure_ascii=False),
                json.dumps(c["mapping"], ensure_ascii=False), json.dumps(c["reasons"], ensure_ascii=False),
                json.dumps(c.get("notes") or [], ensure_ascii=False),
                json.dumps(c.get("sample") or [], ensure_ascii=False, default=str),
                json.dumps(c["profile"], ensure_ascii=False, default=str),
                json.dumps(c.get("joins_found") or [], ensure_ascii=False), json.dumps(c.get("scores") or {}),
                c["row_count"], c.get("app_guess"), ENGINE_VERSION, row["sha256"], now)
        if old is None:
            db.execute("INSERT INTO af_candidates(kind, confidence, mapping, mapping_detected, reasons, notes, sample, "
                       "profile, joins_found, scores, row_count, app_guess, engine_version, item_sha256, updated_at, "
                       "item_id, db_table, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?)",
                       vals + (row["id"], c["table"], now))
        elif old["status"] == "new":
            db.execute("UPDATE af_candidates SET kind=?, confidence=?, mapping=?, mapping_detected=?, reasons=?, notes=?, "
                       "sample=?, profile=?, joins_found=?, scores=?, row_count=?, app_guess=?, engine_version=?, "
                       "item_sha256=?, updated_at=? WHERE id=?", vals + (old["id"],))
        # accepted / rejected: the examiner's decision and mapping are kept as they are
    for r in db.execute("SELECT id, db_table FROM af_candidates WHERE item_id=? AND status='new'", (row["id"],)).fetchall():
        if r["db_table"] not in seen:
            db.execute("DELETE FROM af_candidates WHERE id=?", (r["id"],))
    db.execute("INSERT OR REPLACE INTO af_scans(item_id, sha256, engine_version, scanned_at, tables, profiled, "
               "candidates, seconds, wal_applied, skipped, error) VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
               (row["id"], row["sha256"], ENGINE_VERSION, now, res["tables"], res["profiled"], len(res["candidates"]),
                res.get("seconds"), 1 if info.get("wal_applied") else 0, json.dumps(res.get("skipped") or [])))


def _scan_error(db, row, msg: str):
    db.execute("INSERT OR REPLACE INTO af_scans(item_id, sha256, engine_version, scanned_at, tables, profiled, "
               "candidates, seconds, wal_applied, skipped, error) VALUES (?,?,?,?,0,0,0,0,0,NULL,?)",
               (row["id"], row["sha256"], ENGINE_VERSION, time.time(), msg[:500]))


def detect_items(case: Case, item_ids: list[int] | None = None, force: bool = False, budget: float | None = None,
                 progress=None, cancelled=None) -> dict:
    db = case.db
    rows = _items(db, item_ids)
    scanned = {r[0]: (r[1], r[2]) for r in db.execute("SELECT item_id, sha256, engine_version FROM af_scans")}
    todo, claimed = [], 0
    for r in rows:
        why = claimed_by(db, r)
        if why:
            claimed += 1
            continue
        if not force and scanned.get(r["id"]) == (r["sha256"], ENGINE_VERSION):
            continue
        todo.append(r)
    st = collections.Counter()
    t0 = time.monotonic()
    tmp_dir = tempfile.mkdtemp(prefix="ca_appfinder_")
    try:
        for i, r in enumerate(todo):
            if cancelled and cancelled():
                raise case_jobs.Cancelled()
            if budget is not None and time.monotonic() - t0 > budget:
                st["deferred"] += len(todo) - i
                break
            if progress:
                progress(i, len(todo), f"{r['name']}")
            if db.in_transaction:
                db.commit()            # never hold the case write lock while a database is profiled
            p = os.path.join(tmp_dir, f"db_{r['id']}.sqlite")
            try:
                info = materialise(case, r, p)
                res = detect_db(p, r["vpath"] or "")
                _store(db, r, res, info)
                st["databases"] += 1
                st["candidates"] += len(res["candidates"])
                st["wal_applied"] += 1 if info.get("wal_applied") else 0
            except (OSError, ValueError, OverflowError, sqlite3.Error) as e:
                _scan_error(db, r, f"{type(e).__name__}: {e}")
                st["errors"] += 1
            finally:
                for x in (p, p + "-wal", p + "-shm", p + ".sidecar-journal"):
                    try:
                        os.remove(x)
                    except OSError:
                        pass
        db.commit()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return {"databases": st["databases"], "candidates": st["candidates"], "errors": st["errors"],
            "claimed_by_parsers": claimed, "deferred": st["deferred"], "wal_applied": st["wal_applied"],
            "engine_version": ENGINE_VERSION, "seconds": round(time.monotonic() - t0, 2)}


def on_ingest_finalise(case, actor):
    if os.environ.get(ENV, "1").strip() in ("0", "off", "false", "no"):
        return None
    try:
        case.db.execute("SELECT 1 FROM af_scans LIMIT 1")
    except sqlite3.Error:
        return None
    case.db.commit()
    res = detect_items(case, budget=FINALISE_BUDGET)
    return res if (res["databases"] or res["errors"]) else None


def run_job(case_path: str, job_id: int, item_ids: list[int] | None, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "app_finder")

        def progress(done, total, message):
            case.job_update(job_id, done=done, total=total, **({"message": message} if message else {}))
        res = detect_items(case, item_ids or None, force=True, progress=progress,
                           cancelled=lambda: case_jobs._cancelled(case, job_id))
        case.audit("app_finder.run_done", actor, None, res)
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(),
                        message=f"{res['candidates']} candidate table(s) in {res['databases']} database(s)")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ======================================================================= results (accept)
def _flatten(data) -> str:
    from analyser.ingest.job import flatten
    return flatten(data)


def _remove_results(db, cand_id: int) -> dict:
    """Remove the artifacts of an earlier accept (bookmarked ones are kept and marked superseded)."""
    ids = [r[0] for r in db.execute("SELECT artifact_id FROM af_artifacts WHERE candidate_id=?", (cand_id,))]
    removed = superseded = 0
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = qmarks(len(part))
        try:
            ref = {r[0] for r in db.execute(f"SELECT artifact_id FROM findings WHERE artifact_id IN ({q}) UNION "
                                            f"SELECT artifact_id FROM finding_links WHERE artifact_id IN ({q})",
                                            part + part)}
        except sqlite3.Error:
            ref = set()
        try:
            ref |= {r[0] for r in db.execute(f"SELECT target_id FROM key_evidence WHERE kind='artifact' AND target_id "
                                             f"IN ({q})", part)}
        except sqlite3.Error:
            pass
        for aid in ref:
            r = db.execute("SELECT data, title FROM artifacts WHERE id=?", (aid,)).fetchone()
            if r:
                d = json.loads(r[0] or "{}")
                d["superseded"] = True
                t = r[1] or ""
                db.execute("UPDATE artifacts SET data=?, title=? WHERE id=?", (json.dumps(d, ensure_ascii=False),
                           t if t.startswith("[superseded]") else f"[superseded] {t}"[:300], aid))
                superseded += 1
        gone = [a for a in part if a not in ref]
        if gone:
            g = qmarks(len(gone))
            db.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({g})", gone)
            db.execute(f"DELETE FROM comms WHERE artifact_id IN ({g})", gone)
            db.execute(f"DELETE FROM artifacts WHERE id IN ({g})", gone)
            removed += len(gone)
        db.execute(f"DELETE FROM af_artifacts WHERE artifact_id IN ({q})", part)
    rows = db.execute("SELECT entity_id, item_id, count FROM af_entities WHERE candidate_id=?", (cand_id,)).fetchall()
    for eid, iid, n in rows:
        db.execute("UPDATE entity_hits SET count = count - ? WHERE entity_id=? AND item_id=?", (n, eid, iid))
    if rows:
        db.execute("DELETE FROM entity_hits WHERE count <= 0")
    db.execute("DELETE FROM af_entities WHERE candidate_id=?", (cand_id,))
    return {"removed": removed, "superseded_bookmarked": superseded}


def write_results(db, cand: dict, item_id: int, recs: list[dict], app: str, mhash: str) -> dict:
    kind = cand["kind"]
    if kind not in DEC.ARTIFACT_TYPE:
        raise HTTPException(422, f"Kind {kind!r} cannot be accepted")
    n_art = n_comm = n_rec = 0
    ents: collections.Counter = collections.Counter()
    for rec in recs:
        a, comms, es = DEC.to_artifact(kind, rec, cand["id"], app, mhash, cand["db_table"])
        data = json.dumps(a["data"], ensure_ascii=False, default=str)
        aid = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?)",
                         (item_id, a["type"], a["category"], a["ts"], a["title"], data, a["locator"])).lastrowid
        db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, a["title"] or "",
                                                                                   _flatten(a["data"])))
        db.execute("INSERT INTO af_artifacts(artifact_id, candidate_id, item_id) VALUES (?,?,?)", (aid, cand["id"],
                                                                                                   item_id))
        for c in comms:
            db.execute("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)",
                       (item_id, aid, c["channel"], c["sender"], c["recipient"], c.get("ts")))
            n_comm += 1
        for e in es:
            if e[0] in ENTITY_TYPES:
                ents[(e[0], str(e[1])[:500], str(e[2])[:500])] += 1
        n_art += 1
        n_rec += 1 if rec.get("recovered") else 0
    for (t, v, disp), n in sorted(ents.items()):
        db.execute("INSERT OR IGNORE INTO entities(type, value, display) VALUES (?,?,?)", (t, v, disp))
        eid = db.execute("SELECT id FROM entities WHERE type=? AND value=?", (t, v)).fetchone()[0]
        cur = db.execute("UPDATE entity_hits SET count = count + ? WHERE entity_id=? AND item_id=?", (n, eid, item_id))
        if cur.rowcount == 0:
            db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)", (eid, item_id, n))
        db.execute("INSERT INTO af_entities(candidate_id, entity_id, item_id, count) VALUES (?,?,?,?) "
                   "ON CONFLICT(candidate_id, entity_id, item_id) DO UPDATE SET count = count + excluded.count",
                   (cand["id"], eid, item_id, n))
    return {"artifacts": n_art, "comms": n_comm, "recovered": n_rec, "entities": len(ents)}


def recovered_records(con, item_id: int, table: str) -> list[dict]:
    out = []
    try:
        rows = con.execute("SELECT id, data FROM artifacts WHERE item_id=? AND type='db.recovered_record' "
                           "AND json_extract(data, '$.table') = ? ORDER BY id", (item_id, table)).fetchall()
    except sqlite3.Error:
        return []
    for aid, data in rows:
        try:
            out.append({"id": aid, "data": json.loads(data or "{}")})
        except ValueError:
            continue
    return out


# ======================================================================= API helpers
def _row(con, cid: int):
    try:
        r = con.execute("SELECT c.*, i.name AS item_name, i.vpath AS item_vpath FROM af_candidates c "
                        "LEFT JOIN items i ON i.id = c.item_id WHERE c.id=?", (cid,)).fetchone()
    except sqlite3.OperationalError:
        r = None
    if r is None:
        raise HTTPException(404, f"Candidate {cid} not found")
    return r


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


def public(r, full: bool = False) -> dict:
    d = {"id": r["id"], "item_id": r["item_id"], "item_name": r["item_name"], "item_vpath": r["item_vpath"],
         "db_table": r["db_table"], "kind": r["kind"], "confidence": r["confidence"],
         "mapping": _j(r["mapping"], {}), "reasons": _j(r["reasons"], []), "notes": _j(r["notes"], []),
         "sample": _j(r["sample"], []), "row_count": r["row_count"], "app_guess": r["app_guess"],
         "app_name": r["app_name"], "status": r["status"], "decided_by": r["decided_by"],
         "decided_at": iso(r["decided_at"]), "decision_note": r["decision_note"], "definition_id": r["definition_id"],
         "artifacts": r["artifacts"], "engine_version": r["engine_version"], "heuristic": True,
         "mapping_edited": bool(r["mapping_detected"]) and _j(r["mapping"], {}) != _j(r["mapping_detected"], {})}
    if full:
        d["mapping_detected"] = _j(r["mapping_detected"], {})
        d["profile"] = _j(r["profile"], {})
        d["joins_found"] = _j(r["joins_found"], [])
        d["scores"] = _j(r["scores"], {})
    return d


def _item_row(con, item_id: int):
    r = con.execute("SELECT id, name, vpath, size, sha256, stored, status, meta, mime, is_dir, evidence_id, "
                    "archive_depth FROM items WHERE id=?", (item_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "Database item not found")
    return r


def _open_working(case: Case, item_id: int):
    try:
        p = cached_db(case, _item_row(case.db, item_id))
    except (OSError, ValueError, OverflowError, sqlite3.Error) as e:
        raise HTTPException(409, f"The database cannot be read: {e}")
    from analyser.extract.app_finder.profile import open_db
    return open_db(p)


def db_tables(con) -> list[dict]:
    """Every table of the database with its columns (for the mapping / join editor)."""
    from analyser.extract.app_finder.profile import q
    out = []
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
        try:
            cols = [{"name": r[1], "type": (r[2] or "").upper(), "pk": bool(r[5])}
                    for r in con.execute(f"PRAGMA table_info({q(name)})")]
        except sqlite3.Error:
            cols = []
        out.append({"name": name, "columns": cols})
    return out


def _validated(con, mapping, kind):
    try:
        return DEC.validate_mapping(con, mapping, kind)
    except DEC.MappingError as e:
        raise HTTPException(422, {"message": "Mapping is invalid", "errors": e.errors})


def _busy(con):
    r = con.execute("SELECT id, kind FROM jobs WHERE status IN ('queued','running') AND kind IN "
                    "('ingest','app_finder') ORDER BY id LIMIT 1").fetchone()
    if r:
        raise HTTPException(409, f"A {r[1]} job (#{r[0]}) is still active on this case; try again when it has finished")


def _jsonable_rows(rows):
    return json.loads(json.dumps(rows, ensure_ascii=False, default=str))


# ======================================================================= routes
@router.get("/cases/{c}/app-finder/summary")
def summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            by = [{"status": s, "kind": k, "n": n} for s, k, n in
                  con.execute("SELECT status, kind, COUNT(*) FROM af_candidates GROUP BY 1, 2 ORDER BY 1, 2")]
            sc = con.execute("SELECT COUNT(*), SUM(candidates), SUM(error IS NOT NULL), MAX(scanned_at) "
                             "FROM af_scans").fetchone()
        except sqlite3.OperationalError:
            by, sc = [], (0, 0, 0, None)
        job = con.execute("SELECT id, status, done, total, message FROM jobs WHERE kind='app_finder' "
                          "ORDER BY id DESC LIMIT 1").fetchone()
    return {"by_status_kind": by, "databases_scanned": sc[0] or 0, "candidates": sc[1] or 0,
            "scan_errors": sc[2] or 0, "last_scan": iso(sc[3]), "engine_version": ENGINE_VERSION,
            "job": dict(zip(("id", "status", "done", "total", "message"), tuple(job))) if job else None}


@router.get("/cases/{c}/app-finder/candidates")
def list_candidates(c: str, request: Request, status: str | None = None, kind: str | None = None,
                    min_confidence: float | None = None, item_id: int | None = None, page: int = 1,
                    page_size: int = 50):
    page, page_size = max(1, page), max(1, min(500, page_size))
    where, args = [], []
    if status:
        sts = [s for s in status.split(",") if s in STATUSES]
        if sts:
            where.append(f"c.status IN ({qmarks(len(sts))})")
            args += sts
    if kind:
        ks = [k for k in kind.split(",") if k]
        where.append(f"c.kind IN ({qmarks(len(ks))})")
        args += ks
    if min_confidence is not None:
        where.append("c.confidence >= ?")
        args.append(float(min_confidence))
    if item_id is not None:
        where.append("c.item_id = ?")
        args.append(item_id)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            total = con.execute(f"SELECT COUNT(*) FROM af_candidates c{w}", args).fetchone()[0]
            rows = con.execute(f"SELECT c.*, i.name AS item_name, i.vpath AS item_vpath FROM af_candidates c "
                               f"LEFT JOIN items i ON i.id = c.item_id{w} ORDER BY c.status = 'new' DESC, "
                               f"c.confidence DESC, c.item_id, c.db_table LIMIT ? OFFSET ?",
                               args + [page_size, (page - 1) * page_size]).fetchall()
        except sqlite3.OperationalError:
            total, rows = 0, []
        items = [public(r) for r in rows]
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/cases/{c}/app-finder/candidates/{cand_id}")
def get_candidate(c: str, cand_id: int, request: Request, limit: int = PREVIEW_ROWS, offset: int = 0):
    with state_of(request).ro(c) as case:
        r = _row(case.db, cand_id)
        d = public(r, full=True)
        try:
            con = _open_working(case, r["item_id"])
        except HTTPException as e:
            d["preview"], d["recovered"], d["preview_error"], d["tables"] = [], [], str(e.detail), []
            return d
        try:
            d["tables"] = db_tables(con)
            m = DEC.validate_mapping(con, d["mapping"], d["kind"])
            d["preview"] = _jsonable_rows(list(DEC.iter_rows(con, m, d["kind"], max(1, min(MAX_PREVIEW, limit)),
                                                             max(0, offset))))
            d["recovered"] = _jsonable_rows(DEC.decode_recovered(con, m, d["kind"], recovered_records(
                case.db, r["item_id"], r["db_table"])[:MAX_PREVIEW]))
        except DEC.MappingError as e:
            d["preview"], d["recovered"], d["preview_error"] = [], [], "; ".join(e.errors)
        finally:
            con.close()
    return d


@router.post("/cases/{c}/app-finder/candidates/{cand_id}/preview")
def preview(c: str, cand_id: int, request: Request, body: dict = Body(default={})):
    """Decode rows with an edited mapping. Computes only - nothing is stored (allowed on read-only cases)."""
    body = body or {}
    with state_of(request).ro(c) as case:
        r = _row(case.db, cand_id)
        kind = body.get("kind") or r["kind"]
        if kind not in DEC.ARTIFACT_TYPE:
            raise HTTPException(422, f"Unknown kind {kind!r}")
        mapping = body.get("mapping") if isinstance(body.get("mapping"), dict) else _j(r["mapping"], {})
        con = _open_working(case, r["item_id"])
        try:
            m = _validated(con, mapping, kind)
            lim = max(1, min(MAX_PREVIEW, int(body.get("limit") or PREVIEW_ROWS)))
            rows = _jsonable_rows(list(DEC.iter_rows(con, m, kind, lim, max(0, int(body.get("offset") or 0)))))
            rec = _jsonable_rows(DEC.decode_recovered(con, m, kind, recovered_records(case.db, r["item_id"],
                                                                                     r["db_table"])[:MAX_PREVIEW]))
        finally:
            con.close()
    return {"candidate_id": cand_id, "kind": kind, "mapping": m, "mapping_hash": DEC.mapping_hash(m), "rows": rows,
            "recovered": rec}


@router.post("/cases/{c}/app-finder/candidates/{cand_id}/accept")
def accept(c: str, cand_id: int, request: Request, body: dict = Body(default={})):
    body = body or {}
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        db = case.db
        r = _row(db, cand_id)
        _busy(db)
        kind = body.get("kind") or r["kind"]
        if kind not in DEC.ARTIFACT_TYPE:
            raise HTTPException(422, f"Unknown kind {kind!r}")
        detected = _j(r["mapping_detected"], {})
        mapping_in = body.get("mapping") if isinstance(body.get("mapping"), dict) else _j(r["mapping"], {})
        app = str(body.get("app_name") or r["app_name"] or r["app_guess"] or os.path.splitext(r["item_name"] or "app")[0]
                  )[:120]
        con = _open_working(case, r["item_id"])
        try:
            m = _validated(con, mapping_in, kind)
            recs = list(DEC.iter_rows(con, m, kind))
            rec_rows = []
            if body.get("include_recovered", True):
                rec_rows = DEC.decode_recovered(con, m, kind, recovered_records(db, r["item_id"], r["db_table"]))
        finally:
            con.close()
        mhash = DEC.mapping_hash(m)
        cand = {"id": cand_id, "kind": kind, "db_table": r["db_table"]}
        prev = _remove_results(db, cand_id)
        res = write_results(db, cand, r["item_id"], recs + rec_rows, app, mhash)
        edited = DEC.mapping_hash(detected) != mhash if detected else False
        def_key = None
        if body.get("save_definition"):
            def_key = _save_definition(case, r, m, kind, app, mhash, actor)
        now = time.time()
        db.execute("UPDATE af_candidates SET status='accepted', kind=?, mapping=?, app_name=?, decided_by=?, "
                   "decided_at=?, decision_note=?, artifacts=?, definition_id=COALESCE(?, definition_id), updated_at=? "
                   "WHERE id=?", (kind, json.dumps(m, ensure_ascii=False), app, actor, now,
                                  str(body.get("note") or "")[:1000] or None, res["artifacts"], def_key, now, cand_id))
        case.audit("app_finder.accept", actor, f"app_finder:{cand_id}",
                   {"candidate_id": cand_id, "item_id": r["item_id"], "table": r["db_table"], "kind": kind,
                    "kind_detected": r["kind"], "confidence": r["confidence"], "app": app, "mapping_hash": mhash,
                    "mapping_detected_hash": DEC.mapping_hash(detected) if detected else None, "edited": edited,
                    "mapping": m if edited else None, "artifacts": res["artifacts"], "recovered": res["recovered"],
                    "comms": res["comms"], "replaced": prev, "definition_id": def_key,
                    "engine_version": r["engine_version"]})
    return {"candidate_id": cand_id, "artifacts_added": res["artifacts"], "recovered": res["recovered"],
            "comms": res["comms"], "replaced": prev, "mapping_hash": mhash, "edited": edited,
            **({"definition_id": def_key} if def_key else {})}


def _save_definition(case: Case, r, m: dict, kind: str, app: str, mhash: str, actor) -> str:
    from analyser.extract.app_finder.definition import to_definition
    from analyser.features import custom_artifacts as CA
    defn = to_definition(m, kind, app_name=app, item_name=r["item_name"] or "", candidate_id=r["id"],
                         engine_version=r["engine_version"] or ENGINE_VERSION, mapping_hash=mhash)
    n, errs, _w = CA.case_save(case, defn, actor)
    if errs:
        raise HTTPException(422, {"message": "Could not save the mapping as a custom artifact definition",
                                  "errors": errs})
    key = f"case:{n['id']}"
    # this database is already decoded by the accepted candidate: the definition must not decode it a second time
    case.db.execute("INSERT OR REPLACE INTO custom_artifact_scans(def_key, item_id, def_sha256, scanned_at, records, "
                    "errors) VALUES (?,?,?,?,0,0)", (key, r["item_id"], n.get("sha256"), time.time()))
    case.audit("app_finder.definition_saved", actor, key, {"candidate_id": r["id"], "definition_id": n["id"],
                                                           "version": n.get("version"), "sha256": n.get("sha256")})
    return key


@router.post("/cases/{c}/app-finder/candidates/{cand_id}/reject")
def reject(c: str, cand_id: int, request: Request, body: dict = Body(default={})):
    body = body or {}
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        db = case.db
        r = _row(db, cand_id)
        prev = _remove_results(db, cand_id) if r["status"] == "accepted" else None
        now = time.time()
        db.execute("UPDATE af_candidates SET status='rejected', decided_by=?, decided_at=?, decision_note=?, artifacts=0, "
                   "updated_at=? WHERE id=?", (actor, now, str(body.get("reason") or "")[:1000] or None, now, cand_id))
        case.audit("app_finder.reject", actor, f"app_finder:{cand_id}",
                   {"candidate_id": cand_id, "item_id": r["item_id"], "table": r["db_table"], "kind": r["kind"],
                    "confidence": r["confidence"], "reason": body.get("reason"), "previous_status": r["status"],
                    "removed": prev})
    return {"candidate_id": cand_id, "status": "rejected", **({"removed": prev} if prev else {})}


@router.post("/cases/{c}/app-finder/run")
def run(c: str, request: Request, body: dict = Body(default={})):
    ids = (body or {}).get("item_ids")
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, int) for i in ids)):
        raise HTTPException(400, "item_ids must be a list of item ids")
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        _busy(case.db)
        job_id = case.job_create("app_finder", {"item_ids": ids, "actor": actor})
        case.audit("app_finder.run", actor, None, {"item_ids": ids, "job_id": job_id, "engine_version": ENGINE_VERSION})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, ids, actor)
    return {"job_id": job_id}
