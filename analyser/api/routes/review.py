"""Keyword lists, keyword matrix, tags, tagging."""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from .. import jobs
from ..state import actor_of, state_of
from ..util import chunks, iso, qmarks

router = APIRouter()
TAG_COLORS = ["#ef4444", "#f59e0b", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#64748b"]


# ------------------------------------------------------------- keyword lists
def _lists(con, only_id: int | None = None) -> list[dict]:
    where, params = ("WHERE id = ?", (only_id,)) if only_id is not None else ("", ())
    lists = {r[0]: {"id": r[0], "name": r[1], "created_at": iso(r[2]), "last_run": iso(r[3]), "terms": [],
                    "items": 0} for r in con.execute(
        f"SELECT id, name, created_at, last_run FROM keyword_lists {where} ORDER BY name COLLATE NOCASE", params)}
    if not lists:
        return []
    ids = list(lists)
    qm = qmarks(len(ids))
    for r in con.execute(
            f"SELECT k.id, k.list_id, k.term, k.is_regex, k.case_sensitive, COUNT(kh.item_id), "
            f"COALESCE(SUM(kh.count), 0) FROM keywords k LEFT JOIN keyword_hits kh ON kh.keyword_id = k.id "
            f"WHERE k.list_id IN ({qm}) GROUP BY k.id ORDER BY k.id", ids):
        lists[r[1]]["terms"].append({"id": r[0], "term": r[2], "is_regex": bool(r[3]), "case_sensitive": bool(r[4]),
                                     "items": r[5], "hits": r[6]})
    for lid, n in con.execute(
            f"SELECT k.list_id, COUNT(DISTINCT kh.item_id) FROM keyword_hits kh JOIN keywords k "
            f"ON k.id = kh.keyword_id WHERE k.list_id IN ({qm}) GROUP BY k.list_id", ids):
        lists[lid]["items"] = n
    for lid, jid, status, done, total in con.execute(
            f"SELECT json_extract(params, '$.list_id'), id, status, done, total FROM jobs WHERE kind='keywords' "
            f"AND status IN ('queued','running') AND json_extract(params, '$.list_id') IN ({qm})", ids):
        if lid in lists:
            lists[lid]["job"] = {"id": jid, "status": status, "done": done, "total": total}
    return list(lists.values())


def _start_kw_job(st, case, list_id: int) -> int:
    # cancel any earlier active run for this list so two scanners never race
    case.db.execute("UPDATE jobs SET status='cancelled', message='Superseded by a newer run', finished_at=? "
                    "WHERE kind='keywords' AND status IN ('queued','running') AND json_extract(params,'$.list_id')=?",
                    (time.time(), list_id))
    job_id = case.job_create("keywords", {"list_id": list_id})
    case.db.commit()
    st.start_job_thread(case.path, job_id, jobs.run_keywords, case.path, job_id, list_id)
    return job_id


def _parse_list_body(body: dict) -> tuple[str, list[dict]]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    terms = body.get("terms") or ""
    if isinstance(terms, list):
        terms = "\n".join(str(t) for t in terms)
    parsed = jobs.parse_terms(str(terms))
    if not parsed:
        raise HTTPException(400, "At least one search term is required")
    return name, parsed


def _insert_terms(con, list_id: int, parsed: list[dict]):
    con.executemany("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (?,?,?,?)",
                    [(list_id, t["term"], int(t["is_regex"]), int(t["case_sensitive"])) for t in parsed])


@router.get("/cases/{c}/keyword-lists")
def get_lists(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return _lists(case.db)


@router.post("/cases/{c}/keyword-lists")
def create_list(c: str, request: Request, body: dict = Body(...)):
    name, parsed = _parse_list_body(body)
    st = state_of(request)
    with st.rw(c) as case:
        cur = case.db.execute("INSERT INTO keyword_lists(name, created_at) VALUES (?, ?)", (name, time.time()))
        lid = cur.lastrowid
        _insert_terms(case.db, lid, parsed)
        case.audit("keywords.create", actor=actor_of(request), target=name, detail={"terms": len(parsed)})
        case.db.commit()
        job_id = _start_kw_job(st, case, lid)
        out = _lists(case.db, lid)[0]
    out["job_id"] = job_id
    return out


@router.put("/cases/{c}/keyword-lists/{lid}")
def update_list(c: str, lid: int, request: Request, body: dict = Body(...)):
    name, parsed = _parse_list_body(body)
    st = state_of(request)
    with st.rw(c) as case:
        if not case.db.execute("SELECT 1 FROM keyword_lists WHERE id=?", (lid,)).fetchone():
            raise HTTPException(404, f"Keyword list not found: {lid}")
        case.db.execute("UPDATE keyword_lists SET name=? WHERE id=?", (name, lid))
        old = [r[0] for r in case.db.execute("SELECT id FROM keywords WHERE list_id=?", (lid,))]
        for part in chunks(old):
            case.db.execute(f"DELETE FROM keyword_hits WHERE keyword_id IN ({qmarks(len(part))})", part)
        case.db.execute("DELETE FROM keywords WHERE list_id=?", (lid,))
        _insert_terms(case.db, lid, parsed)
        case.audit("keywords.update", actor=actor_of(request), target=name, detail={"terms": len(parsed)})
        case.db.commit()
        job_id = _start_kw_job(st, case, lid)
        out = _lists(case.db, lid)[0]
    out["job_id"] = job_id
    return out


@router.delete("/cases/{c}/keyword-lists/{lid}")
def delete_list(c: str, lid: int, request: Request):
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT name FROM keyword_lists WHERE id=?", (lid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Keyword list not found: {lid}")
        case.db.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE kind='keywords' AND "
                        "status IN ('queued','running') AND json_extract(params,'$.list_id')=?", (time.time(), lid))
        old = [x[0] for x in case.db.execute("SELECT id FROM keywords WHERE list_id=?", (lid,))]
        for part in chunks(old):
            case.db.execute(f"DELETE FROM keyword_hits WHERE keyword_id IN ({qmarks(len(part))})", part)
        case.db.execute("DELETE FROM keywords WHERE list_id=?", (lid,))
        case.db.execute("DELETE FROM keyword_lists WHERE id=?", (lid,))
        case.audit("keywords.delete", actor=actor_of(request), target=r[0])
        return {"ok": True}


