"""Deleted-data recovery parity (X-Ways / EnCase / FTK style): metadata carving (analyser/image/metacarve.py),
deleted-file status (analyser/image/overwrite.py), signature analysis statuses (analyser/extract/sigstatus.py),
processing integration + "Refine volume snapshot" (analyser/ingest/recovery_ingest.py, analyser/features/recovery.py).

Scenario images are built at test time from tests/fixtures/images/synth_mbr.raw.gz by
validation/recovery_validation.py; the ground truth is written by that builder from the bytes it planted."""
from __future__ import annotations

import gzip
import json
import os
import shutil
import sqlite3
import struct

import pytest

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")


def _engine_ok() -> bool:
    try:
        import pyfsext  # noqa: F401
        import pyfsntfs  # noqa: F401
        return os.path.isfile(os.path.join(FIX, "synth_mbr.raw.gz"))
    except ImportError:
        return False


needs_engine = pytest.mark.skipif(not _engine_ok(), reason="libfsntfs / libfsext or the fixture is not available")


@pytest.fixture(scope="module")
def clean_raw(tmp_path_factory):
    d = tmp_path_factory.mktemp("rec-clean")
    out = str(d / "synth_mbr.raw")
    with gzip.open(os.path.join(FIX, "synth_mbr.raw.gz"), "rb") as src, open(out, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return out


@pytest.fixture(scope="module")
def scenario(clean_raw, tmp_path_factory):
    from validation.recovery_validation import build_recovery_image
    d = tmp_path_factory.mktemp("rec-scenario")
    out = str(d / "recovery.raw")
    truth = build_recovery_image(clean_raw, out)
    return out, truth


# ============================================================================================ signature analysis
@pytest.mark.parametrize("name,content,expected", [
    ("a.jpg", "jpg", "match"), ("a.jpe", "jpg", "alias"), ("a.jfif", "jpg", "alias"), ("a", "jpg", "newly_identified"),
    ("a.qqq", "jpg", "newly_identified"), ("a.doc", "jpg", "mismatch"), ("holiday.jpg", "pdf", "mismatch"),
    ("x.docm", "docx", "alias"), ("x.docx", "docx", "match"), ("n.txt", "text", "not_applicable"),
    ("n.jpg", "text", "mismatch"), ("r.jpg", "random", "unknown_signature"), ("r.qqq", "random", "unknown"),
    ("e.jpg", "empty", "not_applicable"), ("t.csv", "csv", "not_applicable"),
])
def test_signature_statuses(name, content, expected):
    import io
    import zipfile

    from analyser.extract.sigstatus import signature_status
    from analyser.extract.sniff import sniff
    from analyser.ingest.options import file_ext
    jpg = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffdb") + b"\0" * 200
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", '<Types><Override PartName="/word/document.xml"/></Types>')
        z.writestr("word/document.xml", "<w/>")
    data = {"jpg": jpg, "docx": b.getvalue(), "pdf": b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF",
            "text": b"hello world, plain text\n", "random": bytes(range(256)) * 4, "empty": b"",
            "csv": b"a,b\n1,2\n"}[content]
    ti = sniff(data, name)
    st = signature_status(file_ext(name), ti.mime, ti.category, ti.ext_mismatch, len(data))
    assert st["status"] == expected, (name, ti, st)
    if expected in ("match", "alias", "mismatch") and content not in ("text",):
        assert st["true_ext"]


def test_signature_zero_filled_is_not_applicable():
    from analyser.extract.sigstatus import signature_status
    st = signature_status("jpg", "application/octet-stream", "Unknown", False, 4096, zero_filled=True)
    assert st["status"] == "not_applicable" and "zero" in st["detail"]


# ============================================================================================ NTFS record parsing
def test_indx_parsing_fixups_and_slack():
    from analyser.image.metacarve import apply_fixups, parse_indx
    from validation.recovery_validation import fn_key, index_entry, make_indx
    rec = make_indx([index_entry(70, 3, fn_key(65, 1, "live.txt", 10))],
                    slack=[index_entry(71, 2, fn_key(65, 1, "gone in slack.doc", 999))])
    assert apply_fixups(rec) is not None
    ents = parse_indx(rec)
    by = {e["name"]: e for e in ents}
    assert not by["live.txt"]["slack"] and by["live.txt"]["file_ref"] == 70 and by["live.txt"]["file_seq"] == 3
    g = by["gone in slack.doc"]
    assert g["slack"] and g["header_consistent"] and g["file_ref"] == 71 and g["real_size"] == 999
    assert g["parent_ref"] == 65 and g["fn_modified"] == pytest.approx(1683356889, abs=1)
    bad = bytearray(rec)
    bad[1022] ^= 0xFF                     # torn sector: update sequence number no longer matches
    assert apply_fixups(bytes(bad)) is None and parse_indx(bytes(bad)) is None


def test_file_record_rejects_garbage():
    from analyser.image.metacarve import parse_file_record
    assert parse_file_record(b"FILE" + bytes(1020)) is None
    assert parse_file_record(b"FILE0\x00\x03\x00" + os.urandom(1016)) is None


# ============================================================================================ metadata carving
@needs_engine
def test_metacarve_scenario_matches_truth(scenario):
    from validation.recovery_validation import evaluate_metacarve
    path, truth = scenario
    m = evaluate_metacarve(path, truth)
    bad = {vid: [c for c in v["checks"] if not c["ok"]] + v["duplicates_reported"] + v["walk_still_lists"]
           for vid, v in m["volumes"].items() if not v["ok"]}
    assert m["ok"], bad
    assert set(m["volumes"]) == {"p1", "p5", "p6", "p2"}
    assert m["volumes"]["p1"]["stats"]["duplicates"] >= 1          # the live index entry was not reported


@needs_engine
def test_metacarve_details(scenario):
    from analyser.image import open_image
    from analyser.image.metacarve import MetaCarver
    path, truth = scenario
    img = open_image(path)
    try:
        fs = img.volume("p1").open_fs()
        res = {r["name"]: r for r in MetaCarver(fs).run()}
    finally:
        img.close()
    s = res["deleted_secret.txt"]
    assert s["confidence"] == "high" and "update sequence" in s["validation"]
    assert s["ids"]["mft_entry"] == 70 and s["ids"]["mft_sequence"] == 2 and s["record_in_use"] is False
    assert s["times"]["fn_created"] and s["times"]["created"]
    p = res["partial_secret.txt"]["allocation"]
    assert p["status"] == "partially_overwritten" and p["ranges"] == [[0, 16384]]   # clusters 1-4 reused
    assert res["overwr_secret1.txt"]["content"] == "overwritten"
    old = res["old_name_of_notes.txt"]
    assert old["ids"]["mft_entry"] == 68 and "different name" in old["note"]
    ghost = res["ghost_report.docx"]
    assert ghost["extra"]["index_slack"] and "empty / unreadable" in ghost["note"]


@needs_engine
def test_no_false_positives_on_clean_image(clean_raw):
    from analyser.image import open_image
    from analyser.image.metacarve import metadata_carve
    img = open_image(clean_raw)
    try:
        for vid in ("p1", "p5", "p6", "p7"):
            res, st = metadata_carve(img.volume(vid).open_fs())
            assert res == [], (vid, res[:3])
            assert st["invalid"] == 0
    finally:
        img.close()


# ============================================================================================ deleted-file status
@needs_engine
def test_deleted_status_recoverable_and_overwritten(clean_raw, tmp_path):
    from analyser.image import open_image
    from analyser.image.overwrite import AllocationMap, content_note, deleted_status
    img = open_image(clean_raw)
    try:
        for vid in ("p1", "p2", "p5", "p6", "p7"):
            fs = img.volume(vid).open_fs()
            am = AllocationMap(fs)
            for e in fs.walk():
                if e.deleted and not e.virtual and not e.is_dir:
                    st = deleted_status(fs, e._key, e.size, am)
                    assert st["status"] in ("recoverable", "resident"), (vid, e.path, st)
        fs5 = img.volume("p5").open_fs()
        one = next(e for e in fs5.walk() if e.path == "/_ONE.TXT")
        voff, fat_off = img.volume("p5").offset, fs5.fat_offset
        nfats, fatsz, bps = 2, None, fs5.bps
    finally:
        img.close()
    # reuse the deleted file's cluster (FAT entry set in both FATs)
    out = str(tmp_path / "reused.raw")
    shutil.copyfile(clean_raw, out)
    with open(out, "r+b") as f:
        f.seek(voff)
        bs = f.read(512)
        nfats = bs[16]
        fatsz = struct.unpack_from("<H", bs, 22)[0]
        for k in range(nfats):
            f.seek(voff + fat_off + k * fatsz * bps + one.ids["first_cluster"] * 2)
            f.write(b"\xff\xff")
    img = open_image(out)
    try:
        fs5 = img.volume("p5").open_fs()
        one = next(e for e in fs5.walk() if e.path == "/_ONE.TXT")
        st = deleted_status(fs5, one._key, one.size)
        assert st["status"] == "overwritten" and st["overwritten_pct"] == 100.0
        assert "belong to the current allocation" in content_note(st)
        assert "contiguous" in st["method"] and st["allocation_source"] == "FAT"
    finally:
        img.close()


# ============================================================================================ processing + API
def _client(ws):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    return TestClient(create_app(str(ws)))


@needs_engine
def test_ingest_with_metadata_carving(scenario, tmp_path, monkeypatch):
    from analyser.ingest import image_ingest as ii
    from validation.recovery_validation import evaluate_ingest
    ii.set_engine(None)
    path, truth = scenario
    ig = evaluate_ingest(path, truth, str(tmp_path))
    assert ig["ok"], [c for c in ig["checks"] if not c["ok"]]
    assert ig["deleted_status"].get("overwritten") and ig["deleted_status"].get("partially_overwritten")
    ws = tmp_path / "recovery-case"
    case_dir = next(d for d in os.listdir(ws) if d.endswith(".case"))
    cp = str(ws / case_dir)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    rec = {r["name"]: r for r in con.execute(
        "SELECT i.*, f.fn_created, f.mft_entry, f.note fnote, f.locator FROM items i JOIN fs_meta f "
        "ON f.item_id=i.id WHERE i.vpath LIKE '%[Recovered by metadata carving]%'")}
    over = rec["overwr_secret1.txt"]
    m = json.loads(over["meta"])
    assert m["processing"] == "listed_only" and "overwritten" in m["listed_reason"] and over["sha256"] is None
    assert over["locator"] is None
    sec = rec["deleted_secret.txt"]
    ms = json.loads(sec["meta"])["metacarved"]
    assert ms["kind"] == "ntfs.file_record" and ms["media_offset"] == 1048576 + ms["source_offset"]
    assert ms["original_path"] == "/Users/Ravi/deleted_secret.txt" and sec["mft_entry"] == 70
    part = rec["partial_secret.txt"]
    assert "partially overwritten" in (part["fnote"] or "")
    assert "partially overwritten" in (json.loads(part["meta"]).get("support_note") or "")
    con.close()
    with _client(ws) as c:
        cid = c.get("/api/cases").json()[0]["id"]

        def search(filters):
            r = c.post(f"/api/cases/{cid}/search", json={"q": "", "filters": filters, "page_size": 200})
            assert r.status_code == 200, r.text
            return {i["name"] for i in r.json()["items"]}
        assert search({"deleted_status": ["overwritten"]}) >= {"overwr_secret1.txt", "_.TXT",
                                                               "overwritten exfat.bin"}
        assert "deleted_secret.txt" in search({"metacarved": True})
        assert "deleted_secret.txt" not in search({"metacarved": False})
        uk = search({"sig_status": ["unknown_signature"]})
        assert uk and all(n.endswith(".docx") for n in uk)
        rid = sec["id"]
        d = c.get(f"/api/cases/{cid}/items/{rid}/recovery").json()
        assert d["deleted"]["status"] == "recoverable" and d["metacarved"]["confidence"] == "high"
        assert d["signature"] is not None
        ov = c.get(f"/api/cases/{cid}/overview").json()
        assert ov["recovery"]["metacarved"] >= 10
        assert any("metadata carving" in i["title"] for i in ov["insights"])
        summ = c.get(f"/api/cases/{cid}/recovery/summary").json()
        assert {x["status"] for x in summ["signature"]} >= {"match", "mismatch", "unknown_signature"}
        page = c.post(f"/api/cases/{cid}/search", json={"q": "", "filters": {"metacarved": True}}).json()
        assert any(i.get("sig_status") for i in page["items"])
    from analyser.core.case import Case
    from analyser.features import exceptions
    case = Case(cp)
    try:
        data = exceptions.compute(case)
        assert data["summary"]["recovery"]["metacarved"] >= 10
        blocks = exceptions.summary_blocks(data, full_list=False, list_cap=10)
        assert any(b.get("text") == "File signature analysis and deleted-file status" for b in blocks)
    finally:
        case.close()


@needs_engine
def test_refine_job_runs_steps_later_and_is_idempotent(scenario, tmp_path, monkeypatch):
    from analyser.api.routes import cases as cases_routes
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    from analyser.ingest import image_ingest as ii
    ii.set_engine(None)
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    path, truth = scenario
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Refine")
    cp = case.path
    ev, job = add_evidence(case, path, "img", None, {"kind": "image", "image_profile": "triage", "workers": 0,
                                                     "deleted_status": False}, "tester", kind="image")
    case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    assert con.execute("SELECT COUNT(*) FROM recovery_status").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM items WHERE vpath LIKE '%Recovered by metadata%'").fetchone()[0] == 0
    n_unhashed = con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0 AND sha256 IS NULL AND "
                             "json_extract(meta, '$.processing')='listed_only'").fetchone()[0]
    con.close()
    assert n_unhashed > 0
    with _client(ws) as c:
        cid = c.get("/api/cases").json()[0]["id"]
        steps = c.get(f"/api/cases/{cid}/refine/steps").json()
        assert {s["id"] for s in steps["steps"]} >= {"metadata_carving", "deleted_status", "signature_analysis"}
        assert c.post(f"/api/cases/{cid}/refine", json={"evidence_id": ev, "steps": ["nope"]}).status_code == 400
        body = {"evidence_id": ev, "steps": ["deleted_status", "metadata_carving", "signature_analysis", "hashing",
                                             "known_files"],
                "options": {"metadata_carving": {"scope": "unallocated", "indx_slack": True}}}
        r = c.post(f"/api/cases/{cid}/refine", json=body)
        assert r.status_code == 200, r.text
        run = r.json()
        assert run["status"] == "queued" and run["job"]["status"] == "queued"
        assert c.post(f"/api/cases/{cid}/refine", json=body).status_code == 409      # one at a time
        run_job(cp, run["job"]["id"])
        runs = c.get(f"/api/cases/{cid}/refine/runs", params={"evidence_id": ev}).json()["runs"]
        assert runs[0]["status"] == "done" and runs[0]["job"]["status"] == "done"
        res = runs[0]["result"]
        assert res["metadata_carving"]["p1"]["added"] >= 6 and res["deleted_status"]
        assert res["signature_analysis"] and "hashing" in res and "known_files" in res
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    n_mc = con.execute("SELECT COUNT(*) FROM items WHERE vpath LIKE '%Recovered by metadata%'").fetchone()[0]
    assert n_mc >= 15
    assert con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0 AND sha256 IS NULL AND "
                       "json_extract(meta, '$.processing')='listed_only' AND id IN (SELECT item_id FROM fs_meta "
                       "WHERE locator IS NOT NULL)").fetchone()[0] == 0
    audit = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "refine.request" in audit and "refine.done" in audit and "image.metacarve" in audit
    con.close()
    # idempotent: the same steps again add nothing
    with _client(ws) as c:
        cid = c.get("/api/cases").json()[0]["id"]
        r = c.post(f"/api/cases/{cid}/refine", json=body)
        run_job(cp, r.json()["job"]["id"])
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    assert con.execute("SELECT COUNT(*) FROM items WHERE vpath LIKE '%Recovered by metadata%'").fetchone()[0] == n_mc
    con.close()


