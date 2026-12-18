"""App Finder (unknown-app decoder): engine analyser/extract/app_finder + feature analyser/features/app_finder.py.

Synthetic corpus only (tests/app_finder_corpus.py: fictional names / numbers / handles)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_finder_corpus as AC  # noqa: E402

from analyser import edition  # noqa: E402
from analyser.api.app import create_app  # noqa: E402
from analyser.core.case import Case  # noqa: E402
from analyser.extract.app_finder import decode as DEC  # noqa: E402
from analyser.extract.app_finder import detect as DET  # noqa: E402
from analyser.extract.app_finder.definition import to_definition  # noqa: E402
from analyser.extract.app_finder.profile import open_db  # noqa: E402
from analyser.extract.custom import defs as D  # noqa: E402
from analyser.extract.custom.engine import file_info, parse_file, to_artifacts  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"X-Examiner": "Examiner AF"}


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    d = tmp_path_factory.mktemp("af_corpus")
    return AC.build(str(d))


@pytest.fixture(scope="module")
def results(corpus):
    return {f: DET.detect_db(m["path"], m["vpath"]) for f, m in corpus.items()}


def cand(results, db, table):
    return next(c for c in results[db]["candidates"] if c["table"] == table)


# ------------------------------------------------------------------ engine
def test_corpus_precision_recall(corpus, results):
    ev = AC.evaluate(results, corpus)
    bad = [r for r in ev["rows"] if r.get("want") != r.get("got") or r.get("misses")]
    assert ev["precision"] >= 0.9 and ev["recall"] >= 0.9, bad
    assert ev["field_accuracy"] >= 0.9, bad
    # decoys never proposed
    for db, t in (("settings.db", "prefs"), ("settings.db", "kv_store"), ("analytics.db", "events"),
                  ("analytics.db", "image_cache"), ("browser.db", "http_cache"), ("loan_app.db", "app_config"),
                  ("loan_app.db", "analytics_events")):
        assert t not in {c["table"] for c in results[db]["candidates"]}, (db, t)
    # system tables skipped with a reason
    sk = {s["table"]: s["reason"] for s in results["loan_app.db"]["skipped"]}
    assert sk["android_metadata"] == "system table"


def test_holdout_corpus(tmp_path):
    """Second set of app schemas written after the rules were tuned (docs/validation/app-finder.md)."""
    hc = AC.build_holdout(str(tmp_path / "holdout"))
    res = {f: DET.detect_db(m["path"], m["vpath"]) for f, m in hc.items()}
    ev = AC.evaluate(res, hc)
    bad = [r for r in ev["rows"] if r.get("want") != r.get("got") or r.get("misses")]
    assert ev["precision"] >= 0.9 and ev["recall"] >= 0.9 and ev["field_accuracy"] >= 0.85, bad
    assert {s["table"]: s["reason"] for s in res["work.db"]["skipped"]}["room_master_table"] == "system table"
    assert not res["work.db"]["candidates"]                          # WorkManager / ads / crash logs: no proposals


def test_reasons_app_guess_and_determinism(corpus, results):
    c = cand(results, "regional.db", "messages")
    assert c["kind"] == "chat" and c["confidence"] >= 0.8
    assert c["app_guess"] == "in.fict.regionalchat"
    assert any("Devanagari" in r for r in c["reasons"]) and any("is_self" in r for r in c["reasons"])
    assert any("path-based, not verified" in r for r in c["reasons"])
    m = corpus["regional.db"]
    again = DET.detect_db(m["path"], m["vpath"])
    strip = lambda res: json.dumps([{k: v for k, v in x.items()} for x in res["candidates"]], sort_keys=True,
                                   default=str)
    assert strip(again) == strip(results["regional.db"])
    assert cand(results, "notes.sqlite", "ZCHATMESSAGE")["app_guess"] == "com.fict.notesplus"


def test_evidence_not_modified(corpus):
    p = corpus["regional.db"]["path"]
    h0 = hashlib.sha256(open(p, "rb").read()).hexdigest()
    st0 = os.stat(p).st_mtime_ns
    DET.detect_db(p, "")
    assert hashlib.sha256(open(p, "rb").read()).hexdigest() == h0 and os.stat(p).st_mtime_ns == st0
    assert not os.path.exists(p + "-wal") and not os.path.exists(p + "-journal")


def test_decoding_details(corpus, results):
    # regional messenger: owner via users.is_self, 1:1 thread title via the chained peer join, ms times
    c = cand(results, "regional.db", "messages")
    f = c["mapping"]["fields"]
    assert f["ts"]["format"] == "unix_ms" and f["direction"] == {"column": "sender_id", "outgoing": [1]}
    con = open_db(corpus["regional.db"]["path"])
    rows = DEC.decode_rows(con, c["mapping"], "chat", limit=600)
    con.close()
    outs = [r for r in rows if r["direction"] == "out"]
    ins = [r for r in rows if r["direction"] == "in"]
    assert outs and ins
    assert all(r["sender"] == DEC.DEVICE_OWNER for r in outs)
    assert all(r["sender"].startswith("+91") and r["sender_name"] for r in ins)
    assert {r["conversation"] for r in rows if r["raw"]["thread_id"] == 9} == {"Group 9"}
    one2one = [r for r in outs if r["raw"]["thread_id"] == 2]
    assert one2one and all(r["recipient"].startswith("+91") and r["conversation"] != "2" for r in one2one)
    assert any("स्टेशन" in (r["text"] or "") for r in rows)
    assert any(r.get("media", "") and r["media"].endswith(".jpg") for r in rows)
    # tracker: fixed-point microdegrees scaled
    t = cand(results, "tracker.db", "track_points")
    assert t["mapping"]["fields"]["coord_scale"] == 1e6
    s = t["sample"][0]
    assert 18.4 < s["lat"] < 18.7 and 73.7 < s["lon"] < 74.0 and s["ts_iso"].startswith("2024-03-01")
    # browser-like: WebKit microseconds; notes: Cocoa seconds; hinglish: ISO text; dating: JSON blob text
    assert cand(results, "browser.db", "page_visits")["mapping"]["fields"]["ts"]["format"] == "webkit_us"
    assert cand(results, "browser.db", "page_visits")["sample"][0]["ts_iso"].startswith("2024-03-01")
    assert cand(results, "notes.sqlite", "ZCHATMESSAGE")["mapping"]["fields"]["ts"]["format"] == "cocoa_s"
    assert cand(results, "notes.sqlite", "ZCHATMESSAGE")["sample"][0]["ts_iso"].startswith("2024-03-01")
    hc = cand(results, "hchat.db", "msgs")
    assert hc["mapping"]["fields"]["ts"]["format"] == "iso" and hc["sample"][0]["ts_iso"].startswith("2024-03-01")
    assert hc["mapping"]["fields"]["direction"] == {"column": "from_me", "outgoing": [1]}
    # regression: a 0/1 from_me flag is the DIRECTION, never the sender / a foreign key (values 0/1 matched rowids)
    hf = hc["mapping"]["fields"]
    assert "from_me" not in {hf.get(k) for k in ("sender", "recipient", "conversation")}
    assert "from_me" not in {j["column"] for j in hc["mapping"]["joins"]}
    assert not [j for j in hc["joins_found"] if j["column"] == "from_me"]
    con = open_db(corpus["hchat.db"]["path"])
    hrows = DEC.decode_rows(con, hc["mapping"], "chat", limit=400)
    con.close()
    for r in hrows:
        if r["direction"] == "in":
            assert r["sender"].startswith("+91") and r["sender"] not in ("0", "1"), r
        else:
            assert r["sender"] == DEC.DEVICE_OWNER and r["recipient"].startswith("+91"), r
    dm = cand(results, "dating.db", "message")
    assert dm["sample"][0]["text"] and not dm["sample"][0]["text"].startswith("{")
    assert str(dm["sample"][0]["rowid"]).startswith("row")           # WITHOUT ROWID table
    # call log with text direction values
    cl = cand(results, "voip.db", "call_history")
    assert cl["mapping"]["fields"]["direction"]["outgoing"] == ["outgoing"]
    assert cl["mapping"]["fields"]["direction"]["missed"] == ["missed"]
    assert {r["direction"] for r in cl["sample"]} <= {"in", "out", "missed"}
    # SMS-style table: Android 1/2 type codes flagged as an assumption
    sm = cand(results, "smsbak.db", "sms_backup")
    assert sm["mapping"]["fields"]["direction"] == {"column": "type", "outgoing": [2]}
    assert any("ASSUMED" in r for r in sm["reasons"]) and "direction rule is an assumption" in sm["notes"]


def test_mapping_validation_rejects_unknown_names(corpus):
    con = open_db(corpus["regional.db"]["path"])
    try:
        for bad in ({"table": "nope", "fields": {}},
                    {"table": "messages", "fields": {"text": 'body"; DROP TABLE users; --'}},
                    {"table": "messages", "fields": {"text": "body", "ts": {"column": "created_at", "format": "x"}}},
                    {"table": "messages", "joins": [{"column": "sender_id", "ref_table": "users", "ref_key": "nope",
                                                     "display": []}], "fields": {"text": "body"}},
                    {"table": "messages", "fields": {"sender": "sender_id"}}):
            with pytest.raises(DEC.MappingError):
                DEC.validate_mapping(con, bad, "chat")
        m = DEC.validate_mapping(con, {"table": "MESSAGES", "fields": {"text": "BODY"}}, "chat")
        assert m["table"] == "messages" and m["fields"]["text"] == "body"
    finally:
        con.close()


def test_definition_roundtrip_with_custom_engine(corpus, results):
    """The accepted mapping saved as a custom artifact definition decodes the same messages (conversation)."""
    c = cand(results, "regional.db", "messages")
    defn = to_definition(c["mapping"], "chat", app_name="RegionalChat", item_name="regional.db", candidate_id=1,
                         engine_version="t", mapping_hash="0" * 64)
    n, errs, _w = D.validate(defn)
    assert not errs, errs
    p = corpus["regional.db"]["path"]
    res = parse_file(n, p, file_info(p, name="regional.db"))
    assert res["matched"], res
    arts, comms, _e = to_artifacts(n, res)
    assert len(arts) == 600 and {a["type"] for a in arts} == {"chat.message"}
    outs = [a for a in arts if a["data"]["direction"] == "out"]
    assert outs and all(a["data"]["sender"] == "(device owner)" for a in outs)
    assert any(a["data"]["chat"] == "Group 9" for a in arts)
    # other kinds become the definition's own type
    for db, t, k in (("voip.db", "call_history", "call"), ("tracker.db", "track_points", "location"),
                     ("loan_app.db", "transactions", "transaction"), ("browser.db", "page_visits", "web"),
                     ("hchat.db", "msgs", "chat"), ("notes.sqlite", "ZCHATMESSAGE", "chat")):
        cc = cand(results, db, t)
        d2 = to_definition(cc["mapping"], k, app_name="X", item_name=db, candidate_id=2, engine_version="t",
                           mapping_hash="1" * 64)
        n2, errs, _w = D.validate(d2)
        assert not errs, (db, errs)
        r2 = parse_file(n2, corpus[db]["path"], file_info(corpus[db]["path"], name=db))
        assert r2["matched"] and r2["outputs"][0]["total"] == cc["row_count"], (db, r2.get("errors"),
                                                                                r2["outputs"][0]["errors"][:3])
        assert not r2["outputs"][0]["error_count"], r2["outputs"][0]["errors"][:3]


def test_performance_50_tables_1m_rows(tmp_path):
    p = str(tmp_path / "big.db")
    con = sqlite3.connect(p)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    for i in range(50):
        if i % 5 == 0:
            con.execute(f"CREATE TABLE msg_{i} (id INTEGER PRIMARY KEY, peer TEXT, body TEXT, ts INTEGER, out INTEGER)")
            con.execute(f"WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n < 20000) "
                        f"INSERT INTO msg_{i}(peer, body, ts, out) SELECT '+9198765' || printf('%05d', n % 500), "
                        f"'synthetic message number ' || n || ' about the meeting', 1709283600000 + n * 1000, n % 2 "
                        f"FROM s")
        else:
            con.execute(f"CREATE TABLE t_{i} (id INTEGER PRIMARY KEY, a INTEGER, b REAL, c TEXT, d BLOB)")
            con.execute(f"WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n < 20000) "
                        f"INSERT INTO t_{i}(a, b, c, d) SELECT n * 7, n / 3.0, 'code' || (n % 97), "
                        f"randomblob(16) FROM s")
    con.commit()
    con.close()
    t0 = time.monotonic()
    res = DET.detect_db(p, "")
    dt = time.monotonic() - t0
    assert res["profiled"] == 50 and not res["truncated"]
    assert dt < 10.0, dt
    assert {c["table"] for c in res["candidates"] if c["kind"] == "chat"} == {f"msg_{i}" for i in range(0, 50, 5)}


# ------------------------------------------------------------------ API (synthetic case, no ingest)
def _build_case(ws, corpus, name="App Finder Case"):
    c = Case.create(str(ws), name, examiner="DC Test")
    db = c.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'Phone', '/nonexistent', 1, "
               "'done')")
    iid = 100
    ids = {}
    for fname in ("regional.db", "voip.db", "tracker.db", "settings.db", "loan_app.db"):
        m = corpus[fname]
        data = open(m["path"], "rb").read()
        sha = hashlib.sha256(data).hexdigest()
        c.cas.put_bytes(data, sha)
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, mime, category, sha256, stored, meta) "
                   "VALUES (?,?,?,?,?,?,?,?,?,1,?)", (iid, 1, m["vpath"], fname, "db", len(data),
                                                      "application/vnd.sqlite3", "Database", sha,
                                                      json.dumps({"tables": {}})))
        ids[fname] = iid
        iid += 1
    # a WAL-mode database whose newest message is only in its -wal sibling (applied to the private copy)
    wd = os.path.join(str(ws), "walsrc")
    os.makedirs(wd, exist_ok=True)
    wp = os.path.join(wd, "walchat.db")
    w = sqlite3.connect(wp)
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("PRAGMA wal_autocheckpoint=0")
    w.execute("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, peer_phone TEXT, body TEXT, sent_ms INTEGER, "
              "is_outgoing INTEGER)")
    w.executemany("INSERT INTO chat_messages(peer_phone, body, sent_ms, is_outgoing) VALUES (?,?,?,?)",
                  [(f"+9198765000{i % 7:02d}", f"synthetic chat line {i} about the meeting", 1709283600000 + i * 60000,
                    i % 2) for i in range(40)])
    w.commit()
    w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    w.execute("INSERT INTO chat_messages(peer_phone, body, sent_ms, is_outgoing) VALUES "
              "('+919876500001', 'only in the wal: bring the documents', 1709400000000, 0)")
    w.commit()
    blobs = {"walchat.db": open(wp, "rb").read(), "walchat.db-wal": open(wp + "-wal", "rb").read()}
    w.close()
    for nm, data in blobs.items():
        sha = hashlib.sha256(data).hexdigest()
        c.cas.put_bytes(data, sha)
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, mime, category, sha256, stored, meta) "
                   "VALUES (?,1,?,?,?,?,?,?,?,1,?)", (300 if nm.endswith(".db") else 301, f"ev1:/w/{nm}", nm,
                                                      nm.rsplit(".", 1)[-1], len(data),
                                                      "application/vnd.sqlite3" if nm.endswith(".db") else
                                                      "application/octet-stream", "Database", sha,
                                                      json.dumps({"tables": {}} if nm.endswith(".db") else {})))
    ids["walchat.db"] = 300
    # a database a built-in parser already decoded: never a candidate
    data = open(corpus["hchat.db"]["path"], "rb").read()
    sha = hashlib.sha256(data).hexdigest()
    c.cas.put_bytes(data, sha)
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, mime, category, sha256, stored, meta) "
               "VALUES (200, 1, 'ev1:/x/hchat.db', 'hchat.db', 'db', ?, 'application/vnd.sqlite3', 'Database', ?, 1, ?)",
               (len(data), sha, json.dumps({"parser": "SomeBuiltIn", "tables": {}})))
    # a record recovered from the WAL of the messenger database (db.recovered_record, as sqlite_sidecars writes it)
    rec = {"recovered": "wal", "table": "messages", "rowid": 9001, "complete": True,
           "values": {"_id": 9001, "thread_id": 3, "sender_id": 4, "body": "deleted message about the cash",
                      "created_at": 1709300000000, "status": 1, "media_path": None}, "note": "synthetic"}
    db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) VALUES (?, "
               "'db.recovered_record', 'Database', NULL, 'Recovered record', ?, 'sqlite-sidecar:wal:frame=3')",
               (ids["regional.db"], json.dumps(rec)))
    db.commit()
    path = c.path
    c.close()
    return path, ids


@pytest.fixture(scope="module")
def env(tmp_path_factory, corpus):
    ws = tmp_path_factory.mktemp("af_ws")
    path, ids = _build_case(ws, corpus)
    cid = os.path.basename(path)[: -len(".case")]
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "path": path, "ws": ws, "ids": ids, "corpus": corpus}


def api(env, method, path, expect=200, case=None, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{case or env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def q(env, sql, *p):
    con = sqlite3.connect(os.path.join(env["path"], "case.db"))
    try:
        return con.execute(sql, p).fetchall()
    finally:
        con.close()


def wait_job(env, jid, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = api(env, "GET", f"/jobs/{jid}")
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def audits(env, action):
    env["client"].app.state.ca.audit_flush()
    return [json.loads(r[0]) if r[0] else None for r in q(env, "SELECT detail FROM audit WHERE action=? ORDER BY id",
                                                          action)]


def _cand(env, item, table):
    lst = api(env, "GET", f"/app-finder/candidates?item_id={item}")["items"]
    return next(c for c in lst if c["db_table"] == table)


def test_api_run_list_detail(env):
    j = api(env, "POST", "/app-finder/run", json={})
    job = wait_job(env, j["job_id"])
    assert job["status"] == "done", job
    assert audits(env, "app_finder.run")
    lst = api(env, "GET", "/app-finder/candidates")
    tables = {(c["item_id"], c["db_table"]): c for c in lst["items"]}
    ids = env["ids"]
    assert (ids["regional.db"], "messages") in tables and (ids["voip.db"], "call_history") in tables
    assert not [k for k in tables if k[0] in (ids["settings.db"], 200)]
    assert all(c["status"] == "new" and c["heuristic"] for c in lst["items"])
    assert lst["total"] == len(lst["items"])
    hi = api(env, "GET", "/app-finder/candidates?kind=location&min_confidence=0.9")["items"]
    assert hi and {c["kind"] for c in hi} == {"location"}
    m = tables[(ids["regional.db"], "messages")]
    d = api(env, "GET", f"/app-finder/candidates/{m['id']}")
    assert len(d["preview"]) == 50 and d["profile"]["columns"] and d["joins_found"]
    tb = {t["name"]: [c["name"] for c in t["columns"]] for t in d["tables"]}
    assert tb["users"][:3] == ["_id", "display_name", "phone_e164"] and "threads" in tb and "stickers" in tb
    assert d["recovered"] and d["recovered"][0]["recovered"] == "wal" and \
        d["recovered"][0]["text"] == "deleted message about the cash"
    summ = api(env, "GET", "/app-finder/summary")
    assert summ["databases_scanned"] == 6 and summ["candidates"] >= 5
    # the -wal sibling was applied to the private copy: the newest message is decoded; the evidence is unchanged
    wc = tables[(ids["walchat.db"], "chat_messages")]
    assert wc["row_count"] == 41 and q(env, "SELECT wal_applied FROM af_scans WHERE item_id=?", ids["walchat.db"]) == [(1,)]
    pv = api(env, "GET", f"/app-finder/candidates/{wc['id']}?limit=100")["preview"]
    assert pv[-1]["text"] == "only in the wal: bring the documents" and pv[-1]["sender"] == "+919876500001"


def test_api_preview_accept_reject(env):
    ids = env["ids"]
    m = _cand(env, ids["regional.db"], "messages")
    # edited mapping preview (drop the direction rule) - computes only
    edited = json.loads(json.dumps(m["mapping"]))
    edited["fields"].pop("direction")
    pv = api(env, "POST", f"/app-finder/candidates/{m['id']}/preview", json={"mapping": edited, "limit": 5})
    assert len(pv["rows"]) == 5 and all(r["direction"] is None for r in pv["rows"])
    bad = api(env, "POST", f"/app-finder/candidates/{m['id']}/preview", expect=422,
              json={"mapping": {"table": "messages", "fields": {"text": "no_such_col"}}})
    assert "no_such_col" in json.dumps(bad)
    n_before = q(env, "SELECT COUNT(*) FROM artifacts")[0][0]
    r = api(env, "POST", f"/app-finder/candidates/{m['id']}/accept",
            json={"app_name": "RegionalChat", "save_definition": True})
    assert r["artifacts_added"] == 601 and r["recovered"] == 1 and r["definition_id"].startswith("case:")
    assert not r["edited"]
    rows = q(env, "SELECT type, locator, data FROM artifacts WHERE locator LIKE ?", f"appfinder:{m['id']}:%")
    assert len(rows) == 601 and {x[0] for x in rows} == {"chat.message"}
    data = json.loads(rows[0][2])
    assert data["heuristic"] is True and data["candidate_id"] == m["id"] and len(data["mapping_hash"]) == 64
    assert data["app"] == "RegionalChat"
    assert any(x[1] == f"appfinder:{m['id']}:recovered-" + str(q(env, "SELECT id FROM artifacts WHERE type="
                                                                    "'db.recovered_record'")[0][0]) for x in rows)
    assert q(env, "SELECT COUNT(*) FROM comms WHERE artifact_id IN (SELECT artifact_id FROM af_artifacts)")[0][0] >= 600
    # Conversations view picks the messages up; search finds them
    convs = api(env, "GET", "/conversations?page_size=100")["items"]
    assert any(cv["display_name"] == "Group 9" or cv["chat"] == "Group 9" for cv in convs)
    sr = api(env, "GET", "/artifacts?q=deleted%20message%20cash&type=chat.message")
    assert sr["total"] == 1
    # the saved definition will not decode this database a second time
    assert q(env, "SELECT COUNT(*) FROM custom_artifact_scans WHERE item_id=?", ids["regional.db"])[0][0] == 1
    a = audits(env, "app_finder.accept")[-1]
    assert a["candidate_id"] == m["id"] and a["artifacts"] == 601 and a["edited"] is False
    assert audits(env, "app_finder.definition_saved")
    # re-accept with an edited mapping replaces the earlier results (no duplicates) and is audited as edited
    r2 = api(env, "POST", f"/app-finder/candidates/{m['id']}/accept", json={"mapping": edited,
                                                                            "include_recovered": False})
    assert r2["artifacts_added"] == 600 and r2["edited"] and r2["replaced"]["removed"] == 601
    assert q(env, "SELECT COUNT(*) FROM artifacts")[0][0] == n_before + 600
    assert audits(env, "app_finder.accept")[-1]["mapping"]["fields"].get("direction") is None
    # call log accept -> phone.call with comms channel call
    cl = _cand(env, ids["voip.db"], "call_history")
    r3 = api(env, "POST", f"/app-finder/candidates/{cl['id']}/accept", json={})
    assert r3["artifacts_added"] == 180
    assert q(env, "SELECT COUNT(*) FROM comms WHERE channel='call'")[0][0] == 180
    # reject after accept removes the results; reject a new candidate
    rj = api(env, "POST", f"/app-finder/candidates/{cl['id']}/reject", json={"reason": "duplicate of PBX export"})
    assert rj["removed"]["removed"] == 180
    assert q(env, "SELECT COUNT(*) FROM artifacts WHERE type='phone.call'")[0][0] == 0
    tp = _cand(env, ids["tracker.db"], "geofences")
    api(env, "POST", f"/app-finder/candidates/{tp['id']}/reject", json={})
    st = api(env, "GET", f"/app-finder/candidates/{tp['id']}")
    assert st["status"] == "rejected" and st["decided_by"] == "Examiner AF"
    assert audits(env, "app_finder.reject")[-1]["candidate_id"] == tp["id"]
    # a re-run keeps decisions
    wait_job(env, api(env, "POST", "/app-finder/run", json={"item_ids": [ids["tracker.db"]]})["job_id"])
    assert api(env, "GET", f"/app-finder/candidates/{tp['id']}")["status"] == "rejected"
    # location accept -> media.gps (Locations view)
    loc = _cand(env, ids["tracker.db"], "track_points")
    assert api(env, "POST", f"/app-finder/candidates/{loc['id']}/accept", json={})["artifacts_added"] == 500
    g = json.loads(q(env, "SELECT data FROM artifacts WHERE type='media.gps' LIMIT 1")[0][0])
    assert 18.4 < g["lat"] < 18.7


def test_read_only_and_reader_edition(env, monkeypatch, tmp_path):
    ids = env["ids"]
    m = _cand(env, ids["loan_app.db"], "transactions")
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    api(env, "POST", "/app-finder/run", expect=403, json={})
    api(env, "POST", f"/app-finder/candidates/{m['id']}/accept", expect=403, json={})
    api(env, "POST", f"/app-finder/candidates/{m['id']}/preview", json={})
    monkeypatch.delenv(edition.ENV_VAR)
    # read-only copy of the case: GET + preview allowed, decisions blocked
    dst = os.path.join(str(env["ws"]), "ro-copy.case")
    env["client"].app.state.ca.audit_flush()
    shutil.copytree(env["path"], dst)
    w = sqlite3.connect(os.path.join(dst, "case.db"))
    w.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    w.commit()
    w.close()
    ro = "ro-copy"
    assert api(env, "GET", "/app-finder/candidates", case=ro)["total"] >= 1
    assert api(env, "POST", f"/app-finder/candidates/{m['id']}/preview", case=ro, json={})["rows"]
    for p in (f"/app-finder/candidates/{m['id']}/accept", f"/app-finder/candidates/{m['id']}/reject",
              "/app-finder/run"):
        assert "read-only" in api(env, "POST", p, expect=403, case=ro, json={})["detail"]


def test_ingest_finalise_hook(tmp_path, corpus):
    """Real ingest: unknown-app databases become candidates; databases a built-in parser decodes do not."""
    src = tmp_path / "evidence"
    src.mkdir()
    for f in ("voip.db", "tracker.db", "settings.db"):
        shutil.copy(corpus[f]["path"], src / f)
    sms = sqlite3.connect(str(src / "mmssms.db"))            # claimed by the built-in phone database parser
    sms.execute("CREATE TABLE sms (_id INTEGER PRIMARY KEY, address TEXT, body TEXT, date INTEGER, type INTEGER)")
    sms.executemany("INSERT INTO sms(address, body, date, type) VALUES (?,?,?,?)",
                    [("+919876500001", f"synthetic text {i} for the test", 1709283600000 + i, 1 + i % 2)
                     for i in range(20)])
    sms.commit()
    sms.close()
    ws = tmp_path / "ws"

    def run(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=600, env={**os.environ})
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = run("create-case", "--workspace", str(ws), "--name", "AF Ingest").strip().splitlines()[-1]
    run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--no-ocr")
    path = os.path.join(str(ws), cid + ".case") if os.path.isdir(os.path.join(str(ws), cid + ".case")) else \
        next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
    con = sqlite3.connect(os.path.join(path, "case.db"))
    try:
        got = {(n, t, k) for n, t, k in con.execute("SELECT i.name, c.db_table, c.kind FROM af_candidates c JOIN items i "
                                                    "ON i.id = c.item_id")}
        scanned = {r[0] for r in con.execute("SELECT i.name FROM af_scans s JOIN items i ON i.id = s.item_id")}
    finally:
        con.close()
    assert ("voip.db", "call_history", "call") in got and ("tracker.db", "track_points", "location") in got
    assert "mmssms.db" not in scanned and "settings.db" in scanned
    assert not [g for g in got if g[0] in ("mmssms.db", "settings.db")]
