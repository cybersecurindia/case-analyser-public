"""Court readiness: tamper-evident audit chain, integrity check, Section 63 certificate template, validation runner,
version propagation (analyser/core/audit_chain.py, analyser/core/version.py, analyser/features/court.py,
analyser/features/certificate_render/, validation/engine.py)."""
from __future__ import annotations

import email.message
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import time
import zipfile

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader

from analyser.api.app import create_app
from analyser.core import audit_chain as AC
from analyser.core import version as V
from analyser.core.case import TOOL_VERSION, Case
from analyser.ingest import add_evidence, run_job

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _case(tmp_path, name="Court Case"):
    return Case.create(str(tmp_path / "ws"), name, examiner="SI Rao")


def _raw(case):
    con = sqlite3.connect(case.db_path)
    return con


# ------------------------------------------------------------------------------------------------ chain
def test_chain_built_and_verified(tmp_path):
    c = _case(tmp_path)
    for i in range(20):
        c.audit("tag.add", actor="SI Rao", target=str(i), detail={"tag": "relevant", "i": i})
    c.db.commit()
    v = AC.verify(c.db)
    assert v["status"] == "ok" and v["pending"] == 0 and v["sealed"] == v["rows"] == 21
    assert v["checked"] == 21 and v["backfilled_through"] == 0
    # every row links to its predecessor; the first one to the case's genesis hash
    rows = c.db.execute("SELECT audit_id, prev_hash, row_hash, tool_version FROM audit_chain ORDER BY audit_id").fetchall()
    assert rows[0][1] == AC.genesis(c.info()["audit_chain_id"])
    assert all(rows[i][1] == rows[i - 1][2] for i in range(1, len(rows)))
    assert {r[3] for r in rows} == {TOOL_VERSION}
    # quick mode from a checkpoint agrees
    AC.open_check(c.db_path, force=True)
    assert AC.verify(c.db, mode="quick")["status"] == "ok"
    c.close()


@pytest.mark.parametrize("tamper", ["modify_detail", "modify_actor", "modify_time", "delete_row", "delete_both",
                                    "insert_out_of_order", "rewrite_hash", "chain_id"])
def test_tamper_detected(tmp_path, tamper):
    c = _case(tmp_path)
    for i in range(10):
        c.audit("item.view", actor="A", target=str(i), detail={"i": i})
    c.db.commit()
    c.close()
    con = sqlite3.connect(os.path.join(c.path, "case.db"))
    if tamper == "modify_detail":
        con.execute("UPDATE audit SET detail=? WHERE id=5", (json.dumps({"i": 99}),))
    elif tamper == "modify_actor":
        con.execute("UPDATE audit SET actor='B' WHERE id=3")
    elif tamper == "modify_time":
        con.execute("UPDATE audit SET at=at+1 WHERE id=7")
    elif tamper == "delete_row":
        con.execute("DELETE FROM audit WHERE id=4")
    elif tamper == "delete_both":
        con.execute("DELETE FROM audit WHERE id=4")
        con.execute("DELETE FROM audit_chain WHERE audit_id=4")
    elif tamper == "insert_out_of_order":
        con.execute("DELETE FROM audit WHERE id=6")
        con.execute("DELETE FROM audit_chain WHERE audit_id=6")
        con.execute("INSERT INTO audit(id, at, actor, action) VALUES (6, ?, 'X', 'forged')", (time.time(),))
    elif tamper == "rewrite_hash":   # change a row AND recompute its own hash: the next link breaks
        r = con.execute("SELECT a.id, a.at, a.actor, a.action, a.target, a.detail, c.prev_hash, c.sealed_at, "
                        "c.tool_version FROM audit a JOIN audit_chain c ON c.audit_id=a.id WHERE a.id=5").fetchone()
        con.execute("UPDATE audit SET actor='forger' WHERE id=5")
        h = AC.row_hash(r[0], r[1], "forger", r[3], r[4], r[5], r[7], r[8], r[6])
        con.execute("UPDATE audit_chain SET row_hash=? WHERE audit_id=5", (h,))
    elif tamper == "chain_id":
        con.execute("UPDATE case_info SET value='0000' WHERE key='audit_chain_id'")
    con.commit()
    v = AC.verify(con, mode="full")
    con.close()
    assert v["status"] == "broken", tamper
    assert v["breaks"]


