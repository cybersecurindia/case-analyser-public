"""Duplicate-source warning, "new items only" ingest, re-process an evidence, re-run newer parsers, listed-only
image content read through the locator, custom-artifact bundle export to the workers
(analyser/ingest/reprocess.py, analyser/ingest/job.py, analyser/api/content.py, analyser/api/routes/process.py)."""
from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import sqlite3
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api import content as cm
from analyser.api.app import create_app
from analyser.api.routes import cases as cases_routes
from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import job as jobmod
from analyser.ingest import reprocess as rp

ACTIVITY = json.dumps([
    {"header": "Search", "title": "Searched for harbour walrus ferry", "time": "2024-01-02T03:04:05.000Z",
     "products": ["Search"]},
    {"header": "Search", "title": "Searched for courier timetable", "time": "2024-01-03T03:04:05.000Z",
     "products": ["Search"]},
])

EML = ("From: Ravi Mehta <ravi@example.com>\r\nTo: Laura Finch <laura@example.com>\r\nSubject: Ferry plan\r\n"
       "Date: Tue, 02 Jan 2024 10:00:00 +0000\r\nMessage-ID: <m1@example.com>\r\nMIME-Version: 1.0\r\n"
       "Content-Type: multipart/mixed; boundary=XX\r\n\r\n--XX\r\nContent-Type: text/plain\r\n\r\n"
       "Meet at the pier, call +91 98765 43210. walrus\r\n--XX\r\nContent-Type: text/plain\r\n"
       "Content-Disposition: attachment; filename=\"list.txt\"\r\n\r\nattachment walrus list\r\n--XX--\r\n")


