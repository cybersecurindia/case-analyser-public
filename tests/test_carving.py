"""File carving (analyser/image/carve/, analyser/ingest/carve_ingest.py) and SQLite deleted-record recovery.

Sample files are generated (validation/image_validation.py: Pillow images, PDFs, OOXML/ZIP, OLE2, SQLite, EML);
the planted disk image is a copy of the synthetic fixture synth_mbr.raw with noise-filled free space (ground truth
written by the builder, never by the carver)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import shutil
import sqlite3

import pytest

from analyser.image.carve import carve_ranges, carve_volume, carvers, recover_sqlite_records
from analyser.image.carve.reader import Reader
from analyser.image.carve.scanner import make_pieces, merge_results
from validation import image_validation as iv

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture(scope="module")
def samples():
    s, deleted = iv.make_samples(7)
    s["big_zip.zip"] = iv.plain_zip_big(3)
    return s, deleted


def _carve_buf(buf: bytes, **opts):
    return carve_ranges(lambda o, n: buf[o:o + n], len(buf), [(0, len(buf))], opts)


def _embed(data: bytes, lead: int = 8192, tail: int = 40000, seed: int = 1) -> bytes:
    r = random.Random(seed)
    return r.randbytes(lead) + data + r.randbytes(tail)


EXPECT = {"photo.jpg": "jpeg", "diagram.png": "png", "anim.gif": "gif", "statement.pdf": "pdf", "revised.pdf": "pdf",
          "letter.docx": "docx", "accounts.xlsx": "xlsx", "bundle.zip": "zip", "legacy.doc": "doc",
          "chat.sqlite": "sqlite", "mail.eml": "eml", "big_photo.jpg": "jpeg", "big_zip.zip": "zip"}


# ------------------------------------------------------------------------------------------- carvers
@pytest.mark.parametrize("name", sorted(EXPECT))
def test_intact_file_recovered_byte_identical(samples, name):
    data = samples[0][name]
    rep = _carve_buf(_embed(data))
    files = rep["files"]
    assert len(files) == 1, files
    f = files[0]
    assert f["offset"] == 8192 and f["length"] == len(data) and f["sha256"] == _sha(data)
    assert f["validation"] == "valid" and f["type"] == EXPECT[name], f
    assert f["method"] and "name" not in f        # never an original file name


@pytest.mark.parametrize("name", ["big_photo.jpg", "big_zip.zip", "statement.pdf", "diagram.png", "mail.eml",
                                  "chat.sqlite"])
@pytest.mark.parametrize("filler", ["noise", "zeros"])
def test_partially_overwritten_file_flagged_partial(samples, name, filler):
    data = samples[0][name]
    cut = (len(data) * 6 // 10) // 512 * 512
    tail = random.Random(5).randbytes(60000) if filler == "noise" else bytes(60000)
    buf = bytes(8192) + data[:cut] + tail
    files = _carve_buf(buf)["files"]
    f = next(x for x in files if x["offset"] == 8192)
    assert f["validation"] == "partial", f
    k = min(f["length"], cut)
    assert k >= cut // 2 and buf[8192:8192 + k] == data[:k]      # the intact original prefix is carved


def test_file_cut_by_a_later_file_ends_there(samples):
    big, png = samples[0]["big_photo.jpg"], samples[0]["diagram.png"]
    buf = bytearray(bytes(4096) + big + bytes(8192))
    buf[4096 + 16384:4096 + 16384 + len(png)] = png
    files = {f["offset"]: f for f in _carve_buf(bytes(buf))["files"]}
    assert files[4096]["validation"] == "partial" and files[4096]["length"] == 16384
    assert files[4096 + 16384]["sha256"] == _sha(png) and files[4096 + 16384]["validation"] == "valid"


def test_decoys_dropped_unless_keep_invalid():
    r = random.Random(9)
    buf = b"".join(sig + r.randbytes(4096 - len(sig)) for sig in iv.DECOYS) + r.randbytes(4096)
    rep = _carve_buf(buf)
    assert rep["files"] == [] and rep["stats"]["invalid_dropped"] >= 1
    kept = _carve_buf(buf, keep_invalid=True)["files"]
    assert kept and all(f["validation"] == "invalid" for f in kept)


def test_embedded_thumbnail_not_reported_separately(samples):
    inner = samples[0]["photo.jpg"]
    outer = samples[0]["big_photo.jpg"]
    # an APP1 segment carrying a complete JPEG (like an EXIF thumbnail), aligned inside the outer file
    pad = 512 - 6
    seg = b"\xff\xe1" + (len(inner) + pad + 2).to_bytes(2, "big") + bytes(pad) + inner
    data = outer[:2] + seg + outer[2:]
    assert (2 + 4 + pad) % 512 == 0
    files = _carve_buf(bytes(4096) + data + bytes(4096))["files"]
    assert [(f["offset"], f["length"]) for f in files] == [(4096, len(data))]


def test_unaligned_mode_and_alignment(samples):
    data = samples[0]["diagram.png"]
    buf = bytes(1000) + data + bytes(3000)
    assert _carve_buf(buf)["files"] == []                       # default: sector-aligned headers only
    files = _carve_buf(buf, alignment=1)["files"]
    assert len(files) == 1 and files[0]["offset"] == 1000 and files[0]["sha256"] == _sha(data)


def test_text_runs_optional_and_capped():
    text = ("The courier meets Ravi at the harbour on Friday with the ledger and the invoices. " * 200).encode()
    buf = bytes(4096) + text + bytes(4096)
    assert _carve_buf(buf)["files"] == []
    files = _carve_buf(buf, text=True)["files"]
    assert len(files) == 1 and files[0]["type"] == "text" and files[0]["length"] == len(text)
    capped = _carve_buf(buf, text=True, text_max=4096)["files"]
    assert capped[0]["length"] == 4096


def test_carve_type_selection(samples):
    buf = bytes(4096) + samples[0]["photo.jpg"] + bytes(4096 - len(samples[0]["photo.jpg"]) % 4096) + \
        samples[0]["statement.pdf"] + bytes(8192)
    assert {f["type"] for f in _carve_buf(buf)["files"]} == {"jpeg", "pdf"}
    assert {f["type"] for f in _carve_buf(buf, types=["pdf"])["files"]} == {"pdf"}


def test_pieces_and_merge():
    tasks = make_pieces([(0, 100), (200, 50), (1000, 300)], 120)
    flat = [p for t in tasks for p in t]
    assert sum(h - s for s, h, _ in flat) == 450 and all(e in (100, 250, 1300) for _, _, e in flat)
    res = [{"offset": 0, "length": 100, "type": "zip", "validation": "valid"},
           {"offset": 50, "length": 10, "type": "jpeg", "validation": "valid"},       # inside a valid file
           {"offset": 200, "length": 100, "type": "jpeg", "validation": "partial"},
           {"offset": 250, "length": 10, "type": "png", "validation": "valid"}]       # inside a partial one: kept
    assert [r["offset"] for r in merge_results(res)] == [0, 200, 250]


def test_reader_block_boundaries():
    data = os.urandom(3 * (1 << 20) + 123)
    r = Reader(lambda o, n: data[o:o + n], len(data), cache_blocks=2)
    for off, n in ((0, 10), ((1 << 20) - 5, 10), (2 * (1 << 20) - 1, (1 << 20) + 50), (len(data) - 4, 100)):
        assert r.read(off, n) == data[off:off + n]
    assert r.find(data[(1 << 20) - 3:(1 << 20) + 5], 0, len(data)) == (1 << 20) - 3


def test_ole_and_zip_kinds(samples):
    assert carvers._zip_kind(["word/document.xml"], None)[0] == "docx"
    assert carvers._zip_kind(["mimetype"], b"application/vnd.oasis.opendocument.text")[0] == "odt"
    assert carvers._ole_kind(["Workbook"])[0] == "xls"
    assert carvers._ole_kind(["__substg1.0_0037001F"])[0] == "msg"


# ------------------------------------------------------------------------------------------- SQLite recovery
def test_sqlite_deleted_record_recovery(samples):
    data = samples[0]["chat.sqlite"]
    deleted = samples[1]
    rep = recover_sqlite_records(data)
    assert set(rep["tables"]) == {"messages", "contacts"}
    recs = rep["records"]
    assert recs and all(r["recovered"] is True for r in recs)
    bodies = {r["values"].get("body") for r in recs if r["table"] == "messages"}
    names = {r["values"].get("name") for r in recs if r["table"] == "contacts"}
    # isolated deletions -> freeblocks (row id lost, values intact)
    for i in (5, 17, 42, 77, 150):
        assert deleted["messages"][i] in bodies
    assert {"Contact 3", "Contact 4", "Contact 10"} <= names        # incl. merged neighbouring freeblocks
    # whole freed pages -> freelist with row ids
    fl = [r for r in recs if r["source"] == "freelist_page"]
    assert fl and all(r["rowid"] == r["values"]["id"] and r["complete"] for r in fl)
    assert all(r["values"]["body"] == deleted["messages"][r["rowid"]] for r in fl)
    # live rows are never reported as recovered
    con = sqlite3.connect(":memory:")
    con.deserialize(data)
    live = {b for (b,) in con.execute("SELECT body FROM messages")}
    assert not (bodies & live)
    fb = [r for r in recs if r["source"] == "freeblock"]
    assert fb and all(not r["complete"] for r in fb)
    wanted = {v for rows in deleted.values() for v in rows.values()}
    got = bodies | names
    assert len(wanted & got) >= len(wanted) // 2            # best effort: rebalanced pages are lost


def test_sqlite_recovery_rejects_non_sqlite():
    with pytest.raises(ValueError):
        recover_sqlite_records(b"not a database" * 100)


# ------------------------------------------------------------------------------------------- planted image
@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    d = tmp_path_factory.mktemp("carve")
    src = d / "synth_mbr.raw"
    with gzip.open(os.path.join(FIX, "synth_mbr.raw.gz"), "rb") as g, open(src, "wb") as o:
        shutil.copyfileobj(g, o)
    out = str(d / "carve_test.raw")
    truth = iv.build_carving_image(str(src), out)
    return out, truth


def _file_sha(p):
    with open(p, "rb") as f:
        return _sha(f.read())


def test_planted_image_recall_precision(planted):
    path, truth = planted
    before = (_file_sha(path), os.path.getmtime(path))
    m = iv.evaluate_carving(path, truth)
    assert (_file_sha(path), os.path.getmtime(path)) == before          # never writes to the image
    assert m["intact_recall"] == 1.0, iv._fails(m, ("intact", "duplicate"))
    assert m["partial_flagged"] == m["partial_total"] == 4, iv._fails(m, ("partial",))
    assert m["precision"] == 1.0 and m["decoys_kept"] == 0, m["false_positives"]


def test_planted_image_worker_processes(planted):
    path, truth = planted
    m = iv.evaluate_carving(path, truth, workers=2, options={"chunk": 1 << 20})   # files cross piece borders
    assert m["intact_recall"] == 1.0 and m["partial_flagged"] == 4 and m["precision"] == 1.0


def test_carve_volume_cancel_and_progress(planted):
    from analyser.image import OperationCancelled, open_image
    path, _ = planted
    vol = next(v for v in open_image(path).volumes() if v.id == "p1")
    seen = []
    rep = carve_volume(vol, progress=lambda d, t: seen.append((d, t)), options={"chunk": 1 << 20})
    assert seen and seen[-1][0] == seen[-1][1] == rep["stats"]["bytes_scanned"]
    with pytest.raises(OperationCancelled):
        carve_volume(vol, cancel=lambda: True)


# ------------------------------------------------------------------------------------------- processing
def _run_image(tmp_path, path, options):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    case = Case.create(str(tmp_path / "ws"), "Carve", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, path, "Disk", None, {"workers": 0, "ocr": False, **options}, "tester", kind="image")
    case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return cp, ev, con


def _carved(con):
    return {r["vpath"]: r for r in con.execute("SELECT * FROM items WHERE json_extract(meta, '$.carved') IS NOT NULL")}


def test_full_carve_profile_end_to_end(tmp_path, planted):
    path, truth = planted
    cp, ev, con = _run_image(tmp_path, path, {"image_profile": "full_carve"})
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    carved = _carved(con)
    by_sha = {r["sha256"]: r for r in carved.values()}
    for p in truth["plants"]:
        if p["kind"] == "intact":
            r = by_sha[p["sha256"]]
            vol = "Partition 1 (NTFS)" if p["volume"] == "p1" else None
            sec, inner = divmod(p["offset"], 512)
            assert r["name"] == f"Carved_{sec}{'_' + str(inner) if inner else ''}.{r['ext']}"
            assert "/[Carved files]/Carved_" in r["vpath"]
            if vol:
                assert r["vpath"].startswith(f"ev{ev}:/{vol}/[Carved files]/")
            m = json.loads(r["meta"])["carved"]
            assert m["source_offset"] == p["offset"] and m["length"] == p["length"] and m["status"] == "ok"
            assert m["validation"] == "valid" and m["method"] and "unknown" in m["name_note"]
    # duplicate of the allocated holiday photo: kept (X-Ways style) but marked as a duplicate of the file
    dup = by_sha[truth["duplicate_of_allocated"]["sha256"]]
    assert json.loads(dup["meta"])["carved"]["duplicate_of"].endswith("/Photos/holiday photo 2023.jpg")
    assert dup["is_duplicate"] == 1 and "duplicate of" in dup["status_detail"]
    notes = json.loads(con.execute("SELECT notes FROM evidence_image").fetchone()[0])
    assert notes["carve"]["status"] == "complete" and notes["carve"]["duplicates_marked"] >= 1
    assert any(x["same_as"].endswith("/Photos/holiday photo 2023.jpg") for x in notes["carve"]["dedup_examples"])
    assert notes["carve"]["by_source"]["unallocated"]["found"] >= len(carved) - notes["carve"]["by_source"].get(
        "slack", {}).get("found", 0)
    # partial items flagged
    partial = [r for r in carved.values() if json.loads(r["meta"])["carved"]["status"] == "partial"]
    assert len(partial) == 4 and all("partially recovered by carving" in (r["status_detail"] or "")
                                     or r["status"] != "ok" for r in partial)
    # fs_meta: carved locator, not deleted/allocated, note without a name
    fm = con.execute("SELECT f.* FROM fs_meta f JOIN items i ON i.id=f.item_id WHERE i.id=?",
                     (next(iter(carved.values()))["id"],)).fetchone()
    assert fm["allocated"] == 0 and fm["deleted"] == 0 and fm["fs_path"] is None
    assert json.loads(fm["locator"])["kind"] == "carved" and "original name and path unknown" in fm["note"]
    # content processed like any other item (text of the carved e-mail is searchable, natives stored)
    eml = next(r for r in carved.values() if r["ext"] == "eml")
    assert eml["stored"] == 1 and eml["sha256"]
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'consignment' AND rowid=?",
                       (eml["id"],)).fetchone()[0] == 1
    # SQLite deleted rows recovered from the carved database
    db = next(r for r in carved.values() if r["ext"] == "sqlite")
    arts = [json.loads(a[0]) for a in con.execute("SELECT data FROM artifacts WHERE item_id=? AND "
                                                  "type='sqlite.recovered_record'", (db["id"],))]
    assert len(arts) >= 30 and all(a["recovered"] for a in arts)
    assert json.loads(db["meta"])["sqlite_recovery"]["records"] == len(arts)


def test_on_demand_carve_job(tmp_path, planted):
    from analyser.core.case import Case
    from analyser.ingest import run_job
    from analyser.ingest.carve_ingest import create_carve_job
    path, truth = planted
    cp, ev, con = _run_image(tmp_path, path, {"image_profile": "full"})
    assert not _carved(con)
    n_before = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    case = Case(cp)
    job = create_carve_job(case, ev, "tester", {"types": ["jpeg", "png", "pdf"]})
    with pytest.raises(RuntimeError):
        create_carve_job(case, ev, "tester")             # already queued
    case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    carved = _carved(con)
    types = {json.loads(r["meta"])["carved"]["type"] for r in carved.values()}
    assert types <= {"jpeg", "png", "pdf"} and {"jpeg", "png", "pdf"} <= types
    n_folders = sum(1 for r in con.execute("SELECT name FROM items WHERE name IN ('[Carved files]', '[File slack]')"))
    assert con.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n_before + len(carved) + n_folders
    assert all(r["sha256"] for r in carved.values())
    assert con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "done"
    # a second carve job adds nothing new (same vpaths), live databases get record recovery
    case = Case(cp)
    job2 = create_carve_job(case, ev, "tester", {"types": ["jpeg", "png", "pdf"]})
    case.close()
    run_job(cp, job2)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    assert len(_carved(con)) == len(carved)


def test_carve_api(tmp_path, monkeypatch, planted):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    from analyser.ingest import run_job
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    path, _ = planted
    ws = tmp_path / "ws"
    ws.mkdir()
    with TestClient(create_app(str(ws))) as c:
        cid = c.post("/api/cases", json={"name": "Carve API"}).json()["id"]
        r = c.post(f"/api/cases/{cid}/evidence", json={"kind": "image", "path": path, "label": "Disk",
                                                       "options": {"workers": 0, "image_profile": "triage"}})
        ev, job = r.json()["evidence_id"], r.json()["job_id"]
        cp = next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
        run_job(cp, job)
        assert c.get(f"/api/cases/{cid}/evidence/{ev}/carve").json()["summary"] is None
        assert c.post(f"/api/cases/{cid}/evidence/999/carve").status_code == 404
        r = c.post(f"/api/cases/{cid}/evidence/{ev}/carve", json={"types": ["pdf"]})
        assert r.status_code == 200, r.text
        assert c.post(f"/api/cases/{cid}/evidence/{ev}/carve").status_code == 409     # already queued
        run_job(cp, r.json()["id"])
        g = c.get(f"/api/cases/{cid}/evidence/{ev}/carve").json()
        assert g["summary"]["status"] == "complete" and g["carved_items"] >= 3 and g["job"]["status"] == "done"
