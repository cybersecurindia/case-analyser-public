"""Processing speed (analyser/ingest/speed.py, deep.py, analyser/core/accel.py, analyser/features/speed.py):
two-phase processing equals a single-phase run, resumable phase 2, per-stage profile, estimates, GPU detection."""
from __future__ import annotations

import glob
import io
import json
import os
import sqlite3
import zipfile

import pytest
from PIL import Image, ImageDraw, ImageFont

from analyser.core import accel
from analyser.core.case import Case
from analyser.extract import ocr
from analyser.ingest import add_evidence, run_job
from analyser.ingest import speed

HAVE_TESS = any(e["name"] == "tesseract" for e in ocr.available_engines())

EML = ("From: Ravi Mehta <ravi@example.com>\r\nTo: Laura Finch <laura@example.com>\r\nSubject: Ferry plan\r\n"
       "Date: Tue, 02 Jan 2024 10:00:00 +0000\r\nMessage-ID: <m1@example.com>\r\nMIME-Version: 1.0\r\n"
       "Content-Type: text/plain\r\n\r\nMeet at the pier, call +91 98765 43210. walrus\r\n")


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.setenv("ANALYSER_GPU", "off")


def _font(size):
    for pat in ("**/DejaVuSans.ttf", "**/LiberationSans-Regular.ttf", "**/arial.ttf"):
        for r in ("/usr/share/fonts", r"C:\Windows\Fonts"):
            hits = glob.glob(os.path.join(r, pat), recursive=True)
            if hits:
                return ImageFont.truetype(hits[0], size)
    return ImageFont.load_default(size=size)


def _page(text):
    im = Image.new("L", (1200, 900), 255)
    ImageDraw.Draw(im).text((80, 200), text, font=_font(64), fill=0)
    return im


def _corpus(root):
    root.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    _page("Ledger kilimanjaro payments").save(buf, format="PDF", resolution=150)
    (root / "scan.pdf").write_bytes(buf.getvalue())
    buf = io.BytesIO()
    _page("Invoice zanzibar harbour").convert("1").save(buf, format="TIFF")
    (root / "fax.tif").write_bytes(buf.getvalue())
    (root / "mail.eml").write_text(EML, encoding="utf-8")
    # a long document: the marker word lies beyond phase 1's 1,000,000 indexed characters
    (root / "long.txt").write_text(("filler words about shipping. " * 36000) + " quetzalmarker at the end\n",
                                   encoding="utf-8")
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("inner/note.txt", "walrus note inside the archive, ravi@example.com")
        z.writestr("inner/scan2.pdf", (root / "scan.pdf").read_bytes())
    (root / "bundle.zip").write_bytes(zb.getvalue())
    (root / "notes.txt").write_text("plain note, harbour walrus +91 98765 43210", encoding="utf-8")


def _ingest(tmp_path, name, src, options):
    case = Case.create(str(tmp_path / name), name, examiner="tester")
    cp = case.path
    case.db.execute("INSERT INTO keyword_lists(id, name, created_at) VALUES (1, 'L', 0)")
    case.db.execute("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (1,'quetzalmarker',0,0)")
    case.db.execute("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (1,'kilimanjaro',0,0)")
    case.db.commit()
    ev, job = add_evidence(case, str(src), "EV", "Ravi", {"workers": 0, **options}, "tester")
    case.close()
    run_job(cp, job)
    return cp, ev


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _canon(cp) -> dict:
    """Everything an examiner sees, keyed by stable values (vpath) - not by audit/job rows."""
    con = _con(cp)
    vp = {r[0]: r[1] for r in con.execute("SELECT id, vpath FROM items")}
    out = {}
    cols = [r[1] for r in con.execute("PRAGMA table_info(items)")]
    # Not compared (they differ between ANY two runs, single-phase too): the source files' last-access time (the OS
    # updates it when a file is read) and the OCR duration recorded in the metadata (meta.ocr.secs).
    secs = {}
    items = []
    for r in con.execute("SELECT * FROM items"):
        d = {c: r[c] for c in cols if c != "atime"}
        m = json.loads(d["meta"]) if d["meta"] else None
        if isinstance(m, dict) and isinstance(m.get("ocr"), dict) and "secs" in m["ocr"]:
            secs[r["id"]] = str(m["ocr"].pop("secs"))
            d["meta"] = json.dumps(m, sort_keys=True)
        items.append(tuple(d.items()))
    out["items"] = sorted(items)

    def _fts_meta(rid, meta):
        s = secs.get(rid)
        return (" " + (meta or "") + " ").replace(f" {s} ", " ", 1).strip() if s else meta
    out["fts"] = sorted((vp[r[0]], r[1], r[2], _fts_meta(r[0], r[3])) for r in con.execute(
        "SELECT rowid, name, content, meta FROM fts_items"))
    out["artifacts"] = sorted((vp[r[0]], r[1], r[2], r[3], r[4], r[5], r[6]) for r in con.execute(
        "SELECT item_id, type, category, ts, title, data, locator FROM artifacts"))
    out["emails"] = sorted(tuple(r) for r in con.execute("SELECT * FROM emails"))
    out["entities"] = sorted((vp[r[0]], r[1], r[2], r[3]) for r in con.execute(
        "SELECT h.item_id, e.type, e.value, h.count FROM entity_hits h JOIN entities e ON e.id=h.entity_id"))
    out["keyword_hits"] = sorted((vp[r[0]], r[1], r[2], r[3]) for r in con.execute(
        "SELECT h.item_id, k.term, h.count, h.snippet FROM keyword_hits h JOIN keywords k ON k.id=h.keyword_id"))
    out["comms"] = sorted((vp[r[0]], r[1], r[2], r[3], r[4]) for r in con.execute(
        "SELECT item_id, channel, sender, recipient, ts FROM comms"))
    out["evidence"] = [tuple(r) for r in con.execute(
        "SELECT status, item_count, total_bytes, manifest_sha256 FROM evidence ORDER BY id")]
    con.close()
    return out


