"""Quick-triage listing of targeted processing (analyser/ingest/targeted.py ``targeted_listing='quick'``;
docs/validation/targeted-processing.md).

Quick triage writes every file-system entry of an NTFS volume to the compact ``fs_index`` table and creates case items
only for entries matching the module's path patterns. These tests check, on synthetic images only, that it gives the
same remote-access results (sessions, transfers, verdicts), the same analysed files and the same deleted-log recovery
as the full listing; that the listing is used as metadata only; and that "Process fully" afterwards produces the same
item tree as a full-listing run (no duplicates, ids / tags kept).
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sqlite3
import subprocess

import pytest

from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import image_ingest as ii
from analyser.ingest import targeted as T
from tests.test_image_ingest import FakeEngine

AD_TRACE = "\n".join([
    "   info 2024-03-10 04:29:58.100  gsvc  1234  5678  app.service - * Version 8.0.8",
    "   info 2024-03-10 04:30:00.200  gsvc  1234  5678  app.backend_session - Incoming session request: Caller (123456789)",
    "   info 2024-03-10 04:30:05.300  gsvc  1234  5678  app.session - Logged in from 203.0.113.50:50001 on relay 0a1b",
    "   info 2024-03-10 04:30:06.000  gsvc  1234  5678  app.session - Authenticated with permanent token.",
    "   info 2024-03-10 04:35:00.000  gsvc  1234  5678  app.file_transfer - Receiving file "
    "'C:\\Users\\ravi\\Downloads\\invoice.pdf'",
    "   info 2024-03-10 04:37:00.000  gsvc  1234  5678  app.file_transfer - Receiving file "
    "'C:\\Users\\ravi\\Downloads\\secret.xlsx'",
    "   info 2024-03-10 05:00:00.000  gsvc  1234  5678  app.session - Session closed by remote", ""])
OLD_TRACE = "\n".join([   # deleted AnyDesk log of an earlier session
    "   info 2024-02-01 09:00:00.000  gsvc  1234  5678  app.backend_session - Incoming session request: Old (111222333)",
    "   info 2024-02-01 09:00:05.000  gsvc  1234  5678  app.session - Logged in from 198.51.100.9:50001 on relay 0a1b",
    "   info 2024-02-01 09:00:06.000  gsvc  1234  5678  app.session - Authenticated with permanent token.",
    "   info 2024-02-01 09:20:00.000  gsvc  1234  5678  app.session - Session closed by remote", ""])
TV_LOG = "\n".join([
    "2024/03/10 11:30:00.100  1111  2222 S0   Connecting to partner 987654321",
    "2024/03/10 11:31:00.000  1111  2222 S0   Write file C:\\Users\\ravi\\Downloads\\report.pdf",
    "2024/03/10 11:40:00.000  1111  2222 S0   Session to 987654321 ended", ""])
INVOICE = "%PDF-1.4 synthetic invoice\n" + "0" * 2000
REPORT = "%PDF-1.4 synthetic report\n" + "1" * 900
NOISE = [f"/Users/ravi/Documents/d{i // 10}/note_{i:03d}.txt" for i in range(40)]


def _entries():
    return [
        {"path": "/ProgramData", "is_dir": True},
        {"path": "/ProgramData/AnyDesk", "is_dir": True},
        {"path": "/ProgramData/AnyDesk/ad_svc.trace", "data": AD_TRACE},
        {"path": "/ProgramData/AnyDesk/connection_trace.txt",
         "data": "Incoming    2024-03-10, 04:30    Token    123456789    555666777\n"},
        {"path": "/ProgramData/AnyDesk/ad_svc.trace.old", "name": "ad_svc.trace", "data": OLD_TRACE,
         "deleted": True},
        {"path": "/Program Files", "is_dir": True},
        {"path": "/Program Files/TeamViewer", "is_dir": True},
        {"path": "/Program Files/TeamViewer/TeamViewer15_Logfile.log", "data": TV_LOG},
        {"path": "/Users", "is_dir": True},
        {"path": "/Users/ravi", "is_dir": True},
        {"path": "/Users/ravi/NTUSER.DAT", "data": "regf hive bytes"},
        {"path": "/Users/ravi/Downloads", "is_dir": True},
        {"path": "/Users/ravi/Downloads/invoice.pdf", "data": INVOICE, "ads": {"Zone.Identifier": "[ZoneTransfer]"}},
        {"path": "/Users/ravi/Downloads/report.pdf", "data": REPORT},
        {"path": "/Users/ravi/Desktop/plan.lnk", "data": "L\x00\x00\x00 lnk bytes"},
        {"path": "/Users/ravi/Documents/old_invoice.pdf", "data": "deleted older copy", "deleted": True},
        {"path": "/Windows/System32/kernel32.dll", "data": "MZ fake dll"},
        {"path": "/Windows/Prefetch/ANYDESK.EXE-1A2B3C4D.pf", "data": "MAM prefetch"},
    ] + [{"path": p, "data": f"noise document {i}"} for i, p in enumerate(NOISE)]


@pytest.fixture
def engine():
    ii.set_engine(FakeEngine)
    FakeEngine.fail_once = set()
    FakeEngine.opened = []
    yield FakeEngine
    ii.set_engine(None)


def _run(tmp_path, name, img, listing, kind="image"):
    case = Case.create(str(tmp_path / name), name)
    cp = case.path
    ev, job = add_evidence(case, img, "PC-01", "Ravi",
                           {"workers": 0, "targeted_modules": ["remote_access"], "targeted_listing": listing},
                           "tester", kind=kind)
    case.db.execute("INSERT OR REPLACE INTO evidence_tz(evidence_id, tz_name, source, set_by, set_at) "
                    "VALUES (?,?,?,?,?)", (ev, "Asia/Kolkata", "examiner", "tester", 0))
    case.db.commit()
    case.close()
    run_job(cp, job)
    return cp, ev, job


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _ra(cp):
    from analyser.features import remote_access as R
    case = Case(cp)
    try:
        res = R.result(case.db)
        sessions = sorted((s["app"], s["direction"], str(s["remote_id"]), s["start_utc"], s["end_utc"],
                           str(s["remote_ip"])) for s in res["sessions"])
        transfers = sorted((t["app"], t["file_name"], t["direction"], t["ts_utc"], t["found"])
                           for t in res["transfers"])
        matches = {}
        for m in res["matches"]:
            t = next(x for x in res["transfers"] if x["id"] == m["transfer_id"])
            matches.setdefault(t["file_name"], []).append(m)
        return sessions, transfers, matches
    finally:
        case.close()


def _analysed(con):
    """fs paths of files whose content was read, hashed and analysed."""
    return sorted(r[0] for r in con.execute(
        "SELECT f.fs_path FROM items i JOIN fs_meta f ON f.item_id=i.id WHERE i.is_dir=0 AND i.sha256 IS NOT NULL"))


def _fake_img(tmp_path):
    p = tmp_path / "pc.E01"
    p.write_text(json.dumps({"format": "ewf", "media": "FAKE", "acquisition": {},
                             "volumes": [{"id": "p1", "fs_type": "ntfs", "entries": _entries()}]}), encoding="utf-8")
    return str(p)


# ================================================================================================= options
def test_listing_option_defaults_and_validation():
    assert T.listing_mode({"targeted_modules": ["remote_access"]}) == "quick"
    assert T.listing_mode({"targeted_modules": ["remote_access"], "targeted_listing": "full"}) == "full"
    assert T.listing_mode({}) is None
    with pytest.raises(ValueError):
        T.validate({"targeted_modules": ["remote_access"], "targeted_listing": "fast"})
    T.validate({"targeted_modules": ["remote_access"], "targeted_listing": "quick"})
    assert "quick triage" in T.listing_text({"targeted_modules": ["remote_access"]})


def test_selector_index_equals_brute_force():
    """The pattern index (folder-candidate cache, prefix keys) gives exactly the result of testing every pattern."""
    s = T.Selector(["remote_access"])
    rnd = random.Random(7)
    segs = ["Users", "ravi", "AppData", "Roaming", "Local", "AnyDesk", "TeamViewer", "Documents", "Downloads",
            "Windows", "System32", "config", "winevt", "Logs", "Prefetch", "ProgramData", "Recent", "data", "media",
            "0", "Android", "com.anydesk.anydeskandroid", "files", "Library", "Logs", "home", ".anydesk", "x01",
            "Microsoft", "Windows", "Desktop", "databases", "$Extend"]
    names = ["ad.trace", "ad_svc.trace", "connection_trace.txt", "NTUSER.DAT", "ntuser.dat.LOG1", "SYSTEM",
             "a.lnk", "b.pf", "TeamViewer15_Logfile.log", "Connections_incoming.txt", "mmssms.db", "notes.txt",
             "x.docx", "Security.evtx", "file_0001.dat", "user.conf", "$UsnJrnl:$J", "plan.automaticDestinations-ms"]
    for fs_type in ("ntfs", "ext", "apfs", None):
        plats = T.FS_PLATFORMS.get(fs_type) if fs_type else None
        pats = [re.compile(T._glob_rx(p.glob)) for p in s.patterns
                if plats is None or p.platform in plats or p.platform == "any"]
        hits = 0
        for _ in range(4000):
            path = "/" + "/".join(rnd.choice(segs) for _ in range(rnd.randint(0, 6))) + "/" + rnd.choice(names)
            want = any(rx.search(T.norm_path(path)) for rx in pats)
            assert s.match(path, fs_type) == want, (path, fs_type)
            hits += want
        assert hits > 100


# ================================================================================================= fake engine
def test_quick_equals_full_listing_remote_access(tmp_path, engine):
    img = _fake_img(tmp_path)
    cq, evq, jq = _run(tmp_path, "quick", img, "quick")
    opened_quick = sorted(engine.opened)
    engine.opened = []
    cf, evf, jf = _run(tmp_path, "full", img, "full")
    opened_full = sorted(engine.opened)
    assert opened_quick == opened_full, "the same content is read in both listing modes"
    assert not any("/Documents/" in p or "kernel32" in p or "invoice" in p for p in opened_quick)
    q, f = _con(cq), _con(cf)
    try:
        assert _analysed(q) == _analysed(f)
        assert "/ProgramData/AnyDesk/ad_svc.trace.old" in _analysed(q), "deleted log recovered and analysed"
        # quick: only matches (+ their folders) are items; every entry is in fs_index
        n_files_full = f.execute("SELECT COUNT(*) FROM items i JOIN fs_meta m ON m.item_id=i.id WHERE i.is_dir=0 "
                                 "AND m.stream IS NULL").fetchone()[0]
        n_idx_files = q.execute("SELECT COUNT(*) FROM fs_index WHERE is_dir=0").fetchone()[0]
        assert n_idx_files == n_files_full == len([e for e in _entries() if not e.get("is_dir")])
        assert q.execute("SELECT COUNT(*) FROM fs_index WHERE evidence_id=?", (evq,)).fetchone()[0] == len(_entries())
        assert f.execute("SELECT COUNT(*) FROM fs_index").fetchone()[0] == 0
        n_items_q = q.execute("SELECT COUNT(*) FROM items WHERE is_dir=0").fetchone()[0]
        assert n_items_q < n_files_full / 3
        # same vpaths for the items both runs have
        vq = {r[0] for r in q.execute("SELECT vpath FROM items")}
        vf = {r[0] for r in f.execute("SELECT vpath FROM items")}
        assert vq <= vf
        # listing-only entries: metadata only - not items, not in the search index, content never read
        inv = q.execute("SELECT * FROM fs_index WHERE path='/Users/ravi/Downloads/invoice.pdf'").fetchone()
        assert inv["item_id"] is None and inv["size"] == len(INVOICE) and inv["deleted"] == 0
        assert inv["mft_ref"] is not None and inv["btime"] is not None
        assert q.execute("SELECT COUNT(*) FROM items WHERE name='invoice.pdf'").fetchone()[0] == 0
        assert q.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'noise'").fetchone()[0] == 0
        dl = q.execute("SELECT deleted, item_id FROM fs_index WHERE path='/Users/ravi/Documents/old_invoice.pdf'"
                       ).fetchone()
        assert dl["deleted"] == 1 and dl["item_id"] is None
        # matched items carry their fs_index link; folders of matches have their own MFT metadata
        assert q.execute("SELECT COUNT(*) FROM fs_index WHERE item_id IS NOT NULL AND is_dir=0").fetchone()[0] == \
            q.execute("SELECT COUNT(*) FROM items i JOIN fs_meta m ON m.item_id=i.id WHERE i.is_dir=0 AND "
                      "m.stream IS NULL").fetchone()[0]
        fold = q.execute("SELECT m.mft_entry FROM items i JOIN fs_meta m ON m.item_id=i.id WHERE i.is_dir=1 AND "
                         "m.fs_path='/ProgramData/AnyDesk'").fetchone()
        assert fold is not None and fold[0] is not None
        # recorded
        opts = json.loads(q.execute("SELECT options FROM evidence WHERE id=?", (evq,)).fetchone()[0])
        assert opts["targeted_result"]["listing"] == "quick"
        assert opts["targeted_result"]["index_only"] == \
            q.execute("SELECT COUNT(*) FROM fs_index WHERE is_dir=0 AND item_id IS NULL").fetchone()[0] > 40
        audit = [json.loads(r[0]) for r in q.execute("SELECT detail FROM audit WHERE action='ingest.targeted'")]
        assert audit and audit[0]["listing"] == "quick"
    finally:
        q.close()
        f.close()
    sq, tq, mq = _ra(cq)
    sf, tf, mf = _ra(cf)
    assert sq == sf and len(sq) >= 3, "same remote-access sessions (incl. the deleted log's session)"
    assert any(s[2] == "111222333" for s in sq)
    assert tq == tf, "same transfers and verdicts"
    found = {t[1]: t[4] for t in tq}
    assert found["invoice.pdf"] == "found" and found["report.pdf"] == "found" and found["secret.xlsx"] == "not_found"
    # quick: the matches point to the listing, marked as such; full: to case items
    assert all(m["item_id"] is None and T.INDEX_NOTE in m["detail"] for m in mq["invoice.pdf"] if not m["artifact_id"])
    assert {m["rule"] for m in mq["invoice.pdf"]} == {m["rule"] for m in mf["invoice.pdf"]}
    assert all(m["item_id"] for m in mf["invoice.pdf"] if not m["artifact_id"])


def test_quick_reports_state_listing(tmp_path, engine):
    cq, evq, _ = _run(tmp_path, "quick", _fake_img(tmp_path), "quick")
    case = Case(cq)
    try:
        scopes = T.evidence_scopes(case.db)
        assert scopes[0]["listing"] == "quick" and scopes[0]["index_only"] > 40
        assert scopes[0]["text"] == "Targeted: Remote access (quick triage)"
        head = T.annex_header(case.db)
        assert "quick triage" in head and T.INDEX_NOTE in head and "Process fully" in head
        from analyser.features import exceptions as X
        s = X.compute(case)["summary"]
        assert s["reconciliation_balanced"], [c for e in s["evidence"] for c in e["checks"] if not c["ok"]]
        assert any(d.get("index_only") for d in s["targeted"])
        from analyser.features import exhibit as EX
        assert "quick triage" in EX._scope({"options": json.dumps(dict(json.loads(case.db.execute(
            "SELECT options FROM evidence WHERE id=?", (evq,)).fetchone()[0])))})
    finally:
        case.close()


def test_folder_backfill_updates_rows_by_id_not_by_path_scan(tmp_path, engine, monkeypatch):
    """Regression (real 932 GB C: drive, 2.2M entries): after the listing, the folder chain of every match got its
    metadata with one ``UPDATE fs_index ... WHERE path=?`` per folder - a full scan of the un-indexed listing each
    time, so the scan sat for minutes to hours with a frozen progress line. Rows are now updated by primary key, with
    progress and cancel checks."""
    statements: list[str] = []
    orig = T._backfill_dirs

    def traced(ing, ctx, paths):
        ing.db.set_trace_callback(statements.append)
        try:
            return orig(ing, ctx, paths)
        finally:
            ing.db.set_trace_callback(None)
    monkeypatch.setattr(T, "_backfill_dirs", traced)
    cq, evq, _ = _run(tmp_path, "quick", _fake_img(tmp_path), "quick")
    upd = [s for s in statements if s.lstrip().upper().startswith("UPDATE FS_INDEX")]
    assert upd, "the folder chain of the matches was back-filled"
    assert not any(re.search(r"\bpath\s*=", s, re.I) for s in upd), upd[:3]
    con = _con(cq)
    try:
        # every folder created for a match is linked from its fs_index row and has its file-system metadata
        rows = con.execute("SELECT x.path, x.item_id, m.note FROM fs_index x JOIN fs_meta m ON m.item_id=x.item_id "
                           "WHERE x.evidence_id=? AND x.is_dir=1", (evq,)).fetchall()
        paths = {r["path"] for r in rows}
        assert {"/ProgramData", "/ProgramData/AnyDesk"} <= paths
        assert all(r["note"] == "folder metadata from the quick-triage listing" for r in rows
                   if r["path"] in ("/ProgramData", "/ProgramData/AnyDesk"))
    finally:
        con.close()


def test_process_fully_after_quick_triage(tmp_path, engine):
    img = _fake_img(tmp_path)
    cq, evq, _ = _run(tmp_path, "quick", img, "quick")
    cf, evf, _ = _run(tmp_path, "full", img, "full")
    con = _con(cq)
    before = {r["vpath"]: r["id"] for r in con.execute("SELECT id, vpath FROM items WHERE sha256 IS NOT NULL")}
    tag_item = con.execute("SELECT id FROM items WHERE name='ad_svc.trace' AND sha256 IS NOT NULL").fetchone()[0]
    con.close()
    case = Case(cq)
    case.db.execute("INSERT INTO tags(name) VALUES ('Key')")
    tid = case.db.execute("SELECT id FROM tags WHERE name='Key'").fetchone()[0]
    case.db.execute("INSERT INTO item_tags(item_id, tag_id, at) VALUES (?,?,0)", (tag_item, tid))
    case.db.commit()
    up = T.create_upgrade_job(case, evq, "tester")
    assert up["listed"] > 40
    case.close()
    run_job(cq, up["job_id"])
    for cp in (cf,):            # the reference: full listing then process fully
        case = Case(cp)
        j = T.create_upgrade_job(case, evf, "tester")["job_id"]
        case.close()
        run_job(cp, j)
    q, f = _con(cq), _con(cf)
    try:
        vq = sorted(r[0] for r in q.execute("SELECT vpath FROM items"))
        vf = sorted(r[0] for r in f.execute("SELECT vpath FROM items"))
        assert vq == vf, (set(vq) ^ set(vf))
        assert len(vq) == len(set(vq))
        assert not any("[deleted" in v for v in vq if "old" not in v)
        for vp, iid in before.items():   # analysed items keep their ids
            assert q.execute("SELECT id FROM items WHERE vpath=?", (vp,)).fetchone()[0] == iid
        assert q.execute("SELECT COUNT(*) FROM item_tags WHERE item_id=?", (tag_item,)).fetchone()[0] == 1
        assert q.execute("SELECT COUNT(*) FROM fs_index WHERE evidence_id=?", (evq,)).fetchone()[0] == 0
        fm = q.execute("SELECT m.note, m.owner_sid FROM items i JOIN fs_meta m ON m.item_id=i.id WHERE i.is_dir=1 "
                       "AND m.fs_path='/ProgramData/AnyDesk'").fetchone()
        assert fm["note"] is None and fm["owner_sid"], "the folder got its full metadata from the re-walk"
        assert q.execute("SELECT COUNT(*) FROM items WHERE name='invoice.pdf' AND sha256 IS NOT NULL"
                         ).fetchone()[0] == 1
        assert q.execute("SELECT COUNT(*) FROM items WHERE CASE WHEN json_valid(meta) THEN "
                         "json_extract(meta, '$.listed_reason') END=?", (T.REASON,)).fetchone()[0] == 0
        opts = json.loads(q.execute("SELECT options FROM evidence WHERE id=?", (evq,)).fetchone()[0])
        assert opts["targeted_upgrade"]["status"] == "done"
        assert sorted(_analysed(q)) == sorted(_analysed(f))
    finally:
        q.close()
        f.close()
    _s, tq, mq = _ra(cq)
    assert dict((t[1], t[4]) for t in tq)["invoice.pdf"] == "found"
    assert any(m["item_id"] for m in mq["invoice.pdf"]), "after Process fully the match is a case item"


def test_non_ntfs_volume_uses_full_listing(tmp_path, engine):
    p = tmp_path / "usb.E01"
    p.write_text(json.dumps({"format": "ewf", "media": "FAKE", "acquisition": {},
                             "volumes": [{"id": "p1", "fs_type": "fat", "entries": _entries()}]}), encoding="utf-8")
    cp, ev, _ = _run(tmp_path, "fat", str(p), "quick")
    con = _con(cp)
    try:
        assert con.execute("SELECT COUNT(*) FROM fs_index").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM items WHERE name='invoice.pdf'").fetchone()[0] == 1
    finally:
        con.close()


# ================================================================================================= real NTFS
def _ntfs_ok() -> bool:
    try:
        import pyfsntfs  # noqa: F401
    except ImportError:
        return False
    return bool(shutil.which("mkntfs") and shutil.which("ntfs-3g") and os.path.exists("/dev/fuse")
                and hasattr(os, "geteuid") and os.geteuid() == 0)


def _build_ntfs(tmp_path) -> str:
    img = str(tmp_path / "pc.raw")
    mnt = str(tmp_path / "mnt")
    os.makedirs(mnt)
    with open(img, "wb") as f:
        f.truncate(48 << 20)
    subprocess.run(["mkntfs", "-F", "-Q", "-q", "-c", "4096", img], check=True, capture_output=True)
    subprocess.run(["ntfs-3g", img, mnt], check=True, capture_output=True)
    try:
        for e in _entries():
            p = os.path.join(mnt, *e["path"].strip("/").split("/"))
            if e.get("is_dir"):
                os.makedirs(p, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(e["data"] if not e.get("deleted") else e["data"] + "\n" + "x" * 3000)   # non-resident
        for i in range(400):
            d = os.path.join(mnt, "Windows", "WinSxS", f"x{i // 100}")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"file_{i:04d}.dat"), "w") as f:
                f.write("noise %d" % i)
        for e in _entries():
            if e.get("deleted"):
                os.remove(os.path.join(mnt, *e["path"].strip("/").split("/")))
    finally:
        subprocess.run(["umount", mnt], check=True)
    return img


@pytest.mark.skipif(not _ntfs_ok(), reason="mkntfs / ntfs-3g (FUSE, root) / libfsntfs not available")
def test_real_ntfs_quick_equals_full_with_deleted_log(tmp_path):
    ii.set_engine(None)
    img = _build_ntfs(tmp_path)
    cq, evq, _ = _run(tmp_path, "quick", img, "quick")
    cf, evf, _ = _run(tmp_path, "full", img, "full")
    q, f = _con(cq), _con(cf)
    try:
        aq, af = _analysed(q), _analysed(f)
        assert aq == af
        assert any(p.startswith("/ProgramData/AnyDesk/ad_svc.trace.old") or "ad_svc.trace.old" in p for p in aq), aq
        files_full = {r[0] for r in f.execute("SELECT m.fs_path FROM items i JOIN fs_meta m ON m.item_id=i.id "
                                              "WHERE i.is_dir=0 AND m.stream IS NULL AND m.fs_path IS NOT NULL")}
        files_idx = {r[0] for r in q.execute("SELECT path FROM fs_index WHERE is_dir=0")}
        assert files_idx == files_full, files_idx ^ files_full
        dq = {r[0] for r in q.execute("SELECT path FROM fs_index WHERE deleted=1 AND is_dir=0")}
        df = {r[0] for r in f.execute("SELECT m.fs_path FROM items i JOIN fs_meta m ON m.item_id=i.id WHERE "
                                      "m.deleted=1 AND i.is_dir=0 AND m.stream IS NULL")}
        assert dq == df and dq
        res = json.loads(q.execute("SELECT volumes FROM evidence_image WHERE evidence_id=?", (evq,)).fetchone()[0])
        ql = next(v["quick_listing"] for v in res if v.get("quick_listing"))
        assert ql["entries"] >= len(files_idx) and ql["source"]
    finally:
        q.close()
        f.close()
    sq, tq, _mq = _ra(cq)
    sf, tf, _mf = _ra(cf)
    assert sq == sf and len(sq) >= 3
    assert tq == tf
    assert {t[1]: t[4] for t in tq}["invoice.pdf"] == "found"


# ================================================================================================= $MFT progress hook
def _synth_ntfs(tmp_path) -> str:
    import gzip
    src = os.path.join(os.path.dirname(__file__), "fixtures", "images", "synth_mbr.raw.gz")
    dst = str(tmp_path / "synth_mbr.raw")
    with gzip.open(src, "rb") as g, open(dst, "wb") as o:
        shutil.copyfileobj(g, o)
    return dst


@pytest.mark.parametrize("listing", ["quick", "full"])
def test_mft_pass1_progress_reaches_the_job(tmp_path, monkeypatch, listing):
    """Both listing modes install the walk hook: the progress line moves while $MFT pass 1 yields no entries."""
    pytest.importorskip("pyfsntfs")
    from analyser.image.filesystems import ntfs_mft
    ii.set_engine(None)
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    monkeypatch.setattr(ntfs_mft.MftWalker.__init__, "__defaults__", (64 << 10, 32 << 20))   # several blocks
    msgs = []
    orig = ii.ImageIngestor.progress

    def progress(self, force=False, message=None):
        if message:
            msgs.append(message)
        return orig(self, force=force, message=message)
    monkeypatch.setattr(ii.ImageIngestor, "progress", progress)
    cp, ev, job = _run(tmp_path, listing, _synth_ntfs(tmp_path), listing)
    con = _con(cp)
    try:
        assert con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "done"
    finally:
        con.close()
    pass1 = [m for m in msgs if m.startswith("Reading file table (MFT)\u2026 ") and " records" in m]
    assert pass1 and any(" of " in m for m in pass1), msgs[:20]


def test_cancel_during_mft_pass1_stops_without_fallback(tmp_path, monkeypatch):
    pytest.importorskip("pyfsntfs")
    from analyser.image.filesystems import ntfs as ntfs_mod
    from analyser.image.filesystems import ntfs_mft
    from analyser.ingest import job as jobmod
    ii.set_engine(None)
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    state = {"pass1": False, "fallback": 0}
    orig_p1, orig_cc = ntfs_mft.MftWalker._pass1, jobmod.Ingestor.check_cancel

    def pass1(self):
        state["pass1"] = True
        try:
            return orig_p1(self)
        finally:
            state["pass1"] = False

    def check_cancel(self):        # the examiner pressed Cancel while the $MFT was being read
        if state["pass1"]:
            raise jobmod.Cancelled()
        return orig_cc(self)

    def no_fallback(self, include_deleted=True):
        state["fallback"] += 1
        return iter(())
    monkeypatch.setattr(ntfs_mft.MftWalker, "_pass1", pass1)
    monkeypatch.setattr(jobmod.Ingestor, "check_cancel", check_cancel)
    monkeypatch.setattr(ntfs_mod.NtfsFileSystem, "walk_libfsntfs", no_fallback)
    cp, ev, job = _run(tmp_path, "cancel", _synth_ntfs(tmp_path), "quick")
    con = _con(cp)
    try:
        r = con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
        assert r["message"] == "Cancelled by user", dict(r)
        assert con.execute("SELECT COUNT(*) FROM audit WHERE action='ingest.cancelled'").fetchone()[0] == 1
    finally:
        con.close()
    assert state["fallback"] == 0, "cancel must not restart the listing with the libfsntfs walk"
