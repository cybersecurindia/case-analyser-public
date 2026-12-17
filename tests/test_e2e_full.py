"""Full end-to-end: demo dataset -> case (real CLI ingest processes) -> examine through the API.

Covers OCR of scanned documents, mail-store expansion (mbox without extension, mboxrd, zip->mbox,
7z->zip->mbox), optional RAR/PST/OST fixtures in tests/fixtures/containers/, self-containment
(source deleted after ingest) and search latency.

    pytest -q -m slow tests/test_e2e_full.py        (~1-3 min)
"""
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "containers")
PASSWORD = "Harbour2024!"
FOLDERS = [("Custodian_A_Ravi_Mehta", "Ravi Mehta"), ("Custodian_B_Laura_Finch", "Laura Finch"),
           ("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Seized_USB_Drive", "Ravi Mehta")]
CONTAINER_EXTS = (".rar", ".pst", ".ost")

pytestmark = pytest.mark.slow

ingest = pytest.importorskip("analyser.ingest")


def ocr_available() -> bool:
    try:
        from analyser.extract import ocr
        if hasattr(ocr, "available_engines"):
            return bool(ocr.available_engines())
    except Exception:  # noqa: BLE001
        pass
    return shutil.which("tesseract") is not None


def hindi_ocr_available() -> bool:
    try:
        from analyser.extract import ocr
        info = ocr.tesseract_info() if hasattr(ocr, "tesseract_info") else None
        if info:
            return "hin" in (info.get("langs") or info.get("languages") or [])
    except Exception:  # noqa: BLE001
        pass
    exe = shutil.which("tesseract")
    if not exe:
        return False
    out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True).stdout
    return "hin" in out.split()


def container_fixtures() -> list[str]:
    """Third-party RAR / PST / OST (+ misc) sample files placed by the containers work, if any."""
    if not os.path.isdir(FIXTURES):
        return []
    out = []
    for r, _, fs in os.walk(FIXTURES):
        out += [os.path.join(r, f) for f in fs if not f.lower().endswith((".md", ".txt"))]
    return sorted(out)


def cli(*args, timeout=900):
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=timeout)
    assert p.returncode == 0, f"analyser {' '.join(args)} failed:\n{p.stdout[-3000:]}\n{p.stderr[-5000:]}"
    return p.stdout, time.time() - t0


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("e2e")
    src, ws = base / "demo_data", base / "cases"
    timings = {}
    t0 = time.time()
    from demo.make_demo_data import generate
    generate(str(src))
    timings["generate"] = time.time() - t0
    out, timings["create"] = cli("create-case", "--workspace", str(ws), "--name", "Operation Silver Harbour",
                                 "--examiner", "QA")
    case_id = out.strip().splitlines()[-1].strip()
    folders = [(str(src / f), c) for f, c in FOLDERS]
    fx = container_fixtures()
    if fx:
        fxdir = src / "Container_Fixtures"
        shutil.copytree(FIXTURES, fxdir)
        folders.append((str(fxdir), "Fixtures"))
    api_folders = [x for x in folders if x[1] == "Sam Okoro"]   # phone: via API with picture OCR enabled
    for path, cust in folders:
        if (path, cust) in api_folders:
            continue
        _, dt = cli("ingest", "--workspace", str(ws), "--case", case_id, "--path", path,
                    "--custodian", cust, "--password", PASSWORD, "--password", "password")
        timings["ingest(cli) " + os.path.basename(path)] = dt
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    with TestClient(create_app(str(ws))) as client:
        for path, cust in api_folders:
            t0 = time.time()
            r = client.post(f"/api/cases/{case_id}/evidence", json={
                "path": path, "label": os.path.basename(path), "custodian": cust,
                "options": {"passwords": [PASSWORD], "ocr_images": True}})
            assert r.status_code == 200, r.text
            job, end = r.json()["job_id"], time.time() + 900
            while time.time() < end:
                j = client.get(f"/api/cases/{case_id}/jobs/{job}").json()
                if j["status"] in ("done", "failed", "cancelled"):
                    break
                time.sleep(0.25)
            assert j["status"] == "done", j
            timings["ingest(api) " + os.path.basename(path)] = time.time() - t0
        shutil.rmtree(src)  # self-contained: the source must not be needed any more
        db = sqlite3.connect(os.path.join(str(ws), case_id + ".case", "case.db"))
        db.row_factory = sqlite3.Row
        yield {"client": client, "c": case_id, "db": db, "timings": timings, "fixtures": fx}
        db.close()
    print("\nE2E timings (s):", json.dumps({k: round(v, 1) for k, v in timings.items()}))