@router.post("/cases/{c}/keyword-lists/{lid}/run")
def run_list(c: str, lid: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        if not case.db.execute("SELECT 1 FROM keyword_lists WHERE id=?", (lid,)).fetchone():
            raise HTTPException(404, f"Keyword list not found: {lid}")
        return {"job_id": _start_kw_job(st, case, lid)}


@router.get("/cases/{c}/keyword-matrix")
def keyword_matrix(c: str, request: Request, list_id: int | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        where, params = ("WHERE k.list_id = ?", [list_id]) if list_id is not None else ("", [])
        terms = [{"id": r[0], "term": r[1], "list_id": r[2]} for r in con.execute(
            f"SELECT k.id, k.term, k.list_id FROM keywords k {where} ORDER BY k.list_id, k.id", params)]
        cells_raw = con.execute(
            f"SELECT kh.keyword_id, i.category, COUNT(DISTINCT kh.item_id) FROM keyword_hits kh "
            f"JOIN keywords k ON k.id = kh.keyword_id JOIN items i ON i.id = kh.item_id {where} "
            f"GROUP BY kh.keyword_id, i.category", params).fetchall()
        col_tot = {r[0] or "Unknown": r[1] for r in con.execute(
            f"SELECT i.category, COUNT(DISTINCT kh.item_id) FROM keyword_hits kh JOIN keywords k "
            f"ON k.id = kh.keyword_id JOIN items i ON i.id = kh.item_id {where} GROUP BY i.category", params)}
        row_tot = {r[0]: r[1] for r in con.execute(
            f"SELECT kh.keyword_id, COUNT(DISTINCT kh.item_id) FROM keyword_hits kh JOIN keywords k "
            f"ON k.id = kh.keyword_id {where} GROUP BY kh.keyword_id", params)}
    columns = sorted(col_tot, key=lambda k: -col_tot[k])
    cidx = {c: i for i, c in enumerate(columns)}
    tidx = {t["id"]: i for i, t in enumerate(terms)}
    cells = [[0] * len(columns) for _ in terms]
    for kid, cat, n in cells_raw:
        if kid in tidx:
            cells[tidx[kid]][cidx[cat or "Unknown"]] = n
    return {"terms": terms, "columns": columns, "cells": cells,
            "row_totals": [row_tot.get(t["id"], 0) for t in terms],
            "col_totals": [col_tot[c] for c in columns]}


# ---------------------------------------------------------------------- tags
def _tag(con, tid: int) -> dict:
    r = con.execute("SELECT t.id, t.name, t.color, COUNT(it.item_id) FROM tags t LEFT JOIN item_tags it "
                    "ON it.tag_id = t.id WHERE t.id=? GROUP BY t.id", (tid,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Tag not found: {tid}")
    return {"id": r[0], "name": r[1], "color": r[2], "count": r[3]}


def _record_tag_counts(con, tid: int | None = None) -> dict[int, int]:
    """Artifact-level (message / record) tags per tag (analyser/features/artifact_tags.py); {} without that table."""
    where, params = ("WHERE tag_id=?", (tid,)) if tid is not None else ("", ())
    try:
        return {r[0]: r[1] for r in con.execute(
            f"SELECT tag_id, COUNT(*) FROM artifact_tags {where} GROUP BY tag_id", params)}
    except sqlite3.OperationalError:
        return {}


@router.get("/cases/{c}/tags")
def get_tags(c: str, request: Request):
    with state_of(request).ro(c) as case:
        groups = {r[0]: r[1] for r in case.db.execute("SELECT tag_id, group_id FROM tag_group_members")}
        records = _record_tag_counts(case.db)
        return [{"id": r[0], "name": r[1], "color": r[2], "count": r[3], "group_id": groups.get(r[0]),
                 "records": records.get(r[0], 0)}
                for r in case.db.execute(
            "SELECT t.id, t.name, t.color, COUNT(it.item_id) FROM tags t LEFT JOIN item_tags it ON it.tag_id = t.id "
            "GROUP BY t.id ORDER BY t.name COLLATE NOCASE")]


@router.post("/cases/{c}/tags")
def create_tag(c: str, request: Request, body: dict = Body(...)):
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT id FROM tags WHERE lower(name) = lower(?)", (name,)).fetchone()
        if r:
            return _tag(case.db, r[0])
        n = case.db.execute("SELECT COUNT(*) FROM tags").fetchone()[0]
        color = body.get("color") or TAG_COLORS[n % len(TAG_COLORS)]
        cur = case.db.execute("INSERT INTO tags(name, color) VALUES (?, ?)", (name, color))
        case.audit("tag.create", actor=actor_of(request), target=name)
        return _tag(case.db, cur.lastrowid)


@router.delete("/cases/{c}/tags/{tid}")
def delete_tag(c: str, tid: int, request: Request):
    with state_of(request).rw(c) as case:
        t = _tag(case.db, tid)
        records = _record_tag_counts(case.db, tid).get(tid, 0)   # artifact-level tags (cascade with the tag)
        case.db.execute("DELETE FROM item_tags WHERE tag_id=?", (tid,))
        case.db.execute("DELETE FROM tags WHERE id=?", (tid,))
        case.audit("tag.delete", actor=actor_of(request), target=t["name"],
                   detail={"items": t["count"], "records": records})
        return {"ok": True}


def _expand_family(con, ids: list[int]) -> list[int]:
    out = set(ids)
    for part in chunks(ids):
        fams = [r[0] for r in con.execute(f"SELECT DISTINCT family_id FROM items WHERE id IN ({qmarks(len(part))}) "
                                          f"AND family_id IS NOT NULL", part)]
        for fp in chunks(fams):
            out.update(r[0] for r in con.execute(
                f"SELECT id FROM items WHERE family_id IN ({qmarks(len(fp))})", fp))
    return sorted(out)


def _existing(con, ids: list[int]) -> list[int]:
    out = []
    for part in chunks(ids):
        out += [r[0] for r in con.execute(f"SELECT id FROM items WHERE id IN ({qmarks(len(part))})", part)]
    return out


@router.post("/cases/{c}/tag-items")
def tag_items(c: str, request: Request, body: dict = Body(...)):
    """Tag item_ids and/or every item matching a SearchRequest (`search`), optionally with family. Recorded as an
    undoable batch; applying a tag of an exclusive group removes the items' other tags of that group
    (analyser/features/bulk_tagging.py)."""
    from analyser.features import bulk_tagging as bt
    if body.get("tag_id") is None:
        raise HTTPException(400, "tag_id is required")
    tid = int(body["tag_id"])
    with state_of(request).rw(c) as case:
        r = bt.run(case, tid, "add", actor_of(request), item_ids=body.get("item_ids"),
                   search=body.get("search") if isinstance(body.get("search"), dict) else None,
                   include_family=bool(body.get("include_family")), note=body.get("note"))
    out = {"tagged": r["added"], "batch_id": r["batch_id"]}
    if r["excl_removed"]:
        out["exclusive_removed"] = r["excl_by_tag"]
    return out


@router.post("/cases/{c}/untag-items")
def untag_items(c: str, request: Request, body: dict = Body(...)):
    from analyser.features import bulk_tagging as bt
    if body.get("tag_id") is None:
        raise HTTPException(400, "tag_id is required")
    tid = int(body["tag_id"])
    with state_of(request).rw(c) as case:
        r = bt.run(case, tid, "remove", actor_of(request), item_ids=body.get("item_ids"),
                   search=body.get("search") if isinstance(body.get("search"), dict) else None,
                   include_family=bool(body.get("include_family")))
    return {"untagged": r["removed"], "batch_id": r["batch_id"]}