def test_two_phase_equals_single_phase(tmp_path):
    src = tmp_path / "src"
    _corpus(src)
    cp1, _ = _ingest(tmp_path, "single", src, {})
    cp2, ev2 = _ingest(tmp_path, "two", src, {"two_phase": True})
    con = _con(cp2)
    jobs = con.execute("SELECT id, status, params, result FROM jobs ORDER BY id").fetchall()
    assert [j["status"] for j in jobs] == ["done", "done"]
    assert json.loads(jobs[1]["params"])["deep"]["deferred"]["ocr"] is True
    r2 = json.loads(jobs[1]["result"])
    assert r2["two_phase"]["phase"] == 2 and r2["deep"]["reanalysed"] >= 3     # scan.pdf, fax.tif, zip pdf, long.txt
    st = con.execute("SELECT status FROM deep_state WHERE evidence_id=?", (ev2,)).fetchone()[0]
    assert st == "done"
    assert con.execute("SELECT COUNT(*) FROM deep_items").fetchone()[0] == 0
    assert any(a[0] == "ingest.phase2.done" for a in con.execute("SELECT action FROM audit"))
    con.close()
    a, b = _canon(cp1), _canon(cp2)
    for k in a:
        assert a[k] == b[k], k
    if HAVE_TESS:   # the OCR text really is there (and only arrived in phase 2)
        con = _con(cp2)
        assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'kilimanjaro'").fetchone()[0] >= 1
        con.close()


def test_phase1_state_before_phase2(tmp_path, monkeypatch):
    """Stop after phase 1: OCR and the tail of long documents are pending, visible per item; resume completes."""
    src = tmp_path / "src"
    _corpus(src)
    case = Case.create(str(tmp_path / "p1"), "p1", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, str(src), "EV", "Ravi", {"workers": 0, "two_phase": True}, "tester")
    case.close()
    from analyser.ingest import job as jobmod
    monkeypatch.setattr(jobmod, "_next_queued", lambda _cp: None)     # do not drain the queue: phase 1 only
    run_job(cp, job)
    con = _con(cp)
    s = speed.deep_status(con)
    assert s["incomplete"] and s["items_pending"] >= 3
    reasons = dict(con.execute("SELECT i.name, d.reason FROM deep_items d JOIN items i ON i.id=d.item_id").fetchall())
    assert reasons.get("long.txt") == "full_text" and reasons.get("fax.tif") == "ocr" and reasons.get("scan.pdf") == "ocr"
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'quetzalmarker'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'walrus'").fetchone()[0] >= 2
    iid = con.execute("SELECT id FROM items WHERE name='long.txt'").fetchone()[0]
    assert speed.item_pending(con, iid) == "full_text"
    deep_job = con.execute("SELECT id FROM jobs WHERE status='queued'").fetchone()[0]
    con.close()
    run_job(cp, deep_job)
    con = _con(cp)
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'quetzalmarker'").fetchone()[0] == 1
    assert speed.deep_status(con)["incomplete"] is False
    assert speed.item_pending(con, iid) is None
    con.close()