def search(env, q, **kw):
    r = env["client"].post(f"/api/cases/{env['c']}/search", json={"q": q, "page_size": 200, **kw})
    assert r.status_code == 200, (q, r.status_code, r.text[:500])
    return r.json()


def names(res) -> set[str]:
    return {i["name"] for i in res["items"]}


def one(env, sql, *p):
    r = env["db"].execute(sql, p).fetchone()
    assert r is not None, (sql, p)
    return r


def children(env, iid):
    return env["db"].execute("SELECT * FROM items WHERE parent_id=? ORDER BY name", (iid,)).fetchall()


# ------------------------------------------------------------------ totals
def test_ingest_completed_and_totals_sane(env):
    db = env["db"]
    st = [r[0] for r in db.execute("SELECT status FROM evidence")]
    assert st and all(s == "done" for s in st), st
    ov = env["client"].get(f"/api/cases/{env['c']}/overview").json()
    t = ov["totals"]
    assert 380 <= t["items"] <= 5000, t   # non-folder items (files + nested members)
    assert t["emails"] >= 240, t           # ~230 baseline + 11 new messages in mail stores
    assert t["duplicates"] >= 50, t
    assert t["folders"] >= 60, t
    errs = db.execute("SELECT vpath, status_detail FROM items WHERE status='error'").fetchall()
    assert not errs, [tuple(e) for e in errs]
    assert one(env, "SELECT status FROM items WHERE name='old_backup_2023.7z'")[0] == "encrypted"
    assert one(env, "SELECT status FROM items WHERE name='transfer_batch_0521.zip'")[0] == "corrupt"
    assert one(env, "SELECT ext_mismatch FROM items WHERE name='scan_0042.jpg'")[0] == 1


# ------------------------------------------------------------------ OCR
needs_ocr = pytest.mark.skipif(not ocr_available(), reason="no OCR engine installed")


@needs_ocr
def test_scanned_bill_of_lading_found_by_container_number(env):
    res = search(env, "AULU5188300")
    assert "BL_AURL2403117_surrendered_scan.pdf" in names(res), sorted(names(res))
    assert "BL_AURL2403117_surrendered_scan.pdf" in names(search(env, "RLS88412"))


@needs_ocr
@pytest.mark.parametrize("q,expected", [
    ('"exam moved to my shift"', "scan_note_0313.pdf"),                         # "handwritten" note
    ('"review limit"', "Payment_approval_BRC-2024-019_signed.pdf"),             # scanned page of mixed PDF
    ('"Payment approval request"', "Payment_approval_BRC-2024-019_signed.pdf"),  # text page of mixed PDF
    ('"sort code" 0377', "cash_deposit_slips_2024-03.tif"),                     # page 2 of multipage TIFF
    ('"tea money tonight"', "Screenshot_20240314-061602.png"),                  # phone screenshot
])
def test_ocr_text_searchable(env, q, expected):
    assert expected in names(search(env, q)), q


@needs_ocr
def test_multipage_tiff_all_pages_ocrd(env):
    txt = env["client"].get(f"/api/cases/{env['c']}/items/"
                            f"{one(env, 'SELECT id FROM items WHERE name=?', 'cash_deposit_slips_2024-03.tif')[0]}/text")
    assert txt.status_code == 200
    body = txt.text
    for br in ("0412", "0377", "0519"):
        assert br in body, f"TIFF page with branch {br} not OCR'd"


@pytest.mark.skipif(not hindi_ocr_available(), reason="no Hindi OCR language data")
def test_hindi_scan(env):
    assert "hisaab_mai_2024_scan.pdf" in names(search(env, "बिटकॉइन"))
    lang = one(env, "SELECT lang FROM items WHERE name='hisaab_mai_2024_scan.pdf'")[0]
    assert lang == "hi", lang
    assert "hisaab_mai_2024_scan.pdf" in names(search(env, "lang:hi"))
    res = env["client"].post(f"/api/cases/{env['c']}/search", json={"q": "lang:hi has:ocr", "page_size": 200})
    assert res.status_code == 200, f"'has:ocr' not supported by the query language: {res.text[:200]}"
    assert "hisaab_mai_2024_scan.pdf" in names(res.json())


