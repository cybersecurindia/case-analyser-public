"""End-to-end tests for analyser.ingest (scan -> process -> finalise)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import sqlite3
import time
import zipfile
from email.message import EmailMessage

import pytest

from analyser.core.case import Case

py7zr = pytest.importorskip("py7zr")
docx = pytest.importorskip("docx")

try:  # the real extract package (preferred)
    from analyser.extract import analyse as _real_analyse  # noqa: F401
    from analyser.extract import sniff as _real_sniff  # noqa: F401
    HAVE_EXTRACT = True
except Exception:  # pragma: no cover - only while extract is being written
    HAVE_EXTRACT = False

UNIQUE = "zanzibarflamingo"


# ---------------------------------------------------------------- stub extract
def _install_stub(monkeypatch):  # pragma: no cover
    """Minimal stand-in for analyser.extract (in-process only: workers=0)."""
    import email as _email
    import email.policy
    import types

    import analyser.extract as ex
    from analyser.extract.model import Analysis, AnalyseOptions, TypeInfo

    def sniff(head, name, opener=None):
        low = name.lower()
        ext = low.rsplit(".", 1)[-1] if "." in low else ""
        if head[:4] == b"PK\x03\x04":
            names = zipfile.ZipFile(opener()).namelist() if opener else []
            if "word/document.xml" in names:
                return TypeInfo("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                "Word Processing", "docx", "office", ext != "docx")
            return TypeInfo("application/zip", "Archive", "zip", "zip", ext != "zip")
        if head[:6] == b"7z\xbc\xaf'\x1c":
            return TypeInfo("application/x-7z-compressed", "Archive", "7z", "7z", ext != "7z")
        if head[:2] == b"\x1f\x8b":
            return TypeInfo("application/gzip", "Archive", "gz", "gzip", False)
        if head.startswith(b"From "):
            return TypeInfo("application/mbox", "Mail Store", "mbox", "mbox", False)
        if ext == "eml" or b"\nSubject:" in head[:2000] or head.startswith(b"Message-ID"):
            return TypeInfo("message/rfc822", "Email", "eml", "eml", ext != "eml")
        return TypeInfo("text/plain", "Text", "txt", None, False)

    def analyse(opener, name, size, ti, opts):
        raw = opener().read()
        a = Analysis()
        if ti.ext == "eml":
            m = _email.message_from_bytes(raw, policy=_email.policy.default)
            body = m.get_body(("plain",))
            a.text = (m["subject"] or "") + "\n" + (body.get_content() if body else "")
            a.email = {"message_id": m["message-id"], "in_reply_to": m["in-reply-to"], "refs": m["references"],
                       "subject": m["subject"], "from_addr": str(m["from"]).lower(),
                       "to_addrs": [str(m["to"]).lower()],
                       "msg_hash": hashlib.sha256(((m["message-id"] or "") + " ".join(a.text.split())).encode()).hexdigest()}
        elif ti.ext == "docx":
            import docx as d
            a.text = "\n".join(p.text for p in d.Document(io.BytesIO(raw)).paragraphs)
        elif ti.container is None:
            a.text = raw.decode("utf-8", "replace")
        return a

    monkeypatch.setattr(ex, "sniff", sniff, raising=False)
    monkeypatch.setattr(ex, "analyse", analyse, raising=False)
    monkeypatch.setattr(ex, "TypeInfo", TypeInfo, raising=False)
    monkeypatch.setattr(ex, "AnalyseOptions", AnalyseOptions, raising=False)


# ---------------------------------------------------------------- fixtures
def _eml(subject, mid, body, frm="alice@example.com", to="bob@example.com", in_reply_to=None, att=None,
         date="Mon, 03 Feb 2025 10:00:00 +0000") -> bytes:
    m = EmailMessage()
    m["From"] = frm
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = date
    m["Message-ID"] = mid
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
        m["References"] = in_reply_to
    m.set_content(body)
    if att:
        name, data, maintype, subtype = att
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return m.as_bytes()


def _docx_bytes(text: str) -> bytes:
    d = docx.Document()
    d.add_paragraph(text)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("ingest")
    ev = base / "evidence"
    (ev / "Docs" / "sub" / "deep").mkdir(parents=True)
    (ev / "Other").mkdir()
    (ev / "Mail").mkdir()
    (ev / "Archives").mkdir()
    (ev / "Misc").mkdir()
    report = b"Quarterly report alpha. The shipment arrives Tuesday.\n" * 3
    (ev / "Docs" / "report.txt").write_bytes(report)
    (ev / "Other" / "report_copy.txt").write_bytes(report)  # exact duplicate
    (ev / "Docs" / "sub" / "deep" / "notes.txt").write_bytes(b"deep notes about the harbour\n")

    # thread: m1 -> m2 (reply); m3 unrelated
    m1 = _eml("Invoice 4471", "<m1@example.com>", "Please pay invoice 4471.")
    m2 = _eml("Re: Invoice 4471", "<m2@example.com>", "Paid today.", frm="bob@example.com",
              to="alice@example.com", in_reply_to="<m1@example.com>", date="Tue, 04 Feb 2025 10:00:00 +0000")
    m3 = _eml("Lunch", "<m3@example.com>", "Lunch on Friday?", frm="carol@example.com", to="dave@example.com")
    (ev / "Mail" / "loose.eml").write_bytes(m2)
    mbox = b""
    for m in (m1, m2, m3):
        mbox += b"From MAILER-DAEMON Thu Jan  1 00:00:00 2025\n" + m.replace(b"\r\n", b"\n").rstrip(b"\n") + b"\n\n"
    (ev / "Mail" / "box.mbox").write_bytes(mbox)

    # zip -> 7z -> eml -> docx attachment
    att = _docx_bytes(f"Confidential invoice {UNIQUE} total 9000 EUR")
    nested_eml = _eml("Shipment docs", "<nested@example.com>", "See attached invoice.",
                      att=("invoice.docx", att, "application",
                           "vnd.openxmlformats-officedocument.wordprocessingml.document"))
    seven = base / "inner.7z"
    with py7zr.SevenZipFile(seven, "w") as z:
        z.writestr(nested_eml, "mail.eml")
    with zipfile.ZipFile(ev / "Archives" / "outer.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(seven, "inner.7z")
        z.writestr("readme.txt", "readme inside the zip")
        z.writestr("folder/in_folder.txt", "nested folder inside zip")

    # encrypted 7z: password known / unknown
    with py7zr.SevenZipFile(ev / "Archives" / "secret.7z", "w", password="s3cret") as z:
        z.writestr(b"classified pineapple operation", "secret.txt")
    with py7zr.SevenZipFile(ev / "Archives" / "locked.7z", "w", password="unknown-pw") as z:
        z.writestr(b"you cannot read this", "locked.txt")

    # single-file gzip
    with gzip.GzipFile(ev / "Archives" / "single.txt.gz", "wb", mtime=1700000000) as g:
        g.write(b"gzip content walrus")
    # zip bomb-like member (50 MB of zeros)
    with zipfile.ZipFile(ev / "Archives" / "bomb.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("zeros.bin", b"\x00" * (50 * 1024 * 1024))
        z.writestr("ok.txt", "small ok member")
    # wrong extension: a docx named .jpg
    (ev / "Misc" / "holiday.jpg").write_bytes(_docx_bytes("not a picture at all"))

    ws = base / "cases"
    case = Case.create(str(ws), "Test Case", examiner="tester")
    # a keyword list that exists before ingest
    case.db.execute("INSERT INTO keyword_lists(id, name, created_at) VALUES (1, 'kw', ?)", (time.time(),))
    case.db.execute("INSERT INTO keywords(list_id, term) VALUES (1, 'pineapple')")
    case.db.execute("INSERT INTO keywords(list_id, term) VALUES (1, ?)", (UNIQUE,))
    case.db.commit()
    return base, ev, case.path, att


@pytest.fixture(scope="module")
def ingested(built, request):
    from analyser.ingest import add_evidence, run_job
    base, ev, case_path, att = built
    mp = pytest.MonkeyPatch()
    workers = 2
    if not HAVE_EXTRACT:  # pragma: no cover
        _install_stub(mp)
        workers = 0
    c = Case(case_path)
    ev_id, job_id = add_evidence(c, str(ev), "Laptop export", "J. Doe",
                                 {"passwords": ["wrong", "s3cret"], "max_ratio": 50, "ratio_min_bytes": 1024 * 1024, "workers": workers}, "tester")
    c.close()
    run_job(case_path, job_id)
    mp.undo()
    con = sqlite3.connect(os.path.join(case_path, "case.db"))
    con.row_factory = sqlite3.Row
    yield {"base": base, "ev": ev, "case_path": case_path, "att": att, "ev_id": ev_id, "job_id": job_id, "con": con}
    con.close()


def _item(con, vpath):
    r = con.execute("SELECT * FROM items WHERE vpath=?", (vpath,)).fetchone()
    assert r is not None, f"missing item {vpath}; have: " + ", ".join(
        x[0] for x in con.execute("SELECT vpath FROM items ORDER BY id"))
    return r


# ---------------------------------------------------------------- tests
def test_job_and_evidence(ingested):
    con = ingested["con"]
    job = con.execute("SELECT * FROM jobs WHERE id=?", (ingested["job_id"],)).fetchone()
    assert job["status"] == "done", job["message"]
    assert job["phase"] == "done"
    assert job["started_at"] and job["finished_at"] and job["pid"]
    ev = con.execute("SELECT * FROM evidence WHERE id=?", (ingested["ev_id"],)).fetchone()
    assert ev["status"] == "done"
    assert ev["item_count"] > 20
    assert ev["total_bytes"] > 0 and len(ev["manifest_sha256"]) == 64
    actions = [r[0] for r in con.execute("SELECT action FROM audit")]
    assert "ingest.start" in actions and "ingest.done" in actions
    assert os.path.exists(os.path.join(ingested["case_path"], "manifest.json"))
    assert not os.path.exists(os.path.join(ingested["case_path"], "tmp", f"ingest-{ingested['job_id']}"))


def test_tree_and_vpaths(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    root = _item(con, f"ev{e}:/")
    assert root["parent_id"] is None and root["is_dir"] == 1 and root["name"] == "Laptop export"
    docs = _item(con, f"ev{e}:/Docs")
    assert docs["is_dir"] == 1 and docs["category"] == "Folder" and docs["parent_id"] == root["id"]
    deep = _item(con, f"ev{e}:/Docs/sub/deep/notes.txt")
    assert deep["archive_depth"] == 0 and deep["mtime"] and deep["size"] == 29
    zf = _item(con, f"ev{e}:/Archives/outer.zip")
    assert zf["is_container"] == 1 and zf["family_id"] is None
    readme = _item(con, f"ev{e}:/Archives/outer.zip!/readme.txt")
    assert readme["family_id"] == readme["id"] and readme["parent_id"] == zf["id"] and readme["archive_depth"] == 1
    zdir = _item(con, f"ev{e}:/Archives/outer.zip!/folder")
    assert zdir["is_dir"] == 1
    inf = _item(con, f"ev{e}:/Archives/outer.zip!/folder/in_folder.txt")
    assert inf["parent_id"] == zdir["id"]
    seven = _item(con, f"ev{e}:/Archives/outer.zip!/inner.7z")
    assert seven["is_container"] == 1 and seven["family_id"] is None and seven["parent_id"] == zf["id"]
    mail = _item(con, f"ev{e}:/Archives/outer.zip!/inner.7z!/mail.eml")
    assert mail["category"] == "Email" and mail["is_container"] == 1
    assert mail["family_id"] == mail["id"] and mail["archive_depth"] == 2
    att = _item(con, f"ev{e}:/Archives/outer.zip!/inner.7z!/mail.eml!/invoice.docx")
    assert att["parent_id"] == mail["id"] and att["family_id"] == mail["id"] and att["archive_depth"] == 3
    assert att["stored"] == 1 and att["sha256"] == hashlib.sha256(ingested["att"]).hexdigest()
    assert att["category"] == "Word Processing"
    loose = _item(con, f"ev{e}:/Docs/report.txt")
    assert loose["family_id"] == loose["id"]


def test_mbox_and_threads(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    mb = _item(con, f"ev{e}:/Mail/box.mbox")
    assert mb["is_container"] == 1 and mb["family_id"] is None
    kids = con.execute("SELECT * FROM items WHERE parent_id=? ORDER BY name", (mb["id"],)).fetchall()
    assert [k["name"] for k in kids] == ["0001 Invoice 4471.eml", "0002 Re- Invoice 4471.eml", "0003 Lunch.eml"]
    for k in kids:
        assert k["family_id"] == k["id"] and k["category"] == "Email"
    th = {r["subject"]: r["thread_id"] for r in con.execute("SELECT * FROM emails")}
    assert th["Invoice 4471"] == th["Re: Invoice 4471"]
    assert th["Lunch"] != th["Invoice 4471"]
    loose = _item(con, f"ev{e}:/Mail/loose.eml")
    tids = {r[0] for r in con.execute(
        "SELECT thread_id FROM emails WHERE item_id IN (?,?,?)", (loose["id"], kids[0]["id"], kids[1]["id"]))}
    assert len(tids) == 1


def test_dedup(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    a = _item(con, f"ev{e}:/Docs/report.txt")
    b = _item(con, f"ev{e}:/Other/report_copy.txt")
    assert a["is_duplicate"] == 0 and b["is_duplicate"] == 1 and b["dup_of"] == a["id"]
    loose = _item(con, f"ev{e}:/Mail/loose.eml")
    reply = _item(con, f"ev{e}:/Mail/box.mbox!/0002 Re- Invoice 4471.eml")
    first, second = sorted([loose, reply], key=lambda r: r["id"])
    assert second["is_duplicate"] == 1 and second["dup_of"] == first["id"]


def test_statuses(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    sec = _item(con, f"ev{e}:/Archives/secret.7z!/secret.txt")
    assert sec["status"] == "ok" and sec["stored"] == 1
    locked = _item(con, f"ev{e}:/Archives/locked.7z")
    assert locked["status"] == "encrypted"
    lt = _item(con, f"ev{e}:/Archives/locked.7z!/locked.txt")
    assert lt["status"] == "encrypted"
    g = _item(con, f"ev{e}:/Archives/single.txt.gz!/single.txt")
    assert g["status"] == "ok" and g["size"] == len(b"gzip content walrus")
    bomb = _item(con, f"ev{e}:/Archives/bomb.zip!/zeros.bin")
    assert bomb["status"] == "limit" and "ratio" in bomb["status_detail"] and bomb["stored"] == 0
    ok = _item(con, f"ev{e}:/Archives/bomb.zip!/ok.txt")
    assert ok["status"] == "ok"
    wrong = _item(con, f"ev{e}:/Misc/holiday.jpg")
    assert wrong["ext_mismatch"] == 1 and wrong["ext"] == "jpg" and wrong["category"] == "Word Processing"


def test_fts_and_keywords(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    att = _item(con, f"ev{e}:/Archives/outer.zip!/inner.7z!/mail.eml!/invoice.docx")
    hits = [r[0] for r in con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH ?", (UNIQUE,))]
    assert att["id"] in hits
    sec = _item(con, f"ev{e}:/Archives/secret.7z!/secret.txt")
    hits = [r[0] for r in con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH 'pineapple'")]
    assert sec["id"] in hits
    kh = {(r[0], r[1]) for r in con.execute(
        "SELECT k.term, h.item_id FROM keyword_hits h JOIN keywords k ON k.id=h.keyword_id")}
    assert ("pineapple", sec["id"]) in kh and (UNIQUE, att["id"]) in kh


def test_self_contained_after_source_removed(ingested):
    con, e = ingested["con"], ingested["ev_id"]
    shutil.rmtree(ingested["ev"])
    case = Case(ingested["case_path"], readonly=True)
    try:
        att = _item(con, f"ev{e}:/Archives/outer.zip!/inner.7z!/mail.eml!/invoice.docx")
        assert case.cas.read(att["sha256"]) == ingested["att"]
        assert case.cas.verify(att["sha256"])
        rep = _item(con, f"ev{e}:/Docs/report.txt")
        assert case.cas.read(rep["sha256"]).startswith(b"Quarterly report alpha")
        # every stored item's blob is present and the right size
        for r in con.execute("SELECT sha256, size FROM items WHERE stored=1"):
            assert case.cas.size(r[0]) == r[1]
    finally:
        case.close()


def test_rerun_is_idempotent(tmp_path):
    """Running the same job twice (e.g. after a crash) starts over without duplicating items."""
    from analyser.ingest import add_evidence, run_job
    if not HAVE_EXTRACT:  # pragma: no cover
        pytest.skip("needs real extract")
    src = tmp_path / "src"
    src.mkdir()
    for i in range(5):
        (src / f"f{i}.txt").write_text(f"file number {i}")
    c = Case.create(str(tmp_path / "ws"), "rerun")
    ev, job = add_evidence(c, str(src), "src", None, {"workers": 0}, None)
    path = c.path
    c.close()
    run_job(path, job)
    run_job(path, job)
    c = Case(path)
    n = c.db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=?", (ev,)).fetchone()[0]
    assert n == 6
    assert c.db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "done"
    c.close()


def test_failure_is_recorded(tmp_path):
    from analyser.ingest import add_evidence, run_job
    src = tmp_path / "src"
    src.mkdir()
    c = Case.create(str(tmp_path / "ws"), "fail")
    ev, job = add_evidence(c, str(src), "src", None, {"workers": 0}, None)
    path = c.path
    c.close()
    src.rmdir()
    run_job(path, job)
    c = Case(path)
    st, msg = c.db.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
    assert st == "failed" and "not found" in msg
    assert c.db.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "failed"
    c.close()


def test_cancel(tmp_path):
    import threading
    from analyser.ingest import add_evidence, run_job
    src = tmp_path / "src"
    for i in range(3000):
        d = src / f"d{i % 10}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"f{i}.txt").write_text(f"file number {i} " * 20)
    c = Case.create(str(tmp_path / "ws"), "cancel")
    ev, job = add_evidence(c, str(src), "src", None, {"workers": 2}, None)
    path = c.path
    t = threading.Thread(target=run_job, args=(path, job))
    t.start()
    con = sqlite3.connect(os.path.join(path, "case.db"), timeout=30)
    deadline = time.time() + 60
    while time.time() < deadline:
        r = con.execute("SELECT phase, done FROM jobs WHERE id=?", (job,)).fetchone()
        if r[0] == "process" and r[1] > 50:
            break
        time.sleep(0.05)
    con.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (job,))
    con.commit()
    t.join(60)
    assert not t.is_alive()
    st, fin, msg = con.execute("SELECT status, finished_at, message FROM jobs WHERE id=?", (job,)).fetchone()
    assert st == "cancelled" and fin and "Cancel" in msg
    assert con.execute("SELECT status FROM evidence WHERE id=?", (ev,)).fetchone()[0] == "failed"
    con.close()
    c.close()
