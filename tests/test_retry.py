"""Retry problem items in place (analyser/ingest/retry.py, POST /api/cases/{c}/process/retry)."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import zipfile

import py7zr
import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.api.routes import process as proc
from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest.problems import classify, describe
from analyser.ingest.retry import create_retry_jobs

PW = "Harbour2024!"


def _zip(members: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in members.items():
            z.writestr(k, v)
    return b.getvalue()


def _evidence(root):
    root.mkdir(parents=True)
    (root / "plain.txt").write_text("plain text file", encoding="utf-8")
    # max_members limit: 6 members, limit 3
    (root / "many.zip").write_bytes(_zip({f"m/f{i}.txt": f"member {i}".encode() for i in range(6)}))
    # ratio limit: one highly compressible member + one small ok member
    (root / "logs.zip").write_bytes(_zip({"logs/app.json": b'{"tick":0}\n' * 40000, "logs/readme.txt": b"hi"}))
    # nesting depth: zip > zip > zip > txt
    inner = _zip({"deep.txt": b"the innermost walrus"})
    mid = _zip({"inner.zip": inner})
    (root / "nested.zip").write_bytes(_zip({"mid.zip": mid}))
    # encrypted 7z, password not supplied at ingest
    with py7zr.SevenZipFile(root / "secret.7z", "w", password=PW) as z:
        z.writestr(b"classified pineapple ledger", "ledger.txt")


def _ingest(tmp_path, options):
    ev = tmp_path / "ev"
    _evidence(ev)
    case = Case.create(str(tmp_path / "ws"), "Retry Case", examiner="tester")
    cp = case.path
    ev_id, job_id = add_evidence(case, str(ev), "Laptop", "J. Doe", {"workers": 0, **options}, "tester")
    case.close()
    run_job(cp, job_id)
    return cp, ev_id


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _retry(cp, ev_id=None, statuses=("limit", "encrypted", "error", "corrupt"), reasons=None, options=None):
    case = Case(cp)
    try:
        jobs = create_retry_jobs(case, ev_id, list(statuses), reasons, options or {}, "tester")
    finally:
        case.close()
    out = []
    for j in jobs:
        run_job(cp, j["job_id"])
        con = _con(cp)
        r = con.execute("SELECT status, result, message FROM jobs WHERE id=?", (j["job_id"],)).fetchone()
        con.close()
        assert r["status"] == "done", r["message"]
        out.append(json.loads(r["result"])["retry"])
    return out


def _kids(con, vpath):
    return sorted(r[0] for r in con.execute(
        "SELECT vpath FROM items WHERE vpath LIKE ? AND is_dir=0", (vpath + "!/%",)))


def _status_count(con, ev_id):
    return {r[0]: r[1] for r in con.execute(
        "SELECT status, COUNT(*) FROM items WHERE evidence_id=? GROUP BY 1", (ev_id,))}


@pytest.fixture()
def limited(tmp_path):
    return _ingest(tmp_path, {"max_members": 3, "max_ratio": 20, "ratio_min_bytes": 1024, "max_depth": 2})


def test_classifier_buckets():
    assert classify("limit", "expansion ratio 408:1 exceeds 50:1 (compressed 1 -> 2 bytes)") == "limit:ratio"
    assert classify("limit", "max_depth (3) reached; not expanded") == "limit:depth"
    assert classify("limit", "max_members (3) reached; remaining members skipped") == "limit:members"
    assert classify("encrypted", "password required") == "encrypted:password"
    assert classify("encrypted", "none of the supplied passwords worked") == "encrypted:wrong_password"
    assert classify("corrupt", "BadZipFile: File is not a zip file") == "corrupt:zip"
    assert classify("error", "analyse: KeyError: 'x'") == "error:exc:KeyError"
    d = describe("limit:ratio")
    assert d["title"].startswith("Limit") and d["explain"] and d["action"] and "max_ratio" in d["retry"]
    assert describe("error:exc:KeyError")["title"] == "Error — KeyError"


def test_limits_retried_expand_exactly_once(limited):
    cp, ev = limited
    con = _con(cp)
    e = f"ev{ev}:/"
    many = con.execute("SELECT * FROM items WHERE vpath=?", (e + "many.zip",)).fetchone()
    assert many["status"] == "limit" and len(_kids(con, e + "many.zip")) == 3
    app = con.execute("SELECT * FROM items WHERE vpath=?", (e + "logs.zip!/logs/app.json",)).fetchone()
    assert app["status"] == "limit" and app["sha256"] is None
    deep = con.execute("SELECT * FROM items WHERE vpath=?", (e + "nested.zip!/mid.zip!/inner.zip",)).fetchone()
    assert deep["status"] == "limit" and "max_depth" in deep["status_detail"]
    n_before = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    st_before = _status_count(con, ev)
    con.close()

    (r,) = _retry(cp, ev, statuses=["limit"],
                  options={"max_members": 1000, "max_ratio": 1000, "ratio_min_bytes": 0, "max_depth": 10})
    con = _con(cp)
    # every member exactly once, same ids for the existing ones
    assert _kids(con, e + "many.zip") == [f"{e}many.zip!/m/f{i}.txt" for i in range(6)]
    assert con.execute("SELECT COUNT(*) FROM items WHERE vpath LIKE ? AND is_dir=1",
                       (e + "many.zip!/m",)).fetchone()[0] == 1
    app2 = con.execute("SELECT * FROM items WHERE vpath=?", (e + "logs.zip!/logs/app.json",)).fetchone()
    assert app2["id"] == app["id"] and app2["status"] == "ok" and app2["stored"] == 1 and app2["sha256"]
    hist = json.loads(app2["meta"])["retry_history"]
    assert hist[-1]["from"] == "limit" and hist[-1]["to"] == "ok" and hist[-1]["options"]["max_ratio"] == 1000
    deep_txt = con.execute("SELECT * FROM items WHERE vpath=?",
                           (e + "nested.zip!/mid.zip!/inner.zip!/deep.txt",)).fetchone()
    assert deep_txt is not None and deep_txt["status"] == "ok"
    assert con.execute("SELECT status FROM items WHERE id=?", (deep["id"],)).fetchone()[0] == "ok"
    # no duplicate vpaths anywhere
    assert con.execute("SELECT COUNT(*) FROM (SELECT vpath FROM items GROUP BY vpath HAVING COUNT(*)>1)").fetchone()[0] == 0
    # counts reconcile
    n_after = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    assert r["targets"] == st_before["limit"] == r["resolved"] + r["still_problem"]
    assert r["still_problem"] == 0 and r["unavailable"] == 0
    assert n_after - n_before == r["new_items"] + r["new_placeholders"] + r["new_folders"]
    assert _status_count(con, ev).get("limit", 0) == 0
    ev_row = con.execute("SELECT status, item_count FROM evidence WHERE id=?", (ev,)).fetchone()
    assert ev_row["status"] == "done" and ev_row["item_count"] == con.execute(
        "SELECT COUNT(*) FROM items WHERE evidence_id=?", (ev,)).fetchone()[0]
    audit = [json.loads(x[0]) for x in con.execute("SELECT detail FROM audit WHERE action='process.retry'")]
    assert audit and audit[-1]["targets"] == r["targets"] and audit[-1]["resolved"] == r["resolved"]
    # keyword/FTS: the recovered content is searchable
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'walrus'").fetchone()[0] == 1
    con.close()

    # idempotent: nothing left to retry, and a forced re-run of the containers adds nothing
    case = Case(cp)
    assert create_retry_jobs(case, ev, ["limit"], None, {}, "tester") == []
    case.close()


def test_encrypted_archive_with_password(limited):
    cp, ev = limited
    e = f"ev{ev}:/"
    con = _con(cp)
    sec = con.execute("SELECT * FROM items WHERE vpath=?", (e + "secret.7z",)).fetchone()
    led = con.execute("SELECT * FROM items WHERE vpath=?", (e + "secret.7z!/ledger.txt",)).fetchone()
    assert sec["status"] == "encrypted" and led["status"] == "encrypted"
    con.close()
    # wrong password first: still encrypted, history recorded, nothing duplicated
    (r1,) = _retry(cp, ev, statuses=["encrypted"], options={"passwords": ["nope"]})
    assert r1["resolved"] == 0 and r1["still_problem"] == r1["targets"] == 2
    (r2,) = _retry(cp, ev, statuses=["encrypted"], options={"passwords": [PW]})
    assert r2["resolved"] == 2 and r2["still_problem"] == 0
    con = _con(cp)
    led2 = con.execute("SELECT * FROM items WHERE vpath=?", (e + "secret.7z!/ledger.txt",)).fetchone()
    assert led2["id"] == led["id"] and led2["status"] == "ok" and led2["stored"] == 1
    assert _kids(con, e + "secret.7z") == [e + "secret.7z!/ledger.txt"]
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'pineapple'").fetchone()[0] == 1
    assert len(json.loads(led2["meta"])["retry_history"]) == 2
    opts = json.loads(con.execute("SELECT options FROM evidence WHERE id=?", (ev,)).fetchone()[0])
    assert PW in opts["passwords"]
    con.close()


def test_second_retry_is_idempotent(limited):
    cp, ev = limited
    _retry(cp, ev, statuses=["limit"], options={"max_members": 1000, "max_ratio": 1000, "ratio_min_bytes": 0,
                                                 "max_depth": 10})
    con = _con(cp)
    snap = [tuple(r) for r in con.execute("SELECT id, vpath, status, sha256 FROM items ORDER BY id")]
    con.close()
    # mark an item as failed to force re-processing of a container whose members all exist
    con = _con(cp)
    con.execute("UPDATE items SET status='error', status_detail='analyse: KeyError: x' WHERE vpath=?",
                (f"ev{ev}:/many.zip",))
    con.commit()
    con.close()
    (r,) = _retry(cp, ev, statuses=["error"], options={"max_members": 1000})
    assert r["targets"] == 1 and r["resolved"] == 1 and r["new_items"] == 0 and r["already_present"] == 6
    con = _con(cp)
    again = [tuple(r) for r in con.execute("SELECT id, vpath, status, sha256 FROM items ORDER BY id")]
    con.close()
    assert again == snap


def test_error_item_reanalysed_and_index_only_source(tmp_path):
    cp, ev = _ingest(tmp_path, {"store_natives": False})
    con = _con(cp)
    con.execute("UPDATE items SET status='error', status_detail='worker process crashed or timed out while "
                "processing this item' WHERE vpath=?", (f"ev{ev}:/plain.txt",))
    con.commit()
    con.close()
    (r,) = _retry(cp, ev, statuses=["error"], reasons=["error:crash"])
    assert r["targets"] == 1 and r["resolved"] == 1
    con = _con(cp)
    it = con.execute("SELECT status, stored FROM items WHERE vpath=?", (f"ev{ev}:/plain.txt",)).fetchone()
    assert it["status"] == "ok" and it["stored"] == 0  # index-only evidence: still not copied
    con.close()


def test_missing_native_is_reported_not_fatal(limited, tmp_path):
    cp, ev = limited
    con = _con(cp)
    # simulate an older case whose store lacks the container native and whose source moved
    con.execute("UPDATE items SET stored=0 WHERE vpath=?", (f"ev{ev}:/logs.zip",))
    con.commit()
    con.close()
    os.rename(tmp_path / "ev" / "logs.zip", tmp_path / "ev" / "logs.moved")
    (r,) = _retry(cp, ev, statuses=["limit"], reasons=["limit:ratio"], options={"max_ratio": 1000, "ratio_min_bytes": 0})
    assert r["targets"] == 1 and r["unavailable"] == 1 and r["resolved"] == 0


# ------------------------------------------------------------------ API
@pytest.fixture()
def api(tmp_path, monkeypatch):
    cp, ev = _ingest(tmp_path, {"max_members": 3, "max_ratio": 20, "ratio_min_bytes": 1024, "max_depth": 2})

    def fake_spawn(case_path, job_id):
        run_job(case_path, job_id)
        return os.getpid()

    monkeypatch.setattr(proc, "spawn_ingest", fake_spawn)
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as c:
        yield c, os.path.basename(cp)[: -len(".case")], ev


def test_api_summary_retry_unknown(api):
    c, cid, ev = api
    s = c.get(f"/api/cases/{cid}/process/problem-summary").json()
    keys = {g["key"]: g for g in s["groups"]}
    assert {"limit:ratio", "limit:members", "limit:depth", "encrypted:password"} <= set(keys)
    g = keys["limit:ratio"]
    assert g["count"] == 1 and g["examples"][0]["vpath"].endswith("app.json") and g["hints"]["ratio_max"] > 20
    assert s["total"] == sum(s["by_status"].values())
    li = c.get(f"/api/cases/{cid}/process/issues", params={"reason": "limit:depth"}).json()
    assert li["total"] == 1 and li["items"][0]["reason"] == "limit:depth"
    st = c.get(f"/api/cases/{cid}/process/stats", params={"evidence_ids": str(ev)}).json()
    assert st["totals"]["files"] > 0 and st["evidence_ids"] == [ev]
    assert c.post(f"/api/cases/{cid}/process/retry", json={"statuses": ["bogus"]}).status_code == 400
    assert c.post(f"/api/cases/{cid}/process/retry", json={"options": {"max_depth": "x"}}).status_code == 400
    r = c.post(f"/api/cases/{cid}/process/retry", json={"statuses": ["limit", "encrypted"],
                                                        "options": {"max_members": 500, "max_ratio": 1000,
                                                                    "ratio_min_bytes": 0, "max_depth": 8,
                                                                    "passwords": [PW]}})
    assert r.status_code == 200, r.text
    assert r.json()["items"] == sum(g["count"] for g in s["groups"] if g["status"] in ("limit", "encrypted"))
    s2 = c.get(f"/api/cases/{cid}/process/problem-summary").json()
    assert s2["total"] == 0
    jobs = c.get(f"/api/cases/{cid}/jobs").json()
    assert jobs[0]["params"]["retry"]["options"]["max_depth"] == 8 and "passwords" not in jobs[0]["params"]["retry"]
    assert c.post(f"/api/cases/{cid}/process/retry", json={}).status_code == 400  # nothing left
    u = c.get(f"/api/cases/{cid}/process/unknown-breakdown").json()
    assert u["total"] == sum(x["count"] for x in u["extensions"]) or len(u["extensions"]) == 25