def test_open_check_flags_and_records_break(tmp_path):
    c = _case(tmp_path)
    c.audit("x", detail={"a": 1})
    c.db.commit()
    path, dbp = c.path, c.db_path
    c.close()
    con = sqlite3.connect(dbp)
    con.execute("UPDATE audit SET detail='{\"a\":2}' WHERE action='x'")
    con.commit()
    con.close()
    res = AC.open_check(dbp, force=True)
    assert res["status"] == "broken"
    c = Case(path)
    fl = AC.flags(c.db)
    assert "audit_chain" in fl and "row content changed" in fl["audit_chain"]["summary"]
    acts = [r[0] for r in c.db.execute("SELECT action FROM audit ORDER BY id")]
    assert acts[-1] == "integrity.audit_chain_broken"
    # the record of the break is itself sealed, the earlier break stays visible; a second check adds nothing new
    n = len(acts)
    AC.open_check(dbp, force=True)
    assert c.db.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == n
    c.close()


def test_backfill_of_legacy_case(tmp_path):
    c = _case(tmp_path)
    c.close()
    con = sqlite3.connect(c.db_path)       # simulate a case written by a version without chaining
    con.execute("DELETE FROM audit_chain")
    for k in ("audit_chain_id", "audit_chain_started_at", "audit_chain_backfilled_through", "audit_chain_checkpoint"):
        con.execute("DELETE FROM case_info WHERE key=?", (k,))
    con.executemany("INSERT INTO audit(at, actor, action) VALUES (?,?,?)", [(time.time(), "old", "search")] * 5)
    con.commit()
    con.close()
    AC.open_check(c.db_path, force=True)
    c = Case(c.path)
    info = c.info()
    assert int(info["audit_chain_backfilled_through"]) == 6
    assert "chained retroactively" in info["audit_chain_note"]
    last = c.db.execute("SELECT action, detail FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    assert last[0] == "audit.chain_started" and json.loads(last[1])["backfilled_rows"] == 6
    v = AC.verify(c.db)
    assert v["status"] == "ok" and v["pending"] == 0 and v["sealed"] == 7
    c.close()


def test_audit_writer_thread_seals(tmp_path):
    c = _case(tmp_path)
    path, cid = c.path, c.id
    c.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        st = cl.app.state.ca
        for i in range(30):
            st.audit(path, "item.view", "A", i, {"i": i})
        st.audit_flush()
        con = sqlite3.connect(os.path.join(path, "case.db"))
        v = AC.verify(con)
        con.close()
        assert v["status"] == "ok" and v["pending"] == 0 and v["sealed"] >= 31
        r = cl.get(f"/api/cases/{cid}/integrity/status").json()
        assert r["flags"] == {} and r["chain_started_at"]


# ------------------------------------------------------------------------------------------------ manifest / integrity
def test_manifest_anchors_and_incremental_pack_hashes(tmp_path):
    c = _case(tmp_path)
    c.cas.put_bytes(b"alpha" * 1000)
    c.db.commit()
    c.write_manifest()
    m1 = json.load(open(os.path.join(c.path, "manifest.json")))
    assert m1["tool_version"] == TOOL_VERSION and m1["build"]["semver"] == V.__version__
    assert m1["audit_chain"]["head_hash"] and m1["audit_chain"]["head_id"]
    (pack, ph), = m1["pack_hashes"].items()
    data = open(os.path.join(c.path, "store", pack), "rb").read()
    assert ph["segments"] == [[0, len(data), hashlib.sha256(data).hexdigest()]]
    c.cas.put_bytes(b"bravo" * 1000)
    c.db.commit()
    c.write_manifest()
    m2 = json.load(open(os.path.join(c.path, "manifest.json")))
    segs = m2["pack_hashes"][pack]["segments"]
    assert len(segs) == 2 and segs[0] == ph["segments"][0] and segs[1][0] == len(data)
    data2 = open(os.path.join(c.path, "store", pack), "rb").read()
    assert segs[1][2] == hashlib.sha256(data2[len(data):]).hexdigest()
    c.close()


def test_integrity_endpoint_detects_and_flags(tmp_path):
    c = _case(tmp_path)
    sha = c.cas.put_bytes(b"evidence bytes " * 500, ext="txt")
    c.db.commit()
    c.write_manifest()
    path, cid = c.path, c.id
    c.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        r = cl.get(f"/api/cases/{cid}/integrity?full=1").json()
        assert r["status"] in ("ok", "warn"), r
        names = {x["name"]: x["status"] for x in r["checks"]}
        assert names["audit_chain"] == "ok" and names["cas"] == "ok" and names["manifest"] == "ok"
        assert set(names) == {"schema", "audit_chain", "cas", "manifest", "evidence"}
        head = r["anchor"]
        ok = cl.get(f"/api/cases/{cid}/integrity", params={"anchor_id": head["head_id"],
                                                          "anchor_hash": head["head_hash"]}).json()
        assert ok["anchor_check"]["ok"] is True
        bad = cl.get(f"/api/cases/{cid}/integrity", params={"anchor_id": head["head_id"], "anchor_hash": "0" * 64}).json()
        assert bad["anchor_check"]["ok"] is False
        # flip one byte in the pack: CAS sample + manifest segment both fail, case is flagged, insight shown
        p = os.path.join(path, "store", "pack-00001.dat")
        b = bytearray(open(p, "rb").read())
        b[10] ^= 0xFF
        open(p, "wb").write(bytes(b))
        r = cl.get(f"/api/cases/{cid}/integrity?full=1").json()
        names = {x["name"]: x["status"] for x in r["checks"]}
        assert r["status"] == "fail" and names["cas"] == "fail" and names["manifest"] == "fail"
        assert {"cas", "manifest"} <= set(r["flags"])
        st = cl.get(f"/api/cases/{cid}/integrity/status").json()
        assert "cas" in st["flags"]
        ins = cl.get(f"/api/cases/{cid}/overview").json()["insights"]
        assert any(i["title"] == "Case integrity problem detected" for i in ins)
        cl.app.state.ca.audit_flush()
    con = sqlite3.connect(os.path.join(path, "case.db"))
    acts = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "integrity.cas_broken" in acts and "integrity.check" in acts
    assert AC.verify(con)["status"] == "ok"
    con.close()
    assert sha


# ------------------------------------------------------------------------------------------------ certificate
def _docx_text(data: bytes) -> str:
    d = Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts += [cell.text for cell in row.cells]
    return "\n".join(parts)


@pytest.fixture()
def processed(tmp_path):
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "ledger.txt").write_text("Payment to DE89 3704 0044 0532 0130 00 approved", encoding="utf-8")
    (ev / "docs.zip").write_bytes(_zip({"inner/a.txt": b"alpha member", "b.txt": b"bravo member"}))
    c = Case.create(str(tmp_path / "ws"), "Cert Case", examiner="SI Rao")
    c.set_info("case_number", "FIR 123/2026")
    c.db.commit()
    ev_id, job = add_evidence(c, str(ev), "Seized laptop", "Accused 1", {"workers": 0, "ocr": False}, "SI Rao")
    path = c.path
    c.close()
    run_job(path, job)
    return path


