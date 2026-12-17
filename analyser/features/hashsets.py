"""Hash sets (docs/FEATURES_B1.md §3): library endpoints, per-case matching, hits, ingest-finalise hook.

Matching attaches the shared library read-only (``ATTACH 'file:...hashsets.db?mode=ro' AS lib``) to a URI-enabled
connection on the case database and joins on the indexed hash columns, strongest algorithm first
(SHA-256, then SHA-1, then MD5). A set entry matches an item only if every hash present in BOTH the entry and the
item agrees (an MD5 match whose SHA-1 disagrees is a conflict, never a hit). Zero-byte items are never matched
(the hash of empty content appears in many reference sets and proves nothing). Hits for the matched sets are
replaced; a snapshot of set name / category / per-hash label is stored in the case (``hash_hits``).
"""
from __future__ import annotations

import os
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api import jobs as case_jobs
from analyser.api.items import hash_cat_order, summaries
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks
from analyser.core.case import Case

from . import hashlib_store as lib

router = APIRouter()
AUTO_CATEGORIES = ("known_bad", "alert", "known_good")      # matched automatically after ingest
ALGOS = ("sha256", "sha1", "md5")                            # strongest first: INSERT OR IGNORE keeps the first


# ------------------------------------------------------------------------------------------- matching
def open_case_conn(case_path: str) -> sqlite3.Connection:
    """Read-write connection to <case>/case.db opened with URI support (needed for a read-only ATTACH)."""
    con = sqlite3.connect(lib.file_uri(os.path.join(case_path, "case.db")), uri=True, timeout=60,
                          check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA cache_size=-65536")
    return con


def _agree(other: str) -> str:
    return f"(e.{other} IS NULL OR i.{other} IS NULL OR e.{other} = i.{other})"


def _disagree(other: str) -> str:
    return f"(e.{other} IS NOT NULL AND i.{other} IS NOT NULL AND e.{other} <> i.{other})"


def match_case(con: sqlite3.Connection, set_uids: list[str] | None = None, categories=None, actor: str | None = None,
               trigger: str = "manual", progress=None, cancelled=None) -> dict:
    """Match case items against library sets and write hash_hits (replacing earlier hits of those sets).

    con: connection from open_case_conn() (URI-enabled, autocommit mode). set_uids: explicit sets (unknown uids
    only clear their old hits); else categories (iterable) or all sets. Audits 'hashset.match'. Returns a summary."""
    t0 = time.time()
    uri = lib.library_attach_uri()
    requested = list(dict.fromkeys(set_uids or []))
    lib_sets: list = []
    if uri:
        con.execute("ATTACH DATABASE ? AS lib", (uri,))
    try:
        if uri:
            if requested:
                lib_sets = con.execute(f"SELECT * FROM lib.sets WHERE uid IN ({qmarks(len(requested))})",
                                       requested).fetchall()
            elif categories is not None:
                cats = list(categories)
                lib_sets = con.execute(f"SELECT * FROM lib.sets WHERE category IN ({qmarks(len(cats))})",
                                       cats).fetchall() if cats else []
            else:
                lib_sets = con.execute("SELECT * FROM lib.sets").fetchall()
        uids = [r["uid"] for r in lib_sets]
        clear = requested or uids
        if not clear:
            return {"sets": [], "items": 0, "hits": 0, "conflicts": 0, "missing": [], "trigger": trigger}
        missing = [u for u in requested if u not in set(uids)]
        now = time.time()
        if progress:        # never called inside the write transaction (progress is written by another connection)
            progress(total=len(ALGOS), done=0, message=f"Matching {len(uids)} hash set(s)")
        con.execute("BEGIN IMMEDIATE")
        try:
            con.execute(f"DELETE FROM main.hash_hits WHERE set_uid IN ({qmarks(len(clear))})", clear)
            conflict_ids: dict[int, None] = {}
            zero = 0
            if uids:
                qm = qmarks(len(uids))
                for algo in ALGOS:
                    if cancelled and cancelled():
                        raise case_jobs.Cancelled()
                    others = [a for a in ALGOS if a != algo]
                    con.execute(
                        f"INSERT OR IGNORE INTO main.hash_hits(item_id, set_uid, set_name, category, matched_on, "
                        f"label, matched_at) "
                        f"SELECT i.id, e.set_uid, s.name, s.category, '{algo}', MIN(e.label), ? "
                        f"FROM main.items i JOIN lib.entries e ON e.{algo} = i.{algo} "
                        f"JOIN lib.sets s ON s.uid = e.set_uid "
                        f"WHERE i.{algo} IS NOT NULL AND e.{algo} IS NOT NULL AND i.is_dir = 0 "
                        f"AND COALESCE(i.size, -1) <> 0 AND e.set_uid IN ({qm}) "
                        f"AND {' AND '.join(_agree(o) for o in others)} "
                        f"GROUP BY i.id, e.set_uid", (now, *uids))
                    for (iid,) in con.execute(
                            f"SELECT DISTINCT i.id FROM main.items i JOIN lib.entries e ON e.{algo} = i.{algo} "
                            f"WHERE i.{algo} IS NOT NULL AND e.{algo} IS NOT NULL AND e.set_uid IN ({qm}) "
                            f"AND ({' OR '.join(_disagree(o) for o in others)})", uids):
                        conflict_ids[iid] = None
                # zero-byte items all carry the empty-content hashes: count them if a selected set lists one
                if any(con.execute(f"SELECT 1 FROM lib.entries WHERE {a} = ? AND set_uid IN ({qm}) LIMIT 1",
                                   (h, *uids)).fetchone()
                       for h in lib.EMPTY_HASHES for a in (lib.algo_of(h),)):
                    zero = con.execute("SELECT COUNT(*) FROM main.items WHERE size = 0 AND is_dir = 0 "
                                       "AND sha256 IS NOT NULL").fetchone()[0]
            conflicts = len(conflict_ids)
            per = {r[0]: r[1] for r in con.execute(
                f"SELECT set_uid, COUNT(*) FROM main.hash_hits WHERE set_uid IN ({qmarks(len(clear))}) "
                f"GROUP BY set_uid", clear)}
            on = {r[0]: r[1] for r in con.execute(
                f"SELECT matched_on, COUNT(*) FROM main.hash_hits WHERE set_uid IN ({qmarks(len(clear))}) "
                f"GROUP BY matched_on", clear)}
            items = con.execute(f"SELECT COUNT(DISTINCT item_id) FROM main.hash_hits WHERE set_uid IN "
                                f"({qmarks(len(clear))})", clear).fetchone()[0]
            sets_out = [{"uid": r["uid"], "name": r["name"], "category": r["category"], "hits": per.get(r["uid"], 0),
                         "entry_count": r["entry_count"], "source_sha256": r["source_sha256"],
                         "source_file": r["source_file"], "imported_at": iso(r["imported_at"])} for r in lib_sets]
            result = {"sets": sets_out, "items": items, "hits": sum(per.values()), "matched_on": on,
                      "conflicts": conflicts, "conflict_items": list(conflict_ids)[:50],
                      "excluded_zero_byte": zero, "missing": missing, "trigger": trigger,
                      "seconds": round(time.time() - t0, 2)}
            detail = dict(result)
            detail["rule"] = ("strongest algorithm first (sha256, sha1, md5); every hash present in both the set "
                              "entry and the item must agree; zero-byte items are not matched")
            con.execute("INSERT INTO main.audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                        (time.time(), actor, "hashset.match", ",".join(clear)[:2000], _json(detail)))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return result
    finally:
        if uri:
            try:
                con.execute("DETACH DATABASE lib")
            except sqlite3.Error:
                pass


def _json(d) -> str:
    import json
    return json.dumps(d, default=str)


def run_match_job(case_path: str, job_id: int, set_uids: list[str] | None, actor: str | None):
    """Thread body for POST /cases/{c}/hashsets/match (case jobs table, kind 'hashset_match')."""
    case = Case(case_path)
    con = None
    try:
        case_jobs._start(case, job_id, "match")
        con = open_case_conn(case_path)

        def progress(done=None, total=None, message=None):
            f = {k: v for k, v in (("done", done), ("total", total), ("message", message)) if v is not None}
            if f:
                case.job_update(job_id, **f)

        res = match_case(con, set_uids, actor=actor, trigger="manual", progress=progress,
                         cancelled=lambda: case_jobs._cancelled(case, job_id))
        msg = f"{res['items']} item(s) matched {len(res['sets'])} hash set(s)"
        if res["conflicts"]:
            msg += f"; {res['conflicts']} hash conflict(s) not counted as hits"
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        case_jobs._fail(case_path, job_id, exc)
    finally:
        if con is not None:
            con.close()
        case.close()


def on_ingest_finalise(case, actor):
    """After keyword lists: match every library set of category known_bad / alert / known_good."""
    if not os.path.exists(lib.library_path()):
        return None
    sets = [s for s in lib.list_sets() if s["category"] in AUTO_CATEGORIES]
    if not sets:
        return None
    case.db.commit()                       # release the ingest connection's write transaction
    con = open_case_conn(case.path)
    try:
        res = match_case(con, [s["uid"] for s in sets], actor=actor, trigger="after_ingest")
    finally:
        con.close()
    return {"sets": len(res["sets"]), "items": res["items"], "hits": res["hits"], "conflicts": res["conflicts"]}


# ------------------------------------------------------------------------------------------- hits (case side)
def hits_page(con, category: str | None = None, set_uid: str | None = None, page: int = 1,
              page_size: int = 100) -> dict:
    cats = [c for c in (category or "").split(",") if c.strip()]
    w, p = [], []
    if cats:
        w.append(f"category IN ({qmarks(len(cats))})")
        p += [c.strip() for c in cats]
    where = (" WHERE " + " AND ".join(w)) if w else ""
    order = hash_cat_order()
    sets = [{"set_uid": r[0], "set_name": r[1], "category": r[2], "items": r[3], "matched_at": iso(r[4])}
            for r in con.execute(f"SELECT set_uid, MAX(set_name), MAX(category), COUNT(DISTINCT item_id), "
                                 f"MAX(matched_at) FROM hash_hits{where} GROUP BY set_uid "
                                 f"ORDER BY MIN({order}), 2 COLLATE NOCASE", p)]
    if set_uid:
        w.append("set_uid = ?")
        p.append(set_uid)
    where = (" WHERE " + " AND ".join(w)) if w else ""
    total = con.execute(f"SELECT COUNT(DISTINCT item_id) FROM hash_hits{where}", p).fetchone()[0]
    ids = [r[0] for r in con.execute(f"SELECT item_id FROM hash_hits{where} GROUP BY item_id "
                                     f"ORDER BY MIN({order}), item_id LIMIT ? OFFSET ?",
                                     (*p, page_size, (page - 1) * page_size))]
    return {"total": total, "page": page, "page_size": page_size, "sets": sets, "items": summaries(con, ids)}


# ------------------------------------------------------------------------------------------- routes
@router.get("/hashsets")
def get_sets():
    return lib.list_sets()


@router.post("/hashsets/import")
def import_set(request: Request, body: dict = Body(...)):
    if not isinstance(body, dict):
        raise HTTPException(400, "Body must be a JSON object")
    try:
        job = lib.start_import(body.get("path"), body.get("name"), body.get("category"), body.get("description"),
                               actor_of(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"job_id": job["id"]}


@router.get("/hashsets/jobs")
def get_import_jobs():
    return lib.list_jobs()


@router.get("/hashsets/jobs/{job_id}")
def get_import_job(job_id: str):
    j = lib.get_job(job_id)
    if j is None:
        raise HTTPException(404, f"Import job not found: {job_id}")
    return j


@router.post("/hashsets/jobs/{job_id}/cancel")
def cancel_import_job(job_id: str):
    j = lib.cancel_job(job_id)
    if j is None:
        raise HTTPException(404, f"Import job not found: {job_id}")
    return j


@router.get("/hashsets/audit")
def get_library_audit(limit: int = 200):
    return lib.library_audit(min(5000, max(1, limit)))


@router.get("/hashsets/{uid}")
def get_one_set(uid: str):
    s = lib.get_set(uid)
    if s is None:
        raise HTTPException(404, f"Hash set not found: {uid}")
    return s


@router.delete("/hashsets/{uid}")
def delete_one_set(uid: str, request: Request):
    try:
        return lib.delete_set(uid, actor_of(request))
    except KeyError:
        raise HTTPException(404, f"Hash set not found: {uid}")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.post("/cases/{c}/hashsets/match")
def match(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    uids = body.get("set_uids")
    if uids is not None:
        if not isinstance(uids, list) or not all(isinstance(u, str) and u for u in uids):
            raise HTTPException(400, "set_uids must be a list of set uids")
        known = {s["uid"] for s in lib.list_sets()}
        st = state_of(request)
        with st.ro(c) as case:
            in_case = {r[0] for r in case.db.execute("SELECT DISTINCT set_uid FROM hash_hits")}
        unknown = [u for u in uids if u not in known and u not in in_case]
        if unknown:
            raise HTTPException(404, f"Hash set not found: {', '.join(unknown)}")
    elif not lib.list_sets():
        raise HTTPException(400, "The hash-set library is empty - import a hash set first")
    st = state_of(request)
    with st.rw(c) as case:
        job_id = case.job_create("hashset_match", {"set_uids": uids})
        path = case.path
    st.start_job_thread(path, job_id, run_match_job, path, job_id, uids, actor_of(request))
    return {"job_id": job_id}


@router.get("/cases/{c}/hashsets/hits")
def hits(c: str, request: Request, category: str | None = None, set_uid: str | None = None, page: int = 1,
         page_size: int = 100):
    page, page_size = max(1, page), min(1000, max(1, page_size))
    with state_of(request).ro(c) as case:
        return hits_page(case.db, category, set_uid, page, page_size)