def _zip(members: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in members.items():
            z.writestr(zipfile.ZipInfo(k, date_time=(2024, 1, 2, 3, 4, 6)), v)
    return b.getvalue()


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _case(tmp_path, name="Reprocess Case"):
    case = Case.create(str(tmp_path / "ws"), name, examiner="tester")
    return case


def _ingest(cp, path, label, options=None):
    case = Case(cp)
    ev, job = add_evidence(case, str(path), label, "Ravi", {"workers": 0, **(options or {})}, "tester")
    case.close()
    run_job(cp, job)
    return ev, job


def _run(cp, job_ids):
    for j in job_ids if isinstance(job_ids, list) else [job_ids]:
        run_job(cp, j)


# ======================================================================
# duplicate-source detection
# ======================================================================
def test_duplicate_folder_identical_same_files_overlap(tmp_path):
    a = tmp_path / "TakeoutMay"
    (a / "Mail").mkdir(parents=True)
    for i in range(20):
        (a / "Mail" / f"m{i}.txt").write_text(f"message {i}", encoding="utf-8")
    case = _case(tmp_path)
    cp = case.path
    case.close()
    ev, _ = _ingest(cp, a, "Takeout May")
    con = _con(cp)
    fp = con.execute("SELECT * FROM evidence_fingerprint WHERE evidence_id=?", (ev,)).fetchone()
    assert fp["kind"] == "folder" and fp["files"] == 20
    # identical copy (copy2 keeps mtimes)
    b = tmp_path / "copy"
    shutil.copytree(a, b)
    r = rp.check_duplicate(con, str(b), "folder")
    assert r["duplicate"] and r["matches"][0]["match"] == "identical" and r["matches"][0]["evidence_id"] == ev
    assert "same 20 files" in r["matches"][0]["text"]
    # same names and sizes, different dates
    c = tmp_path / "touched"
    shutil.copytree(a, c)
    for p in (c / "Mail").iterdir():
        os.utime(p, (1_600_000_000, 1_600_000_000))
    r = rp.check_duplicate(con, str(c), "folder")
    assert r["matches"][0]["match"] == "same_files"
    # incremental export: 20 old + 5 new files
    d = tmp_path / "TakeoutJune"
    shutil.copytree(a, d)
    for i in range(20, 25):
        (d / "Mail" / f"m{i}.txt").write_text(f"message {i}", encoding="utf-8")
    r = rp.check_duplicate(con, str(d), "folder")
    m = r["matches"][0]
    assert m["match"] == "overlap" and m["overlap_files"] == 20 and m["checked"] == 25
    # unrelated folder
    e = tmp_path / "other"
    e.mkdir()
    (e / "x.txt").write_text("unrelated", encoding="utf-8")
    assert not rp.check_duplicate(con, str(e), "folder")["duplicate"]
    # same path again
    r = rp.check_duplicate(con, str(a), "folder")
    assert {x["match"] for x in r["matches"]} >= {"identical"}
    con.close()


def test_duplicate_fingerprint_from_items_for_older_cases(tmp_path):
    a = tmp_path / "src"
    a.mkdir()
    (a / "one.txt").write_text("one", encoding="utf-8")
    cp = _case(tmp_path).path
    ev, _ = _ingest(cp, a, "Src")
    con = _con(cp)
    con.execute("DELETE FROM evidence_fingerprint")
    con.commit()
    b = tmp_path / "copy"
    shutil.copytree(a, b)
    r = rp.check_duplicate(con, str(b), "folder")
    assert r["matches"][0]["match"] == "identical"
    con.close()


FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")
E01 = os.path.join(FIX, "synth_mbr.E01")


def _real_engine_ok() -> bool:
    try:
        import analyser.image as m
        return os.path.isfile(E01) and m.capabilities().get("ewf", {}).get("available", False)
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _real_engine_ok(), reason="analyser.image / libewf or fixture not available")
def test_duplicate_image_fixture(tmp_path):
    from analyser.ingest import image_ingest as ii
    ii.set_engine(None)
    case = _case(tmp_path)
    cp = case.path
    ev, _job = add_evidence(case, E01, "Synth", None, {"workers": 0}, None, kind="image")
    case.close()
    con = _con(cp)
    fp = con.execute("SELECT * FROM evidence_fingerprint WHERE evidence_id=?", (ev,)).fetchone()
    assert fp["kind"] == "image" and fp["method"] == "acquisition_hash" and "md5=" in fp["loose"]
    r = rp.check_duplicate(con, E01, "image")
    assert r["matches"][0]["match"] == "identical" and "acquisition" in r["matches"][0]["text"]
    # the raw image of the same media: no stored hash, but the same first/last MiB and size
    raw = tmp_path / "synth_mbr.raw"
    with gzip.open(os.path.join(FIX, "synth_mbr.raw.gz"), "rb") as f, open(raw, "wb") as o:
        shutil.copyfileobj(f, o)
    r = rp.check_duplicate(con, str(raw), "image")
    assert r["fingerprint"]["method"] == "head_tail"
    assert r["matches"] and r["matches"][0]["match"] == "identical" and "first and last" in r["matches"][0]["text"]
    con.close()


# ======================================================================
# new items only
# ======================================================================
def test_new_only_skips_present_and_reconciles(tmp_path):
    a = tmp_path / "may"
    a.mkdir()
    (a / "a.txt").write_text("alpha content", encoding="utf-8")
    (a / "b.txt").write_text("beta content", encoding="utf-8")
    b = tmp_path / "june"
    b.mkdir()
    (b / "a.txt").write_text("alpha content", encoding="utf-8")             # already present (top level)
    (b / "c.txt").write_text("gamma content new", encoding="utf-8")         # new
    (b / "bundle.zip").write_bytes(_zip({"old/b.txt": b"beta content", "new/m.txt": b"brand new member"}))
    cp = _case(tmp_path).path
    _ingest(cp, a, "May")
    ev2, job2 = _ingest(cp, b, "June", {"mode": "new_only"})
    con = _con(cp)
    names = {r["vpath"] for r in con.execute("SELECT vpath FROM items WHERE evidence_id=? AND is_dir=0", (ev2,))}
    assert names == {f"ev{ev2}:/c.txt", f"ev{ev2}:/bundle.zip", f"ev{ev2}:/bundle.zip!/new/m.txt"}
    ap = {r["vpath"]: r for r in con.execute("SELECT * FROM evidence_already_present WHERE evidence_id=?", (ev2,))}
    assert set(ap) == {f"ev{ev2}:/a.txt", f"ev{ev2}:/bundle.zip!/old/b.txt"}
    assert ap[f"ev{ev2}:/a.txt"]["existing_item_id"] is not None and ap[f"ev{ev2}:/a.txt"]["archive_depth"] == 0
    res = json.loads(con.execute("SELECT result FROM jobs WHERE id=?", (job2,)).fetchone()[0])
    assert res["already_present"] == 2 and res["mode"] == "new_only"
    con.close()
    # exception report reconciliation: files found at scan = items + already present; balanced
    from analyser.features import exceptions as ex
    case = Case(cp)
    try:
        s = ex.compute(case)["summary"]
    finally:
        case.close()
    e2 = next(e for e in s["evidence"] if e["evidence_id"] == ev2)
    assert e2["already_present"]["top"] == 1 and e2["already_present"]["nested"] == 1
    assert e2["balanced"], [c for c in e2["checks"] if not c["ok"]]
    assert any("already present" in c["check"] for c in e2["checks"])
    rows = ex.recon_table(e2)["rows"]
    assert any(r[0].startswith("Already present") for r in rows)
    # dashboard status
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        st = cl.get(f"/api/cases/{cid}/process/status").json()
        ev = next(e for e in st["evidence"] if e["id"] == ev2)
        assert ev["mode"] == "new_only" and ev["already_present"]["count"] == 2


