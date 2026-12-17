"""Case Processor endpoints (analyser/api/routes/process.py) and the live progress fields of ingest jobs."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import zipfile
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.api.routes import process as proc
from analyser.core.case import Case

T0 = 1710000000.0


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as c:
        yield c


def make_evidence(root):
    (root / "docs" / "sub").mkdir(parents=True)
    (root / "docs" / "plan.txt").write_text("The shipment arrives on Tuesday. Contact alice@example.test", encoding="utf-8")
    (root / "docs" / "sub" / "scan.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (root / "docs" / "fax.tif").write_bytes(b"II*\x00" + b"\x00" * 100)
    (root / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 200)
    with zipfile.ZipFile(root / "archive.zip", "w") as z:
        z.writestr("inner/secret.txt", "bank transfer of 25000 EUR")
    msg = EmailMessage()
    msg["From"] = "Bob <bob@example.test>"
    msg["To"] = "alice@example.test"
    msg["Subject"] = "Invoice"
    msg["Message-ID"] = "<p-1@example.test>"
    msg.set_content("Please pay the invoice.")
    (root / "mail.eml").write_bytes(msg.as_bytes())
    (root / "Mail").mkdir()
    (root / "Mail" / "Inbox").write_bytes(b"From bob@example.test Tue Mar  5 10:00:00 2024\nSubject: x\n\nhello\n")
    (root / "Mail" / "Inbox.msf").write_bytes(b"// mork")
    (root / "Mail" / "backup.pst").write_bytes(b"!BDN" + b"\x00" * 64)
    (root / "broken.zip").write_bytes(b"PK\x03\x04 this is not really a zip file")


# ------------------------------------------------------------------ defaults / scan / folders
def test_defaults(client):
    d = client.get("/api/process/defaults").json()
    assert d["cpu_count"] >= 1
    assert d["options"]["expand_archives"] is True and d["options"]["ocr"] is True
    assert "passwords" not in d["options"]
    assert os.path.isdir(d["workspace"])


def test_scan_summary(client, tmp_path):
    src = tmp_path / "ev"
    make_evidence(src)
    r = client.post("/api/process/scan", json={"path": str(src)})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["files"] == 10 and s["folders"] == 3 and not s["partial"]
    assert s["bytes"] == sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(src) for f in fs)
    assert s["containers"] == {"archives": 2, "mail_stores": 2, "emails": 1, "total": 5}  # Inbox (+.msf) and .pst
    assert s["ocr_candidates"] == {"pdf": 1, "tiff": 1, "pictures": 1}
    exts = {e["ext"]: e["count"] for e in s["top_ext"]}
    assert exts["zip"] == 2 and exts["txt"] == 1
    assert {c["path"] for c in s["container_samples"]} >= {"archive.zip", "Mail/Inbox", "Mail/backup.pst"}
    assert s["largest"][0]["size"] >= s["largest"][-1]["size"]
    assert s["newest_mtime"] and s["oldest_mtime"]


def test_scan_errors(client, tmp_path):
    assert client.post("/api/process/scan", json={"path": ""}).status_code == 400
    r = client.post("/api/process/scan", json={"path": str(tmp_path / "missing")})
    assert r.status_code == 400 and "not found" in r.json()["detail"]
    f = tmp_path / "file.txt"
    f.write_text("x")
    r = client.post("/api/process/scan", json={"path": str(f)})
    assert r.status_code == 400 and "folder" in r.json()["detail"]


def test_scan_time_cap_reports_partial(tmp_path, monkeypatch):
    src = tmp_path / "many"
    src.mkdir()
    for i in range(600):
        (src / f"f{i}.txt").write_text("x")
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(proc.time, "monotonic", lambda: float(next(clock)))
    s = proc.prescan(str(src), max_seconds=0.5)
    assert s["partial"] is True
    assert 0 < s["files"] < 600


def test_check_folder(client, tmp_path):
    r = client.post("/api/process/check-folder", json={"path": str(tmp_path)}).json()
    assert r["exists"] and r["is_dir"] and r["writable"] and not r["created"]
    target = tmp_path / "Documents" / "Cases"
    r = client.post("/api/process/check-folder", json={"path": str(target)}).json()
    assert not r["exists"] and not r["writable"]
    r = client.post("/api/process/check-folder", json={"path": str(target), "create": True}).json()
    assert r["created"] and r["is_dir"] and target.is_dir()
    assert client.post("/api/process/check-folder", json={"path": "  "}).status_code == 400


# ------------------------------------------------------------------ case info
def test_case_info_whitelist(client, tmp_path):
    loc = tmp_path / "elsewhere"
    loc.mkdir()
    c = client.post("/api/cases", json={"name": "Op Info", "examiner": "E1", "location": str(loc)}).json()
    cid = c["id"]
    info = client.get(f"/api/cases/{cid}/process/info").json()
    assert info["name"] == "Op Info" and info["case_number"] == "" and info["path"] == c["path"]
    r = client.put(f"/api/cases/{cid}/process/info", json={"case_number": "CR-2024-1", "agency": "Met", "unit": "DFU"})
    assert r.status_code == 200, r.text
    assert r.json()["case_number"] == "CR-2024-1" and r.json()["agency"] == "Met"
    assert client.get(f"/api/cases/{cid}/process/info").json()["unit"] == "DFU"
    bad = client.put(f"/api/cases/{cid}/process/info", json={"tool_version": "9", "created_at": "0"})
    assert bad.status_code == 400 and "tool_version" in bad.json()["detail"]
    assert client.put(f"/api/cases/{cid}/process/info", json={"name": "  "}).status_code == 400
    con = sqlite3.connect(os.path.join(c["path"], "case.db"))
    try:
        rows = con.execute("SELECT detail FROM audit WHERE action='case.info'").fetchall()
        tv = con.execute("SELECT value FROM case_info WHERE key='tool_version'").fetchone()[0]
    finally:
        con.close()
    assert len(rows) == 1 and json.loads(rows[0][0])["case_number"] == "CR-2024-1"
    assert tv != "9"
    assert client.get("/api/cases/nope/process/info").status_code == 404


# ------------------------------------------------------------------ status / issues / report (fixture case)
def build_case(ws: str) -> str:
    case = Case.create(ws, "Status Case", "", "Examiner")
    db = case.db
    cust = case.custodian_id("Alice")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, options, item_count, total_bytes) "
               "VALUES (1, 'Laptop', '/src/laptop', ?, ?, 'done', ?, 9, 4000)",
               (cust, T0, json.dumps({"passwords": ["s3cret-pw", "other"], "notes": "Exhibit AB/1", "ocr": False})))
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, options) "
               "VALUES (2, 'Phone', '/src/phone', NULL, ?, 'running', '{}')", (T0,))
    rows = [
        # id, ev, parent, vpath, name, is_dir, is_cont, depth, size, category, status, detail, meta, dup
        (1, 1, None, "ev1:/", "Laptop", 1, 1, 0, None, "Folder", "ok", None, None, 0),
        (2, 1, 1, "ev1:/a.zip", "a.zip", 0, 1, 0, 1000, "Archive", "ok", None, None, 0),
        (3, 1, 2, "ev1:/a.zip!/x.txt", "x.txt", 0, 0, 1, 10, "Text", "ok", None, None, 0),
        (4, 1, 2, "ev1:/a.zip!/y.txt", "y.txt", 0, 0, 1, 10, "Text", "ok", None, None, 1),
        (5, 1, 1, "ev1:/locked.7z", "locked.7z", 0, 1, 0, 500, "Archive", "encrypted", "password required (tried 2 passwords)", None, 0),
        (6, 1, 1, "ev1:/scan.pdf", "scan.pdf", 0, 0, 0, 2000, "PDF", "ok", None,
         json.dumps({"ocr": {"engine": "tesseract", "pages_ocr": 3}}), 0),
        (7, 1, 1, "ev1:/old.pdf", "old.pdf", 0, 0, 0, 300, "PDF", "ok", None, json.dumps({"ocr_unavailable": True}), 0),
        (8, 1, 1, "ev1:/bad.docx", "bad.docx", 0, 0, 0, 200, "Word Processing", "corrupt", "not a zip file", None, 0),
        (9, 1, 1, "ev1:/disk.iso", "disk.iso", 0, 1, 0, 0, "Archive", "unsupported", "7-Zip not found", None, 0),
        (10, 2, None, "ev2:/", "Phone", 1, 1, 0, None, "Folder", "ok", None, None, 0),
        (11, 2, 10, "ev2:/chat.db", "chat.db", 0, 0, 0, 4096, None, "ok", None, None, 0),  # not yet processed
    ]
    db.executemany("INSERT INTO items(id, evidence_id, parent_id, vpath, name, is_dir, is_container, archive_depth, size, "
                   "category, status, status_detail, meta, is_duplicate) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    db.execute("INSERT INTO jobs(id, kind, status, phase, done, total, message, params, result, started_at, finished_at) "
               "VALUES (1, 'ingest', 'done', 'done', 9, 9, '9 items', ?, ?, ?, ?)",
               (json.dumps({"evidence_id": 1}), json.dumps({"items": 9, "errors": 0, "seconds": 10.0, "bytes": 4000,
                                                            "phases": {"scan": 1, "process": 8, "finalise": 1},
                                                            "log": [{"t": T0, "level": "info", "msg": "done"}]}),
                T0, T0 + 10))
    db.execute("INSERT INTO jobs(id, kind, status, phase, done, total, params, result, started_at, pid) "
               "VALUES (2, 'ingest', 'running', 'process', 50, 200, ?, ?, ?, ?)",
               (json.dumps({"evidence_id": 2}),
                json.dumps({"live": True, "phase": "process", "phase_seconds": 20.0, "items_per_sec": 2.5,
                            "avg_items_per_sec": 2.5, "current": "ev2:/chat.db", "current_secs": 4.0,
                            "bytes_done": 1000, "bytes_real_done": 1000, "bytes_total": 5000,
                            "log": [{"t": T0, "level": "warn", "msg": "encrypted: ev2:/x.zip"}]}),
                time.time() - 30, os.getpid()))
    db.commit()
    path = case.path
    case.close()
    return path


def test_status_aggregates(client):
    ws = client.app.state.ca.workspace
    build_case(ws)
    s = client.get("/api/cases/Status-Case/process/status").json()
    assert s["case"]["name"] == "Status Case" and s["active"] is True and s["running_job_id"] == 2
    t = s["totals"]
    assert t["files"] == 9 and t["folders"] == 2 and t["items"] == 11 and t["pending"] == 1
    assert t["by_status"] == {"ok": 5, "encrypted": 1, "corrupt": 1, "limit": 0, "unsupported": 1, "error": 0}
    assert t["nested"] == 2 and t["expanded"] == 1 and t["duplicates"] == 1
    assert t["ocr_docs"] == 1 and t["ocr_pages"] == 3 and t["needs_ocr"] == 1
    cats = {c["category"]: c["count"] for c in s["by_category"]}
    assert cats["Archive"] == 3 and cats["Text"] == 2 and "Folder" not in cats
    assert [i["id"] for i in s["issues"]] == [9, 8, 5]
    assert {(r["status"], r["reason"]) for r in s["issue_reasons"]} >= {("encrypted", "password required (tried 2 passwords)")}
    ev = {e["id"]: e for e in s["evidence"]}
    assert ev[1]["options"]["passwords"] == 2 and ev[1]["notes"] == "Exhibit AB/1"
    assert "s3cret-pw" not in json.dumps(s)
    assert ev[1]["stats"]["files"] == 8 and ev[1]["stats"]["by_status"]["encrypted"] == 1
    assert ev[2]["stats"]["pending"] == 1 and ev[1]["job_id"] == 1 and ev[2]["job_id"] == 2
    jobs = {j["id"]: j for j in s["jobs"]}
    run = jobs[2]
    assert run["current"] == "ev2:/chat.db" and run["items_per_sec"] == 2.5 and run["alive"] is True
    assert 20 < run["elapsed"] < 120
    # eta: blend of item rate (150 left / 2.5 = 60 s) and byte rate (4000 B left at 50 B/s = 80 s)
    assert run["eta_seconds"] == pytest.approx(70, abs=1)
    assert jobs[1]["items_per_sec"] is not None and jobs[1]["phases"]["process"] == 8
    assert "log" not in (jobs[1]["result"] or {})
    assert s["log"]["job_id"] == 2 and s["log"]["lines"][0]["msg"].startswith("encrypted")
    s1 = client.get("/api/cases/Status-Case/process/status", params={"log_job": 1, "evidence_id": 2, "fresh": True}).json()
    assert s1["log"]["job_id"] == 1 and s1["log"]["lines"][0]["msg"] == "done"
    assert s1["totals"]["files"] == 1 and s1["issues"] == []


def test_status_log_falls_back_to_log_file(client):
    ws = client.app.state.ca.workspace
    path = build_case(ws)
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.execute("UPDATE jobs SET result=NULL WHERE id=1")
    con.commit()
    con.close()
    os.makedirs(os.path.join(path, "logs"), exist_ok=True)
    with open(os.path.join(path, "logs", "ingest-1.log"), "w", encoding="utf-8") as f:
        f.write("[ingest 10:00:00] ev1 phase scan\n[ingest 10:00:05] ev1 FAILED: OSError: boom\n")
    s = client.get("/api/cases/Status-Case/process/status", params={"log_job": 1}).json()
    lines = s["log"]["lines"]
    assert [ln["clock"] for ln in lines] == ["10:00:00", "10:00:05"] and lines[1]["level"] == "error"


def test_issues_endpoint(client):
    build_case(client.app.state.ca.workspace)
    r = client.get("/api/cases/Status-Case/process/issues").json()
    assert r["total"] == 3 and r["counts"] == {"encrypted": 1, "corrupt": 1, "unsupported": 1}
    r = client.get("/api/cases/Status-Case/process/issues", params={"status": "encrypted,corrupt"}).json()
    assert {i["id"] for i in r["items"]} == {5, 8}
    r = client.get("/api/cases/Status-Case/process/issues", params={"q": "7-zip"}).json()
    assert [i["id"] for i in r["items"]] == [9]
    r = client.get("/api/cases/Status-Case/process/issues", params={"page": 2, "page_size": 2}).json()
    assert r["total"] == 3 and len(r["items"]) == 1
    assert client.get("/api/cases/Status-Case/process/issues", params={"evidence_id": 2}).json()["total"] == 0
    assert client.get("/api/cases/Status-Case/process/issues", params={"status": "bogus"}).status_code == 400


def test_processing_report(client):
    path = build_case(client.app.state.ca.workspace)
    client.put("/api/cases/Status-Case/process/info", json={"case_number": "CR-77", "agency": "Harbour Police"})
    r = client.post("/api/cases/Status-Case/process/report", headers={"X-Examiner": "DC Smith"})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["name"].startswith("processing-report-") and rep["name"].endswith(".html")
    assert os.path.isfile(rep["path"]) and os.path.dirname(rep["path"]) == os.path.join(path, "exports")
    with open(rep["path"], encoding="utf-8") as fh:
        html = fh.read()
    for s in ("Status Case", "CR-77", "Harbour Police", "Laptop", "password required", "locked.7z", "DC Smith", "2 password(s) supplied"):
        assert s in html, s
    assert "s3cret-pw" not in html
    dl = client.get(rep["url"])
    assert dl.status_code == 200 and b"Processing report" in dl.content


# ------------------------------------------------------------------ live progress from a real ingest
def test_ingest_live_progress_fields(client, tmp_path):
    src = tmp_path / "ev"
    make_evidence(src)
    c = client.post("/api/cases", json={"name": "Live", "examiner": "t"}).json()
    r = client.post(f"/api/cases/{c['id']}/evidence", json={"path": str(src), "label": "Src", "custodian": "Bob",
                                                             "options": {"passwords": ["pw1"], "notes": "Exhibit 1",
                                                                         "ocr": False, "workers": 1}})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    end, s = time.time() + 180, None
    seen_live = False
    while time.time() < end:
        s = client.get(f"/api/cases/{c['id']}/process/status").json()
        j = next(x for x in s["jobs"] if x["id"] == job_id)
        if j["status"] == "running" and j["result"] and j["result"].get("live"):
            seen_live = True
            assert "items_per_sec" in j["result"] and "bytes_total" in j["result"]
        if j["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.2)
    assert j["status"] == "done", j
    res = j["result"]
    assert res["live"] is False and res["bytes"] > 0 and set(res["phases"]) == {"scan", "process", "finalise"}
    assert res["warnings"] >= 1 and j["items_per_sec"] is not None and j["elapsed"] > 0
    assert seen_live or res["phases"]["process"] < 2  # very fast runs may finish between polls
    msgs = [ln["msg"] for ln in s["log"]["lines"]]
    assert any("phase process" in m for m in msgs) and any("broken.zip" in m for m in msgs)
    ev = s["evidence"][0]
    assert ev["notes"] == "Exhibit 1" and ev["options"]["passwords"] == 1 and ev["custodian"] == "Bob"
    assert s["totals"]["pending"] == 0 and s["totals"]["expanded"] >= 1
    assert sum(s["totals"]["by_status"].values()) == s["totals"]["files"]


def test_ingestor_live_status_snapshot(tmp_path):
    from analyser.ingest import add_evidence
    from analyser.ingest.job import Ingestor
    src = tmp_path / "ev"
    make_evidence(src)
    case = Case.create(str(tmp_path / "ws"), "Snap")
    ev, job = add_evidence(case, str(src), "src", None, {"workers": 0, "ocr": False}, None)
    ing = Ingestor(case, job)
    try:
        ing.set_phase("scan")
        ing.scan()
        snap = ing.live_status()
        assert snap["live"] is True and snap["phase"] == "scan" and snap["bytes_total"] > 0
        assert snap["current"].startswith(f"ev{ev}:/") and any("phase scan" in x["msg"] for x in snap["log"])
        ing.item_warning("encrypted", f"ev{ev}:/x.zip", "password required")
        assert ing.live_status()["warnings"] == 1 and ing.log_tail[-1]["level"] == "warn"
        stored = json.loads(case.db.execute("SELECT result FROM jobs WHERE id=?", (job,)).fetchone()[0])
        assert stored["phase"] == "scan"
    finally:
        ing.cleanup()
        case.close()