# ------------------------------------------------------------------ mail stores & nesting chains
def _msgs(env, parent_vpath_like):
    par = one(env, "SELECT * FROM items WHERE vpath LIKE ?", parent_vpath_like)
    return par, [c for c in children(env, par["id"]) if c["name"].lower().endswith(".eml")]


def test_thunderbird_mbox_without_extension(env):
    par, msgs = _msgs(env, "%/Mail/Local Folders/Inbox")
    assert par["is_container"] == 1, dict(par)
    assert len(msgs) == 5, [m["name"] for m in msgs]
    m = msgs[0]
    assert m["vpath"].startswith(par["vpath"] + "!/") and m["archive_depth"] == 1
    assert m["family_id"] == m["id"]
    assert one(env, "SELECT is_container FROM items WHERE vpath LIKE ?", "%/Local Folders/Inbox.msf")[0] == 0
    hits = search(env, '"OTC trade confirmation"')["items"]
    assert any(i["vpath"].startswith(par["vpath"] + "!/") for i in hits), [i["vpath"] for i in hits]


def test_mboxrd_unescaped(env):
    par, msgs = _msgs(env, "%/Mail/Private/laura_home.mboxrd")
    assert len(msgs) == 2, [m["name"] for m in msgs]
    first = [m for m in msgs if "your bonus" in m["name"] and not m["name"].startswith("0002")][0]
    body = env["client"].get(f"/api/cases/{env['c']}/items/{first['id']}/content").content
    assert b"\n>From the April lot" in body, body[-400:]     # '>>From' -> '>From' (one level only)
    assert b"\n>>From" not in body


def test_zip_mbox_chain(env):
    mb = one(env, "SELECT * FROM items WHERE vpath LIKE ?", "%/Mail/Archive/mail_backup_2024-04.zip!/ops_shared.mbox")
    assert mb["archive_depth"] == 1 and mb["is_container"] == 1
    msgs = children(env, mb["id"])
    assert len(msgs) == 2
    assert msgs[0]["vpath"] == mb["vpath"] + "!/0001 Booking NGFU2206145 confirmed.eml", msgs[0]["vpath"]
    assert all(m["archive_depth"] == 2 for m in msgs)
    assert msgs[0]["id"] in {i["id"] for i in search(env, "NGFU2206145")["items"]}


def test_7z_zip_mbox_chain(env):
    mb = one(env, "SELECT * FROM items WHERE vpath LIKE ?",
             "%/Backups/mail_export.7z!/mail_export.zip!/mailboxes/ops_private.mbox")
    assert mb["archive_depth"] == 2 and mb["is_container"] == 1
    msgs = [c for c in children(env, mb["id"]) if c["name"].endswith(".eml")]
    assert len(msgs) == 2 and msgs[0]["name"] == "0001 gate rota May.eml", [m["name"] for m in msgs]
    assert all(m["archive_depth"] == 3 and m["family_id"] == m["id"] for m in msgs)
    hit = search(env, '"G is on nights"')
    assert any(i["vpath"].startswith(mb["vpath"] + "!/") for i in hit["items"]), hit["items"]
    # e-mail metadata extracted for nested messages
    e = one(env, "SELECT * FROM emails WHERE item_id=?", msgs[0]["id"])
    assert "gate rota" in (e["subject"] or "")


# ------------------------------------------------------------------ RAR / PST / OST fixtures
def _fx_item(env, rel):
    return env["db"].execute("SELECT * FROM items WHERE vpath LIKE ? AND archive_depth=0",
                             ("%:/" + rel,)).fetchone()


def _members(env, it) -> int:
    return env["db"].execute("SELECT COUNT(*) FROM items WHERE vpath LIKE ?", (it["vpath"] + "!/%",)).fetchone()[0]


def _emails_under(env, it) -> int:
    return env["db"].execute("SELECT COUNT(*) FROM emails e JOIN items i ON i.id=e.item_id WHERE i.vpath LIKE ?",
                             (it["vpath"] + "!/%",)).fetchone()[0]