def test_refine_rejects_image_steps_for_folder_evidence(tmp_path):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    src = tmp_path / "src"
    src.mkdir()
    (src / "photo.jpg").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF")
    (src / "a.txt").write_text("hello")
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Folder refine")
    cp = case.path
    ev, job = add_evidence(case, str(src), "folder", None, {"workers": 0}, "tester")
    case.close()
    run_job(cp, job)
    with _client(ws) as c:
        cid = c.get("/api/cases").json()[0]["id"]
        assert c.post(f"/api/cases/{cid}/refine", json={"evidence_id": ev,
                                                        "steps": ["metadata_carving"]}).status_code == 400
        r = c.post(f"/api/cases/{cid}/refine", json={"evidence_id": ev, "steps": ["signature_analysis"]})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "done" and r.json()["result"]["signature_analysis"]["by_status"]["mismatch"] == 1
        con = sqlite3.connect(os.path.join(cp, "case.db"))
        st = dict(con.execute("SELECT i.name, s.status FROM sig_analysis s JOIN items i ON i.id=s.item_id"))
        con.close()
        assert st == {"photo.jpg": "mismatch", "a.txt": "not_applicable"}


# ============================================================================================ reference-image fixes
def _p5_patch(clean_raw, tmp_path, name, edits):
    """Copy the clean image and apply edits [(volume offset in p5, bytes)]."""
    from analyser.image import open_image
    img = open_image(clean_raw)
    try:
        v = img.volume("p5")
        voff = v.offset
        fs = v.open_fs()
        info = {"root": fs.root_offset, "fat": fs.fat_offset, "bps": fs.bps}
    finally:
        img.close()
    out = str(tmp_path / name)
    shutil.copyfile(clean_raw, out)
    with open(out, "r+b") as f:
        for off, data in edits(info):
            f.seek(voff + off)
            f.write(data)
    return out