# ======================================================================
# re-process an evidence
# ======================================================================
def _rich_folder(root):
    root.mkdir(parents=True)
    (root / "notes.txt").write_text("Contact ravi@example.com about the walrus shipment.", encoding="utf-8")
    (root / "ferry.eml").write_text(EML, encoding="utf-8")
    (root / "Takeout" / "My Activity" / "Search").mkdir(parents=True)
    (root / "Takeout" / "My Activity" / "Search" / "MyActivity.json").write_text(ACTIVITY, encoding="utf-8")
    (root / "pack.zip").write_bytes(_zip({"inner.txt": b"zipped walrus note"}))


def _snapshot(con, ev):
    items = [tuple(r) for r in con.execute(
        "SELECT id, vpath, parent_id, family_id, is_container, sha256, status, text_len FROM items "
        "WHERE evidence_id=? ORDER BY id", (ev,))]
    text = {r[0]: r[1] for r in con.execute("SELECT rowid, content FROM fts_items")}
    arts = [tuple(r) for r in con.execute("SELECT id, item_id, type, title, ts, data FROM artifacts ORDER BY id")]
    ents = sorted(tuple(r) for r in con.execute("SELECT entity_id, item_id, count FROM entity_hits"))
    kws = sorted(tuple(r) for r in con.execute("SELECT keyword_id, item_id, count FROM keyword_hits"))
    comms = sorted(tuple(r) for r in con.execute("SELECT item_id, artifact_id, sender, recipient FROM comms"))
    emails = sorted(tuple(r) for r in con.execute("SELECT item_id, subject, attachment_count, thread_id FROM emails"))
    return {"items": items, "text": text, "arts": arts, "ents": ents, "kws": kws, "comms": comms, "emails": emails}