def test_resume_after_cancel(tmp_path, monkeypatch):
    src = tmp_path / "src"
    _corpus(src)
    case = Case.create(str(tmp_path / "rs"), "rs", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, str(src), "EV", "Ravi", {"workers": 0, "two_phase": True}, "tester")
    case.close()
    from analyser.ingest import job as jobmod
    monkeypatch.setattr(jobmod, "_next_queued", lambda _cp: None)
    run_job(cp, job)
    con = _con(cp)
    deep_job = con.execute("SELECT id FROM jobs WHERE status='queued'").fetchone()[0]
    con.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (deep_job,))
    con.commit()
    con.close()
    run_job(cp, deep_job)                      # cancelled before it started: not run
    case = Case(cp)
    assert speed.deep_status(case.db)["evidence"][0]["status"] == "cancelled"
    from analyser.ingest.deep import resume_deep
    j2 = resume_deep(case, ev, "tester")
    case.close()
    run_job(cp, j2)
    con = _con(cp)
    assert con.execute("SELECT status FROM deep_state").fetchone()[0] == "done"
    assert con.execute("SELECT COUNT(*) FROM deep_items").fetchone()[0] == 0
    con.close()


def test_profile_and_estimate_recorded(tmp_path):
    src = tmp_path / "src"
    _corpus(src)
    cp, ev = _ingest(tmp_path, "prof", src, {})
    con = _con(cp)
    res = json.loads(con.execute("SELECT result FROM jobs ORDER BY id LIMIT 1").fetchone()[0])
    con.close()
    p = res["profile"]
    assert set(p["phases"]) >= {"scan", "process", "finalise"}
    assert {g["group"] for g in p["process_groups"]} >= {"pdf", "text", "email"}
    assert any(s["step"] == "dedup" for s in p["finalise_steps"])
    assert any(s["step"].startswith("hook:") for s in p["finalise_steps"])
    assert p["bottleneck"]["stage"] in p["phases"]
    assert p["device"]["setting"] == "off"
    est = res["estimate"]
    assert est["total"]["low"] <= est["total"]["likely"] <= est["total"]["high"]
    assert any("slowest stage" in line["msg"] for line in res["log"])
    stats = speed.load_stats()
    assert stats["runs"] and stats["runs"][-1]["job_id"] == 1


def test_estimate_ranges_and_calibration():
    c = speed.empty_counts()
    c["files"], c["bytes"] = 1000, 500 * 1048576
    c["groups"]["pdf"] = [200, 200 * 1048576]
    c["groups"]["text"] = [800, 300 * 1048576]
    st = {"version": 1, "ratios": {}, "group_cost": {}, "runs": []}
    e0 = speed.estimate(c, {"workers": 4}, st)
    assert not e0["calibrated"] and "not yet calibrated" in e0["text"]
    t = e0["total"]
    assert t["low"] < t["likely"] < t["high"] and t["high"] / t["low"] >= 3.5
    st["ratios"] = {"process": [2.0, 2.1, 1.9, 2.0], "scan": [1.0] * 4, "finalise": [1.0] * 4}
    e1 = speed.estimate(c, {"workers": 4}, st)
    assert e1["calibrated"]
    p0, p1 = e0["stages"]["process"], e1["stages"]["process"]
    assert abs(p1["likely"] / p0["likely"] - 2.0) < 0.05
    assert (p1["high"] - p1["low"]) / p1["likely"] < (p0["high"] - p0["low"]) / p0["likely"]
    e2 = speed.estimate(c, {"workers": 4, "transcribe": True, "ocr": True}, st)
    assert "deep:ocr" in e2["stages"]


def test_count_folder(tmp_path):
    _corpus(tmp_path / "src")
    c = speed.count_folder(str(tmp_path / "src"))
    assert c["files"] == 6 and c["groups"]["pdf"][0] == 1 and c["groups"]["archive"][0] == 1


def test_gpu_detection_and_setting(monkeypatch):
    d = accel.detect(refresh=True)
    assert "cuda_ctranslate2" in d and "onnx_providers" in d
    assert accel.device_for("ctranslate2") == ("cpu", "int8")          # ANALYSER_GPU=off (fixture)
    assert accel.ort_providers() == ["CPUExecutionProvider"]
    monkeypatch.setenv("ANALYSER_GPU", "auto")
    monkeypatch.setitem(accel._CACHE, "cuda_ctranslate2", True)
    monkeypatch.setitem(accel._CACHE, "cuda_onnx", True)
    assert accel.device_for("ctranslate2") == ("cuda", "float16")
    assert accel.ort_providers()[0] == "CUDAExecutionProvider"
    monkeypatch.delenv("ANALYSER_GPU")
    accel.set_setting("off")
    assert accel.setting() == "off" and accel.device_for()[0] == "cpu"
    accel.set_setting("auto")
    monkeypatch.setitem(accel._FALLBACK, "ctranslate2", "out of memory")
    assert accel.device_for()[0] == "cpu"
    assert accel.summary()["gpu_fallback"] == {"ctranslate2": "out of memory"}


