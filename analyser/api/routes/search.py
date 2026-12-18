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


@router.get("/cases/{c}/saved-searches")
def list_saved(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return [{"id": r[0], "name": r[1], "query": jloads(r[2], {}), "created_at": iso(r[3])}
                for r in case.db.execute("SELECT id, name, query, created_at FROM saved_searches ORDER BY name")]


@router.post("/cases/{c}/saved-searches")
def create_saved(c: str, request: Request, body: dict = Body(...)):
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    query = body.get("query") or {}
    if not isinstance(query, dict):
        raise HTTPException(400, "query must be a SearchRequest object")
    now = time.time()
    with state_of(request).rw(c) as case:
        cur = case.db.execute("INSERT INTO saved_searches(name, query, created_at) VALUES (?,?,?)",
                              (name, json.dumps(query), now))
        case.audit("search.save", actor=actor_of(request), target=name)
        return {"id": cur.lastrowid, "name": name, "query": query, "created_at": iso(now)}


@router.delete("/cases/{c}/saved-searches/{sid}")
def delete_saved(c: str, sid: int, request: Request):
    with state_of(request).rw(c) as case:
        cur = case.db.execute("DELETE FROM saved_searches WHERE id=?", (sid,))
        if cur.rowcount == 0:
            raise HTTPException(404, f"Saved search not found: {sid}")
        return {"ok": True}