@needs_engine
def test_fat_volume_label_entry_with_data_is_listed(clean_raw, tmp_path):
    """DFTT #9: data hidden behind a volume-label directory entry (cluster + size recorded) is exposed."""
    import hashlib

    from analyser.image import open_image
    from analyser.image.filesystems.fat import FatFileSystem  # noqa: F401
    out = _p5_patch(clean_raw, tmp_path, "label.raw", lambda i: [
        (i["root"] + 26, struct.pack("<H", 10)), (i["root"] + 28, struct.pack("<I", 30004))])
    img = open_image(out)
    try:
        fs = img.volume("p5").open_fs()
        ents = {e.path: e for e in fs.walk()}
        lab = next(e for p, e in ents.items() if "volume-label" in (e.note or ""))
        hol = ents["/Photos/holiday photo 2023.jpg"]
        assert "volume-label directory entry" in lab.note and lab.size == 30004
        assert hashlib.sha256(lab.open().read()).digest() == hashlib.sha256(hol.open().read()).digest()
        assert fs.info["label_entries_with_data"] == 1 and fs.info["volume_label"] == "SYNTHFAT16"
    finally:
        img.close()
    img = open_image(clean_raw)
    try:                                            # a normal label entry stays a label, not a file
        assert not any("volume-label" in (e.note or "") for e in img.volume("p5").open_fs().walk())
    finally:
        img.close()