def test_reprocess_keeps_ids_findings_tags_coding_and_is_idempotent(tmp_path):
    src = tmp_path / "ev"
    _rich_folder(src)
    case = _case(tmp_path)
    cp = case.path
    case.db.execute("INSERT INTO keyword_lists(id, name, created_at) VALUES (1, 'kw', ?)", (time.time(),))
    case.db.execute("INSERT INTO keywords(list_id, term) VALUES (1, 'walrus')")
    case.db.commit()
    case.close()
    ev, _ = _ingest(cp, src, "Laptop")
    con = _con(cp)
    before = _snapshot(con, ev)
    notes = con.execute("SELECT id FROM items WHERE name='notes.txt'").fetchone()[0]
    act = con.execute("SELECT id FROM items WHERE name='MyActivity.json'").fetchone()[0]
    art = con.execute("SELECT id FROM artifacts WHERE item_id=? ORDER BY id LIMIT 1", (act,)).fetchone()
    assert art is not None, "takeout parser produced no artifacts"
    art = art[0]
    assert before["kws"] and before["ents"] and before["emails"]
    now = time.time()
    con.execute("INSERT INTO tags(id, name) VALUES (1, 'Relevant')")
    con.execute("INSERT INTO item_tags(item_id, tag_id, at) VALUES (?, 1, ?)", (notes, now))
    con.execute("INSERT INTO findings(title, target_kind, item_id, artifact_id, provenance, created_at) "
                "VALUES ('search', 'artifact', ?, ?, '{}', ?)", (act, art, now))
    con.execute("INSERT INTO review_fields(key, label, kind, created_at) VALUES ('rel', 'Relevance', 'single', ?)",
                (now,))
    con.execute("INSERT INTO review_coding(item_id, field_id, value, updated_at) VALUES (?, 1, '\"Responsive\"', ?)",
                (notes, now))
    # stale / foreign derived data the re-process must replace
    con.execute("UPDATE fts_items SET content='stale text' WHERE rowid=?", (notes,))
    con.execute("DELETE FROM entity_hits WHERE item_id=?", (notes,))
    con.execute("DELETE FROM keyword_hits WHERE item_id=?", (notes,))
    con.execute("INSERT INTO artifacts(item_id, type, category, title, data) VALUES (?, 'log.event', 'Log', 'bogus', '{}')",
                (notes,))
    con.commit()
    con.close()

    case = Case(cp)
    jobs = rp.create_reprocess_job(case, ev, "all", {"ocr": False}, "tester")
    case.close()
    assert len(jobs) == 1
    _run(cp, jobs[0]["job_id"])
    con = _con(cp)
    j = con.execute("SELECT status, result FROM jobs WHERE id=?", (jobs[0]["job_id"],)).fetchone()
    assert j["status"] == "done", j["result"]
    res = json.loads(j["result"])["reprocess"]
    assert res["reanalysed"] >= 4 and res["containers_skipped"] == 1 and res["artifacts_removed"] == 1
    after = _snapshot(con, ev)
    assert after["items"] == before["items"]           # same ids, vpaths, families, hashes
    assert after["text"][notes] == before["text"][notes] and "walrus" in after["text"][notes]
    assert [a[0] for a in after["arts"]] == [a[0] for a in before["arts"]]   # bogus removed, others kept ids
    assert after["ents"] == before["ents"] and after["kws"] == before["kws"]
    assert after["comms"] == before["comms"] and after["emails"] == before["emails"]
    assert con.execute("SELECT COUNT(*) FROM item_tags WHERE item_id=?", (notes,)).fetchone()[0] == 1
    assert con.execute("SELECT artifact_id FROM findings").fetchone()[0] == art
    assert con.execute("SELECT value FROM review_coding WHERE item_id=?", (notes,)).fetchone()[0] == '"Responsive"'
    meta = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (notes,)).fetchone()[0])
    assert meta["reprocess_history"][-1]["job_id"] == jobs[0]["job_id"]
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'process.reprocess%'")]
    assert "process.reprocess.request" in acts and "process.reprocess" in acts
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()
    # idempotent: a second run changes nothing but the history
    case = Case(cp)
    jobs2 = rp.create_reprocess_job(case, ev, "all", None, "tester")
    case.close()
    _run(cp, jobs2[0]["job_id"])
    con = _con(cp)
    again = _snapshot(con, ev)
    assert again == after
    meta = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (notes,)).fetchone()[0])
    assert len(meta["reprocess_history"]) == 2
    con.close()


def test_reprocess_problems_delegates_to_retry_and_api(tmp_path, monkeypatch):
    src = tmp_path / "ev"
    src.mkdir()
    (src / "many.zip").write_bytes(_zip({f"m/f{i}.txt": f"member {i}".encode() for i in range(6)}))
    cp = _case(tmp_path).path
    ev, _ = _ingest(cp, src, "Laptop", {"max_members": 3})
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    from analyser.api.routes import process as proc
    monkeypatch.setattr(proc, "spawn_ingest", lambda case_path, job_id: None)
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        r = cl.post(f"/api/cases/{cid}/evidence/{ev}/reprocess", json={"scope": "problems",
                                                                      "options": {"max_members": 100}})
        assert r.status_code == 200, r.text
        jid = r.json()["jobs"][0]["job_id"]
        assert cl.post(f"/api/cases/{cid}/evidence/{ev}/reprocess", json={"scope": "bad"}).status_code == 400
        assert cl.post(f"/api/cases/{cid}/evidence/999/reprocess", json={"scope": "all"}).status_code == 404
        assert cl.post(f"/api/cases/{cid}/evidence/{ev}/reprocess",
                       json={"scope": "all", "options": {"nope": 1}}).status_code == 400
    con = _con(cp)
    assert json.loads(con.execute("SELECT params FROM jobs WHERE id=?", (jid,)).fetchone()[0])["retry"]
    con.close()
    _run(cp, jid)
    con = _con(cp)
    n = con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND vpath LIKE '%!/m/f%'", (ev,)).fetchone()[0]
    assert n == 6
    con.close()