def _zip(members: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in members.items():
            z.writestr(k, v)
    return b.getvalue()


def test_certificate_content(processed):
    exp = os.path.join(processed, "exports")
    os.makedirs(exp, exist_ok=True)
    open(os.path.join(exp, "export-1.zip"), "wb").write(b"PK fake export")
    cid = os.path.basename(processed)[:-5]
    with TestClient(create_app(os.path.dirname(processed))) as cl:
        r = cl.post(f"/api/cases/{cid}/court/certificate", json={"formats": ["docx", "pdf"]})
        assert r.status_code == 200, r.text
        res = r.json()
        files = {f["format"]: f for f in res["files"]}
        assert set(files) == {"csv", "docx", "pdf"}
        docx = open(os.path.join(exp, files["docx"]["file"]), "rb").read()
        assert hashlib.sha256(docx).hexdigest() == files["docx"]["sha256"]
        t = _docx_text(docx)
        con = sqlite3.connect(os.path.join(processed, "case.db"))
        man = con.execute("SELECT manifest_sha256 FROM evidence").fetchone()[0]
        con.close()
        for needle in ("DRAFT TEMPLATE", "NOT A CERTIFICATE", "does not certify anything", "legal counsel",
                       "Bharatiya Sakshya Adhiniyam, 2023", "PART A", "PART B", "Cert Case", "FIR 123/2026",
                       "Seized laptop", man, f"Case Analyser {TOOL_VERSION}", "SHA-256", "export-1.zip",
                       hashlib.sha256(b"PK fake export").hexdigest(), "Make & model", "IMEI", "Signature",
                       "Time (IST", files["csv"]["sha256"], "Insert here the statement of Part A"):
            assert needle in t, needle
        pdf = PdfReader(io.BytesIO(open(os.path.join(exp, files["pdf"]["file"]), "rb").read()))
        pt = "\n".join(p.extract_text() for p in pdf.pages)
        assert "DRAFT TEMPLATE" in pt and "PART B" in pt
        csv_t = open(os.path.join(exp, files["csv"]["file"]), encoding="utf-8-sig").read()
        assert "ledger.txt" in csv_t and hashlib.sha256(
            "Payment to DE89 3704 0044 0532 0130 00 approved".encode()).hexdigest() in csv_t
        lst = cl.get(f"/api/cases/{cid}/court/files").json()["items"]
        assert {f["file"] for f in lst} == {f["file"] for f in res["files"]}
        d = cl.get(f"/api/cases/{cid}/court/files/{files['pdf']['file']}")
        assert d.status_code == 200 and d.content[:4] == b"%PDF"
        open(os.path.join(exp, files["pdf"]["file"]), "ab").write(b"x")       # changed after generation
        assert cl.get(f"/api/cases/{cid}/court/files/{files['pdf']['file']}").status_code == 409
        assert cl.get(f"/api/cases/{cid}/court/files/..%2Fcase.db").status_code == 404
    con = sqlite3.connect(os.path.join(processed, "case.db"))
    row = con.execute("SELECT detail FROM audit WHERE action='court.certificate'").fetchone()
    con.close()
    d = json.loads(row[0])
    assert d["tool_version"] == TOOL_VERSION and len(d["files"]) == 3 and d["audit_chain_head"]["head_hash"]


# ------------------------------------------------------------------------------------------------ validation
def _engine():
    spec = importlib.util.spec_from_file_location("ca_validation_engine_t", os.path.join(ROOT, "validation", "engine.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_validation_runner_small_subset(tmp_path):
    eng = _engine()
    ds = tmp_path / "ds"
    ds.mkdir()
    txt = "Transfer to DE89 3704 0044 0532 0130 00 for the blue gaskets".encode()
    (ds / "note.txt").write_bytes(txt)
    msg = email.message.EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "a@example.test", "b@example.test", "invoice"
    msg["Message-ID"], msg["Date"] = "<m1@example.test>", "Mon, 01 Jan 2024 10:00:00 +0000"
    msg.set_content("see the attached invoice; blue gaskets")
    att = b"INVOICE 42 blue gaskets"
    msg.add_attachment(att, maintype="text", subtype="plain", filename="invoice.txt")
    zdata = _zip({"mail/one.eml": msg.as_bytes(), "x.txt": b"member text"})
    (ds / "bundle.zip").write_bytes(zdata)
    gt = {"files": {"note.txt": hashlib.sha256(txt).hexdigest(), "bundle.zip": hashlib.sha256(zdata).hexdigest()},
          "nested": [hashlib.sha256(b"member text").hexdigest(), hashlib.sha256(att).hexdigest(),
                     hashlib.sha256(msg.as_bytes()).hexdigest()],
          "entities": {"iban": ["DE89370400440532013000"]}, "emails": 1,
          "keywords": ["blue gaskets"], "keyword_hits": {"blue gaskets": [3, 3]}}
    out = tmp_path / "out"
    rep = eng.run(str(out), suites=("corpus", "determinism", "integrity"), corpus_only="synthetic/docs/ledger",
                  dataset={"path": str(ds), "label": "small", "ground_truth": gt}, workers=1)
    res = {c["id"]: c["result"] for c in rep["test_cases"]}
    assert rep["summary"]["verdict"] == "PASS", [c for c in rep["test_cases"] if c["result"] == "FAIL"]
    for k in ("DS-01", "DS-03", "DS-04-iban", "DS-05", "DS-09", "DT-01", "DT-03", "IN-01", "IN-02", "IN-04"):
        assert res.get(k) == "PASS", (k, res)
    assert any(k.startswith("FC-") for k in res)
    assert res["DT-10"] == "INFO"
    files = {f["format"]: f for f in rep["files"]}
    j = json.load(open(out / files["json"]["file"], encoding="utf-8"))
    assert j["tool"]["version"] == TOOL_VERSION and j["environment"]["python"]
    assert any(p["record_sha256"] for p in j["environment"]["packages"])
    assert j["known_limitations"] and j["sign_off"]["approved_by"] is None
    pdf = PdfReader(str(out / files["pdf"]["file"]))
    text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Validation Report" in text and "Sign-off" in text and TOOL_VERSION in text


def test_demo_ground_truth_is_well_formed():
    gt = json.load(open(os.path.join(ROOT, "validation", "datasets", "demo", "ground_truth.json"), encoding="utf-8"))
    assert gt["emails"]["count"] > 0 and gt["category_counts"] and gt["keyword_hits"]
    assert set(gt["entities"]) >= {"iban", "card"}
    assert "reviewed_by" in gt


# ------------------------------------------------------------------------------------------------ version
def test_version_single_source_and_propagation(tmp_path):
    from analyser.core import case as case_mod
    assert TOOL_VERSION == V.TOOL_VERSION == V.full_version() == case_mod.TOOL_VERSION
    assert TOOL_VERSION.split("+")[0] == V.__version__
    import re
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", V.__version__)
    from analyser.features.report_render import model as report_model
    assert report_model.TOOL_VERSION == TOOL_VERSION
    c = _case(tmp_path)
    assert c.info()["tool_version"] == TOOL_VERSION
    assert json.load(open(os.path.join(c.path, "manifest.json")))["tool_version"] == TOOL_VERSION
    assert c.db.execute("SELECT tool_version FROM audit_chain").fetchone()[0] == TOOL_VERSION
    cid = c.id
    c.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        assert cl.get("/api/health").json()["version"] == TOOL_VERSION
        v = cl.get("/api/version").json()
        assert v["full_version"] == TOOL_VERSION and v["semver"] == V.__version__
        assert cl.get(f"/api/cases/{cid}/integrity").json()["tool_version"] == TOOL_VERSION
    # installer/build.sh reads the same single source
    sh = open(os.path.join(ROOT, "installer", "build.sh"), encoding="utf-8").read()
    assert "analyser/core/version.py" in sh


def test_build_info_file_overrides(tmp_path, monkeypatch):
    p = tmp_path / "_build_info.json"
    p.write_text(json.dumps({"git_sha": "abcdef123456", "git_dirty": False, "build_date": "2026-12-20T10:00:00Z"}))
    monkeypatch.setattr(V, "BUILD_INFO_FILE", str(p))
    monkeypatch.setattr(V, "_ROOT", str(tmp_path))          # no .git here
    monkeypatch.delenv("CA_BUILD_SHA", raising=False)
    V.build_info.cache_clear()
    try:
        assert V.full_version() == f"{V.__version__}+abcdef123456"
        assert V.describe()["source"] == "build-info"
    finally:
        V.build_info.cache_clear()


# ------------------------------------------------------------------------------------------------ release / docs
def test_update_channel_stable_uses_tags_api_after_pin_check():
    s = open(os.path.join(ROOT, "windows", "update.ps1"), encoding="utf-8").read()
    assert "https://api.github.com/repos/" in s and "/tags?per_page=100" in s
    assert "ls-remote --tags" in s                                    # fallback without the API
    assert r"'^v(\d+)\.(\d+)\.(\d+)$'" in s                            # only plain release tags
    assert s.index("pinned.txt") < s.index("$channel = Read-Channel") < s.index("Get-RemoteSha $repo $ref")


def test_validation_documents_present(tmp_path):
    d = os.path.join(ROOT, "docs", "validation")
    for n in ("validation-plan", "known-limitations", "user-manual", "sop", "third-party-components",
              "release-policy", "section63-notes"):
        assert os.path.isfile(os.path.join(d, n + ".md")), n
    rel = open(os.path.join(ROOT, "docs", "RELEASE.md"), encoding="utf-8").read()
    assert "v1.0.0" in rel and "signtool" in rel and "SHA256SUMS" in rel and "stable" in rel
    notes = open(os.path.join(d, "section63-notes.md"), encoding="utf-8").read()
    assert "not reproduced" in notes and "legal counsel" in notes
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        names = {x["name"] for x in cl.get("/api/court/docs").json()["items"]}
        assert {"validation-plan", "section63-notes", "RELEASE"} <= names
        assert "Acceptance criteria" in cl.get("/api/court/docs/validation-plan").text
        assert cl.get("/api/court/docs/..%2F..%2FREADME").status_code == 404


def test_validation_job_via_api(tmp_path):
    c = _case(tmp_path)
    cid, path = c.id, c.path
    c.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        r = cl.post(f"/api/cases/{cid}/court/validation", json={"suites": ["integrity"]})
        assert r.status_code == 200, r.text
        job = r.json()["job_id"]
        for _ in range(300):
            runs = cl.get(f"/api/cases/{cid}/court/validation").json()
            run = next(x for x in runs["items"] if x["id"] == job)
            if run["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert run["status"] == "done", run
        assert run["result"]["verdict"] == "INCOMPLETE" and run["result"]["counts"] == {"SKIP": 1}
        files = cl.get(f"/api/cases/{cid}/court/files").json()["items"]
        assert {f["kind"] for f in files} == {"validation"} and len(files) == 2
        pdf = next(f for f in files if f["file"].endswith(".pdf"))
        assert cl.get(f"/api/cases/{cid}/court/files/{pdf['file']}").content[:4] == b"%PDF"


# ------------------------------------------------------------------------------------------------ portable copies
def test_portable_copy_starts_new_chain_bound_to_source(processed, tmp_path):
    cid = os.path.basename(processed)[:-5]
    out = tmp_path / "out"
    out.mkdir()
    with TestClient(create_app(os.path.dirname(processed))) as cl:
        cl.post(f"/api/cases/{cid}/tags", json={"name": "relevant"})
        src_head = cl.get(f"/api/cases/{cid}/integrity").json()["anchor"]
        job = cl.post(f"/api/cases/{cid}/portable", json={"scope": "all", "name": "Copy", "dest_dir": str(out)}).json()
        for _ in range(300):
            j = next(x for x in cl.get(f"/api/cases/{cid}/jobs").json() if x["id"] == job["job_id"])
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert j["status"] == "done", j
        res = j["result"] if isinstance(j["result"], dict) else json.loads(j["result"])
    target = res["path"]
    con = sqlite3.connect(os.path.join(target, "case.db"))
    src_rec = json.loads(con.execute("SELECT value FROM case_info WHERE key='audit_chain_source'").fetchone()[0])
    assert src_rec["case_id"] == cid and src_rec["head_hash"] and src_rec["head_id"] >= src_head["head_id"]
    assert src_rec["verification"] == "ok"
    v = AC.verify(con)
    assert v["status"] == "ok" and v["pending"] == 0 and v["derived_from"]["case_id"] == cid
    first = con.execute("SELECT prev_hash FROM audit_chain ORDER BY audit_id LIMIT 1").fetchone()[0]
    chain_id = con.execute("SELECT value FROM case_info WHERE key='audit_chain_id'").fetchone()[0]
    assert first == AC.genesis(chain_id, src_rec["head_hash"])
    started = con.execute("SELECT detail FROM audit WHERE action='audit.chain_started'").fetchone()
    assert json.loads(started[0])["derived_from"]["head_hash"] == src_rec["head_hash"]
    # the source chain head is the anchor: it must still be part of the source chain
    scon = sqlite3.connect(os.path.join(processed, "case.db"))
    assert AC.check_anchor(scon, src_rec["head_id"], src_rec["head_hash"])["ok"]
    scon.close()
    # changing the recorded source head breaks the copy's chain at its genesis
    con.execute("UPDATE case_info SET value=? WHERE key='audit_chain_source'",
                (json.dumps(dict(src_rec, head_hash="0" * 64), sort_keys=True),))
    assert AC.verify(con)["status"] == "broken"
    con.close()
    from analyser.features import portable as PT
    m = json.load(open(os.path.join(target, PT.MANIFEST_NAME), encoding="utf-8"))
    assert m["source"]["audit_chain"]["head_hash"] == src_rec["head_hash"] and m["source"]["case_id"] == cid
    assert m["audit_chain"]["chain_id"] == chain_id


def test_report_statement_and_report_model(tmp_path):
    c = _case(tmp_path)
    c.audit("x")
    c.db.commit()
    st = AC.report_statement(c.db, time.time() + 1)
    head = AC.anchor(c.db)
    assert st["status"] == "ok" and st["head_hash"] == head["head_hash"]
    assert "verified" in st["text"] and head["head_hash"] in st["text"]
    from analyser.features.report_render import build_model, normalise_settings
    m = build_model(c, normalise_settings({"title": "R", "formats": ["html"]}), 1, time.time(), "SI Rao", None)
    assert "Audit log SHA-256 hash chain verified" in json.dumps(m, ensure_ascii=False)
    c.db.execute("UPDATE audit SET actor='zz' WHERE action='x'")
    assert "no audit row recorded" in AC.report_statement(c.db, 0)["text"]
    assert "BROKEN" in AC.report_statement(c.db)["text"]
    c.close()


def test_certificate_pdf_renders_devanagari():
    from analyser.features.certificate_render import render
    doc = {"meta": {"title": "t", "footer": "f"}, "blocks": [
        {"t": "title", "text": "मामला संख्या 12"}, {"t": "kv", "rows": [["नाम", "राम कुमार", True]]},
        {"t": "blank", "label": "हस्ताक्षर"}, {"t": "choices", "label": "स्रोत", "options": ["मोबाइल", "Cloud"]}]}
    r = PdfReader(io.BytesIO(render(doc, "pdf")))
    text = "\n".join(p.extract_text() for p in r.pages)
    assert "मामला" in text and "राम कुमार" in text and "मोबाइल" in text
    fonts = {f.get_object()["/BaseFont"] for p in r.pages for f in p["/Resources"]["/Font"].values()}
    assert any("NotoSansDevanagari" in f for f in fonts)
