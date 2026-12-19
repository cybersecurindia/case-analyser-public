"""Search and saved searches."""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Body, HTTPException, Query, Request

from ..search import (ADDRESS_FACET_LIMIT, QueryError, _materialise, address_facet, expand_addresses,
                      recipient_cols, run_search)
from ..state import actor_of, state_of
from ..util import iso, jloads

router = APIRouter()


@router.post("/cases/{c}/search")
def search(c: str, request: Request, body: dict = Body(default={})):
    if not isinstance(body, dict):
        raise HTTPException(400, "Search request must be a JSON object")
    if body.get("filters") is not None and not isinstance(body.get("filters"), dict):
        raise HTTPException(400, "filters must be an object")
    st = state_of(request)
    with st.ro(c) as case:
        try:
            res = run_search(case.db, body)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, f"Invalid search request: {e}")
        if (body.get("q") or body.get("filters")) and int(body.get("page") or 1) == 1:
            st.audit_search(case.path, actor_of(request), body.get("q") or "", body.get("filters") or {})
        if isinstance(res, dict):   # two-phase processing: results may still grow (analyser/ingest/speed.py)
            from analyser.ingest.speed import deep_status
            ds = deep_status(case.db)
            if ds["incomplete"]:
                res["deep_pending"] = {"items": ds["items_pending"], "evidence": ds["active"],
                                       "note": "Deep processing (OCR, full text of very large documents, "
                                               "speech-to-text, translation) is not complete: results may grow."}
        return res


@router.get("/cases/{c}/email-addresses")
def email_addresses(c: str, request: Request, role: str = "sender", q: str = "", limit: int = ADDRESS_FACET_LIMIT,
                    within: str = "", recipient_fields: str = ""):
    """Sender / recipient picker typeahead: addresses (with display name and message count) of all e-mails, or of
    the e-mails matching `within` (a SearchRequest as JSON; its own from[] / to[] filter is ignored so more
    addresses can be added). `q` matches address or display name."""
    if role not in ("sender", "recipient"):
        raise HTTPException(400, "role must be sender or recipient")
    limit = max(1, min(1000, int(limit)))
    req: dict = {}
    if within:
        try:
            req = json.loads(within)
        except ValueError:
            raise HTTPException(400, "within must be a SearchRequest JSON object")
        if not isinstance(req, dict) or (req.get("filters") is not None and not isinstance(req["filters"], dict)):
            raise HTTPException(400, "within must be a SearchRequest JSON object")
    f = dict(req.get("filters") or {})
    f.pop("from" if role == "sender" else "to", None)
    if recipient_fields:
        f["recipient_fields"] = [x for x in recipient_fields.split(",") if x]
    with state_of(request).ro(c) as case:
        con = case.db
        cols = recipient_cols(f)
        try:
            if req:
                try:
                    _materialise(con, dict(req, filters=f), "_ea")
                except QueryError as e:
                    raise HTTPException(400, str(e))
                source = "SELECT id FROM temp._ea"
            else:
                source = "SELECT item_id AS id FROM emails"
            items, total = address_facet(con, source, role, cols, limit, q.strip() or None)
        finally:
            con.execute("DROP TABLE IF EXISTS temp._ea")
        return {"role": role, "total": total, "items": items}


@router.get("/cases/{c}/email-addresses/aliases")
def email_aliases(c: str, request: Request, addr: list[str] = Query(default=[])):
    """Each address -> all e-mail addresses identity resolution attributes to the same person."""
    with state_of(request).ro(c) as case:
        vals = [a.strip().lower() for a in addr if a.strip()]
        return expand_addresses(case.db, vals) if vals else {}


_SAVED_COLS = ("SELECT s.id, s.name, s.query, s.created_at, m.description, m.updated_at "
               "FROM saved_searches s LEFT JOIN saved_search_meta m ON m.id = s.id")


def _saved_row(r) -> dict:
    return {"id": r[0], "name": r[1], "query": jloads(r[2], {}), "created_at": iso(r[3]),
            "description": r[4] or "", "updated_at": iso(r[5]) if r[5] else None}


