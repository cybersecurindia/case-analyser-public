"""Prioritised review (analyser/features/prioritise.py): synthetic corpus with a known relevant topic."""
from __future__ import annotations

import json
import os
import random
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import prioritise as pr

H = {"X-Examiner": "Reviewer One"}

TOPIC = ["hawala", "hawaala", "havala", "courier", "cash", "dubai", "transfer", "commission", "lakh", "settlement",
         "हवाला", "नकद", "angadia", "token", "handover"]
NOISE = ["lunch", "meeting", "football", "printer", "holiday", "invoice", "weather", "report", "schedule", "birthday",
         "training", "laptop", "password", "canteen", "parking", "budget", "review", "agenda", "project", "deadline",
         "cricket", "movie", "traffic", "recipe", "family", "doctor", "school", "garden", "music", "station",
         "monday", "friday", "office", "client", "update", "status", "minutes", "draft", "slides", "coffee"]
N_DOCS = 320


def _make_case(ws) -> tuple[str, dict[int, int]]:
    rng = random.Random(7)
    case = Case.create(str(ws), "Prioritise Synthetic", examiner="QA")
    con = case.db
    con.execute("INSERT INTO custodians(name) VALUES ('Ravi Mehta'), ('Laura Finch')")
    con.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'ev1', '/x', 0, 'done')")
    truth = {}
    for i in range(1, N_DOCS + 1):
        rel = rng.random() < 0.18
        words = [rng.choice(NOISE) for _ in range(rng.randint(40, 90))]
        if rel:
            for _ in range(rng.randint(3, 8)):
                words.insert(rng.randrange(len(words)), rng.choice(TOPIC))
        elif rng.random() < 0.15:          # a few non-relevant documents mention one ambiguous topic word
            words.insert(rng.randrange(len(words)), rng.choice(["cash", "transfer", "dubai"]))
        text = " ".join(words)
        is_mail = i % 2 == 0
        name = f"msg{i}.eml" if is_mail else f"doc{i}.txt"
        con.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, size, category, text_len, sha256) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", (i, 1, 1 + i % 2, f"ev1:/{name}", name, name.rsplit('.', 1)[1],
                                                     len(text), "Email" if is_mail else "Document", len(text), f"{i:064x}"))
        con.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (i, name, text, ""))
        if is_mail:
            subj = (rng.choice(TOPIC) + " " if rel and rng.random() < 0.5 else "") + rng.choice(NOISE)
            frm = "agent@gulf-exchange.ae" if rel and rng.random() < 0.5 else f"user{i % 9}@corp.example"
            con.execute("INSERT INTO emails(item_id, subject, from_addr, to_addrs, sent_at) VALUES (?,?,?,?,?)",
                        (i, subj, frm, json.dumps([f"desk{i % 5}@corp.example"]), 1.7e9 + i * 3600))
        truth[i] = int(rel)
    con.commit()
    path = case.path
    case.close()
    return path, truth


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("prio")
    path, truth = _make_case(ws)
    cid = os.path.basename(path)[: -len(".case")]
    db = sqlite3.connect(f"file:{os.path.join(path, 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "truth": truth, "db": db, "path": path, "state": {}}
    db.close()


def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def code(env, ids, **kw):
    vals = {i: ("Relevant" if env["truth"][i] else "Not relevant") for i in ids}
    out = []
    for v in ("Relevant", "Not relevant"):
        sel = [i for i in ids if vals[i] == v]
        if sel:
            out.append(api(env, "POST", "/review/code", json=dict({"item_ids": sel, "values": {"relevance": v}}, **kw)))
    return out


def scores(env, pid):
    return {r[0]: r[1] for r in env["db"].execute("SELECT item_id, score FROM prio_scores WHERE project_id=?", (pid,))}


def wait_jobs(env, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        jobs = env["db"].execute("SELECT status FROM jobs WHERE kind='prioritise'").fetchall()
        if all(j[0] in ("done", "failed") for j in jobs):
            return [j[0] for j in jobs]
        time.sleep(0.1)
    raise AssertionError("prioritise job did not finish")


def test_project_and_not_ready(env):
    api(env, "GET", "/review/fields")
    p = api(env, "POST", "/prioritise/projects", json={"field_key": "relevance", "positive": "Relevant",
                                                       "settings": {"auto_retrain": False}})
    assert p["name"] == "Relevance = Relevant" and p["negatives"] == ["Not relevant"]     # "Needs further review" ignored
    assert p["model"] is None and not p["ready"] and "not a determination" in p["disclaimer"]
    api(env, "POST", "/prioritise/projects", 409, json={"field_key": "relevance", "positive": "Relevant"})
    api(env, "POST", "/prioritise/projects", 400, json={"field_key": "hot"})
    api(env, "POST", f"/prioritise/projects/{p['id']}/train", 409, json={"wait": True})
    q = api(env, "GET", f"/prioritise/projects/{p['id']}/queue?limit=10")
    assert len(q["items"]) == 10 and {it["priority"]["reason"] for it in q["items"]} == {"training_sample"}
    env["state"]["pid"] = p["id"]


def test_active_learning_ranks_relevant_higher(env):
    pid, truth = env["state"]["pid"], env["truth"]
    rng = random.Random(3)
    pos = sorted(i for i, v in truth.items() if v)
    neg = sorted(i for i, v in truth.items() if not v)
    code(env, rng.sample(pos, 5) + rng.sample(neg, 6))                  # seed set (e.g. from a keyword search)
    r = api(env, "POST", f"/prioritise/projects/{pid}/train", json={"wait": True})
    assert not r["unchanged"] and r["model"]["version"] == 1
    while api(env, "GET", f"/prioritise/projects/{pid}")["coded"] < 36:  # review the queue, retrain every 10
        q = api(env, "GET", f"/prioritise/projects/{pid}/queue?limit=10")
        assert any(it["priority"]["reason"] == "uncertainty" for it in q["items"]) or len(q["items"]) < 10
        code(env, [it["id"] for it in q["items"]])
        api(env, "POST", f"/prioritise/projects/{pid}/train", json={"wait": True})
    coded = {r[0] for r in env["db"].execute("SELECT item_id FROM review_coding")}
    sc = scores(env, pid)
    assert len(sc) == N_DOCS and all(0 <= v <= 100 for v in sc.values())
    un = [i for i in sc if i not in coded]
    a = pr.auc([sc[i] for i in un], [truth[i] for i in un])
    assert a > 0.85, a
    top = sorted(un, key=lambda i: -sc[i])[:20]
    assert sum(truth[i] for i in top) >= 14
    # ranks: 1..n over uncoded documents, highest score first
    ranks = {r[0]: r[1] for r in env["db"].execute("SELECT item_id, rank FROM prio_scores WHERE project_id=?", (pid,))}
    assert ranks[top[0]] == 1 and all(ranks[i] is None for i in coded)
    m = api(env, "GET", f"/prioritise/projects/{pid}/models")
    assert m[0]["version"] >= 3 and m[0]["cv_auc"] is not None and m[0]["params"]["seed"] == 1729
    # explanations: the topic words drive a relevant document's score
    best = top[0]
    e = api(env, "GET", f"/prioritise/items/{best}")["projects"][0]
    assert e["score"] == sc[best] and e["for"] and "not a determination" in e["disclaimer"]
    assert any(t["term"] in TOPIC or t["term"] == "gulf-exchange.ae" for t in e["for"][:5]), e["for"]


def test_determinism_and_idempotent_retrain(env):
    pid = env["state"]["pid"]
    before = scores(env, pid)
    n_models = env["db"].execute("SELECT COUNT(*) FROM prio_models WHERE project_id=?", (pid,)).fetchone()[0]
    r = api(env, "POST", f"/prioritise/projects/{pid}/train", json={"wait": True})
    assert r["unchanged"] is True
    assert env["db"].execute("SELECT COUNT(*) FROM prio_models WHERE project_id=?", (pid,)).fetchone()[0] == n_models
    assert scores(env, pid) == before
    last = env["db"].execute("SELECT model_sha256 FROM prio_models WHERE project_id=? ORDER BY version DESC", (pid,)).fetchone()[0]
    r = api(env, "POST", f"/prioritise/projects/{pid}/train", json={"wait": True, "force": True})
    assert not r["unchanged"] and r["model"]["model_sha256"] == last        # same labels + seed -> identical model
    assert scores(env, pid) == before
    acts = [a[0] for a in env["db"].execute("SELECT action FROM audit WHERE action LIKE 'prioritise.%'")]
    assert "prioritise.project.create" in acts and "prioritise.train.unchanged" in acts and acts.count("prioritise.train") >= 4
    d = json.loads(env["db"].execute("SELECT detail FROM audit WHERE action='prioritise.train' ORDER BY id DESC").fetchone()[0])
    assert d["labels_sha256"] and d["model_sha256"] == last and "not a determination" in d["note"]


def test_review_query_score_filter_and_sort(env):
    pid = env["state"]["pid"]
    r = api(env, "POST", "/review/query", json={"prioritise": {"project_id": pid, "sort": "desc"}, "page_size": 30})
    sc = [it["priority"]["score"] for it in r["items"]]
    assert r["total"] == N_DOCS and sc == sorted(sc, reverse=True)
    r = api(env, "POST", "/review/query", json={"prioritise": {"project_id": pid, "min": 50}, "coding": {"relevance": None}})
    assert r["total"] > 0 and all(it["priority"]["score"] >= 50 and not it["coding"] for it in r["items"])
    api(env, "POST", "/review/query", 404, json={"prioritise": {"project_id": 999}})


def test_queue_batch_and_dashboard(env):
    pid = env["state"]["pid"]
    q = api(env, "GET", f"/prioritise/projects/{pid}/queue?limit=12")
    b = api(env, "POST", f"/prioritise/projects/{pid}/batch", json={"size": 12})
    batch = api(env, "GET", f"/review/batches/{b['id']}")
    assert [it["id"] for it in batch["items"]] == [it["id"] for it in q["items"]]
    d = api(env, "GET", f"/prioritise/projects/{pid}/dashboard")
    assert d["documents"] == N_DOCS and d["positives"] + d["negatives"] == d["coded"]
    assert len(d["histogram"]) == 20 and sum(x["uncoded"] for x in d["histogram"]) == N_DOCS - d["coded"]
    assert d["estimate"]["likely_relevant_uncoded"] > 0 and d["models"][0]["version"] >= 4


def test_elusion_estimate(env):
    pid, truth = env["state"]["pid"], env["truth"]
    sc = scores(env, pid)
    coded = {r[0] for r in env["db"].execute("SELECT item_id FROM review_coding")}
    t = api(env, "POST", f"/prioritise/projects/{pid}/elusion", json={"cutoff": 40, "sample_size": 60})
    pile = [i for i in sc if sc[i] < 40 and i not in coded]
    assert t["population"] == len(pile) and len(t["item_ids"]) == min(60, len(pile)) and set(t["item_ids"]) <= set(pile)
    assert t["estimate"] is None and t["batch_id"]
    t2 = api(env, "POST", f"/prioritise/projects/{pid}/elusion", json={"cutoff": 40, "sample_size": 60, "create_batch": False})
    assert t2["item_ids"] == t["item_ids"]                                  # seeded sample
    code(env, t["item_ids"])
    e = api(env, "GET", f"/prioritise/projects/{pid}/elusion/{t['id']}")
    est = e["estimate"]
    assert e["complete"] and e["reviewed"] == len(t["item_ids"])
    assert 0 <= est["elusion_low"] <= est["elusion_rate"] <= est["elusion_high"] <= 1
    assert 0 <= est["recall_low"] <= est["recall"] <= est["recall_high"] <= 1
    true_rate = sum(truth[i] for i in pile) / len(pile)
    assert est["elusion_low"] <= true_rate <= est["elusion_high"]
    true_recall = t["found"] / (t["found"] + sum(truth[i] for i in pile))
    assert est["recall_low"] <= true_recall <= est["recall_high"] + 1e-9
    assert "Estimate" in e["note"]


def test_auto_retrain_every_n(env):
    pid = env["state"]["pid"]
    api(env, "PUT", f"/prioritise/projects/{pid}", json={"settings": {"auto_retrain": True, "retrain_every": 5}})
    v0 = api(env, "GET", f"/prioritise/projects/{pid}")["model"]["version"]
    q = api(env, "GET", f"/prioritise/projects/{pid}/queue?limit=6")
    res = code(env, [it["id"] for it in q["items"]])
    assert any(r["retrain_jobs"] for r in res)
    assert set(wait_jobs(env)) == {"done"}
    p = api(env, "GET", f"/prioritise/projects/{pid}")
    assert p["model"]["version"] > v0 and p["model"]["trigger"] == "auto"
    acts = [json.loads(a[0])["trigger"] for a in env["db"].execute("SELECT detail FROM audit WHERE action='prioritise.train'")]
    assert "auto" in acts


def test_wilson_and_auc_helpers():
    p, lo, hi = pr.wilson(0, 50)
    assert p == 0 and lo == 0 and 0 < hi < 0.1
    p, lo, hi = pr.wilson(5, 10)
    assert lo < 0.5 < hi
    assert pr.auc([1, 2, 3, 4], [0, 0, 1, 1]) == 1.0
    assert pr.auc([1, 1, 1, 1], [0, 1, 0, 1]) == 0.5
