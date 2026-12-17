"""GET /cases/{c}/connections — linked-data graph around an item, entity or person (docs/FEATURES_B1.md §2).
Uses the demo case built through the real ingest pipeline (shared builder in test_findings.py)."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_findings import demo_workspace

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features.linking import identities

NODE_KINDS = {"item", "entity", "person"}
EDGE_KINDS = {"contains", "attachment", "mentions", "sent", "received", "same_hash", "thread", "near_dup"}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    path = os.path.join(ws, cid + ".case")
    db = sqlite3.connect(f"file:{os.path.join(path, 'case.db')}?mode=ro", uri=True)
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "db": db, "path": path}
    db.close()


def graph(env, expect=200, **params):
    r = env["client"].get(f"/api/cases/{env['c']}/connections", params=params)
    assert r.status_code == expect, (params, r.status_code, r.text[:500])
    g = r.json()
    if expect == 200:
        check_shape(g)
    return g


def check_shape(g):
    assert set(g) == {"nodes", "edges", "truncated"} and isinstance(g["truncated"], bool)
    ids = [n["id"] for n in g["nodes"]]
    assert len(ids) == len(set(ids))
    for n in g["nodes"]:
        assert n["kind"] in NODE_KINDS and n["id"] == f"{n['kind']}:{n['ref_id']}" and n["label"] is not None
        if n["kind"] == "item":
            assert isinstance(n["ref_id"], int) and n["category"]
        elif n["kind"] == "entity":
            assert isinstance(n["ref_id"], int) and n["type"] and n["count"] >= 1
        else:
            assert isinstance(n["ref_id"], str) and n["type"] in ("email", "phone", "name") and n["count"] >= 1
    s = set(ids)
    for e in g["edges"]:
        assert set(e) == {"source", "target", "kind", "weight"}
        assert e["kind"] in EDGE_KINDS and e["source"] in s and e["target"] in s and e["source"] != e["target"]
        assert isinstance(e["weight"], int) and e["weight"] >= 1


def edges(g, kind=None):
    return {(e["source"], e["target"]) for e in g["edges"] if kind is None or e["kind"] == kind}


def one(env, sql, *p):
    r = env["db"].execute(sql, p).fetchone()
    return r[0] if r else None


def canon(env, ident):
    case = Case(env["path"], readonly=True)
    try:
        return identities(case.db).resolve(ident)
    finally:
        case.close()


def test_item_depth1(env):
    iid = one(env, "SELECT item_id FROM emails WHERE subject='Invoice BRC-2024-011' ORDER BY item_id LIMIT 1")
    g = graph(env, item_id=iid)
    me = f"item:{iid}"
    assert g["nodes"][0]["id"] == me and g["nodes"][0]["label"] == "Invoice BRC-2024-011"
    att = [r[0] for r in env["db"].execute("SELECT id FROM items WHERE parent_id=? AND is_dir=0", (iid,))]
    assert att and {(me, f"item:{a}") for a in att} <= edges(g, "attachment")
    hits = dict(env["db"].execute("SELECT entity_id, count FROM entity_hits WHERE item_id=?", (iid,)).fetchall())
    ments = {e["target"]: e["weight"] for e in g["edges"] if e["kind"] == "mentions"}
    assert ments and all(e.startswith("entity:") and hits[int(e[7:])] == w for e, w in ments.items())
    de28 = one(env, "SELECT id FROM entities WHERE value='DE28999888770123456789'")
    assert f"entity:{de28}" in ments
    frm, to = env["db"].execute("SELECT from_addr, to_addrs FROM emails WHERE item_id=?", (iid,)).fetchone()
    assert (f"person:{canon(env, frm)}", me) in edges(g, "sent")
    assert all((me, f"person:{canon(env, a)}") in edges(g, "received") for a in json.loads(to))
    tid = one(env, "SELECT thread_id FROM emails WHERE item_id=?", iid)
    thread = {r[0] for r in env["db"].execute("SELECT item_id FROM emails WHERE thread_id=? AND item_id<>?",
                                              (tid, iid))}
    got = {t for s, t in edges(g, "thread")} | {s for s, t in edges(g, "thread")}
    assert thread and {f"item:{x}" for x in thread} <= got
    assert not g["truncated"]


def test_item_depth2_reaches_second_hop(env):
    iid = one(env, "SELECT item_id FROM emails WHERE subject='Invoice BRC-2024-011' ORDER BY item_id LIMIT 1")
    g1 = graph(env, item_id=iid, depth=1)
    g2 = graph(env, item_id=iid, depth=2, limit=1000)
    n1, n2 = {n["id"] for n in g1["nodes"]}, {n["id"] for n in g2["nodes"]}
    assert n1 < n2
    de28 = one(env, "SELECT id FROM entities WHERE value='DE28999888770123456789'")
    # an item that mentions the IBAN but is not adjacent to the e-mail
    far = [f"item:{r[0]}" for r in env["db"].execute("SELECT item_id FROM entity_hits WHERE entity_id=?", (de28,))]
    assert any(x in n2 and x not in n1 for x in far)


def test_containment_edges(env):
    iid, zid, mid = env["db"].execute(
        "SELECT i.id, i.parent_id, i.family_id FROM items i JOIN items z ON z.id=i.parent_id "
        "WHERE i.name='Audit_Notes_Q4_2023.docx' AND i.archive_depth=2 AND z.is_container=1 ORDER BY i.id LIMIT 1"
    ).fetchone()
    g = graph(env, item_id=iid)
    assert (f"item:{zid}", f"item:{iid}") in edges(g, "contains")
    g = graph(env, item_id=zid)
    assert (f"item:{mid}", f"item:{zid}") in edges(g, "attachment")
    assert (f"item:{zid}", f"item:{iid}") in edges(g, "contains")


def test_duplicate_and_near_duplicate_edges(env):
    a, b = env["db"].execute("SELECT MIN(id), MAX(id) FROM items WHERE is_dir=0 AND size>0 AND sha256 IN "
                             "(SELECT sha256 FROM items WHERE is_dir=0 AND size>0 GROUP BY sha256 "
                             "HAVING COUNT(*)=2) GROUP BY sha256 ORDER BY 1 LIMIT 1").fetchone()
    assert (f"item:{a}", f"item:{b}") in edges(graph(env, item_id=a), "same_hash")
    grp, x = env["db"].execute("SELECT near_dup_group, MIN(id) FROM items WHERE near_dup_group IS NOT NULL "
                               "GROUP BY near_dup_group HAVING COUNT(*) > 1 ORDER BY 1 LIMIT 1").fetchone()
    others = {f"item:{r[0]}" for r in env["db"].execute("SELECT id FROM items WHERE near_dup_group=? AND id<>?",
                                                         (grp, x))}
    nd = edges(graph(env, item_id=x), "near_dup")
    assert others == {t for s, t in nd}


def test_entity_root(env):
    de28 = one(env, "SELECT id FROM entities WHERE value='DE28999888770123456789'")
    n = one(env, "SELECT COUNT(*) FROM entity_hits WHERE entity_id=?", de28)
    g = graph(env, entity_id=de28)
    assert g["nodes"][0] == {"id": f"entity:{de28}", "kind": "entity", "ref_id": de28,
                             "label": "DE28 9998 8877 0123 4567 89", "type": "iban", "count": n}
    m = edges(g, "mentions")
    assert len(m) == min(n, 50) and all(t == f"entity:{de28}" for s, t in m)
    assert g["truncated"] == (n > 50)
    g2 = graph(env, entity_id=de28, depth=2, limit=400)
    assert len(g2["nodes"]) > len(g["nodes"])
    # a common e-mail address is capped at 50 items -> truncated
    ravi = one(env, "SELECT id FROM entities WHERE value='ravi.mehta@meridianspares.test'")
    g = graph(env, entity_id=ravi)
    assert len(edges(g, "mentions")) == 50 and g["truncated"]


def test_identity_root_resolves_aliases(env):
    c = canon(env, "ravi.mehta@meridianspares.test")
    g_alias = graph(env, identity="Ravi Mehta")
    g_addr = graph(env, identity="ravi.mehta@meridianspares.test")
    assert g_alias == g_addr and g_alias["nodes"][0]["id"] == f"person:{c}"
    assert g_alias["nodes"][0]["label"] == "Ravi Mehta"
    sent = {e["target"]: e["weight"] for e in g_addr["edges"] if e["kind"] == "sent"}
    assert sent and all(s == f"person:{c}" for s, _ in edges(g_addr, "sent"))
    assert all(t == f"person:{c}" for _, t in edges(g_addr, "received"))
    # WhatsApp group chat: weight = messages Ravi sent there
    chat_item = one(env, "SELECT item_id FROM artifacts WHERE type='chat.message' AND title LIKE "
                         "'%Pay balance to the German%'")
    n = one(env, "SELECT COUNT(*) FROM artifacts WHERE item_id=? AND type='chat.message' AND "
                 "json_extract(data,'$.sender')='Ravi Mehta'", chat_item)
    assert n > 0 and sent[f"item:{chat_item}"] == n
    graph(env, 404, identity="nobody-at-all@nowhere.test")


def test_truncation_limit_and_validation(env):
    iid = one(env, "SELECT item_id FROM emails WHERE subject='Invoice BRC-2024-011' ORDER BY item_id LIMIT 1")
    g = graph(env, item_id=iid, depth=2, limit=5)
    assert len(g["nodes"]) == 5 and g["truncated"]
    graph(env, 400)
    graph(env, 400, item_id=iid, entity_id=1)
    graph(env, 400, item_id=iid, depth=3)
    graph(env, 400, item_id=iid, limit=0)
    graph(env, 404, item_id=99999999)
    graph(env, 404, entity_id=99999999)


def test_deterministic(env):
    iid = one(env, "SELECT item_id FROM emails WHERE subject='Invoice BRC-2024-011' ORDER BY item_id LIMIT 1")
    assert graph(env, item_id=iid, depth=2) == graph(env, item_id=iid, depth=2)
    assert graph(env, identity="Laura Finch", depth=2, limit=80) == graph(env, identity="Laura Finch", depth=2,
                                                                          limit=80)
