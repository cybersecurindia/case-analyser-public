"""Saved searches: create (with description + fuzzy/sort settings), rename / re-describe, delete, audit, read-only."""
from __future__ import annotations

import json
import os
import sqlite3

from fastapi.testclient import TestClient

from analyser.api.app import create_app
from tests.test_api import C, build_case


def _audit(path):
    con = sqlite3.connect(os.path.join(path, "case.db"))
    try:
        return [(r[0], r[1], json.loads(r[2]) if r[2] else None)
                for r in con.execute("SELECT action, target, detail FROM audit WHERE action LIKE 'search.%' "
                                     "AND action != 'search.run' ORDER BY id")]
    finally:
        con.close()


def test_saved_search_crud_and_audit(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    with TestClient(create_app(ws)) as client:
        base = f"/api/cases/{C}/saved-searches"
        q = {"q": "cocaine", "filters": {"category": ["PDF"]}, "sort": {"field": "name", "dir": "asc"},
             "fuzzy": True, "exclude_alts": ["cocain"], "page": 3, "page_size": 200, "facets": True}
        s = client.post(base, json={"name": "  Drugs  ", "description": "PDF mentions", "query": q}).json()
        assert s["name"] == "Drugs" and s["description"] == "PDF mentions"
        assert s["query"] == {"q": "cocaine", "filters": {"category": ["PDF"]}, "sort": {"field": "name", "dir": "asc"},
                              "fuzzy": True, "exclude_alts": ["cocain"]}   # paging / facets not stored
        b = client.post(base, json={"name": "alpha", "query": {"q": "x"}}).json()
        assert b["description"] == ""
        assert [x["name"] for x in client.get(base).json()] == ["alpha", "Drugs"]
        # the stored query still runs
        assert client.post(f"/api/cases/{C}/search", json=s["query"]).status_code == 200
        # validation
        assert client.post(base, json={"name": " ", "query": {}}).status_code == 400
        assert client.post(base, json={"name": "x", "query": []}).status_code == 400
        assert client.post(base, json={"name": "x", "query": {"filters": []}}).status_code == 400
        # rename + description
        u = client.patch(f"{base}/{s['id']}", json={"name": "Drugs (PDF)", "description": ""}).json()
        assert u["name"] == "Drugs (PDF)" and u["description"] == "" and u["updated_at"] and u["query"] == s["query"]
        u = client.patch(f"{base}/{s['id']}", json={"description": "Narcotics"}).json()
        assert u["name"] == "Drugs (PDF)" and u["description"] == "Narcotics"
        assert client.patch(f"{base}/{s['id']}", json={"name": ""}).status_code == 400
        assert client.patch(f"{base}/999", json={"name": "y"}).status_code == 404
        # delete
        assert client.delete(f"{base}/{s['id']}").json() == {"ok": True}
        assert client.delete(f"{base}/{s['id']}").status_code == 404
        assert [x["name"] for x in client.get(base).json()] == ["alpha"]
    acts = _audit(path)
    assert [a[0] for a in acts] == ["search.save", "search.save", "search.update", "search.update", "search.delete"]
    assert acts[0][2]["query"]["fuzzy"] is True and acts[0][2]["description"] == "PDF mentions"
    assert acts[2][2]["name"] == {"from": "Drugs", "to": "Drugs (PDF)"}
    assert acts[3][2]["description"] == {"from": "", "to": "Narcotics"}
    assert acts[4][1] == "Drugs (PDF)"


def test_saved_search_read_only_case(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.execute("INSERT INTO saved_searches(name, query, created_at) VALUES ('Kept', '{\"q\": \"x\"}', 1)")
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    con.commit()
    con.close()
    with TestClient(create_app(ws)) as client:
        base = f"/api/cases/{C}/saved-searches"
        assert [x["name"] for x in client.get(base).json()] == ["Kept"]
        assert client.post(base, json={"name": "n", "query": {}}).status_code == 403
        assert client.patch(f"{base}/1", json={"name": "n"}).status_code == 403
        assert client.delete(f"{base}/1").status_code == 403
