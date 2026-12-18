"""Processing exception report (analyser/features/exceptions.py): reconciliation, exception list, exports, annex."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import zipfile

import py7zr
import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import exceptions as X
from analyser.features.report_render import build_model, normalise_settings, render
from analyser.ingest import add_evidence, run_job
from analyser.ingest.retry import create_retry_jobs

PW = "Harbour2024!"
GEN = 1767225600.0   # 2026-01-01 00:00:00 UTC (fixed generation time for determinism checks)


def _zip(members: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in members.items():
            z.writestr(k, v)
    return b.getvalue()


def _evidence(root):
    root.mkdir(parents=True)
    (root / "plain.txt").write_text("plain text file", encoding="utf-8")
    (root / "notes.txt").write_text("another document with words", encoding="utf-8")
    (root / "many.zip").write_bytes(_zip({f"m/f{i}.txt": f"member {i}".encode() for i in range(6)}))     # limit
    (root / "logs.zip").write_bytes(_zip({"logs/app.json": b'{"tick":0}\n' * 40000, "logs/readme.txt": b"hi"}))
    (root / "ok.zip").write_bytes(_zip({"a.txt": b"alpha", "d/b.txt": b"bravo"}))
    (root / "broken.zip").write_bytes(b"PK\x03\x04 this is not really a zip archive" * 4)                  # corrupt
    with py7zr.SevenZipFile(root / "secret.7z", "w", password=PW) as z:                                     # encrypted
        z.writestr(b"classified pineapple ledger", "ledger.txt")


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


@pytest.fixture()
def synthetic(tmp_path):
    ev = tmp_path / "ev"
    _evidence(ev)
    case = Case.create(str(tmp_path / "ws"), "Exception Case", examiner="tester")
    cp = case.path
    ev_id, job_id = add_evidence(case, str(ev), "Laptop", "J. Doe",
                                 {"workers": 0, "max_members": 3, "max_ratio": 20, "ratio_min_bytes": 1024}, "tester")
    case.close()
    run_job(cp, job_id)
    # retry the limit items without new settings: they stay problems but carry a retry history
    case = Case(cp)
    jobs = create_retry_jobs(case, ev_id, ["limit"], None, {}, "tester")
    case.close()
    for j in jobs:
        run_job(cp, j["job_id"])
    # partial support / identified only (as recorded by format extractors) on two processed items
    con = _con(cp)
    e = f"ev{ev_id}:/"
    for vp, meta in ((e + "notes.txt", {"support_level": "partial", "support_note": "strings only"}),
                     (e + "ok.zip!/a.txt", {"support_level": "detected", "ocr_error": "TesseractError: boom"})):
        old = json.loads(con.execute("SELECT meta FROM items WHERE vpath=?", (vp,)).fetchone()[0] or "{}")
        con.execute("UPDATE items SET meta=? WHERE vpath=?", (json.dumps({**old, **meta}), vp))
    con.commit()
    con.close()
    return cp, ev_id


def _data(cp):
    case = Case(cp, readonly=True)
    try:
        return X.compute(case)
    finally:
        case.close()


def _adds_up(s):
    for e in s["evidence"]:
        assert sum(v["count"] for v in e["top"].values()) == e["source_files"]
        assert sum(v["bytes"] for v in e["top"].values()) == e["source_bytes"]
        assert sum(v["count"] for v in e["nested"].values()) == e["extracted_items"]
        assert e["source_files"] + e["extracted_items"] + e["folders"] == e["items"]


def test_synthetic_reconciliation_and_exception_list(synthetic):
    cp, ev = synthetic
    d = _data(cp)
    s = d["summary"]
    _adds_up(s)
    e = s["evidence"][0]
    assert e["source_files"] == 7 and e["balanced"] and s["reconciliation_balanced"]
    assert {c["check"] for c in e["checks"] if c["ok"]} >= {
        "Manifest SHA-256 recomputed = recorded manifest SHA-256",
        "Regular files recorded at scan = regular source files in the manifest",
        "Bytes recorded at scan = bytes of source files in the manifest"}
    top = e["top"]
    assert top["limit"]["count"] == 1 and top["corrupt"]["count"] == 1 and top["encrypted"]["count"] == 1
    assert top["exceptions"]["count"] == 1 and top["ok"]["count"] == 3          # notes.txt partial
    by = {r["vpath"].split(":/", 1)[1]: r for r in d["rows"]}
    assert by["many.zip"]["reason"] == "limit:members" and by["many.zip"]["retry_count"] >= 1
    assert "job #" in by["many.zip"]["retry_history"] and by["many.zip"]["action"]
    assert by["broken.zip"]["status"] == "corrupt" and by["secret.7z"]["status"] == "encrypted"
    assert by["notes.txt"]["reason"] == "partial:support" and by["notes.txt"]["sha256"]
    assert by["ok.zip!/a.txt"]["flags"] == ["detected:support", "ocr:failed"]
    assert by["logs.zip!/logs/app.json"]["reason"] == "limit:ratio"
    assert {g["key"] for g in s["by_reason"]} >= {"limit:members", "limit:ratio", "corrupt:zip", "partial:support",
                                                  "detected:support"}
    assert sum(g["count"] for g in s["by_reason"]) == len(d["rows"]) == s["totals"]["exceptions"]
    assert s["by_custodian"][0]["custodian"] == "J. Doe"


def test_zip_member_count_vs_recorded(synthetic):
    cp, _ = synthetic
    s = _data(cp)["summary"]
    cs = {c["vpath"].split(":/", 1)[1]: c for c in s["evidence"][0]["containers"]["all"]}
    assert cs["ok.zip"]["declared"] == 2 and cs["ok.zip"]["found"] == 2 and cs["ok.zip"]["result"] == "matched"
    m = cs["many.zip"]
    assert m["declared"] == 6 and m["found"] == 3 and "3 fewer" in m["result"] and "limit" in m["result"]
    assert m in s["evidence"][0]["containers"]["discrepancies"]
    assert cs["broken.zip"]["declared"] is None and "unreadable" in cs["broken.zip"]["source"]
    assert s["totals"]["container_discrepancies"] >= 1 and not s["balanced"]


def test_discrepancy_is_reported_not_hidden(synthetic):
    cp, ev = synthetic
    con = _con(cp)
    con.execute("UPDATE evidence SET total_bytes=total_bytes+1, manifest_sha256='00' WHERE id=?", (ev,))
    con.commit()
    con.close()
    s = _data(cp)["summary"]
    bad = {c["check"] for c in s["evidence"][0]["checks"] if not c["ok"]}
    assert bad == {"Recorded evidence size = bytes of source files",
                   "Manifest SHA-256 recomputed = recorded manifest SHA-256"}
    assert not s["reconciliation_balanced"] and s["totals"]["failed_checks"] == 2


def test_exports_columns_pdf_and_determinism(synthetic):
    cp, _ = synthetic
    case = Case(cp, readonly=True)
    try:
        data = X.compute(case)
        files = {f: X.build_file(case, f, GEN, data=data) for f in X.FORMATS}
        again = {f: X.build_file(case, f, GEN) for f in X.FORMATS}
    finally:
        case.close()
    assert files == again                                            # byte-identical for the same state and time
    rows = list(csv.reader(io.StringIO(files["csv"].decode("utf-8-sig"))))
    assert rows[0] == [c for c, _ in X.CSV_COLUMNS]
    assert {"virtual_path", "sha256", "status", "reason", "retry_history", "recommended_action"} <= set(rows[0])
    assert len(rows) - 1 == len(data["rows"])
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(files["xlsx"]))
    assert wb.sheetnames == ["Exceptions", "Reconciliation", "Containers", "By reason"]
    assert [c.value for c in wb["Exceptions"][1]] == rows[0] and wb["Exceptions"].max_row == len(rows)
    from pypdf import PdfReader
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(files["pdf"])).pages)
    tot = data["summary"]["totals"]
    for s in ("Processing exception report", "Exceptions and reconciliation", "Independent checks",
              f"{tot['source_files']}", "Total accounted for", "many.zip"):
        assert s in text, s
    h = files["html"].decode()
    assert "Exception list" in h and "Stopped by a safety limit" in h


def test_api_endpoints_and_audit(synthetic):
    cp, ev = synthetic
    ws, cid = os.path.dirname(cp), os.path.basename(cp)[:-5]
    with TestClient(create_app(ws)) as client:
        s = client.get(f"/api/cases/{cid}/exceptions/summary").json()
        assert s["totals"]["source_files"] == 7
        r = client.get(f"/api/cases/{cid}/exceptions/items", params={"reason": "limit:members"}).json()
        assert r["total"] == 1 and r["items"][0]["vpath"].endswith("many.zip")
        r = client.get(f"/api/cases/{cid}/exceptions/items", params={"status": "corrupt", "evidence_id": ev}).json()
        assert r["total"] == 1
        r = client.get(f"/api/cases/{cid}/exceptions/items", params={"page_size": 2, "page": 2}).json()
        assert r["total"] == s["totals"]["exceptions"] and len(r["items"]) == 2
        d = client.get(f"/api/cases/{cid}/exceptions.csv")
        assert d.status_code == 200 and d.headers["x-content-sha256"] == hashlib.sha256(d.content).hexdigest()
        assert client.get(f"/api/cases/{cid}/exceptions.exe").status_code == 400
        p = client.post(f"/api/cases/{cid}/exceptions/report", json={"format": "pdf"}).json()
        with open(p["path"], "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == p["sha256"]
        assert client.get(p["url"]).status_code == 200
        client.app.state.ca.audit_flush()
    import time
    con = _con(cp)
    for _ in range(100):
        rows = con.execute("SELECT detail FROM audit WHERE action='report.exceptions'").fetchall()
        if len(rows) >= 2:
            break
        time.sleep(0.05)
    shas = {json.loads(r[0])["sha256"] for r in rows}
    assert p["sha256"] in shas and len(rows) >= 2
    con.close()


def test_court_report_annex(synthetic):
    cp, _ = synthetic
    case = Case(cp, readonly=True)
    try:
        for layout in ("readable", "detailed"):
            m = build_model(case, normalise_settings({"layout": layout, "formats": ["html"]}), 1, GEN)
            sec = [x for x in m["sections"] if x["anchor"] == "sec-exceptions"]
            assert sec and sec[0]["title"] == "Exceptions and reconciliation"
            h = render(m, "html").decode()
            assert "Reconciliation" in h
            if layout == "readable":
                assert "Reconciliation by evidence source" in h and "separate processing exception report" in h
            else:
                assert "many.zip" in h and "Independent checks" in h
        m = build_model(case, normalise_settings({"include": {"exceptions": False}}), 1, GEN)
        assert not [x for x in m["sections"] if x["anchor"] == "sec-exceptions"]
    finally:
        case.close()


@pytest.fixture(scope="module")
def demo_case(tmp_path_factory):
    base = tmp_path_factory.mktemp("excdemo")
    from demo.make_demo_data import generate
    generate(str(base / "data"))
    case = Case.create(str(base / "ws"), "Operation Silver Harbour", examiner="QA")
    cp = case.path
    jobs = []
    for folder, cust in (("Custodian_A_Ravi_Mehta", "Ravi Mehta"), ("Custodian_B_Laura_Finch", "Laura Finch"),
                         ("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Seized_USB_Drive", "Ravi Mehta")):
        jobs.append(add_evidence(case, str(base / "data" / folder), folder, cust,
                                 {"workers": 0, "passwords": [PW]}, "QA")[1])
    case.close()
    for j in jobs:
        run_job(cp, j)
    return cp


def test_demo_case_reconciles(demo_case):
    s = _data(demo_case)["summary"]
    _adds_up(s)
    assert len(s["evidence"]) == 4 and s["reconciliation_balanced"], [
        (e["evidence_id"], c) for e in s["evidence"] for c in e["checks"] if not c["ok"]]
    assert s["totals"]["source_files"] == sum(e["source_files"] for e in s["evidence"]) > 0
    assert sum(1 for e in s["evidence"] for c in e["containers"]["all"] if c["result"] == "matched") >= 1