# ======================================================================
# re-run newer parsers
# ======================================================================
def test_reparse_runs_requested_parsers_and_updates_version(tmp_path, monkeypatch):
    src = tmp_path / "ev"
    _rich_folder(src)
    cp = _case(tmp_path).path
    ev, _ = _ingest(cp, src, "Laptop")
    con = _con(cp)
    st = rp.parsers_status(con)
    assert st["up_to_date"] and st["case_version"] == rp.PARSERS_VERSION
    act = con.execute("SELECT id FROM items WHERE name='MyActivity.json'").fetchone()[0]
    notes = con.execute("SELECT id FROM items WHERE name='notes.txt'").fetchone()[0]
    n_art = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=?", (act,)).fetchone()[0]
    assert n_art >= 2
    # simulate a case processed before the Takeout parser existed
    con.execute("DELETE FROM fts_artifacts WHERE rowid IN (SELECT id FROM artifacts WHERE item_id=?)", (act,))
    con.execute("DELETE FROM artifacts WHERE item_id=?", (act,))
    con.execute("UPDATE case_info SET value='0' WHERE key='parsers_version'")
    con.commit()
    st = rp.parsers_status(con)
    assert not st["up_to_date"] and [p["parser"] for p in st["pending"]] == list(rp.PARSERS)
    con.close()
    called = []
    import analyser.features.pii as pii
    monkeypatch.setattr(pii, "rescan", lambda db, **kw: called.append("pii") or {"items": 0})
    case = Case(cp)
    job = rp.create_reparse_job(case, ["takeout"], None, "tester")
    case.close()
    _run(cp, job["job_id"])
    con = _con(cp)
    j = con.execute("SELECT status, result, message FROM jobs WHERE id=?", (job["job_id"],)).fetchone()
    assert j["status"] == "done", j["message"]
    assert con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=?", (act,)).fetchone()[0] == n_art
    assert not called                                               # only the requested parser ran
    m_notes = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (notes,)).fetchone()[0] or "{}")
    assert "reprocess_history" not in m_notes                       # non-Takeout items untouched
    m_act = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (act,)).fetchone()[0])
    assert m_act["reprocess_history"][-1]["scope"] == "parsers:takeout"
    st = rp.parsers_status(con)
    assert "takeout" not in [p["parser"] for p in st["pending"]] and st["case_version"] == 0
    con.close()
    # the rest of the pending parsers -> the case is up to date
    case = Case(cp)
    job = rp.create_reparse_job(case, None, None, "tester")
    case.close()
    assert "takeout" not in job["parsers"] and "pii" in job["parsers"]
    _run(cp, job["job_id"])
    con = _con(cp)
    j = con.execute("SELECT status, result, message FROM jobs WHERE id=?", (job["job_id"],)).fetchone()
    assert j["status"] == "done", j["message"]
    assert called == ["pii"]
    st = rp.parsers_status(con)
    assert st["up_to_date"] and st["case_version"] == rp.PARSERS_VERSION
    assert con.execute("SELECT COUNT(*) FROM audit WHERE action='process.reparse'").fetchone()[0] == 2
    con.close()


