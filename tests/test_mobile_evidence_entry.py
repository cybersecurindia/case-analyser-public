"""A single mobile extraction file (or an iTunes / Finder backup folder) added directly as evidence
(analyser/ingest/file_evidence.py, docs/MOBILE.md "Adding a mobile extraction").

Every input is SYNTHETIC (tests/test_mobile_containers_fixtures.py, tests/fixtures/ufdr/make_ufdr.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import file_evidence as FE

from tests.test_mobile_containers_fixtures import (android_ffs_members, build_adb, build_clbx, build_itunes_backup,
                                                   fs_tar, fs_zip, ios_ffs_members, ufd_text, ufdx_text)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "fixtures", "ufdr"))
import make_ufdr as M  # noqa: E402


def _md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def _sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def _ingest(path, tmp_path, name="ws", **opts):
    c = Case.create(str(tmp_path / name), "mob")
    ev, job = add_evidence(c, str(path), "", None, {"workers": 0, "ocr": False, **opts}, None)
    cp = c.path
    c.close()
    run_job(cp, job)
    c = Case(cp)
    return c, ev, _rows(c, ev)


def _rows(c, ev):
    return {r["vpath"]: dict(r) for r in c.db.execute(
        "SELECT id, vpath, name, status, status_detail, md5, sha1, sha256, meta, archive_depth FROM items "
        "WHERE evidence_id=?", (ev,))}


def _ev(c, ev):
    return dict(c.db.execute("SELECT * FROM evidence WHERE id=?", (ev,)).fetchone())


def _ufed(root, name="EXTRACTION_FFS"):
    d = root / f"{name} 01"
    d.mkdir(parents=True)
    z = d / f"{name}.zip"
    fs_zip(str(z), android_ffs_members("Dump/"))
    u = d / f"{name}.ufd"
    u.write_text(ufd_text({"FileDump": z.name}, sha={z.name: _sha(z)},
                          sections={"FileDump": {"Type": "ZIPfolder", "ZIPLogicalPath": "Dump"}}), encoding="utf-8")
    (d / "unrelated.txt").write_text("not part of the extraction")
    return u, z


# ============================================================================================== probe
def test_probe_detects_by_content_not_extension(tmp_path):
    p = tmp_path / "renamed.bin"
    build_clbx(str(p))
    r = FE.probe(str(p))
    assert r["container"] == "clbx" and r["mobile"] and r["platform"] == "ios"
    u = tmp_path / "k.ufdr"
    M.build(str(u))
    r = FE.probe(str(u))
    assert r["container"] == "ufdr" and r["device"]["model"] == "SM-A515F" and r["platform"] == "android"
    assert r["extraction"]["tool"].startswith("Cellebrite") and r["members"] > 3
    plain = tmp_path / "notes.zip"
    fs_zip(str(plain), {"a.txt": b"x"})
    r = FE.probe(str(plain))
    assert r["container"] == "zip" and not r["mobile"]
    z = tmp_path / "dump.zip"
    fs_zip(str(z), android_ffs_members())
    r = FE.probe(str(z))
    assert r["mobile"] and r["platform"] == "android" and r["device"]["model"] == "Pixel 7a"


def test_probe_adb_password(tmp_path):
    p = tmp_path / "e.ab"
    build_adb(str(p), password="pw1")
    r = FE.probe(str(p))
    assert r["encrypted"] and r["password_needed"] and r["password_ok"] is None
    assert FE.probe(str(p), ["nope"])["password_ok"] is False
    r = FE.probe(str(p), ["nope", "pw1"])
    assert r["password_ok"] is True and r["password_needed"] is False


def test_probe_itunes_folder_and_manifest(tmp_path):
    bk = tmp_path / "bk"
    build_itunes_backup(str(bk), password="pw123")
    for p in (bk, bk / "Manifest.plist"):
        r = FE.probe(str(p))
        assert r["container"] == "itunes_folder" and r["path"] == str(bk) and r["encrypted"] and r["password_needed"]
        assert r["device"]["model"] == "iPhone 13"
    assert FE.probe(str(bk), ["pw123"])["password_ok"] is True
    assert FE.probe(str(bk), ["bad"])["password_ok"] is False


def test_probe_huawei_backup_folder_and_zip(tmp_path):
    hb = pytest.importorskip("tests.test_huawei_backup")
    d = tmp_path / "HuaweiBackup"
    hb.build_huawei_backup(str(d), password="hw-pass")
    for p in (d, d / "info.xml"):
        r = FE.probe(str(p))
        assert r["container"] == "huawei_backup_folder" and r["path"] == str(d) and r["mobile"]
        assert r["platform"] == "android" and r["device"] and r["encrypted"] and r["password_needed"]
    r = FE.probe(str(d), ["wrong", "hw-pass"])
    assert r["password_ok"] is True and r["password_needed"] is False
    assert FE.probe(str(d), ["wrong"])["password_ok"] is False
    # a non-Huawei info.xml folder is not a Huawei backup (content, not name)
    other = tmp_path / "other"
    other.mkdir()
    (other / "info.xml").write_text("<info><model>X</model></info>")
    assert FE.huawei_folder_of(str(other)) is None
    # zipped backup: offered as mobile evidence
    from tests.test_mobile_containers_fixtures import zip_folder
    z = tmp_path / "huawei.zip"
    zip_folder(str(d), str(z), "HuaweiBackup/")
    r = FE.probe(str(z))
    assert r["container"] in ("huawei_zip", "huawei_backup") and r["mobile"] and r["encrypted"] and r["device"].get("model")


def test_probe_ufd_lists_siblings(tmp_path):
    u, z = _ufed(tmp_path)
    r = FE.probe(str(u))
    assert r["container"] == "ufd" and r["device"]["model"] == "Pixel 7a"
    assert [f["rel"] for f in r["files"]] == [u.name, z.name]
    x = tmp_path / "col.ufdx"
    x.write_text(ufdx_text([("FFS", "EXTRACTION_FFS 01\\EXTRACTION_FFS.ufd")]), encoding="utf-8")
    r = FE.probe(str(x))
    assert r["container"] == "ufdx"
    assert [f["rel"] for f in r["files"]] == ["col.ufdx", "EXTRACTION_FFS 01/EXTRACTION_FFS.ufd",
                                               "EXTRACTION_FFS 01/EXTRACTION_FFS.zip"]
    z.unlink()
    r = FE.probe(str(u))
    assert "not beside it" in r["warning"] and r["files"][1]["missing"]


def test_unsupported_vendor_formats_named(tmp_path):
    for ext in (".xry", ".bec", ".mfdb"):
        p = tmp_path / f"x{ext}"
        p.write_bytes(b"\0" * 64)
        r = FE.probe(str(p))
        assert r["supported"] is False and r["message"]
    p = tmp_path / "x.ofbx"
    p.write_bytes(b"\0" * 64)
    r = FE.probe(str(p))          # Oxygen: decided by content; unrecognised content -> a clear note
    assert r["mobile"] and "Oxygen" in r["label"]
    c = Case.create(str(tmp_path / "ws"), "x")
    try:
        with pytest.raises(ValueError):
            add_evidence(c, str(tmp_path / "x.xry"), "", None, {}, None)
    finally:
        c.close()


# ============================================================================================== end to end
@pytest.mark.parametrize("kind", ["ufdr", "clbx", "adb", "zip", "tar"])
def test_single_file_evidence_end_to_end(tmp_path, kind):
    src = tmp_path / "src"
    src.mkdir()
    (src / "other.txt").write_text("a file beside the extraction is NOT part of the evidence")
    p = src / {"ufdr": "k.ufdr", "clbx": "f.clbx", "adb": "p.ab", "zip": "ffs.zip", "tar": "ios.tar"}[kind]
    {"ufdr": lambda: M.build(str(p)), "clbx": lambda: build_clbx(str(p)), "adb": lambda: build_adb(str(p)),
     "zip": lambda: fs_zip(str(p), android_ffs_members()), "tar": lambda: fs_tar(str(p), ios_ffs_members())}[kind]()
    c, ev, rows = _ingest(p, tmp_path)
    try:
        e = _ev(c, ev)
        assert e["status"] == "done" and e["source_root"] == str(p)
        assert json.loads(e["options"])["kind"] == "file"
        top = rows[f"ev{ev}:/{p.name}"]
        assert top["archive_depth"] == 0 and top["md5"] == _md5(p)
        assert f"ev{ev}:/other.txt" not in rows
        assert sum(1 for v in rows if v.startswith(f"ev{ev}:/{p.name}!/")) >= 3   # expanded
        rec = FE.evidence_source(c.db, ev)
        f0 = rec["files"][0]
        assert f0["sha256"] == _sha(p) and f0["md5"] == _md5(p) and f0["sha1"] and rec["hashed_at"]
        from analyser.features.court import check_evidence
        chk = check_evidence(c.db)
        src_row = chk["detail"]["sources"][0] if "detail" in chk else chk["details"]["sources"][0]
        assert src_row["result"] == "match" and src_row["acquisition"]["result"] == "match"
        from analyser.features.images import evidence_kinds
        assert evidence_kinds(c.db)[ev] == "file"
        # tampering with the recorded acquisition hash is reported
        files = rec["files"]
        files[0]["sha256"] = "0" * 64
        c.db.execute("UPDATE evidence_source SET files=? WHERE evidence_id=?", (json.dumps(files), ev))
        assert FE.verify_acquisition(c.db, ev)["result"] == "DIFFERS"
    finally:
        c.close()


def test_ufd_descriptor_with_siblings(tmp_path):
    u, z = _ufed(tmp_path / "src")
    c, ev, rows = _ingest(u, tmp_path)
    try:
        assert f"ev{ev}:/{u.name}" in rows and f"ev{ev}:/{z.name}" in rows
        assert f"ev{ev}:/unrelated.txt" not in rows
        assert f"ev{ev}:/{z.name}!/system/build.prop" in rows          # re-rooted by the UFD beside it
        meta = json.loads(rows[f"ev{ev}:/{u.name}"]["meta"] or "{}")
        assert meta["ufd"]["dumps"][0]["hash_check"]["check"] == "match"
        files = {f["rel"]: f for f in FE.evidence_source(c.db, ev)["files"]}
        assert files[z.name]["sha256"] == _sha(z) and files[u.name]["md5"] == _md5(u)
        assert _ev(c, ev)["manifest_sha256"]
    finally:
        c.close()


def test_ufdx_collection(tmp_path):
    src = tmp_path / "src"
    _ufed(src)
    x = src / "col.ufdx"
    x.write_text(ufdx_text([("FFS", "EXTRACTION_FFS 01\\EXTRACTION_FFS.ufd")]), encoding="utf-8")
    c, ev, rows = _ingest(x, tmp_path)
    try:
        assert f"ev{ev}:/EXTRACTION_FFS 01/EXTRACTION_FFS.zip!/system/build.prop" in rows
        assert f"ev{ev}:/EXTRACTION_FFS 01/unrelated.txt" not in rows
        files = FE.evidence_source(c.db, ev)["files"]
        assert all(f.get("sha256") for f in files)
    finally:
        c.close()


def test_itunes_backup_folder_flagged_mobile(tmp_path):
    bk = tmp_path / "bk"
    build_itunes_backup(str(bk), password="pw123")
    c, ev, rows = _ingest(bk / "Manifest.plist", tmp_path, passwords=["pw123"])
    try:
        e = _ev(c, ev)
        assert e["source_root"] == str(bk)
        rec = FE.evidence_source(c.db, ev)
        assert rec["kind"] == "mobile_backup_folder" and rec["probe"]["device"]["model"] == "iPhone 13"
        assert json.loads(e["options"])["mobile_source"]["container"] == "itunes_folder"
        assert any(v.startswith(f"ev{ev}:/Manifest.plist!/") for v in rows)
        assert rows[f"ev{ev}:/Manifest.plist"]["status"] == "ok"
    finally:
        c.close()


def test_encrypted_itunes_backup_without_password(tmp_path):
    bk = tmp_path / "bk"
    build_itunes_backup(str(bk), password="pw123")
    c, ev, rows = _ingest(bk, tmp_path)
    try:
        assert rows[f"ev{ev}:/Manifest.plist"]["status"] == "encrypted"
    finally:
        c.close()


def test_encrypted_adb_without_and_with_password(tmp_path):
    p = tmp_path / "e.ab"
    build_adb(str(p), password="pw1")
    c, ev, rows = _ingest(p, tmp_path, name="a")
    try:
        assert rows[f"ev{ev}:/e.ab"]["status"] == "encrypted"
    finally:
        c.close()
    c, ev, rows = _ingest(p, tmp_path, name="b", passwords=["pw1"])
    try:
        assert rows[f"ev{ev}:/e.ab"]["status"] == "ok"
        assert any(v.startswith(f"ev{ev}:/e.ab!/") for v in rows)
    finally:
        c.close()


def test_reprocess_resume_duplicate_and_content_on_single_file(tmp_path):
    p = tmp_path / "src" / "f.clbx"
    p.parent.mkdir()
    build_clbx(str(p))
    c, ev, rows = _ingest(p, tmp_path)
    try:
        n0 = len(rows)
        man = _ev(c, ev)["manifest_sha256"]
        from analyser.ingest.reprocess import check_duplicate
        d = check_duplicate(c.db, str(p), "file")
        assert d["duplicate"] and d["matches"][0]["match"] == "identical"
        from analyser.api.content import source_path
        r = c.db.execute("SELECT * FROM items WHERE vpath=?", (f"ev{ev}:/f.clbx",)).fetchone()
        assert source_path(c.db, r) == str(p)
        cur = c.db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest','queued',?)",
                           (json.dumps({"evidence_id": ev, "reprocess": {"scope": "all"}}),))
        jid = cur.lastrowid
        c.db.commit()
        cp = c.path
    finally:
        c.close()
    run_job(cp, jid)          # re-process from the case store
    c = Case(cp)
    try:
        assert c.db.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()[0] == "done"
        assert len(_rows(c, ev)) == n0 and _ev(c, ev)["manifest_sha256"] == man
    finally:
        c.close()


def test_interrupted_single_file_job_resumes(tmp_path):
    """A job interrupted after the scan (items exist) starts over: the single file is scanned again."""
    p = tmp_path / "src" / "f.clbx"
    p.parent.mkdir()
    build_clbx(str(p))
    from analyser.ingest.job import Ingestor
    c = Case.create(str(tmp_path / "ws"), "mob")
    ev, job = add_evidence(c, str(p), "", None, {"workers": 0, "ocr": False}, None)
    ing = Ingestor(c, job)
    ing.check_source()
    ing.prepare()
    ing.scan()
    c.db.commit()
    assert f"ev{ev}:/f.clbx" in _rows(c, ev)
    cp = c.path
    c.close()
    run_job(cp, job)
    c = Case(cp)
    try:
        assert _ev(c, ev)["status"] == "done"
        rows = _rows(c, ev)
        assert sum(1 for v in rows if v == f"ev{ev}:/f.clbx") == 1 and len(rows) > 5
    finally:
        c.close()


def test_api_probe_add_duplicate_and_source(tmp_path):
    p = tmp_path / "src" / "p.ab"
    p.parent.mkdir()
    build_adb(str(p))
    from analyser.api.app import create_app
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        r = cl.post("/api/process/mobile-probe", json={"path": str(p)})
        assert r.status_code == 200 and r.json()["container"] == "adb_backup"
        assert cl.post("/api/process/mobile-probe", json={"path": str(tmp_path / "nope")}).status_code == 400
        cid = cl.post("/api/cases", json={"name": "Mob", "examiner": "t"}).json()["id"]
        r = cl.post(f"/api/cases/{cid}/process/check-duplicate", json={"path": str(p), "kind": "mobile"})
        assert r.status_code == 200 and r.json()["kind"] == "file" and not r.json()["duplicate"]
        x = tmp_path / "src" / "a.xry"
        x.write_bytes(b"\0" * 32)
        r = cl.post(f"/api/cases/{cid}/evidence", json={"path": str(x), "kind": "mobile"})
        assert r.status_code == 400
        r = cl.post(f"/api/cases/{cid}/evidence", json={"path": str(p), "kind": "mobile",
                                                        "options": {"workers": 0, "ocr": False}})
        assert r.status_code == 200, r.text
        ev = r.json()["evidence_id"]
        s = cl.get(f"/api/cases/{cid}/evidence/{ev}/source").json()
        assert s["kind"] == "file" and s["container"] == "adb_backup" and s["files"][0]["rel"] == "p.ab"
        assert "path" not in s["files"][0]


def test_portable_source_available(tmp_path):
    p = tmp_path / "src" / "p.ab"
    p.parent.mkdir()
    build_adb(str(p))
    from analyser.features.portable import _evidence_status
    c, ev, _r = _ingest(p, tmp_path)
    try:
        assert _evidence_status(c.db)[0]["source_available"] is True
    finally:
        c.close()


def test_oxygen_backup_probe_and_single_file(tmp_path):
    """Oxygen .ofb (importer: analyser/ingest/logical/oxygen.py) is detected by content and added as one file."""
    ox = pytest.importorskip("tests.test_oxygen_backup")
    p = ox.android_ofb(tmp_path)
    r = FE.probe(p)
    assert r["mobile"] and r["supported"] and r["container"] and "Oxygen" in r["label"]
    c, ev, rows = _ingest(p, tmp_path)
    try:
        assert _ev(c, ev)["status"] == "done"
        assert any(v.startswith(f"ev{ev}:/{os.path.basename(p)}!/") for v in rows)
        assert FE.evidence_source(c.db, ev)["files"][0]["sha256"] == _sha(p)
    finally:
        c.close()
