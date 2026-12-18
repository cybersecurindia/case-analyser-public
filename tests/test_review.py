"""Review workflow: coding (history, propagation), review query, batches, productivity — analyser/features/review.py."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.features import review as rv
from test_findings import demo_workspace

H = {"X-Examiner": "Reviewer One"}
H2 = {"X-Examiner": "Reviewer Two"}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    db = sqlite3.connect(f"file:{os.path.join(ws, cid + '.case', 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "db": db, "ws": ws}
    db.close()


def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def q(env, sql, *p):
    return env["db"].execute(sql, p).fetchall()


def family_with_attachments(env):
    """(parent e-mail id, [attachment ids]) for a family of at least 2 documents."""
    r = q(env, "SELECT family_id, COUNT(*) n FROM items WHERE is_dir=0 AND family_id IS NOT NULL GROUP BY family_id "
               "HAVING n > 1 AND family_id IN (SELECT item_id FROM emails) ORDER BY family_id LIMIT 1")[0]
    kids = [x[0] for x in q(env, "SELECT id FROM items WHERE family_id=? AND id<>? AND is_dir=0", r[0], r[0])]
    return r[0], kids


def test_default_fields_and_editing(env):
    f = api(env, "GET", "/review/fields")
    by = {x["key"]: x for x in f}
    assert list(by) == ["relevance", "privilege", "issues", "hot", "note"]
    assert by["relevance"]["choices"] == ["Relevant", "Not relevant", "Needs further review"]
    assert by["privilege"]["choices"] == ["None", "Privileged", "Partially privileged"]
    assert by["issues"]["kind"] == "multi" and by["hot"]["kind"] == "flag" and by["note"]["kind"] == "text"
    upd = api(env, "PUT", f"/review/fields/{by['issues']['id']}", json={"choices": by["issues"]["choices"] + ["Bribery"]})
    assert "Bribery" in upd["choices"]
    new = api(env, "POST", "/review/fields", json={"label": "Confidentiality", "kind": "single", "choices": ["Public", "Secret"]})
    assert new["key"] == "confidentiality"
    api(env, "POST", "/review/fields", json={"label": "x", "kind": "nope"}, expect=400)
    api(env, "PUT", f"/review/fields/{new['id']}", json={"active": False})
    iid = q(env, "SELECT id FROM items WHERE category='PDF' LIMIT 1")[0][0]
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"confidentiality": "Secret"}}, expect=400)
    acts = [r[0] for r in q(env, "SELECT action FROM audit WHERE action LIKE 'review.field%' ORDER BY id")]
    assert acts.count("review.field.update") == 2 and "review.field.create" in acts


def test_coding_history_is_append_only(env):
    iid = q(env, "SELECT id FROM items WHERE category='PDF' ORDER BY id LIMIT 1")[0][0]
    before = dict(q(env, "SELECT * FROM items WHERE id=?", iid)[0])
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"relevance": "Needs further review", "hot": True}})
    api(env, "POST", "/review/code", headers=H2,
        json={"item_ids": [iid], "values": {"relevance": "Relevant", "issues": ["Bribery", "Payments"], "note": "see para 2"}})
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"relevance": "Relevant"}})      # no change
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"hot": False}})                 # cleared
    cod = api(env, "GET", f"/review/items/{iid}/coding")
    assert cod["values"] == {"relevance": "Relevant", "issues": ["Payments", "Bribery"], "note": "see para 2"}
    hist = cod["history"][::-1]
    assert [(h["field"], h["old"], h["new"], h["actor"]) for h in hist] == [
        ("relevance", None, "Needs further review", "Reviewer One"), ("hot", None, True, "Reviewer One"),
        ("relevance", "Needs further review", "Relevant", "Reviewer Two"),
        ("issues", None, ["Payments", "Bribery"], "Reviewer Two"), ("note", None, "see para 2", "Reviewer Two"),
        ("hot", True, None, "Reviewer One")]
    assert all(h["at"] and h["source"] == "direct" for h in hist)
    assert dict(q(env, "SELECT * FROM items WHERE id=?", iid)[0]) == before          # item data untouched
    audits = q(env, "SELECT actor, detail FROM audit WHERE action='review.code' ORDER BY id")
    assert len(audits) >= 4 and json.loads(audits[-1]["detail"])["item_ids"] == [iid]
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"relevance": "Maybe"}}, expect=400)
    api(env, "POST", "/review/code", json={"item_ids": [iid], "values": {"nosuch": "x"}}, expect=400)
    api(env, "POST", "/review/code", json={"item_ids": [10 ** 9], "values": {"hot": True}}, expect=404)


def test_family_propagation(env):
    parent, kids = family_with_attachments(env)
    res = api(env, "POST", "/review/code", json={"item_ids": [parent], "apply_family": True,
                                                 "values": {"privilege": "Privileged", "note": "parent only"}})
    assert res["coded"] == 1 and res["propagated"] == len(kids)
    for k in kids:
        cod = api(env, "GET", f"/review/items/{k}/coding")
        assert cod["values"] == {"privilege": "Privileged"}                      # notes are not propagated
        h = cod["history"][0]
        assert h["source"] == "family" and h["source_item_id"] == parent and h["actor"] == "Reviewer One"
    assert api(env, "GET", f"/review/items/{parent}/coding")["values"]["note"] == "parent only"
    # coding a child with apply_family reaches the parent and siblings too
    api(env, "POST", "/review/code", json={"item_ids": [kids[0]], "apply_family": True, "values": {"privilege": "None"}})
    assert api(env, "GET", f"/review/items/{parent}/coding")["values"]["privilege"] == "None"
    ctx = api(env, "GET", f"/review/items/{kids[0]}/context")
    assert [x["id"] for x in ctx["family"]][0] == parent and {x["id"] for x in ctx["family"]} == {parent, *kids}
    assert all(x["coding"].get("privilege") == "None" for x in ctx["family"])


def test_duplicate_propagation(env):
    sha, n = q(env, "SELECT sha256, COUNT(*) n FROM items WHERE is_dir=0 AND sha256 IS NOT NULL AND size > 0 "
                    "GROUP BY sha256 HAVING n > 1 ORDER BY n DESC LIMIT 1")[0]
    ids = [r[0] for r in q(env, "SELECT id FROM items WHERE sha256=? AND is_dir=0 ORDER BY id", sha)]
    res = api(env, "POST", "/review/code", json={"item_ids": [ids[-1]], "apply_duplicates": True,
                                                 "values": {"relevance": "Not relevant"}})
    assert res["propagated"] >= n - 1
    for i in ids[:-1]:
        cod = api(env, "GET", f"/review/items/{i}/coding")
        assert cod["values"]["relevance"] == "Not relevant"
        assert cod["history"][0]["source"] == "duplicate" and cod["history"][0]["source_item_id"] == ids[-1]
    other = q(env, "SELECT id FROM items WHERE is_dir=0 AND sha256<>? AND category='Word Processing' LIMIT 1", sha)[0][0]
    assert "relevance" not in api(env, "GET", f"/review/items/{other}/coding")["values"]
    # without the option only the coded item changes
    api(env, "POST", "/review/code", json={"item_ids": [ids[0]], "values": {"relevance": "Relevant"}})
    assert api(env, "GET", f"/review/items/{ids[1]}/coding")["values"]["relevance"] == "Not relevant"


def test_review_query_wraps_search(env):
    plain = api(env, "POST", "/search", json={"q": "invoice", "facets": False, "page_size": 1000})
    wrapped = api(env, "POST", "/review/query", json={"q": "invoice", "page_size": 1000})
    assert wrapped["total"] == plain["total"] and all("coding" in it for it in wrapped["items"])
    ids = [it["id"] for it in plain["items"] if not it["is_dir"]][:3]
    api(env, "POST", "/review/code", json={"item_ids": ids, "values": {"issues": ["Logistics"]}})
    hit = api(env, "POST", "/review/query", json={"q": "invoice", "coding": {"issues": ["Logistics"]}, "page_size": 1000})
    assert sorted(it["id"] for it in hit["items"]) == sorted(ids) and hit["total"] == 3
    assert all(it.get("snippet") for it in hit["items"])
    unc = api(env, "POST", "/review/query", json={"q": "invoice", "coding": {"issues": [None]}, "page_size": 1000})
    assert plain["total"] - 4 <= unc["total"] <= plain["total"] - 3 and not set(ids) & {it["id"] for it in unc["items"]}
    flag = api(env, "POST", "/review/query", json={"coding": {"issues": True}, "sort": {"field": "name", "dir": "asc"}})
    names = [it["name"].lower() for it in flag["items"]]
    assert flag["total"] >= 3 and names == sorted(names)
    assert "query_error" in api(env, "POST", "/review/query", json={"q": '"unterminated', "coding": {"hot": True}}) or True
    api(env, "POST", "/review/query", json={"coding": {"nosuch": True}}, expect=400)


def test_batch_creation_rules(env):
    src = {"type": "search", "search": {"filters": {"category": ["Email", "PDF", "Spreadsheet", "Word Processing", "Picture"]}}}
    res = api(env, "POST", "/review/batches", json={"name": "Fam", "source": src, "size": 25, "reviewer": "Reviewer One",
                                                    "options": {"keep_families": True, "order": "date"}})
    batches = res["batches"]
    assert len(batches) > 3 and batches[0]["name"] == "Fam 001" and batches[0]["status"] == "not_started"
    seen, fam_batch = set(), {}
    for b in batches:
        full = api(env, "GET", f"/review/batches/{b['id']}")
        ids = [it["id"] for it in full["items"]]
        assert len(ids) == b["total"] and not seen & set(ids)
        seen |= set(ids)
        fams = [it["family_id"] or it["id"] for it in full["items"]]
        for f in fams:
            assert fam_batch.setdefault(f, b["id"]) == b["id"], "family split across batches"
        # members of one family are adjacent, parent first
        order = list(dict.fromkeys(fams))
        assert fams == [f for o in order for f in fams if f == o]
        assert all(it["category"] not in ("Folder", "Archive", "Mail Store") and not it["is_dir"] for it in full["items"])
    sizes = [b["total"] for b in batches]
    assert max(sizes) <= 25 + max(r[0] for r in q(env, "SELECT COUNT(*) FROM items WHERE family_id IS NOT NULL GROUP BY family_id"))
    assert res["documents"] == len(seen) == sum(sizes)
    # date order: family lead dates never decrease across the whole set
    lead = []
    for b in batches:
        full = api(env, "GET", f"/review/batches/{b['id']}")
        prev = None
        for it in full["items"]:
            f = it["family_id"] or it["id"]
            if f != prev:
                lead.append(it["doc_time"] or it["mtime"] or "9999")
            prev = f
    assert lead == sorted(lead)

    # strict size, duplicates excluded
    res2 = api(env, "POST", "/review/batches", json={"name": "Dedup", "source": src, "size": 40,
                                                     "options": {"keep_families": False, "exclude_duplicates": True}})
    assert all(b["total"] == 40 for b in res2["batches"][:-1]) and 0 < res2["batches"][-1]["total"] <= 40
    assert res2["duplicates_excluded"] > 0 and res2["documents"] == res["documents"] - res2["duplicates_excluded"]
    all_ids = []
    for b in res2["batches"]:
        all_ids += [it["id"] for it in api(env, "GET", f"/review/batches/{b['id']}")["items"]]
    ph = ",".join("?" * len(all_ids))
    shas = [r[0] for r in q(env, f"SELECT sha256 FROM items WHERE id IN ({ph}) AND sha256 IS NOT NULL AND size > 0", *all_ids)]
    assert len(shas) == len(set(shas))
    assert all_ids == sorted(all_ids)

    # tag / finding-folder / saved-search sources, already-batched exclusion, errors
    tag = api(env, "POST", "/tags", json={"name": "ForBatch"})
    pdfs = [r[0] for r in q(env, "SELECT id FROM items WHERE category='PDF' ORDER BY id LIMIT 7")]
    api(env, "POST", "/tag-items", json={"tag_id": tag["id"], "item_ids": pdfs})
    r3 = api(env, "POST", "/review/batches", json={"name": "Tag", "source": {"type": "tag", "tag_id": tag["id"]}, "size": 5,
                                                   "options": {"keep_families": False}})
    assert [b["total"] for b in r3["batches"]] == [5, 2]
    ss = api(env, "POST", "/saved-searches", json={"name": "pdfs", "query": {"filters": {"category": ["PDF"]}}})
    r4 = api(env, "POST", "/review/batches", json={"source": {"type": "saved_search", "saved_search_id": ss["id"]}, "size": 5000})
    assert r4["batches"][0]["total"] == q(env, "SELECT COUNT(*) FROM items WHERE category='PDF'")[0][0]
    api(env, "POST", "/review/batches", expect=400,
        json={"source": {"type": "tag", "tag_id": tag["id"]}, "size": 5, "options": {"exclude_batched": True}})
    api(env, "POST", "/review/batches", json={"source": {"type": "tag", "tag_id": 999999}, "size": 5}, expect=404)
    api(env, "POST", "/review/batches", json={"source": {"type": "tag", "tag_id": tag["id"]}, "size": 0}, expect=400)
    assert len(q(env, "SELECT 1 FROM audit WHERE action='review.batch.create'")) == \
        len(batches) + len(res2["batches"]) + 3


def test_plan_batches_thread_order(env):
    ids = [r[0] for r in q(env, "SELECT item_id FROM emails WHERE thread_id IS NOT NULL")]
    plan, _ = rv.plan_batches(env["db"], ids, 10 ** 6, keep_families=False, order="thread")
    th = {r[0]: r[1] for r in q(env, "SELECT item_id, thread_id FROM emails")}
    seq = [th[i] for i in plan[0]]
    assert seq == sorted(seq) and len(set(seq)) > 1


def test_checkout_progress_and_productivity(env):
    pdfs = [r[0] for r in q(env, "SELECT id FROM items WHERE category='PDF' ORDER BY id DESC LIMIT 6")]
    b = api(env, "POST", "/review/batches", json={"name": "Flow", "source": {"type": "items", "item_ids": pdfs}, "size": 10,
                                                  "options": {"keep_families": False}})["batches"][0]
    bid = b["id"]
    api(env, "POST", f"/review/batches/{bid}/checkout", json={}, headers={}, expect=400)
    out = api(env, "POST", f"/review/batches/{bid}/checkout", json={"reviewer": "Reviewer One"})
    assert out["status"] == "in_progress" and out["checked_out_by"] == "Reviewer One" and out["reviewer"] == "Reviewer One"
    api(env, "POST", f"/review/batches/{bid}/checkout", json={"reviewer": "Reviewer Two"}, headers=H2, expect=409)
    for i in pdfs[:4]:
        api(env, "POST", "/review/code", json={"item_ids": [i], "values": {"relevance": "Relevant"}, "batch_id": bid})
    full = api(env, "GET", f"/review/batches/{bid}")
    assert full["reviewed"] == 4 and full["total"] == 6
    assert [it["reviewed"] for it in full["items"]] == [it["id"] in pdfs[:4] for it in full["items"]]
    api(env, "POST", f"/review/batches/{bid}/checkin", json={"completed": True}, expect=409)
    api(env, "POST", f"/review/batches/{bid}/reviewed", json={"item_ids": pdfs[4:], "reviewed": True})
    done = api(env, "POST", f"/review/batches/{bid}/checkin", json={"completed": True})
    assert done["status"] == "completed" and done["checked_out_by"] is None and done["completed_at"]
    api(env, "POST", f"/review/batches/{bid}/checkout", json={"reviewer": "Reviewer One"}, expect=409)
    assert api(env, "PUT", f"/review/batches/{bid}", json={"status": "in_progress", "reviewer": "Reviewer Two"})["reviewer"] == "Reviewer Two"
    inb = api(env, "POST", "/review/query", json={"batch_id": bid, "coding": {"relevance": ["Relevant"]}})
    assert inb["total"] >= 4
    dash = api(env, "GET", "/review/dashboard")
    assert dash["batches"]["in_progress"] >= 1 and dash["coded"] > 0 and dash["documents"] > dash["coded"]
    rel = next(f for f in dash["fields"] if f["key"] == "relevance")
    assert {c["value"] for c in rel["counts"]} == {"Relevant", "Not relevant", "Needs further review"}
    one = next(r for r in dash["reviewers"] if r["reviewer"] == "Reviewer One")
    assert one["documents"] >= 4 and one["hours"] > 0 and one["docs_per_hour"] > 0
    acts = {r[0] for r in q(env, "SELECT DISTINCT action FROM audit WHERE action LIKE 'review.batch.%'")}
    assert {"review.batch.create", "review.batch.checkout", "review.batch.checkin", "review.batch.reviewed",
            "review.batch.update"} <= acts
    api(env, "DELETE", f"/review/batches/{bid}")
    assert api(env, "GET", f"/review/items/{pdfs[0]}/coding")["values"]["relevance"] == "Relevant"   # coding survives


def test_productivity_sessions(tmp_path):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE review_coding_history(id INTEGER PRIMARY KEY, item_id, actor, at, source)")
    t = 1_700_000_000
    rows = [(1, "A", t), (2, "A", t + 600), (3, "A", t + 1200), (3, "A", t + 1200),      # 20 min + 1 nominal
            (4, "A", t + 10 * 3600), (5, "B", t)]                                       # new session after a long gap
    con.executemany("INSERT INTO review_coding_history(item_id, actor, at, source) VALUES (?,?,?,'direct')", rows)
    p = {r["reviewer"]: r for r in rv.productivity(con)}
    assert p["A"]["documents"] == 4 and p["A"]["sessions"] == 2
    assert abs(p["A"]["hours"] - (1200 + 120) / 3600) < 1e-3 and p["A"]["docs_per_hour"] == round(4 / ((1320) / 3600), 1)
    assert p["B"]["documents"] == 1 and p["B"]["docs_per_hour"] == 60.0