@needs_engine
def test_fat_fragmentation_suspected(clean_raw, tmp_path):
    """DFTT #6: a deleted file whose contiguous run crosses another entry's first cluster is flagged."""
    from analyser.image import open_image
    from analyser.image.overwrite import fat_fragmentation_suspects
    # _ONE.TXT (deleted, first cluster 25) grows to 2 clusters: its run 25-26 crosses the deleted pdf's first cluster
    out = _p5_patch(clean_raw, tmp_path, "frag.raw", lambda i: [(i["root"] + 160 + 28, struct.pack("<I", 4000))])
    img = open_image(out)
    try:
        sus = fat_fragmentation_suspects(img.volume("p5").open_fs())
    finally:
        img.close()
    assert "cluster(s) 26" in sus["/_ONE.TXT"] and "deleted long name report.pdf" in sus["/_ONE.TXT"]
    assert "most likely continued" in sus["/Docs/deleted long name report.pdf"]
    img = open_image(clean_raw)
    try:
        assert fat_fragmentation_suspects(img.volume("p5").open_fs()) == {}
    finally:
        img.close()


def test_ext_block_map_runs():
    """ext2/3 block-map inodes (journal copies): direct + single indirect blocks -> byte runs."""
    from analyser.image.metacarve import MetaCarver
    bs = 1024
    disk = bytearray(64 * bs)
    struct.pack_into("<3I", disk, 40 * bs, 50, 51, 0)             # indirect block 40 -> blocks 50, 51, hole
    mc = object.__new__(MetaCarver)

    class _V:
        size = len(disk)

        class source:  # noqa: N801
            @staticmethod
            def read_at(o, n):
                return bytes(disk[o:o + n])

    class _FS:
        volume = _V
    mc.fs = _FS
    ptrs = list(range(10, 22)) + [40, 0, 0]
    runs = mc._ext_blockmap(struct.pack("<15I", *ptrs), 15 * bs, bs)
    assert runs == [(10 * bs, 12 * bs), (50 * bs, 2 * bs), (None, bs)]
    assert mc._ext_blockmap(struct.pack("<15I", *([0] * 15)), 100, bs) is None
