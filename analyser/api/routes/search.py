"""Search and saved searches."""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Body, HTTPException, Request

from ..search import run_search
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
        return res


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