EXPAND = ["rar/rar3-subdirs.rar", "rar/rar5-subdirs.rar", "rar/rar3-solid.rar", "rar/rar5-solid.rar",
          "rar/rar3-vols.part1.rar", "rar/rar5-vols.part1.rar", "rar/rar3-old.rar",
          "rar/rar3-comment-psw.rar", "rar/rar5-psw.rar", "rar/rar3-comment-hpsw.rar", "rar/rar5-hpsw.rar",
          "pst/dist-list.pst", "pst/passworded.pst", "pst/example-2013.ost.xz", "pst/pstextractortest.ost.xz",
          "misc/sample.iso.xz", "misc/sample.wim", "misc/sample.arj", "misc/sample.cab"]


def test_container_fixtures_expanded(env):
    """RAR (solid, multi-volume, encrypted with password 'password'), PST, OST (inside .xz), misc formats."""
    if not env["fixtures"]:
        pytest.skip("no fixtures in tests/fixtures/containers/")
    problems = []
    for rel in EXPAND:
        if not os.path.exists(os.path.join(FIXTURES, *rel.split("/"))):
            continue
        it = _fx_item(env, rel)
        if it is None:
            problems.append(f"{rel}: not ingested")
            continue
        n = _members(env, it)
        if it["status"] != "ok" or n == 0:
            problems.append(f"{rel}: status={it['status']} ({it['status_detail']}) members={n}")
    # continuation volumes must not be reported as errors/corrupt nor expanded twice
    for rel in ("rar/rar3-vols.part2.rar", "rar/rar3-vols.part3.rar", "rar/rar5-vols.part2.rar",
                "rar/rar5-vols.part3.rar", "rar/rar3-old.r00", "rar/rar3-old.r01"):
        it = _fx_item(env, rel)
        if it is not None and it["status"] in ("error", "corrupt"):
            problems.append(f"{rel}: continuation volume flagged {it['status']} ({it['status_detail']})")
    # OST with mail: messages + attachments extracted through .xz -> .ost -> messages
    it = _fx_item(env, "pst/pstextractortest.ost.xz")
    if it is not None:
        ne = _emails_under(env, it)
        if ne == 0:
            problems.append("pstextractortest.ost.xz: no e-mail messages extracted")
        att = env["db"].execute("SELECT COUNT(*) FROM items WHERE vpath LIKE ? AND ext IN ('jpg','pdf','txt')",
                                (it["vpath"] + "!/%.eml!/%",)).fetchone()[0]
        if att == 0:
            problems.append("pstextractortest.ost.xz: no attachments (jpg/pdf/txt) under the messages")
    assert not problems, "\n".join(problems)


# ------------------------------------------------------------------ self-contained + speed
def test_serves_content_after_source_deleted(env):
    rows = env["db"].execute(
        "SELECT id, name, sha256 FROM items WHERE is_dir=0 AND sha256 IS NOT NULL AND name IN "
        "('BL_AURL2403117_surrendered_scan.pdf','true_ledger_2024.xlsx','Kestrel_price_list_Q4-2023.pdf',"
        "'cash_deposit_slips_2024-03.tif','0001 gate rota May.eml')").fetchall()
    assert len(rows) >= 4, [r["name"] for r in rows]
    for r in rows:
        resp = env["client"].get(f"/api/cases/{env['c']}/items/{r['id']}/content")
        assert resp.status_code == 200, (r["name"], resp.status_code)
        assert hashlib.sha256(resp.content).hexdigest() == r["sha256"], r["name"]


def test_search_latency_under_one_second(env):
    qs = ['"spare parts"', "AULU5188300", 'NEAR("spare parts" shipment, 10)', "cat:Email after:2024-03-01",
          '"tea money" OR "blue gaskets"', "माल", "ext:pdf", "in:archive"]
    worst = 0.0
    for q in qs:
        search(env, q)  # warm
        t0 = time.perf_counter()
        res = search(env, q)
        dt = time.perf_counter() - t0
        worst = max(worst, dt)
        assert dt < 1.0, (q, dt)
        assert res["total"] > 0, q
    env["timings"]["worst search"] = worst