def test_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    from analyser.api.routes import process as proc
    from analyser.ingest import job as jobmod
    src = tmp_path / "src"
    _corpus(src)
    case = Case.create(str(tmp_path / "ws"), "api", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, str(src), "EV", "Ravi", {"workers": 0, "two_phase": True}, "tester")
    case.close()
    monkeypatch.setattr(jobmod, "_next_queued", lambda _cp: None)
    run_job(cp, job)
    con = _con(cp)
    deep_job = con.execute("SELECT id FROM jobs WHERE status='queued'").fetchone()[0]
    con.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (deep_job,))
    con.commit()
    iid = con.execute("SELECT id FROM items WHERE name='long.txt'").fetchone()[0]
    con.close()
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    monkeypatch.setattr(proc, "spawn_ingest", lambda case_path, job_id: None)
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        s = cl.get(f"/api/cases/{cid}/deep/status").json()
        assert s["incomplete"] and s["evidence"][0]["status"] == "cancelled" and s["evidence"][0]["label"] == "EV"
        assert "still running" in s["message"]
        r = cl.post(f"/api/cases/{cid}/search", json={"q": "walrus"}).json()
        assert r["deep_pending"]["items"] >= 3
        it = cl.get(f"/api/cases/{cid}/deep/items/{iid}").json()
        assert it["pending"] and it["reason"] == "full_text" and "1,000,000" in it["text"]
        r = cl.post(f"/api/cases/{cid}/process/deep/{ev}/resume")
        assert r.status_code == 200, r.text
        jid = r.json()["job_id"]
        assert cl.post(f"/api/cases/{cid}/process/deep/{ev}/resume").status_code == 409   # already queued
        e = cl.post("/api/process/estimate", json={"path": str(src), "options": {"workers": 2}}).json()
        assert e["files"] == 6 and e["total"]["low"] <= e["total"]["high"] and e["counts"]["pdf"][0] == 1
        a = cl.get("/api/process/acceleration").json()
        assert a["setting"] == "off" and "onnx_providers" in a
        assert cl.put("/api/process/acceleration", json={"gpu": "bogus"}).status_code == 400
        assert cl.get("/api/process/throughput").status_code == 200
    run_job(cp, jid)
    con = _con(cp)
    assert speed.deep_status(con)["incomplete"] is False
    con.close()


def test_simhash_vectorised_equals_reference():
    from analyser.extract import simhash as sh
    texts = ["", "one", "two words", "the quick brown fox jumps over the lazy dog " * 50,
             "हिंदी पाठ के साथ mixed text 123 " * 20, "x " * 5000]
    for t in texts:
        toks = sh._WORD.findall(t.lower())
        if not toks:
            assert sh.simhash(t) is None
            continue
        shingles = toks if len(toks) < 3 else [" ".join(toks[i:i + 3]) for i in range(len(toks) - 2)]
        assert sh.simhash(t) == sh._simhash_py(shingles)


def test_schedule_heavy_first(tmp_path):
    from types import SimpleNamespace
    case = Case.create(str(tmp_path / "ws"), "s", examiner="t")
    case.db.execute("PRAGMA foreign_keys=OFF")
    ids = []
    for name, size in (("a.txt", 10), ("scan.tif", 2_000_000), ("b.txt", 10), ("big.pst", 900 * 1048576)):
        ids.append(case.db.execute("INSERT INTO items(evidence_id, vpath, name, size) VALUES (1,?,?,?)",
                                   (f"ev1:/{name}", name, size)).lastrowid)
    import collections
    jobs = [{"task": {"item_id": i, "name": n}} for i, n in zip(ids, ("a.txt", "scan.tif", "b.txt", "big.pst"))]
    ing = SimpleNamespace(pending=collections.deque(jobs), db=case.db, opts={"ocr": True})
    assert speed.schedule(ing) == 2
    assert [j["task"]["name"] for j in ing.pending] == ["big.pst", "scan.tif", "a.txt", "b.txt"]
    case.close()


def test_two_phase_disk_image_equals_single_phase(tmp_path):
    """Disk image evidence (fake image engine of tests/test_image_ingest.py): two-phase == single-phase."""
    import test_image_ingest as TI
    from analyser.ingest import image_ingest as ii
    ii.set_engine(TI.FakeEngine)
    TI.FakeEngine.fail_once = set()
    TI.FakeEngine.opened = []
    try:
        cp1, _, _ = TI._ingest(tmp_path / "a", {"image_profile": "full"})
        cp2, ev2, _ = TI._ingest(tmp_path / "b", {"image_profile": "full", "two_phase": True})
    finally:
        ii.set_engine(None)
    con = _con(cp2)
    assert con.execute("SELECT status FROM deep_state WHERE evidence_id=?", (ev2,)).fetchone()[0] in ("done",)
    con.close()
    a, b = _canon(cp1), _canon(cp2)
    for k in a:
        if k == "evidence":   # the image path differs between the two test folders
            continue
        assert a[k] == b[k], k
