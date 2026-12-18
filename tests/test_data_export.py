"""Data export engine (analyser/features/data_export): planner (tree / category / deleted / carved), writer
(Windows-safe names, collisions, timestamps, hash verification, resume), ZIP / split / AES-256, manifest, history,
audit, read-only rules.

The synthetic case is built directly in SQLite with a small raw "disk image" file: listed-only items (content not
stored in the case) are read from that file through their locator (a test locator kind handled by a patched
analyser.ingest.image_ingest.open_locator). A second test (needs libfsntfs) exports from a real NTFS image with
deleted, partially overwritten, overwritten and metadata-carved files (tests/fixtures/images/synth_mbr.raw.gz +
validation/recovery_validation.py). Synthetic data only."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import time
import zipfile

import pytest

from analyser.core.case import Case

T0 = 1709280000.0          # 2024-03-01 08:00 UTC
LONG_DIR = "D" * 300
JPEG = b"\xff\xd8\xff\xe0" + b"synthetic-jpeg-" * 40
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-png-" * 30


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _zip_bytes() -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("inner/a.txt", "member a")
        z.writestr("b.txt", "member b")
    return b.getvalue()


class Builder:
    def __init__(self, case: Case, raw: str):
        self.c = case
        self.db = case.db
        self.raw = raw
        self.ids: dict[str, int] = {}
        self.raw_bytes = open(raw, "rb").read()
        self.n = 0

    def add(self, vpath, data=None, *, ev=1, store=True, is_dir=0, is_container=0, category=None, mtime=None,
            fs=None, rec=None, meta=None, depth=None, image_range=None, sig=None, parent=None):
        self.n += 1
        name = vpath.rsplit("/", 1)[-1].split("!/")[-1]
        if "!/" in vpath.rsplit("/", 1)[-1]:
            name = vpath.rsplit("!/", 1)[-1].rsplit("/", 1)[-1]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name[1:] else ""
        sha = md5 = None
        if image_range is not None:
            data_for_hash = self.raw_bytes[image_range[0]:image_range[0] + image_range[1]]
            sha, md5 = _sha(data_for_hash), hashlib.md5(data_for_hash).hexdigest()
        if data is not None:
            sha, md5 = _sha(data), hashlib.md5(data).hexdigest()
            if store:
                self.c.cas.put_bytes(data, sha)
        size = len(data) if data is not None else (image_range[1] if image_range else None)
        depth = depth if depth is not None else vpath.count("!/")
        cur = self.db.execute(
            "INSERT INTO items(evidence_id, parent_id, vpath, name, ext, is_dir, is_container, archive_depth, size, "
            "category, mtime, atime, ctime, md5, sha256, stored, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev, parent, vpath, name, ext, is_dir, is_container, depth, size, category or ("Folder" if is_dir else
                                                                                         "Unknown"),
             mtime, mtime + 3600 if mtime else None, mtime - 3600 if mtime else None, md5, sha,
             1 if (data is not None and store) else 0, json.dumps(meta) if meta else None))
        iid = cur.lastrowid
        self.ids[vpath] = iid
        if fs is not None or image_range is not None:
            loc = None
            if image_range is not None:
                loc = json.dumps({"kind": "dxtest", "image": self.raw, "offset": image_range[0],
                                  "length": image_range[1]})
            f = fs or {}
            self.db.execute("INSERT INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, locator, note) "
                            "VALUES (?,?,?,?,?,?,?)", (iid, "p1", "ntfs", 0 if f.get("deleted") else 1,
                                                       1 if f.get("deleted") else 0, f.get("locator", loc),
                                                       f.get("note")))
        if rec is not None:
            self.db.execute("INSERT INTO recovery_status(item_id, status, ranges, overwritten_pct) VALUES (?,?,?,?)",
                            (iid, rec["status"], json.dumps(rec.get("ranges")) if rec.get("ranges") else None,
                             rec.get("pct")))
        if sig is not None:
            self.db.execute("INSERT INTO sig_analysis(item_id, status, name_ext, true_ext, true_category) VALUES "
                            "(?,?,?,?,?)", (iid, "mismatch", ext, sig[0], sig[1]))
        return iid


def _open_locator_patch(orig):
    def f(loc):
        if loc.get("kind") == "dxtest":
            fh = open(loc["image"], "rb")
            fh.seek(int(loc["offset"]))
            return io.BytesIO(fh.read(int(loc["length"])))
        return orig(loc)
    return f


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from analyser.ingest import image_ingest
    monkeypatch.setattr(image_ingest, "open_locator", _open_locator_patch(image_ingest.open_locator))
    raw = str(tmp_path / "disk.raw")
    with open(raw, "wb") as f:
        f.write(bytes(range(256)) * 64)                      # 16 KiB "image"
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "DX Synthetic", examiner="SI Test")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'Laptop HDD', ?, ?, 'done')",
               (raw, T0))
    db.execute("INSERT INTO evidence_image(evidence_id, image_path, format) VALUES (1, ?, 'raw')", (raw,))
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (2, 'Old disk', "
               "'/nonexistent/old.E01', ?, 'done')", (T0,))
    db.execute("INSERT INTO evidence_image(evidence_id, image_path, format) VALUES (2, '/nonexistent/old.E01', 'ewf')")
    b = Builder(case, raw)
    P = "ev1:/Partition 1 (NTFS)"
    for d in (P, f"{P}/Users", f"{P}/Users/Ravi", f"{P}/Windows", f"{P}/Windows/System32",
              f"{P}/{LONG_DIR}", f"{P}/[Recovered by metadata carving]", f"{P}/[Carved files]", f"{P}/[File slack]"):
        b.add(d, is_dir=1, mtime=T0 - 86400)
    R = f"{P}/Users/Ravi"
    report = b"%PDF-1.4 synthetic report\n%%EOF"
    b.add(f"{R}/report.pdf", report, category="PDF", mtime=T0)
    b.add(f"{R}/photo.jpg", JPEG, category="Picture", mtime=T0 + 60)
    b.add(f"{R}/copy_of_report.pdf", report, category="PDF", mtime=T0 + 120)
    b.add(f"{R}/document.doc", PNG, category="Word Processing", mtime=T0, sig=("png", "Picture"))
    b.add(f"{R}/a:b?.txt", b"illegal chars", category="Text", mtime=T0)
    b.add(f"{R}/CON.txt", b"reserved name", category="Text", mtime=T0)
    b.add(f"{R}/notes. ", b"trailing dot space", category="Text", mtime=T0)
    b.add(f"{R}/Readme.TXT", b"upper", category="Text", mtime=T0)
    b.add(f"{R}/README.txt", b"lower", category="Text", mtime=T0)
    b.add(f"{P}/{LONG_DIR}/{'n' * 280}.txt", b"long name", category="Text", mtime=T0)
    b.add(f"{P}/Windows/System32/SYSTEM", None, store=False, category="Data File", mtime=T0, image_range=(4096, 1000))
    zb = _zip_bytes()
    b.add(f"{R}/bundle.zip", zb, is_container=1, category="Archive", mtime=T0)
    b.add(f"{R}/bundle.zip!/inner", is_dir=1, is_container=1)
    b.add(f"{R}/bundle.zip!/inner/a.txt", b"member a", category="Text", mtime=T0)
    b.add(f"{R}/bundle.zip!/b.txt", b"member b", category="Text", mtime=T0)
    b.add(f"{R}/mail.eml", b"From: a@example.test\r\nSubject: invoice\r\n\r\nsee attachment", is_container=1,
          category="Email", mtime=T0)
    b.add(f"{R}/mail.eml!/invoice.pdf", b"%PDF-1.4 invoice", category="PDF", mtime=T0)
    # deleted files
    b.add(f"{R}/old.docx", b"PK\x03\x04 deleted docx", category="Word Processing", mtime=T0 - 10,
          fs={"deleted": 1}, rec={"status": "recoverable"})
    b.add(f"{R}/partial.txt", b"0123456789abcdef", category="Text", mtime=T0, fs={"deleted": 1},
          rec={"status": "partially_overwritten", "ranges": [[4, 4]], "pct": 25.0})
    b.add(f"{R}/gone.jpg", None, store=False, category="Picture", mtime=T0, fs={"deleted": 1, "locator": None},
          rec={"status": "overwritten", "ranges": [[0, 4096]], "pct": 100.0})
    # metadata carving
    MC = f"{P}/[Recovered by metadata carving]"
    b.add(f"{MC}/secret.txt", b"recovered by metadata carving", category="Text", mtime=T0,
          meta={"metacarved": {"kind": "ntfs.file_record", "original_path": "/Users/Ravi/secret.txt",
                               "source_offset": 12345}}, fs={"deleted": 1}, rec={"status": "recoverable"})
    b.add(f"{MC}/lost.doc", None, store=False, category="Word Processing", mtime=T0,
          meta={"metacarved": {"kind": "ntfs.file_record", "original_path": "/lost.doc"},
                "processing": "listed_only",
                "listed_reason": "metadata only: content overwritten - every cluster is now allocated to another file"},
          fs={"deleted": 1, "locator": None})
    # file carving
    CF = f"{P}/[Carved files]"
    b.add(f"{CF}/Carved_2048.jpg", JPEG + b"x", category="Picture",
          meta={"carved": {"source_offset": 1048576, "sector": 2048, "type": "jpg", "method": "header-footer",
                           "validation": "valid", "complete": True, "source": "unallocated"}}, fs={})
    b.add(f"{CF}/Carved_4096_17.pdf", b"%PDF-1.4 partial carve", category="PDF",
          meta={"carved": {"source_offset": 2097169, "sector": 4096, "type": "pdf", "method": "header-size",
                           "validation": "partial", "complete": False, "detail": "no %%EOF",
                           "runs": [[2097169, 512], [3000000, 100]]}}, fs={})
    b.add(f"{CF}/Carved_8192.jpg", JPEG, category="Picture",
          meta={"carved": {"source_offset": 4194304, "sector": 8192, "type": "jpg", "validation": "valid",
                           "complete": True, "duplicate_of": f"{R}/photo.jpg"}}, fs={})
    b.add(f"{P}/[File slack]/Slack_100_8.txt", b"slack text", category="Text",
          meta={"carved": {"source_offset": 51208, "sector": 100, "type": "txt", "validation": "valid",
                           "complete": True, "source": "slack", "slack_of": f"{R}/report.pdf"}}, fs={})
    b.add(f"{P}/[Unallocated clusters]", None, store=False, category="Unknown",
          meta={"virtual": "unallocated"}, image_range=(0, 512))
    # evidence 2: image not reachable
    b.add("ev2:/Partition 1 (FAT32)", ev=2, is_dir=1)
    b.add("ev2:/Partition 1 (FAT32)/x.bin", None, ev=2, store=False, category="Data File", mtime=T0,
          fs={"locator": json.dumps({"kind": "fs", "image": "/nonexistent/old.E01"})})
    # parsed records (app data) from a chat database
    db_id = b.add(f"{R}/msgstore.db", b"SQLite format 3\x00 synthetic", category="Database", mtime=T0)
    for i, (sender, text) in enumerate([("Ravi", "hello"), ("(device owner)", "hi"), ("Ravi", "meet at 5")]):
        db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?,?)",
                   (db_id, "chat.message", "Chat", T0 + i * 60, text, json.dumps(
                       {"chat": "Ravi", "sender": sender, "text": text, "app": "WhatsApp",
                        **({"attachment": "photo.jpg"} if i == 0 else {})})))
    db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?,?)",
               (db_id, "sqlite.recovered_record", "Database", None, "Recovered deleted record", json.dumps(
                   {"table": "messages", "rowid": 7, "values": {"text": "deleted msg"}, "source": "freelist_page",
                    "page": 3, "offset": 100, "complete": True})))
    db.commit()
    case.close()
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    with TestClient(create_app(str(ws))) as client:
        cid = client.get("/api/cases").json()[0]["id"]
        yield {"client": client, "cid": cid, "ids": b.ids, "raw": raw, "case_path": [
            os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case")][0], "tmp": tmp_path,
               "report": report}


def _api(env, method, path, **kw):
    r = env["client"].request(method, f"/api/cases/{env['cid']}{path}", headers={"X-Examiner": "SI Test"}, **kw)
    assert r.status_code == 200, (path, r.status_code, r.text[:500])
    return r.json()


def _wait(env, job_id, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        j = _api(env, "GET", f"/data-export/jobs/{job_id}")
        if j["status"] in ("done", "failed", "cancelled") and j["phase"] in ("done", "cancelled", None) or \
                j["status"] == "failed":
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def _run(env, body, dest_name="out"):
    dest = str(env["tmp"] / dest_name)
    body = {**body, "output": {"kind": "folder", **(body.get("output") or {}), "dest": dest}}
    r = _api(env, "POST", "/data-export/start", json=body)
    j = _wait(env, r["job_id"])
    assert j["status"] == "done", j
    root = j["result"]["export_root"]
    return root, j, _manifest(root)


def _manifest(root):
    with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    return m


def _rows(m, vpath_end):
    return [r for r in m["entries"] if (r["original_vpath"] or "").endswith(vpath_end)]


def _files(root):
    out = set()
    for dp, _, fn in os.walk(root):
        for f in fn:
            out.add(os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/"))
    return out


# ================================================================================================ unit: names
def test_safe_names_and_collisions():
    from analyser.features.data_export.names import PathAllocator, safe_segment
    assert safe_segment('a:b?.txt') == "a_b_.txt"
    assert safe_segment("CON.txt") == "_CON.txt" and safe_segment("lpt1") == "_lpt1"
    assert safe_segment("notes. ") == "notes"
    s = safe_segment("x" * 300 + ".txt")
    assert len(s) <= 255 and s.endswith(".txt") and "~" in s
    hindi = safe_segment("रिपोर्ट" * 60 + ".pdf")
    assert len(hindi.encode("utf-8")) <= 255 and hindi.endswith(".pdf")
    a = PathAllocator()
    assert a.file(["E", "d", "Readme.TXT"]) == "E/d/Readme.TXT"
    assert a.file(["E", "d", "README.txt"]) == "E/d/README (2).txt"
    assert a.file(["E", "d", "a:b"]) == "E/d/a_b"
    assert a.file(["E", "d", "a_b"]) == "E/d/a_b (2)"
    # a folder named like an existing file
    assert a.file(["E", "d", "a_b", "x.txt"]) == "E/d/a_b (3)/x.txt"
    assert a.file(["manifest.csv"]) == "manifest (2).csv"
    capped = PathAllocator(max_path=80).file(["Ev", "P"] + ["folder%02d" % i for i in range(20)] + ["file.txt"])
    assert len(capped) <= 80 and capped.endswith("file.txt") and "~" in capped


# ================================================================================================ plan
def test_plan_counts_and_determinism(env):
    body = {"mode": "tree", "scope": {"all": True}}
    p1 = _api(env, "POST", "/data-export/plan", json=body)
    p2 = _api(env, "POST", "/data-export/plan", json=body)
    assert p1["sample"] == p2["sample"] and p1["by_status"] == p2["by_status"]
    assert p1["by_status"]["manifest_only"] >= 3          # gone.jpg, lost.doc, ev2 x.bin
    assert p1["files"] > 10 and p1["bytes"] > 0
    reasons = {s["reason"] for s in p1["skipped"]}
    assert any("not reachable" in r for r in reasons)
    assert any("overwritten" in r for r in reasons)
    assert p1["free_space_ok"] is None                     # no dest given
    bad = env["client"].post(f"/api/cases/{env['cid']}/data-export/plan", json={"mode": "nope"})
    assert bad.status_code == 400
    inside = env["client"].post(f"/api/cases/{env['cid']}/data-export/plan",
                                json={"mode": "tree", "output": {"dest": os.path.join(env["case_path"], "x")}})
    assert inside.status_code == 400 and "inside the case" in inside.text


def test_plan_performance_large_synthetic(tmp_path):
    """Planner throughput on 200,000 synthetic items (extrapolates to 1M in < 60 s on a normal PC)."""
    from analyser.features.data_export.plan import Planner, Summary
    from analyser.features.data_export.request import normalise
    ws = tmp_path / "big"
    case = Case.create(str(ws), "Big")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'E', '/x', 1, 'done')")
    rows = []
    n = 200_000
    for i in range(n):
        rows.append((1, f"ev1:/P/d{i // 500}/f{i}.txt", f"f{i}.txt", "txt", 0, 10, "Text", "%064x" % i, 1))
    db.executemany("INSERT INTO items(evidence_id, vpath, name, ext, is_dir, size, category, sha256, stored) "
                   "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO blobs(sha256, pack_no, offset, orig_len, chunks) VALUES (?,0,0,10,'[]')",
                   [(r[7],) for r in rows])
    db.commit()
    for mode in ("tree", "category"):
        t0 = time.time()
        s = Summary()
        for e in Planner(db, case.path, normalise({"mode": mode}, need_dest=False)).entries():
            s.add(e)
        dt = time.time() - t0
        assert s.files == n
        assert dt < 30, f"{mode}: {dt:.1f}s for {n} items"
    case.close()


# ================================================================================================ tree
def test_tree_export_layout_hashes_times(env):
    root, j, m = _run(env, {"mode": "tree", "scope": {"all": True}, "title": "Tree export"})
    files = _files(root)
    L = "Laptop HDD/Partition 1 (NTFS)"
    for p in (f"{L}/Users/Ravi/report.pdf", f"{L}/Users/Ravi/copy_of_report.pdf", f"{L}/Users/Ravi/a_b_.txt",
              f"{L}/Users/Ravi/_CON.txt", f"{L}/Users/Ravi/notes", f"{L}/Users/Ravi/Readme.TXT",
              f"{L}/Users/Ravi/README (2).txt", f"{L}/Users/Ravi/bundle.zip", f"{L}/Users/Ravi/mail.eml",
              f"{L}/[Deleted]/Users/Ravi/old.docx", f"{L}/[Deleted]/Users/Ravi/partial.txt",
              f"{L}/[Recovered by metadata carving]/secret.txt", f"{L}/Windows/System32/SYSTEM",
              "manifest.csv", "manifest.json", "manifest.xlsx", "export_log.txt", "export_summary.pdf"):
        assert p in files, (p, sorted(files))
    assert not any("gone.jpg" in f or "lost.doc" in f for f in files)          # overwritten: never exported
    assert not any("[expanded]" in f for f in files)                          # containers not expanded
    assert not any("[Carved files]" in f or "[File slack]" in f for f in files)  # carving not included by default
    assert not any(f.endswith(".dxpart") or f.startswith(".dx_") for f in files)
    longf = [f for f in files if f.startswith(f"{L}/DDD")]
    assert len(longf) == 1 and all(len(s) <= 255 for s in longf[0].split("/")) and "~" in longf[0]
    # listed-only file read from the image
    with open(os.path.join(root, L, "Windows/System32/SYSTEM"), "rb") as f:
        raw = open(env["raw"], "rb").read()
        assert f.read() == raw[4096:5096]
    # timestamps restored
    st = os.stat(os.path.join(root, L, "Users/Ravi/report.pdf"))
    assert abs(st.st_mtime - T0) < 1 and abs(st.st_atime - (T0 + 3600)) < 1
    assert abs(os.stat(os.path.join(root, L, "Users")).st_mtime - (T0 - 86400)) < 1
    # manifest rows
    gone = _rows(m, "gone.jpg")[0]
    assert gone["status"] == "manifest_only" and "overwritten" in gone["reason"] and not gone["export_path"]
    assert gone["deleted_status"] == "overwritten"
    lost = _rows(m, "lost.doc")[0]
    assert lost["status"] == "manifest_only" and "overwritten" in lost["reason"]
    part = _rows(m, "partial.txt")[0]
    assert part["result"] == "exported" and part["deleted_status"] == "partially_overwritten"
    assert json.loads(part["overwritten_ranges"]) == [[4, 4]]
    x = _rows(m, "x.bin")[0]
    assert x["status"] == "manifest_only" and "not reachable" in x["reason"]
    virt = _rows(m, "[Unallocated clusters]")[0]
    assert virt["status"] == "skip"
    rep = _rows(m, "/report.pdf")[0]
    assert rep["hash_check"] == "verified" and rep["exported_sha256"] == rep["sha256"] == _sha(env["report"])
    assert rep["modified_utc"] == "2024-03-01T08:00:00Z" and rep["modified_local"].endswith("+0530")
    exported = [r for r in m["entries"] if r["result"] == "exported"]
    assert exported and all(r["hash_check"].startswith("verified") for r in exported)
    # manifest.csv sha256 = job result = history = audit
    sha = hashlib.sha256(open(os.path.join(root, "manifest.csv"), "rb").read()).hexdigest()
    assert j["result"]["manifest_sha256"] == sha
    h = _api(env, "GET", "/data-export/history")["items"][0]
    assert h["manifest_sha256"] == sha and h["status"] == "done" and h["mode"] == "tree" and h["by_user"] == "SI Test"
    audit = _api(env, "GET", "/audit?action=data_export")["items"]
    assert {a["action"] for a in audit} >= {"data_export.start", "data_export.done"}
    done = [a for a in audit if a["action"] == "data_export.done"][0]
    assert done["detail"]["manifest_sha256"] == sha
    log = open(os.path.join(root, "export_log.txt"), encoding="utf-8").read()
    assert sha in log and "summary PDF written" in log, log
    # nothing written inside the case folder
    assert not any("Partition" in f for f in os.listdir(env["case_path"]))


def test_tree_determinism_same_manifest(env):
    body = {"mode": "tree", "scope": {"all": True}, "title": "Same"}
    r1, j1, _ = _run(env, body, "d1")
    r2, j2, _ = _run(env, body, "d2")
    assert j1["result"]["manifest_sha256"] == j2["result"]["manifest_sha256"]
    assert _files(r1) - {"export_summary.pdf", "export_log.txt", "manifest.xlsx"} == \
        _files(r2) - {"export_summary.pdf", "export_log.txt", "manifest.xlsx"}


def test_tree_expand_containers_and_explicit_scope(env):
    root, _, m = _run(env, {"mode": "tree", "options": {"expand_containers": True, "include_carved": True,
                                                        "include_slack": True}})
    files = _files(root)
    L = "Laptop HDD/Partition 1 (NTFS)"
    assert f"{L}/Users/Ravi/bundle.zip [expanded]/inner/a.txt" in files
    assert f"{L}/Users/Ravi/bundle.zip [expanded]/b.txt" in files
    assert f"{L}/Users/Ravi/mail.eml [expanded]/invoice.pdf" in files
    assert f"{L}/[Carved files]/Carved_2048.jpg" in files and f"{L}/[File slack]/Slack_100_8.txt" in files
    assert f"{L}/[Carved files]/Carved_8192.jpg" not in files      # carved duplicate skipped by default
    dup = _rows(m, "Carved_8192.jpg")[0]
    assert dup["status"] == "skip" and "duplicate" in dup["reason"] and dup["duplicate_of"].endswith("photo.jpg")
    # explicit selection: one attachment + one folder sub-tree, no expansion option
    ids = env["ids"]
    root2, _, _ = _run(env, {"mode": "tree", "scope": {"item_ids": [
        ids["ev1:/Partition 1 (NTFS)/Users/Ravi/mail.eml!/invoice.pdf"], ids["ev1:/Partition 1 (NTFS)/Windows"]]}},
        "sel")
    f2 = _files(root2) - {"manifest.csv", "manifest.json", "manifest.xlsx", "export_log.txt", "export_summary.pdf"}
    assert f2 == {f"{L}/Users/Ravi/mail.eml [expanded]/invoice.pdf", f"{L}/Windows/System32/SYSTEM"}


# ================================================================================================ category
def test_category_mode_signature_vs_extension_dedupe_app_data(env):
    root, _, m = _run(env, {"mode": "category", "filters": {"dedupe": "hash"}})
    files = _files(root)
    assert "Documents/PDF/report.pdf" in files and "Documents/PDF/copy_of_report.pdf" not in files
    cp = _rows(m, "copy_of_report.pdf")[0]
    assert cp["status"] == "skip" and cp["duplicate_of"] == "Documents/PDF/report.pdf"
    assert "Media/Picture/document.doc" in files                     # true type by signature
    assert "Documents/Word Processing/[Deleted]/old.docx" in files
    assert "Documents/Text/[Recovered by metadata carving]/secret.txt" in files
    from analyser.features.data_export import renderers  # noqa: F401  (DX-2)
    assert any(f.startswith("Chats/") for f in files), sorted(files)
    assert any(r["entry_type"].startswith("app data") for r in m["entries"])
    att = [r for r in m["entries"] if r["entry_type"] == "attachment"]
    assert att and att[0]["export_path"].startswith("Chats/") and "/attachments/" in att[0]["export_path"]
    assert att[0]["exported_sha256"] == _sha(JPEG) and att[0]["hash_check"] == "verified"
    assert att[0]["export_path"] in files
    root2, _, _ = _run(env, {"mode": "category", "options": {"category_by": "extension", "app_data": False,
                                                             "category_layout": "keep_path"},
                             "filters": {"categories": ["Word Processing"]}}, "cat2")
    f2 = _files(root2)
    assert "Documents/Word Processing/Laptop HDD/Partition 1 (NTFS)/Users/Ravi/document.doc" in f2
    assert "Documents/Word Processing/Laptop HDD/Partition 1 (NTFS)/[Deleted]/Users/Ravi/old.docx" in f2
    assert not any(f.startswith("Documents/PDF") or f.startswith("Chats") for f in f2)


# ================================================================================================ deleted / carved
def test_deleted_mode(env):
    root, _, m = _run(env, {"mode": "deleted"})
    files = _files(root)
    assert "Deleted/Documents/Word Processing/old.docx" in files
    assert "Deleted/Documents/Text/partial.txt" in files
    assert "Deleted/Documents/Text/[Recovered by metadata carving]/secret.txt" in files
    assert not any("report.pdf" in f for f in files)                   # live files are not part of it
    assert not any("gone.jpg" in f for f in files)
    gone = _rows(m, "gone.jpg")[0]
    assert gone["status"] == "manifest_only"
    assert any(f.startswith("Deleted/Database records/") for f in files), sorted(files)


def test_carved_mode(env):
    root, _, m = _run(env, {"mode": "carved"})
    files = _files(root)
    assert "Carved/Media/Picture/JPG/Carved_2048.jpg" in files
    assert "Carved/Documents/PDF/PDF/Carved_4096_17.pdf" in files
    assert "Carved/[File slack]/Documents/Text/TXT/Slack_100_8.txt" in files
    assert not any("Carved_8192" in f for f in files)
    c = _rows(m, "Carved_4096_17.pdf")[0]
    assert c["carve_offset"] == 2097169 and c["carve_complete"] is False and json.loads(c["carve_fragments"])
    root2, _, m2 = _run(env, {"mode": "carved", "options": {"carved_split_partial": True, "carved_duplicates": "mark",
                                                            "include_slack": False}}, "carved2")
    f2 = _files(root2)
    assert "Carved/[Partial]/Documents/PDF/PDF/Carved_4096_17.pdf" in f2
    assert "Carved/Media/Picture/JPG/Carved_8192.jpg" in f2
    assert not any("Slack_" in f for f in f2)
    assert "duplicate" in _rows(m2, "Carved_8192.jpg")[0]["reason"]


# ================================================================================================ ZIP
def test_zip_plain_aes_and_split(env):
    from analyser.features.data_export.zipw import hash_member
    root, j, m = _run(env, {"mode": "tree", "output": {"kind": "zip"}, "title": "Zipped"})
    z = os.path.join(root, "Zipped.zip")
    assert os.path.isfile(z) and j["result"]["volumes"][0]["name"] == "Zipped.zip"
    with zipfile.ZipFile(z) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        arc = "Laptop HDD/Partition 1 (NTFS)/Users/Ravi/report.pdf"
        assert arc in names
        info = zf.getinfo(arc)
        assert info.date_time[:3] == (2024, 3, 1) and info.date_time[3] == 13   # 08:00 UTC in Asia/Kolkata
        assert zf.read(arc) == env["report"]
    assert all(r["hash_check"].startswith("verified") for r in m["entries"] if r["result"] == "exported")
    if shutil.which("unzip"):
        assert subprocess.run(["unzip", "-tq", z], capture_output=True).returncode == 0
    # AES-256
    root, j, m = _run(env, {"mode": "tree", "output": {"kind": "zip", "password": "s3cret!"}, "title": "Enc"}, "enc")
    z = os.path.join(root, "Enc.zip")
    with zipfile.ZipFile(z) as zf:
        info = zf.getinfo("Laptop HDD/Partition 1 (NTFS)/Users/Ravi/report.pdf")
        assert info.compress_type == 99
        assert hash_member(zf, info, "s3cret!")[0] == _sha(env["report"])
        with pytest.raises(Exception):
            hash_member(zf, info, "wrong")
    assert not os.path.exists(os.path.join(root, ".dx_state.sqlite"))
    assert "s3cret" not in open(os.path.join(root, "manifest.json"), encoding="utf-8").read()
    assert "s3cret" not in json.dumps(_api(env, "GET", "/data-export/history"))
    if shutil.which("7z"):
        r = subprocess.run(["7z", "t", "-ps3cret!", z], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        out = env["tmp"] / "7zout"
        subprocess.run(["7z", "x", "-ps3cret!", f"-o{out}", z], capture_output=True, check=True)
        assert open(out / "Laptop HDD/Partition 1 (NTFS)/Users/Ravi/report.pdf", "rb").read() == env["report"]
    # split into small volumes
    root, j, m = _run(env, {"mode": "tree", "output": {"kind": "zip", "split_gb": 0.0000015}, "title": "Split"},
                      "split")
    vols = j["result"]["volumes"]
    assert len(vols) > 2 and vols[0]["name"] == "Split.part001.zip"
    seen = {}
    for v in vols:
        with zipfile.ZipFile(os.path.join(root, v["name"])) as zf:
            assert zf.testzip() is None
            for n in zf.namelist():
                seen[n] = v["name"]
    for r in m["entries"]:
        if r["result"] == "exported" and r["entry_type"] == "file":
            assert seen[r["export_path"]] == r["volume"]


# ================================================================================================ resume
@pytest.mark.parametrize("kind", ["folder", "zip"])
def test_resume_after_interruption(env, monkeypatch, kind):
    from analyser.features.data_export import writer as W
    orig = W.Exporter._file
    calls = {"n": 0}

    def flaky(self, e, row):
        calls["n"] += 1
        if calls["n"] == 6:
            raise KeyboardInterrupt("simulated power cut")
        return orig(self, e, row)
    monkeypatch.setattr(W.Exporter, "_file", flaky)
    dest = str(env["tmp"] / f"res-{kind}")
    body = {"mode": "tree", "title": "Resumable", "output": {"kind": kind, "dest": dest}}
    r = _api(env, "POST", "/data-export/start", json=body)
    j = _wait(env, r["job_id"])
    assert j["status"] == "failed" and j["resumable"], j
    root = j["result"]["export_root"]
    assert os.path.isfile(os.path.join(root, ".dx_state.sqlite"))
    monkeypatch.setattr(W.Exporter, "_file", orig)
    r2 = _api(env, "POST", f"/data-export/jobs/{r['job_id']}/resume", json={})
    j2 = _wait(env, r2["job_id"])
    assert j2["status"] == "done", j2
    assert j2["result"]["export_root"] == root
    m = _manifest(root)
    ok = [x for x in m["entries"] if x["result"] == "exported"]
    # identical to an uninterrupted run
    ref_root, _, ref = _run(env, {**body, "title": "Resumable"}, f"ref-{kind}")
    assert [(x["seq"], x["export_path"], x["result"], x["exported_sha256"]) for x in m["entries"]] == \
        [(x["seq"], x["export_path"], x["result"], x["exported_sha256"]) for x in ref["entries"]]
    assert ok and all(x["hash_check"].startswith("verified") for x in ok)
    h = [x for x in _api(env, "GET", "/data-export/history")["items"] if x["export_root"] == root][0]
    assert h["resumes"] == 1 and h["status"] == "done"
    acts = {a["action"] for a in _api(env, "GET", "/audit?action=data_export")["items"]}
    assert {"data_export.failed", "data_export.resume", "data_export.done"} <= acts


def test_cancel_and_resume(env, monkeypatch):
    from analyser.features.data_export import writer as W
    orig = W.Exporter._file

    def slow(self, e, row):
        time.sleep(0.05)
        return orig(self, e, row)
    monkeypatch.setattr(W.Exporter, "_file", slow)
    dest = str(env["tmp"] / "cancel")
    r = _api(env, "POST", "/data-export/start", json={"mode": "tree", "output": {"dest": dest}})
    time.sleep(0.3)
    _api(env, "POST", f"/data-export/jobs/{r['job_id']}/cancel")
    j = _wait(env, r["job_id"])
    assert j["status"] == "cancelled" and j["resumable"]
    monkeypatch.setattr(W.Exporter, "_file", orig)
    j2 = _wait(env, _api(env, "POST", f"/data-export/jobs/{r['job_id']}/resume", json={})["job_id"])
    assert j2["status"] == "done"


# ================================================================================================ read-only / edition
def test_read_only_case_allowed_and_dest_rules(env):
    con = sqlite3.connect(os.path.join(env["case_path"], "case.db"))
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    con.commit()
    con.close()
    root, j, m = _run(env, {"mode": "deleted"}, "ro")
    assert j["status"] == "done"
    r = env["client"].post(f"/api/cases/{env['cid']}/tags", json={"name": "x"})
    assert r.status_code == 403
    bad = env["client"].post(f"/api/cases/{env['cid']}/data-export/start",
                             json={"mode": "tree", "output": {"dest": env["case_path"]}})
    assert bad.status_code == 400
    rel = env["client"].post(f"/api/cases/{env['cid']}/data-export/start", json={"mode": "tree",
                                                                                 "output": {"dest": "relative/x"}})
    assert rel.status_code == 400
    pw = env["client"].post(f"/api/cases/{env['cid']}/data-export/start",
                            json={"mode": "tree", "output": {"dest": str(env["tmp"] / "q"), "password": "abcd"}})
    assert pw.status_code == 400                                      # password needs ZIP


# ================================================================================================ real NTFS image
def _engine_ok() -> bool:
    try:
        import pyfsntfs  # noqa: F401
        return os.path.isfile(os.path.join(os.path.dirname(__file__), "fixtures", "images", "synth_mbr.raw.gz"))
    except ImportError:
        return False


@pytest.mark.skipif(not _engine_ok(), reason="libfsntfs or the image fixture is not available")
def test_real_image_deleted_export(tmp_path):
    """Ingest the synthetic NTFS/FAT/ext image with planted deleted files (recovery scenario, metadata carving on),
    then export deleted data: recoverable files are exported and match their case hash, overwritten ones are
    manifest-only, partially overwritten ones carry their ranges."""
    import gzip

    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.ingest import image_ingest as ii
    from validation.recovery_validation import build_recovery_image, evaluate_ingest
    ii.set_engine(None)
    fix = os.path.join(os.path.dirname(__file__), "fixtures", "images", "synth_mbr.raw.gz")
    clean = str(tmp_path / "clean.raw")
    with gzip.open(fix, "rb") as s, open(clean, "wb") as d:
        shutil.copyfileobj(s, d)
    img = str(tmp_path / "recovery.raw")
    truth = build_recovery_image(clean, img)
    ig = evaluate_ingest(img, truth, str(tmp_path))
    assert ig["ok"]
    ws = tmp_path / "recovery-case"
    with TestClient(create_app(str(ws))) as c:
        cid = c.get("/api/cases").json()[0]["id"]
        dest = str(tmp_path / "out")
        r = c.post(f"/api/cases/{cid}/data-export/start", json={"mode": "deleted", "output": {"dest": dest}})
        assert r.status_code == 200, r.text
        jid = r.json()["job_id"]
        for _ in range(600):
            j = c.get(f"/api/cases/{cid}/data-export/jobs/{jid}").json()
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert j["status"] == "done", j
        root = j["result"]["export_root"]
    m = _manifest(root)
    rows = {r["original_vpath"].rsplit("/", 1)[-1]: r for r in m["entries"] if r["original_vpath"]}
    over = rows["overwr_secret1.txt"]
    assert over["status"] == "manifest_only" and "overwritten" in over["reason"]
    assert not any("overwr_secret1.txt" in f for f in _files(root))
    sec = rows["deleted_secret.txt"]
    assert sec["result"] == "exported" and sec["hash_check"].startswith("verified")
    assert any(r["deleted_status"] == "partially_overwritten" and r["result"] == "exported"
               and r["overwritten_ranges"] for r in m["entries"])
    for r in m["entries"]:
        if r["result"] == "exported" and r["entry_type"] == "file":
            assert not r["hash_check"].startswith("MISMATCH"), r
    with open(os.path.join(root, "manifest.csv"), encoding="utf-8-sig") as f:
        assert len(list(csv.reader(f))) == len(m["entries"]) + 1