def _saved_rows(con, where: str = "", args: tuple = ()) -> list[dict]:
    try:
        rows = con.execute(f"{_SAVED_COLS} {where} ORDER BY s.name COLLATE NOCASE, s.id", args).fetchall()
    except Exception:   # older read-only case without saved_search_meta
        rows = [tuple(r) + (None, None) for r in con.execute(
            f"SELECT id, name, query, created_at FROM saved_searches s {where} ORDER BY name COLLATE NOCASE, id", args)]
    return [_saved_row(r) for r in rows]


def _clean_saved_query(query) -> dict:
    """The stored SearchRequest: query, filters, sort and fuzzy settings - never paging / facet flags."""
    if not isinstance(query, dict):
        raise HTTPException(400, "query must be a SearchRequest object")
    if query.get("filters") is not None and not isinstance(query.get("filters"), dict):
        raise HTTPException(400, "filters must be an object")
    return {k: v for k, v in query.items() if k not in ("page", "page_size", "facets")}


def _name_of(body: dict) -> str:
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    if len(name) > 200:
        raise HTTPException(400, "name is too long (200 characters at most)")
    return name


@router.get("/cases/{c}/saved-searches")
def list_saved(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return _saved_rows(case.db)


@router.post("/cases/{c}/saved-searches")
def create_saved(c: str, request: Request, body: dict = Body(...)):
    name = _name_of(body)
    query = _clean_saved_query({} if body.get("query") is None else body.get("query"))
    desc = str(body.get("description") or "").strip()[:2000]
    now = time.time()
    with state_of(request).rw(c) as case:
        cur = case.db.execute("INSERT INTO saved_searches(name, query, created_at) VALUES (?,?,?)",
                              (name, json.dumps(query), now))
        sid = cur.lastrowid
        if desc:
            case.db.execute("INSERT OR REPLACE INTO saved_search_meta(id, description, updated_at) VALUES (?,?,NULL)",
                            (sid, desc))
        case.audit("search.save", actor=actor_of(request), target=name,
                   detail={"id": sid, "query": query, **({"description": desc} if desc else {})})
        return _saved_rows(case.db, "WHERE s.id=?", (sid,))[0]


@router.patch("/cases/{c}/saved-searches/{sid}")
def update_saved(c: str, sid: int, request: Request, body: dict = Body(...)):
    """Rename / re-describe a saved search, or replace its query (``query``)."""
    with state_of(request).rw(c) as case:
        con = case.db
        r = con.execute("SELECT name, query FROM saved_searches WHERE id=?", (sid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Saved search not found: {sid}")
        changes: dict = {}
        if "name" in body:
            name = _name_of(body)
            if name != r[0]:
                con.execute("UPDATE saved_searches SET name=? WHERE id=?", (name, sid))
                changes["name"] = {"from": r[0], "to": name}
        if "query" in body:
            query = _clean_saved_query({} if body.get("query") is None else body.get("query"))
            con.execute("UPDATE saved_searches SET query=? WHERE id=?", (json.dumps(query), sid))
            changes["query"] = {"from": jloads(r[1], {}), "to": query}
        now = time.time()
        m = con.execute("SELECT description FROM saved_search_meta WHERE id=?", (sid,)).fetchone()
        old_desc = (m[0] if m else None) or ""
        desc = str(body.get("description") or "").strip()[:2000] if "description" in body else old_desc
        if desc != old_desc:
            changes["description"] = {"from": old_desc, "to": desc}
        if changes:
            con.execute("INSERT OR REPLACE INTO saved_search_meta(id, description, updated_at) VALUES (?,?,?)",
                        (sid, desc or None, now))
            case.audit("search.update", actor=actor_of(request), target=r[0], detail={"id": sid, **changes})
        return _saved_rows(con, "WHERE s.id=?", (sid,))[0]


@router.delete("/cases/{c}/saved-searches/{sid}")
def delete_saved(c: str, sid: int, request: Request):
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT name, query FROM saved_searches WHERE id=?", (sid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Saved search not found: {sid}")
        case.db.execute("DELETE FROM saved_searches WHERE id=?", (sid,))
        case.db.execute("DELETE FROM saved_search_meta WHERE id=?", (sid,))
        case.audit("search.delete", actor=actor_of(request), target=r[0], detail={"id": sid, "query": jloads(r[1], {})})
        return {"ok": True}
