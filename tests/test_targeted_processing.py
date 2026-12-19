"""Targeted processing (analyser/ingest/targeted.py; docs/validation/targeted-processing.md).

Synthetic evidence only: a fake disk-image engine (tests/test_image_ingest.py) with remote-tool logs + noise files,
a folder with a UFDR-style zip, and (when ntfs-3g / mkntfs / mtools exist) real NTFS and FAT images.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import zipfile

import pytest

from analyser.core.case import Case
from analyser.ingest import add_evidence, run_job
from analyser.ingest import image_ingest as ii
from analyser.ingest import targeted as T
from tests.test_image_ingest import FakeEngine

REASON = T.REASON
AD_TRACE = ("   info 2024-05-01 10:00:01.123       gsvc   1234   5678   1  anynet.relay_conn - "
            "Logged in from 203.0.113.7:51234 on relay 1a2b3c4d.\n")
NOISE = [f"/Users/Ravi/Documents/report_{i:03d}.txt" for i in range(30)]


def _spec():
    entries = [
        {"path": "/ProgramData", "is_dir": True},
        {"path": "/ProgramData/AnyDesk", "is_dir": True},
        {"path": "/ProgramData/AnyDesk/ad_svc.trace", "data": AD_TRACE},
        {"path": "/ProgramData/AnyDesk/connection_trace.txt",
         "data": "Incoming    2024-05-01, 10:00    User    123456789    987654321\n"},
        {"path": "/ProgramData/AnyDesk/old_connection_trace.txt", "data": "deleted trace walrus", "deleted": True},
        {"path": "/Users", "is_dir": True},
        {"path": "/Users/Ravi", "is_dir": True},
        {"path": "/Users/Ravi/NTUSER.DAT", "data": "regf hive bytes"},
        {"path": "/Users/Ravi/AppData/Roaming/TeamViewer/Connections.txt", "data": "123456789\tRavi\t01-05-2024"},
        {"path": "/Users/Ravi/Documents", "is_dir": True},
        {"path": "/Users/Ravi/Documents/secret_plan.txt", "data": "pineapple codeword ledger"},
        {"path": "/Users/Ravi/Documents/bundle.zip", "data": "zip-not-really"},
        {"path": "/Users/Ravi/Desktop/plan.lnk", "data": "L\x00\x00\x00 lnk bytes"},
        {"path": "/Windows/System32/config/SYSTEM", "data": "regf system hive"},
        {"path": "/Windows/System32/kernel32.dll", "data": "MZ fake dll"},
        {"path": "/Windows/Prefetch/ANYDESK.EXE-1A2B3C4D.pf", "data": "MAM prefetch"},
        {"path": "/pagefile.sys", "data": "PAGE" * 50},
    ] + [{"path": p, "data": f"noise document {i} harbour"} for i, p in enumerate(NOISE)]
    return {"format": "ewf", "media": "FAKE", "acquisition": {},
            "volumes": [{"id": "p1", "fs_type": "ntfs", "entries": entries}]}


@pytest.fixture
def engine():
    ii.set_engine(FakeEngine)
    FakeEngine.fail_once = set()
    FakeEngine.opened = []
    yield FakeEngine
    ii.set_engine(None)


def _case(tmp_path, name="Targeted"):
    case = Case.create(str(tmp_path / "ws"), name, examiner="tester")
    return case


def _img(tmp_path) -> str:
    p = tmp_path / "laptop.E01"
    p.write_text(json.dumps(_spec()), encoding="utf-8")
    return str(p)


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _by_path(con):
    out = {}
    for r in con.execute("SELECT i.*, f.fs_path, f.deleted FROM items i LEFT JOIN fs_meta f ON f.item_id=i.id "
                         "WHERE i.is_dir=0"):
        out.setdefault(r["fs_path"] or r["vpath"], []).append(r)
    return out


def _meta(r):
    return json.loads(r["meta"]) if r["meta"] else {}


def _targeted_image(tmp_path, engine, listing="full"):
    """Targeted image ingest; listing 'full' = every entry a case item (tests/test_quick_triage.py covers 'quick')."""
    case = _case(tmp_path)
    cp = case.path
    ev, job = add_evidence(case, _img(tmp_path), "Laptop", "Ravi",
                           {"workers": 0, "targeted_modules": ["remote_access"], "targeted_listing": listing},
                           "tester", kind="image")
    case.close()
    run_job(cp, job)
    return cp, ev, job


# ================================================================================================= selection
def test_selector_patterns():
    s = T.Selector(["remote_access"])
    yes = ["/ProgramData/AnyDesk/ad_svc.trace", "/Users/x/AppData/Roaming/AnyDesk/ad.trace",
           "/Program Files (x86)/TeamViewer/Connections_incoming.txt", "/Windows/System32/config/SOFTWARE",
           "/$Extend/$UsnJrnl:$J", "/Windows/Prefetch/RDPCLIP.EXE-1234.pf", "/Users/x/Desktop/a.lnk",
           "/Windows/System32/winevt/Logs/Microsoft-Windows-TerminalServices-RemoteConnectionManager%4Operational.evtx",
           "/x.ufdr/fs/data/data/com.anydesk.anydeskandroid/databases/a.db",
           "/data/data/com.android.providers.telephony/databases/mmssms.db",
           "/Users/x/Library/Logs/TeamViewer/TeamViewer15_Logfile.log", "/home/u/.anydesk/ad.trace"]
    no = ["/Users/x/Documents/plan.docx", "/Windows/System32/kernel32.dll", "/data/media/0/DCIM/a.jpg",
          "/Users/x/Pictures/anydesk.jpg"]
    for p in yes:
        assert s.match(p), p
    for p in no:
        assert not s.match(p), p
    assert s.match("/Users/x/AppData/Roaming/AnyDesk/ad.trace", "ntfs")
    assert not s.match("/home/u/.anydesk/system.conf", "ntfs")    # platform-aware: Linux pattern on NTFS
    assert s.match("/home/u/.anydesk/system.conf", "ext")
    with pytest.raises(ValueError):
        T.validate({"targeted_modules": ["nope"]})
    T.validate({"targeted_modules": ["remote_access"]})
    assert T.scope_text({"targeted_modules": ["remote_access"]}) == "Targeted: Remote access"
    assert T.scope_text({}) is None


# ================================================================================================= disk image
def test_targeted_image_reads_only_matching_content(tmp_path, engine):
    cp, ev, job = _targeted_image(tmp_path, engine)
    opened = set(FakeEngine.opened)
    con = _con(cp)
    items = _by_path(con)
    # metadata of EVERY entry is recorded
    for p in NOISE + ["/Users/Ravi/Documents/secret_plan.txt", "/Windows/System32/kernel32.dll", "/pagefile.sys"]:
        assert p in items, p
        r = items[p][0]
        m = _meta(r)
        assert m["processing"] == "listed_only" and m["listed_reason"] == REASON and m["content_hashed"] is False
        assert r["sha256"] is None and r["size"] is not None and r["mtime"] is not None
        assert p not in opened, f"content of {p} was read"
    # matching entries are hashed + analysed, incl. the DELETED trace
    for p in ["/ProgramData/AnyDesk/ad_svc.trace", "/ProgramData/AnyDesk/connection_trace.txt",
              "/ProgramData/AnyDesk/old_connection_trace.txt", "/Users/Ravi/NTUSER.DAT",
              "/Users/Ravi/AppData/Roaming/TeamViewer/Connections.txt", "/Windows/System32/config/SYSTEM",
              "/Windows/Prefetch/ANYDESK.EXE-1A2B3C4D.pf", "/Users/Ravi/Desktop/plan.lnk"]:
        r = items[p][0]
        assert r["sha256"], p
        assert _meta(r).get("listed_reason") != REASON
    assert items["/ProgramData/AnyDesk/old_connection_trace.txt"][0]["deleted"] == 1
    # not indexed: noise text is not searchable, the AnyDesk trace is
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'harbour'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'relay'").fetchone()[0] >= 1
    # audit + evidence record
    acts = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "ingest.targeted" in acts and "ingest.targeted.done" in acts
    d = json.loads(con.execute("SELECT detail FROM audit WHERE action='ingest.targeted'").fetchone()[0])
    assert d["modules"][0]["id"] == "remote_access" and d["modules"][0]["version"] and d["patterns"] > 50
    opts = json.loads(con.execute("SELECT options FROM evidence WHERE id=?", (ev,)).fetchone()[0])
    assert opts["targeted_result"]["listed_total"] >= len(NOISE)
    res = json.loads(con.execute("SELECT result FROM jobs WHERE id=?", (job,)).fetchone()[0])
    assert "pictures" in res["targeted"]["skipped_hooks"] or res["targeted"]["skipped_hooks"]
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()


def test_targeted_reports_and_reconciliation(tmp_path, engine):
    cp, ev, job = _targeted_image(tmp_path, engine)
    case = Case(cp)
    try:
        from analyser.features.exceptions import compute
        data = compute(case)
        s = data["summary"]
        e = s["evidence"][0]
        assert e["balanced"], [c for c in e["checks"] if not c["ok"]]
        assert e["top"]["excluded"]["count"] >= len(NOISE)
        assert any(g["key"] == "excluded:targeted" for g in s["by_reason"])
        assert not any(r["reason"] == "excluded:targeted" for r in data["rows"])   # grouped, not listed per item
        assert s["targeted"] and s["targeted"][0]["text"] == "Targeted: Remote access"
        hdr = T.annex_header(case.db)
        assert hdr.startswith("Targeted processing:") and "Remote access & file transfers" in hdr
        from analyser.features.exhibit import build_one
        ev_row = dict(case.db.execute("SELECT * FROM evidence WHERE id=?", (ev,)).fetchone())
        doc = json.dumps(build_one(case, ev_row, read_image=False), default=str)
        assert "Targeted: Remote access" in doc
    finally:
        case.close()


def test_upgrade_to_full_processing_no_duplicates_keeps_tags(tmp_path, engine):
    cp, ev, job = _targeted_image(tmp_path, engine)
    con = _con(cp)
    n_items = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    trace = con.execute("SELECT i.id FROM items i JOIN fs_meta f ON f.item_id=i.id "
                        "WHERE f.fs_path='/ProgramData/AnyDesk/ad_svc.trace'").fetchone()[0]
    sha_before = con.execute("SELECT sha256 FROM items WHERE id=?", (trace,)).fetchone()[0]
    con.close()
    case = Case(cp)
    try:
        tid = case.db.execute("INSERT INTO tags(name) VALUES ('Remote session')").lastrowid
        case.db.execute("INSERT INTO item_tags(item_id, tag_id, at) VALUES (?,?,1)", (trace, tid))
        case.db.commit()
        out = T.create_upgrade_job(case, ev, "tester")
        with pytest.raises(RuntimeError):
            T.create_upgrade_job(case, ev, "tester")           # one at a time
    finally:
        case.close()
    run_job(cp, out["job_id"])
    con = _con(cp)
    assert con.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n_items     # nothing created twice
    assert con.execute("SELECT COUNT(*) FROM items WHERE CASE WHEN json_valid(meta) THEN "
                       "json_extract(meta, '$.listed_reason') END=?", (REASON,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM item_tags WHERE item_id=?", (trace,)).fetchone()[0] == 1
    assert con.execute("SELECT sha256 FROM items WHERE id=?", (trace,)).fetchone()[0] == sha_before
    items = _by_path(con)
    assert items["/Users/Ravi/Documents/secret_plan.txt"][0]["sha256"]                   # now processed
    assert _meta(items["/Windows/System32/kernel32.dll"][0])["listed_reason"] != REASON   # profile decides now
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'harbour'").fetchone()[0] == len(NOISE)
    assert con.execute("SELECT COUNT(*) FROM items GROUP BY vpath HAVING COUNT(*)>1").fetchone() is None
    opts = json.loads(con.execute("SELECT options FROM evidence WHERE id=?", (ev,)).fetchone()[0])
    assert "targeted_modules" not in opts and opts["targeted_upgrade"]["status"] == "done"
    assert opts["targeted_history"][0]["modules"][0]["id"] == "remote_access"
    acts = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "ingest.targeted.upgrade.request" in acts and "ingest.targeted.upgrade.done" in acts
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()
    assert T.scope_text(opts) is None and "upgraded" in T.history_text(opts)


# ================================================================================================= extraction
def _ufdr_like(path: str):
    members = {
        "files/data/data/com.anydesk.anydeskandroid/databases/ad.db": b"SQLite format 3\x00 fake anydesk",
        "files/data/data/com.anydesk.anydeskandroid/files/ad.trace": AD_TRACE.encode(),
        "files/data/data/com.android.providers.telephony/databases/mmssms.db": b"fake sms",
        "files/data/media/0/DCIM/IMG_0001.jpg": b"\xff\xd8\xff\xe0 noise picture",
        "files/data/media/0/Documents/notes.txt": b"noise notes harbour",
        "files/data/data/com.whatsapp/databases/msgstore.db": b"noise whatsapp harbour",
    }
    with zipfile.ZipFile(path, "w") as z:
        for k, v in members.items():
            z.writestr(k, v)
    return members


def test_folder_with_extraction_zip_and_upgrade(tmp_path):
    src = tmp_path / "export"
    src.mkdir()
    members = _ufdr_like(str(src / "phone_ffs.zip"))
    (src / "loose_noise.txt").write_text("loose noise harbour")
    (src / "AnyDesk").mkdir()
    (src / "AnyDesk" / "ad.trace").write_text(AD_TRACE)
    case = _case(tmp_path)
    cp = case.path
    ev, job = add_evidence(case, str(src), "Export", None, {"workers": 0, "targeted_modules": ["remote_access"]},
                           "tester")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    rows = {r["vpath"].split(":", 1)[1]: r for r in con.execute("SELECT * FROM items WHERE is_dir=0")}
    z = rows["/phone_ffs.zip"]
    assert z["sha256"] and z["is_container"] == 1                       # container hashed + expanded
    for k in members:
        r = rows["/phone_ffs.zip!/" + k]
        assert r["sha256"], k                                            # every extracted member is hashed
        listed = _meta(r).get("listed_reason") == REASON
        assert listed == (("anydesk" not in k) and ("telephony" not in k)), k
        if listed:
            assert _meta(r)["content_hashed"] is True and r["stored"] == 1
    lo = rows["/loose_noise.txt"]
    assert _meta(lo)["listed_reason"] == REASON and lo["sha256"] is None
    assert rows["/AnyDesk/ad.trace"]["sha256"]
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'harbour'").fetchone()[0] == 0
    n = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    con.close()
    case = Case(cp)
    out = T.create_upgrade_job(case, ev, "tester")
    case.close()
    run_job(cp, out["job_id"])
    con = _con(cp)
    assert con.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n
    assert con.execute("SELECT COUNT(*) FROM items WHERE CASE WHEN json_valid(meta) THEN "
                       "json_extract(meta, '$.listed_reason') END=?", (REASON,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'harbour'").fetchone()[0] == 3
    assert con.execute("SELECT status FROM jobs WHERE id=?", (out["job_id"],)).fetchone()[0] == "done"
    con.close()


def test_full_processing_unchanged_without_option(tmp_path, engine):
    case = _case(tmp_path)
    cp = case.path
    ev, job = add_evidence(case, _img(tmp_path), "Laptop", None, {"workers": 0}, "tester", kind="image")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    assert con.execute("SELECT COUNT(*) FROM items WHERE CASE WHEN json_valid(meta) THEN "
                       "json_extract(meta, '$.listed_reason') END=?", (REASON,)).fetchone()[0] == 0
    assert "ingest.targeted" not in [r[0] for r in con.execute("SELECT action FROM audit")]
    con.close()


# ================================================================================================= real file systems
def _real_engine_ok() -> bool:
    try:
        import pyfsntfs  # noqa: F401
        return True
    except ImportError:
        return False


@pytest.mark.skipif(not (_real_engine_ok() and shutil.which("mkfs.fat") and shutil.which("mcopy")
                         and shutil.which("mdel") and shutil.which("mmd")),
                    reason="dosfstools / mtools / image engine not available")
def test_real_fat_image_deleted_log_and_noise(tmp_path):
    ii.set_engine(None)
    img = str(tmp_path / "usb.raw")
    subprocess.run(["truncate", "-s", "64M", img], check=True)
    subprocess.run(["mkfs.fat", "-F", "32", img], check=True, capture_output=True)
    env = {**os.environ, "MTOOLS_SKIP_CHECK": "1"}

    def put(rel: str, data: bytes):
        src = tmp_path / "src.bin"
        src.write_bytes(data)
        subprocess.run(["mcopy", "-i", img, "-o", str(src), "::" + rel], check=True, env=env, capture_output=True)

    for d in ("/ProgramData", "/ProgramData/AnyDesk", "/Docs"):
        subprocess.run(["mmd", "-i", img, "::" + d], check=True, env=env, capture_output=True)
    put("/ProgramData/AnyDesk/ad_svc.trace", AD_TRACE.encode() * 5)
    put("/ProgramData/AnyDesk/connection_trace.txt", b"Incoming    2024-05-01, 10:00    User    123456789    1\n")
    for i in range(40):
        put(f"/Docs/noise_{i:02d}.txt", b"noise harbour %d" % i)
    subprocess.run(["mdel", "-i", img, "::/ProgramData/AnyDesk/connection_trace.txt"], check=True, env=env,
                   capture_output=True)
    case = _case(tmp_path)
    cp = case.path
    ev, job = add_evidence(case, img, "USB", None, {"workers": 0, "targeted_modules": ["remote_access"]}, "tester",
                           kind="image")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    rows = con.execute("SELECT i.name, i.sha256, i.meta, f.deleted, f.fs_path FROM items i JOIN fs_meta f ON "
                       "f.item_id=i.id WHERE i.is_dir=0").fetchall()
    noise = [r for r in rows if (r["fs_path"] or "").lower().startswith("/docs/")]
    assert len(noise) == 40 and all(r["sha256"] is None and _meta(r)["listed_reason"] == REASON for r in noise)
    ad = [r for r in rows if "/anydesk/" in (r["fs_path"] or "").lower()]
    assert any(r["sha256"] and not r["deleted"] for r in ad)
    assert any(r["deleted"] for r in ad), [dict(r) for r in ad]          # deleted log entry kept and selected
    assert all(_meta(r).get("listed_reason") != REASON for r in ad)
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    con.close()


@pytest.mark.parametrize("fmt", ["tar", "zip"])
def test_mobile_ffs_single_file_evidence(tmp_path, fmt):
    from tests.test_mobile_containers_fixtures import android_ffs_members, fs_tar, fs_zip
    members = android_ffs_members("")
    members["data/data/com.anydesk.anydeskandroid/files/ad.trace"] = AD_TRACE.encode()
    members["data/media/0/Download/holiday.txt"] = b"noise download harbour"
    path = str(tmp_path / f"pixel_ffs.{fmt}")
    (fs_tar if fmt == "tar" else fs_zip)(path, members)
    case = _case(tmp_path)
    cp = case.path
    ev, job = add_evidence(case, path, "Pixel", None, {"workers": 0, "targeted_modules": ["remote_access"]},
                           "tester", kind="file")
    case.close()
    run_job(cp, job)
    con = _con(cp)
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "done"
    top = con.execute("SELECT * FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0", (ev,)).fetchone()
    assert top["sha256"] and top["is_container"] == 1                     # the extraction itself is hashed
    rows = {r["vpath"].rsplit("!/", 1)[-1]: r for r in con.execute("SELECT * FROM items WHERE archive_depth>0 AND "
                                                                     "is_dir=0")}
    tr = next(r for k, r in rows.items() if k.endswith("com.anydesk.anydeskandroid/files/ad.trace"))
    assert _meta(tr).get("listed_reason") != REASON and tr["sha256"]
    pk = next(r for k, r in rows.items() if k.endswith("data/system/packages.xml"))
    assert _meta(pk).get("listed_reason") != REASON                        # correlation source
    wa = next(r for k, r in rows.items() if k.endswith("com.whatsapp/databases/msgstore.db"))
    assert _meta(wa)["listed_reason"] == REASON and wa["sha256"] and wa["stored"] == 1
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'harbour'").fetchone()[0] == 0
    con.close()


def test_api_modules_state_and_upgrade(tmp_path, engine, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import process as proc_routes
    cp, ev, job = _targeted_image(tmp_path, engine)
    monkeypatch.setattr(proc_routes, "spawn_ingest", lambda case_path, job_id: 0, raising=False)
    with TestClient(create_app(str(tmp_path / "ws"))) as c:
        m = c.get("/api/process/targeted-modules").json()
        ra = next(x for x in m["modules"] if x["id"] == "remote_access")
        assert "AnyDesk" in ra["examples"] and ra["skipped"] and ra["patterns"] > 50
        cid = c.get("/api/cases").json()[0]["id"]
        st = c.get(f"/api/cases/{cid}/process/targeted").json()["evidence"]
        assert st[0]["text"] == "Targeted: Remote access" and st[0]["listed"] >= len(NOISE)
        bad = c.post(f"/api/cases/{cid}/evidence", json={"path": str(tmp_path), "kind": "folder",
                                                          "options": {"targeted_modules": ["nope"]}})
        assert bad.status_code == 400
        r = c.post(f"/api/cases/{cid}/process/targeted/{ev}/upgrade")
        assert r.status_code == 200, r.text
        assert c.post(f"/api/cases/{cid}/process/targeted/{ev}/upgrade").status_code == 409
        assert c.post(f"/api/cases/{cid}/process/targeted/999/upgrade").status_code == 404