def test_reparse_api_and_status_banner(tmp_path, monkeypatch):
    src = tmp_path / "ev"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    cp = _case(tmp_path).path
    _ingest(cp, src, "A")
    con = _con(cp)
    con.execute("DELETE FROM case_info WHERE key='parsers_version'")    # older case
    con.commit()
    con.close()
    from analyser.api.routes import process as proc
    monkeypatch.setattr(proc, "spawn_ingest", lambda case_path, job_id: None)
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        st = cl.get(f"/api/cases/{cid}/process/status").json()
        assert st["parsers"]["up_to_date"] is False and st["parsers"]["case_version"] == 0
        assert cl.get(f"/api/cases/{cid}/parsers").json()["current"] == rp.PARSERS_VERSION
        assert cl.post(f"/api/cases/{cid}/reparse", json={"parsers": ["nope"]}).status_code == 400
        r = cl.post(f"/api/cases/{cid}/reparse", json={"parsers": ["fuzzy"]})
        assert r.status_code == 200 and r.json()["parsers"] == ["fuzzy"]
        d = cl.post(f"/api/cases/{cid}/process/check-duplicate", json={"path": str(src), "kind": "folder"}).json()
        assert d["duplicate"]
        d = cl.post("/api/process/check-duplicate", json={"path": str(src), "kind": "folder", "case": cid}).json()
        assert d["matches"][0]["match"] in ("identical", "same_path")


# ======================================================================
# listed-only image items read through the locator
# ======================================================================
def test_listed_only_content_read_via_locator(tmp_path):
    import test_image_ingest as tii
    from analyser.ingest import image_ingest as ii
    ii.set_engine(tii.FakeEngine)
    tii.FakeEngine.fail_once = set()
    tii.FakeEngine.opened = []
    try:
        cp, ev, _ = tii._ingest(tmp_path)
        con = _con(cp)
        r = con.execute("SELECT * FROM items WHERE name='kernel32.dll'").fetchone()
        assert json.loads(r["meta"])["processing"] == "listed_only" and not r["stored"]
        case = Case(cp, readonly=True)
        try:
            src = cm.locate(case, r)
            assert src[0] == "image"
            assert cm.read_range(case, src, 0, 100) == b"MZ fake dll"
            assert b"".join(cm.iter_range(cp, src, 3, 7)) == b"fake"
            info = cm.content_source(case, r)
            assert info["source"] == "image" and info["label"] == cm.IMAGE_LABEL
        finally:
            case.close()
        app = create_app(str(tmp_path / "ws"))
        with TestClient(app) as cl:
            cid = cl.get("/api/cases").json()[0]["id"]
            got = cl.get(f"/api/cases/{cid}/items/{r['id']}/content")
            assert got.status_code == 200 and got.content == b"MZ fake dll"
            assert cl.get(f"/api/cases/{cid}/items/{r['id']}/content-source").json()["label"] == cm.IMAGE_LABEL
            # image disconnected -> clear 404
            img = con.execute("SELECT image_path FROM evidence_image").fetchone()[0]
            os.rename(img, img + ".moved")
            got = cl.get(f"/api/cases/{cid}/items/{r['id']}/content")
            assert got.status_code == 404 and "image is not available" in got.json()["detail"]
            assert cl.get(f"/api/cases/{cid}/items/{r['id']}/content-source").json()["available"] is False
        con.close()
    finally:
        ii.set_engine(None)


# ======================================================================
# custom-artifact bundle exported to the ingest workers
# ======================================================================
def test_custom_bundle_exported_before_workers(tmp_path, monkeypatch):
    import analyser.features.custom_artifacts as ca
    seen = []
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"definitions": []}', encoding="utf-8")
    monkeypatch.setattr(ca, "export_active_bundle", lambda case_path: str(bundle))
    orig = jobmod.process_task
    monkeypatch.setattr(jobmod, "process_task",
                        lambda task: seen.append(os.environ.get("ANALYSER_CUSTOM_ARTIFACTS")) or orig(task))
    src = tmp_path / "ev"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    cp = _case(tmp_path).path
    _ingest(cp, src, "A")
    assert seen and all(s == str(bundle) for s in seen)
    assert "ANALYSER_CUSTOM_ARTIFACTS" not in os.environ          # cleared after the job
    # no enabled definitions -> no variable for the workers
    monkeypatch.setattr(ca, "export_active_bundle", lambda case_path: None)
    os.environ["ANALYSER_CUSTOM_ARTIFACTS"] = "/stale/path.json"
    seen.clear()
    src2 = tmp_path / "ev2"
    src2.mkdir()
    (src2 / "b.txt").write_text("world", encoding="utf-8")
    _ingest(cp, src2, "B")
    assert seen and all(s is None for s in seen)
