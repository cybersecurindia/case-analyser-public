"""Technology-assisted review / continuous active learning (analyser/features/tar.py, tar_model.py).
Synthetic corpus (English + Hindi) with a known relevant topic; no real data."""
from __future__ import annotations

import json
import math
import os
import random
import sqlite3
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.core.fts_tokenizer import TOKENIZE
from analyser.features import tar as T
from analyser.features import tar_model as tm

H = {"X-Examiner": "Reviewer One"}
TOPIC = ["hawala", "hawaala", "courier", "cash", "dubai", "commission", "lakh", "settlement", "हवाला", "नकद",
         "angadia", "token", "handover", "हिसाब"]
NOISE = ["lunch", "meeting", "football", "printer", "holiday", "invoice", "weather", "report", "schedule", "birthday",
         "training", "laptop", "password", "canteen", "parking", "budget", "review", "agenda", "project", "deadline",
         "cricket", "movie", "traffic", "recipe", "family", "doctor", "school", "garden", "music", "station",
         "monday", "friday", "office", "client", "update", "status", "minutes", "draft", "slides", "coffee",
         "बैठक", "छुट्टी", "रिपोर्ट"]


def make_case(ws, name="TAR Synthetic", n_docs=400, seed=11, prevalence=0.12) -> tuple[str, dict[int, int]]:
    rng = random.Random(seed)
    case = Case.create(str(ws), name, examiner="QA")
    con = case.db
    con.execute("INSERT INTO custodians(name) VALUES ('Ravi Mehta'), ('Laura Finch')")
    con.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'ev1', '/x', 0, 'done')")
    con.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (2, 'ev2', '/y', 0, 'done')")
    truth = {}
    for i in range(1, n_docs + 1):
        rel = rng.random() < prevalence
        words = [rng.choice(NOISE) for _ in range(rng.randint(30, 70))]
        if rel:
            for _ in range(rng.randint(3, 7)):
                words.insert(rng.randrange(len(words)), rng.choice(TOPIC))
        elif rng.random() < 0.15:
            words.insert(rng.randrange(len(words)), rng.choice(["cash", "dubai"]))
        text = " ".join(words) + ("।" if i % 3 == 0 else ".")
        is_mail = i % 2 == 0
        fname = f"msg{i}.eml" if is_mail else f"doc{i}.txt"
        con.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, size, category, text_len, sha256) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", (i, 1 if i <= n_docs * 3 // 4 else 2, 1 + i % 2, f"ev1:/{fname}", fname,
                                                     fname.rsplit('.', 1)[1], len(text), "Email" if is_mail else "Document",
                                                     len(text), f"{i:064x}"))
        con.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (i, fname, text, ""))
        if is_mail:
            con.execute("INSERT INTO emails(item_id, subject, from_addr, to_addrs, sent_at) VALUES (?,?,?,?,?)",
                        (i, rng.choice(NOISE), f"user{i % 9}@corp.example", json.dumps([f"desk{i % 5}@corp.example"]),
                         1.7e9 + i * 3600))
        truth[i] = int(rel)
    con.execute("INSERT INTO tags(id, name) VALUES (1, 'Phone A')")
    con.executemany("INSERT INTO item_tags(item_id, tag_id, at) VALUES (?, 1, 0)", [(i,) for i in range(1, n_docs + 1, 2)])
    con.commit()
    path = case.path
    case.close()
    return path, truth


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("tar")
    path, truth = make_case(ws)
    cid = os.path.basename(path)[: -len(".case")]
    db = sqlite3.connect(f"file:{os.path.join(path, 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "truth": truth, "db": db, "path": path, "ws": ws, "state": {}}
    db.close()


def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def wait_jobs(env, kind="tar", timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        jobs = env["db"].execute("SELECT status, message FROM jobs WHERE kind=?", (kind,)).fetchall()
        if all(j[0] in ("done", "failed") for j in jobs):
            return [tuple(j) for j in jobs]
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def decide(env, pid, iid, who=None):
    d = "relevant" if env["truth"][iid] else "not_relevant"
    return api(env, "POST", f"/tar/projects/{pid}/code", json={"item_id": iid, "decision": d},
               headers={"X-Examiner": who or "Reviewer One"})


# ------------------------------------------------------------------------------------------------ unit
def test_tokenizer_matches_fts_index():
    text = "हवाला नकद।हिसाब किताब Café résumé naïve hawala_courier ₹5,00,000 क़ानून 2024 x"
    con = sqlite3.connect(":memory:")
    con.execute(f'CREATE VIRTUAL TABLE f USING fts5(content, tokenize = "{TOKENIZE}")')
    con.execute("CREATE VIRTUAL TABLE v USING fts5vocab(f, 'row')")
    con.execute("INSERT INTO f(content) VALUES (?)", (text,))
    fts = {r[0] for r in con.execute("SELECT term FROM v")}
    mine = set(tm.tokens(text))
    assert mine == fts, (mine ^ fts)
    assert "हवाला" in mine and "हिसाब" in mine and "cafe" in mine and "resume" in mine
    assert "hawala" in mine and "courier" in mine            # underscore separates, as in the index


def test_clopper_pearson_and_sample_size():
    lo, hi = tm.clopper_pearson(0, 100)
    assert lo == 0.0 and abs(hi - (1 - 0.025 ** (1 / 100))) < 1e-6
    lo, hi = tm.clopper_pearson(5, 100)
    assert abs(lo - 0.01643) < 2e-4 and abs(hi - 0.11284) < 2e-4         # published exact values
    lo, hi = tm.clopper_pearson(100, 100)
    assert hi == 1.0 and abs(lo - 0.025 ** (1 / 100)) < 1e-6
    plan = tm.suggested_sample_size(10_000, 300, 0.75, 0.95)
    p = 300 * 0.25 / (0.75 * 10_000)
    assert plan["n"] == math.ceil(math.log(0.025) / math.log1p(-p))
    e = tm.elusion_estimate(0, plan["n"], 10_000, 300, 0.95)
    assert e["recall_low"] >= 0.75 - 1e-3


def test_knee_and_yield():
    steep = [min(i + 1, 100) for i in range(1000)]                # 100 relevant in first 100, then nothing
    k = tm.knee(steep, 150)
    assert k["met"] and k["knee_at"] <= 110
    linear = [i // 10 for i in range(1, 1001)]
    assert not tm.knee(linear, 150)["met"]
    assert tm.recent_yield([1] * 50 + [0] * 100, 100, 0.02)["met"]
    assert not tm.recent_yield([1] * 50 + [0] * 98 + [1, 1, 1], 100, 0.02)["met"]


# ------------------------------------------------------------------------------------------------ API
def test_project_scopes(env):
    api(env, "GET", "/review/fields")
    sc = api(env, "GET", "/tar/scopes")
    assert sc["tags"][0]["name"] == "Phone A" and len(sc["evidence"]) == 2
    p = api(env, "POST", "/tar/projects", json={"scope": {"type": "tag", "tag_id": 1}, "name": "Tagged"})
    assert p["scope_count"] == 200 and p["positive"] == "Relevant" and p["negative"] == "Not relevant"
    pe = api(env, "POST", "/tar/projects", json={"scope": {"type": "evidence", "evidence_ids": [2]}})
    assert pe["scope_count"] == 100 and "ev2" in pe["scope"]["description"]
    api(env, "POST", "/tar/projects", 404, json={"scope": {"type": "tag", "tag_id": 99}})
    api(env, "POST", "/tar/projects", 400, json={"scope": {"type": "all"}, "positive": "Nope"})
    p = api(env, "POST", "/tar/projects", json={"scope": {"type": "all"}, "seed_query": "hawala OR हवाला",
                                                "settings": {"retrain_every": 5, "auto_retrain": False}})
    assert p["scope_count"] == 400 and "review aid" in p["label"]
    env["state"]["pid"] = p["id"]
    q = api(env, "GET", f"/tar/projects/{p['id']}/queue?limit=20")
    reasons = [it["tar"]["reason"] for it in q["items"]]
    assert reasons[0] == "seed_search"
    seeds = [it["id"] for it in q["items"] if it["tar"]["reason"] == "seed_search"]
    assert seeds and all(env["truth"][i] for i in seeds)
    assert q == api(env, "GET", f"/tar/projects/{p['id']}/queue?limit=20")    # deterministic


def test_cal_loop(env):
    pid, truth = env["state"]["pid"], env["truth"]
    api(env, "POST", f"/tar/projects/{pid}/train", 409, json={"wait": True})
    for _ in range(6):        # seed documents
        it = api(env, "GET", f"/tar/projects/{pid}/queue?limit=1")["items"][0]
        decide(env, pid, it["id"])
    # a negative too (random)
    neg = next(i for i in sorted(truth) if not truth[i])
    r = decide(env, pid, neg)
    assert r["reason"] in ("examiner_selected", "random_initial", "seed_search")
    res = api(env, "POST", f"/tar/projects/{pid}/train", json={"wait": True})
    assert not res["unchanged"] and res["model"]["version"] == 1
    assert api(env, "POST", f"/tar/projects/{pid}/train", json={"wait": True})["unchanged"]
    api(env, "PUT", f"/tar/projects/{pid}", json={"settings": {"auto_retrain": True}})
    reasons = []
    for n in range(110):
        q = api(env, "GET", f"/tar/projects/{pid}/queue?limit=3")
        it = q["items"][0]
        out = decide(env, pid, it["id"], who="Reviewer Two" if n % 2 else None)
        assert out["reason"] == it["tar"]["reason"]
        reasons.append(out["reason"])
        if out.get("retrain_job"):
            wait_jobs(env)
    wait_jobs(env)
    assert "calibration_random" in reasons and reasons.count("top_ranked") > 80
    proj = api(env, "GET", f"/tar/projects/{pid}")
    assert proj["model"]["version"] > 3
    found = proj["positives"]
    total = sum(truth.values())
    # CAL should find most relevant documents in ~1/3 of the corpus (random review would find ~1/3)
    assert found >= 0.8 * total, (found, total)
    g = api(env, "GET", f"/tar/projects/{pid}/gain")
    assert g["relevant"] == found and g["points"][-1]["reviewed"] == g["reviewed"]
    log = api(env, "GET", f"/tar/projects/{pid}/decisions?limit=500")
    assert log["total"] == 117 and {x["coder"] for x in log["items"]} == {"Reviewer One", "Reviewer Two"}
    rel = next(i for i in sorted(truth) if truth[i])
    w = api(env, "GET", f"/tar/projects/{pid}/items/{rel}/why")
    terms = {x["term"] for x in w["for"]}
    assert terms & set(TOPIC), w
    assert "review aid" in w["label"]


def test_determinism_and_verify(env, tmp_path):
    pid = env["state"]["pid"]
    con = env["db"]
    proj = T._proj(con, pid)
    lab = T.labels(con, proj)
    s = T._sett(proj)
    tm.clear_cache()
    a = T.fit_scope(con, env["path"], proj, lab, s)
    tm.clear_cache()
    b = T.fit_scope(con, env["path"], proj, lab, s)
    assert tm.ranking_sha(a["ids"][a["order"]]) == tm.ranking_sha(b["ids"][b["order"]])
    assert np.array_equal(a["w"], b["w"])
    # label order / dict order must not matter
    c = T.fit_scope(con, env["path"], proj, dict(reversed(list(lab.items()))), s)
    assert tm.ranking_sha(c["ids"][c["order"]]) == tm.ranking_sha(a["ids"][a["order"]])
    v = api(env, "POST", f"/tar/projects/{pid}/verify", json={})
    assert v["reproduced"] and v["model_match"], v
    # an independent case with the same documents and the same coding gives the same ranking
    path2, _ = make_case(tmp_path, "TAR Twin")
    case2 = Case(path2)
    try:
        rows = con.execute("SELECT * FROM tar_projects WHERE id=?", (pid,)).fetchone()
        case2.db.execute("INSERT INTO review_fields(id, key, label, kind, choices, created_at) VALUES (?,?,?,?,?,0)",
                         (rows["field_id"], "relevance", "Relevance", "single",
                          json.dumps(["Relevant", "Not relevant", "Needs further review"])))
        case2.db.execute("INSERT INTO tar_projects(id, name, scope, scope_count, scope_sha256, field_id, field_key, positive, "
                         "negative, negatives, settings, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                         (pid, "twin", rows["scope"], rows["scope_count"], rows["scope_sha256"], rows["field_id"],
                          "relevance", "Relevant", "Not relevant", rows["negatives"], rows["settings"]))
        case2.db.executemany("INSERT INTO tar_scope(project_id, item_id) VALUES (?,?)",
                             [(pid, i) for i in T.scope_ids(con, pid)])
        case2.db.executemany("INSERT INTO review_coding(item_id, field_id, value, updated_at) VALUES (?,?,?,0)",
                             [(i, rows["field_id"], json.dumps("Relevant" if v else "Not relevant")) for i, v in lab.items()])
        case2.db.commit()
        p2 = T._proj(case2.db, pid)
        d = T.fit_scope(case2.db, case2.path, p2, T.labels(case2.db, p2), T._sett(p2))
        assert tm.ranking_sha(d["ids"][d["order"]]) == tm.ranking_sha(a["ids"][a["order"]])
    finally:
        case2.close()


def test_elusion_and_stopping(env):
    pid, truth = env["state"]["pid"], env["truth"]
    st = api(env, "GET", f"/tar/projects/{pid}/stopping")
    assert st["recommendation"] in ("continue", "validate") and "examiner" in st["label"]
    lst = api(env, "GET", f"/tar/projects/{pid}/elusion")
    assert lst["suggested"]["n"] >= 1
    t = api(env, "POST", f"/tar/projects/{pid}/elusion", json={"sample_size": 60, "seed": 7})
    assert t["sample_size"] == 60 and t["estimate"] is None
    api(env, "POST", f"/tar/projects/{pid}/elusion", 409, json={"sample_size": 10})
    q = api(env, "GET", f"/tar/projects/{pid}/queue?limit=200")
    nx = api(env, "GET", f"/tar/projects/{pid}/elusion/{t['id']}/next")
    assert nx["remaining"] == 60 and nx["items"][0]["tar"]["score"] is None
    sample_ids = set(T._sample_items(env["db"], pid))
    assert not sample_ids & {it["id"] for it in q["items"]}               # held out of the CAL queue
    for _ in range(60):
        it = api(env, "GET", f"/tar/projects/{pid}/elusion/{t['id']}/next")["items"][0]
        assert decide(env, pid, it["id"], who="QC Reviewer")["reason"] == "elusion_sample"
    wait_jobs(env)
    t2 = api(env, "GET", f"/tar/projects/{pid}/elusion")["tests"][0]
    assert t2["complete"] and t2["judged"] == 60 and t2["coders"] == {"QC Reviewer": 60}
    e = t2["estimate"]
    k = sum(truth[i] for i in sample_ids)
    assert t2["relevant"] == k
    lo, hi = tm.clopper_pearson(k, 60)
    assert abs(e["elusion_high"] - round(hi, 6)) < 1e-9 and e["recall_low"] <= e["recall"] <= e["recall_high"]
    st = api(env, "GET", f"/tar/projects/{pid}/stopping")
    assert st["elusion"]["test_id"] == t["id"] and "rule" in st["parameters"]
    # gain curve excludes the sample
    g = api(env, "GET", f"/tar/projects/{pid}/gain")
    assert g["reviewed"] == 117
    api(env, "POST", f"/tar/projects/{pid}/decision", 400, json={"action": "stop"})
    p = api(env, "POST", f"/tar/projects/{pid}/decision", json={"action": "stop", "note": "Synthetic test: recall target met"})
    assert p["status"] == "stopped"
    nxt = api(env, "GET", f"/tar/projects/{pid}/queue?limit=1")["items"][0]
    api(env, "POST", f"/tar/projects/{pid}/code", 409, json={"item_id": nxt["id"], "decision": "relevant"})
    ev = env["db"].execute("SELECT detail FROM tar_events WHERE project_id=? AND kind='stop'", (pid,)).fetchone()
    assert json.loads(ev[0])["statistics"]["elusion"]["test_id"] == t["id"]
    acts = {r[0] for r in env["db"].execute("SELECT action FROM audit WHERE action LIKE 'tar.%'")}
    assert {"tar.project.create", "tar.code", "tar.train", "tar.elusion.create", "tar.stop", "tar.verify"} <= acts


def test_report_and_export(env):
    pid = env["state"]["pid"]
    j = api(env, "POST", f"/tar/projects/{pid}/report", json={"formats": ["html", "docx"]})
    jobs = wait_jobs(env, "report")
    assert all(s == "done" for s, _ in jobs), jobs
    r = env["db"].execute("SELECT files FROM reports ORDER BY id DESC LIMIT 1").fetchone()
    files = json.loads(r[0])
    html = open(os.path.join(env["path"], "exports", next(f["file"] for f in files if f["format"] == "html")),
                encoding="utf-8").read()
    assert "Technology-assisted review" in html and "Clopper-Pearson" in html and "Reviewer Two" in html
    assert "review aid" in html and "Synthetic test: recall target met" in html
    assert j["job_id"]
    x = api(env, "POST", f"/tar/projects/{pid}/export", json={"format": "json"})
    rec = json.load(open(os.path.join(env["path"], "exports", x["file"]), encoding="utf-8"))
    assert rec["models"][0]["labels"] and len(rec["decisions"]) == 177 and rec["elusion_tests"][0]["item_ids"]
    c = api(env, "POST", f"/tar/projects/{pid}/export", json={"format": "csv"})
    assert c["file"].endswith(".csv") and len(c["sha256"]) == 64


@pytest.mark.skipif(not os.environ.get("TAR_BENCH"), reason="set TAR_BENCH=1 (or a document count) to run the benchmark")
def test_benchmark_100k(tmp_path):
    """Retrain + re-rank time on a synthetic corpus (default 100,000 documents). Target: < 2 s."""
    n = int(os.environ["TAR_BENCH"]) if os.environ["TAR_BENCH"].isdigit() and int(os.environ["TAR_BENCH"]) > 1 else 100_000
    rng = random.Random(3)
    case = Case.create(str(tmp_path), "TAR Bench", examiner="QA")
    con = case.db
    con.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'ev1', '/x', 0, 'done')")
    vocab = [f"w{i}" for i in range(20_000)] + NOISE + TOPIC
    truth = {}
    t0 = time.time()
    for i in range(1, n + 1):
        rel = rng.random() < 0.03
        ws = rng.choices(vocab, k=rng.randint(60, 200))
        if rel:
            ws += rng.choices(TOPIC, k=5)
        text = " ".join(ws)
        con.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, category, text_len) VALUES (?,?,?,?,?,?,?,?)",
                    (i, 1, f"ev1:/d{i}.txt", f"d{i}.txt", "txt", len(text), "Document", len(text)))
        con.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (i, f"d{i}.txt", text, ""))
        truth[i] = int(rel)
    con.commit()
    t_make = time.time() - t0
    t0 = time.time()
    corpus = tm.get_corpus(con, case.path)
    t_build = time.time() - t0
    lab = {i: truth[i] for i in rng.sample(range(1, n + 1), 3000)}
    lab.update({i: 1 for i in [k for k, v in truth.items() if v][:200]})
    ks = corpus.ks(sorted(lab))
    y = np.array([lab[i] for i in sorted(lab)], dtype=float)
    X = corpus.rows(np.arange(len(corpus.ids)), f64=False)
    times, cpu = [], []
    for _ in range(3):
        t0, c0 = time.perf_counter(), time.process_time()
        cols, w, b = tm.train_model(corpus, ks, y, 4.0)
        z = tm.score(X, tm.full_weights(corpus.n_features, cols, w), b)
        tm.rank_order(z, corpus.ids)
        times.append(round(time.perf_counter() - t0, 3))
        cpu.append(round(time.process_time() - c0, 3))
    print(f"\nTAR bench: {n} docs, nnz {len(corpus.data)}, features {corpus.n_features}, labels {len(lab)}; "
          f"make {t_make:.1f}s, feature build {t_build:.1f}s, retrain+rank wall {times} s, CPU (all threads) {cpu} s, "
          f"load average {os.getloadavg()}")
    case.close()
    # CPU time (all threads) is the machine-independent measure; wall time on a shared, loaded machine is not.
    assert min(cpu) < 2.0
