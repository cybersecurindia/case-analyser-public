"""Data export renderers (analyser/features/data_export/renderers): app data (chats incl. Hindi and a 20,000-message
chat, calls, contacts, locations, web, finance, accounts, other), recovered database records, summary PDF.
Synthetic case built directly in SQLite (no ingest); synthetic data only."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re

import pytest

from analyser.core.case import Case
from analyser.features.data_export import renderers as R
from analyser.features.data_export.renderers import common as RC

T0 = 1709280000.0          # 2024-03-01 08:00 UTC
GEN = 1767225600.0
HINDI = "नमस्ते रवि, कल मिलते हैं"
BIG = 20_000
JPEG = b"\xff\xd8\xff\xe0synthetic-jpeg"
OPUS = b"OggSsynthetic-voice"


def _art(db, aid, iid, typ, cat, ts, title, data, loc=None):
    db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
               (aid, iid, typ, cat, ts, title, json.dumps(data, ensure_ascii=False), loc))


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    ws = tmp_path_factory.mktemp("dxr")
    c = Case.create(str(ws), "Data Export Renderers", examiner="SI Test")
    db = c.db
    db.execute("INSERT INTO custodians(id, name) VALUES (1, 'Asha Rao')")
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, custodian_id) VALUES "
               "(1, 'Phone', '/nonexistent', 1, 'done', 1)")
    items = [  # id, vpath, name, parent, data
        (1, "ev1:/data", "data", None, None),
        (2, "ev1:/data/msgstore.db", "msgstore.db", 1, b"SQLite format 3\x00 synthetic"),
        (3, "ev1:/data/Media/IMG-0001.jpg", "IMG-0001.jpg", 1, JPEG),
        (4, "ev1:/data/voice.opus", "voice.opus", 1, OPUS),
        (5, "ev1:/data/tg.db", "tg.db", 1, b"SQLite format 3\x00 telegram"),
        (6, "ev1:/data/contacts2.db", "contacts2.db", 1, b"SQLite format 3\x00 contacts"),
    ]
    for iid, vp, nm, parent, data in items:
        sha = hashlib.sha256(data).hexdigest() if data else None
        if data:
            c.cas.put_bytes(data, sha)
        db.execute("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, "
                   "sha256, stored, is_dir) VALUES (?,1,?,1,?,?,?,?,?,?,?,?)",
                   (iid, parent, vp, nm, nm.rsplit(".", 1)[-1] if "." in nm else None, len(data or b""),
                    "Databases" if nm.endswith(".db") else "Other", sha, 1 if data else 0, 0 if data else 1))
    # WhatsApp chat with Hindi text, a deleted message, attachments (relative path + sibling), formula-like text
    msgs = [
        ("Ravi Mehta", HINDI, "in", {}),
        ("(device owner)", "ठीक है, 5 बजे", "out", {"attachment": "Media/IMG-0001.jpg"}),
        ("Ravi Mehta", "=HYPERLINK(\"http://x\")", "in", {}),
        ("Ravi Mehta", "deleted text", "in", {"deleted": True, "deleted_state": "Deleted",
                                               "recovered_by": "extraction tool"}),
        ("(device owner)", "", "out", {"attachment": "voice.opus"}),
        ("Ravi Mehta", "missing file", "in", {"attachment": "Media/NOPE.jpg"}),
    ]
    for i, (s, t, d, extra) in enumerate(msgs):
        _art(db, 100 + i, 2, "chat.message", "Chat", T0 + i * 60, f"{s}: {t}",
             {"chat": "Ravi Mehta", "sender": s, "text": t, "direction": d, "app": "WhatsApp", **extra},
             f"table=messages;rowid={i}")
    # a 20,000-message Telegram group
    db.executemany("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?,?,?,?,?,?,?,?)",
                   [(10_000 + i, 5, "chat.message", "Chat", T0 + i, f"m{i}",
                     json.dumps({"chat": "Big group", "sender": f"User {i % 7}", "text": f"message {i}",
                                 "app": "Telegram"}), f"rowid={i}") for i in range(BIG)])
    _art(db, 300, 6, "phone.call", "Log", T0, "Call +919800000001",
         {"number": "+919800000001", "name": "रवि", "direction": "out", "duration": 31, "app": "Phone"})
    _art(db, 301, 6, "phone.call", "Log", T0 + 99, "[Deleted] Call",
         {"number": "-1", "direction": "in", "duration": 0, "deleted": True})
    _art(db, 310, 6, "contact", "Contacts", None, "रवि मेहता", {"name": "रवि मेहता", "phone": "+919800000001"})
    _art(db, 320, 6, "location.point", "Location", T0, "Point", {"lat": 19.076, "lon": 72.8777, "accuracy": 10})
    _art(db, 321, 6, "location.point", "Location", T0 + 5, "No coordinates", {"address": "Unknown"})
    _art(db, 330, 6, "web.visit", "Web History", T0, "Visit", {"url": "https://example.org/?q=a", "title": "Ex"})
    _art(db, 340, 6, "finance.transaction", "Finance", T0, "UPI", {"amount": 500.0, "currency": "INR",
                                                                   "narration": "@SUM(A1:A9)"})
    _art(db, 350, 6, "account.info", "Accounts", None, "Account", {"username": "asha.r", "app": "Gmail"})
    _art(db, 360, 6, "app.usage", "Log", T0, "Usage", {"package": "com.whatsapp", "seconds": 60})
    # recovered database records
    _art(db, 400, 2, "db.recovered_record", "Database", None, "Recovered (wal)",
         {"recovered": "wal", "table": "messages", "rowid": 7, "values": {"_id": 7, "key_remote_jid": "91@s",
                                                                           "data": "पुराना संदेश"},
          "complete": True, "wal_frame_state": "superseded", "wal_frame_state_text": "superseded committed frame",
          "frame": 3, "page": 5, "offset": 4096, "sidecar": "msgstore.db-wal", "note": "WAL note"},
         "sqlite-sidecar:wal:frame=3;page=5;offset=4096")
    _art(db, 401, 2, "sqlite.recovered_record", "Database", None, "Recovered (free page)",
         {"table": "messages", "rowid": None, "values": {"_id": None, "key_remote_jid": "92@s", "data": "x"},
          "source": "freelist_page", "page": 9, "offset": 32768, "complete": False, "recovered": True})
    _art(db, 402, 6, "db.recovered_record", "Database", None, "Recovered (journal)",
         {"recovered": "journal", "table": "raw_contacts", "rowid": 2, "values": {"_id": 2, "display_name": "X"},
          "complete": True, "record": 1, "page": 2, "offset": 1024})
    # artifact tag + key evidence star on the Hindi message
    db.execute("INSERT INTO tags(id, name, color) VALUES (1, 'Relevant', '#f00')")
    db.execute("INSERT INTO artifact_tags(artifact_id, tag_id, at) VALUES (100, 1, 1)")
    db.execute("INSERT INTO key_evidence(kind, target_id, item_id, rank, at, snapshot) VALUES "
               "('artifact', 100, 2, 1, 1, '{}')")
    db.commit()
    yield c
    c.close()


def _copier(case, log):
    def copy_native(item_id, dest):
        sha = case.db.execute("SELECT sha256 FROM items WHERE id=?", (item_id,)).fetchone()[0]
        with open(dest, "wb") as f:
            f.write(case.cas.read(sha))
        log.append((item_id, dest))
        return {"status": "exported", "sha256": sha}
    return copy_native


def _csv(path):
    with open(path, "rb") as f:
        raw = f.read()
    assert raw.startswith(b"\xef\xbb\xbf")            # BOM: Excel opens Hindi correctly
    return list(csv.reader(raw.decode("utf-8-sig").splitlines()))


@pytest.fixture(scope="module")
def full(case, tmp_path_factory):
    out = str(tmp_path_factory.mktemp("out"))
    log = []
    res = R.app_data(case, {"all": True}, out, ["csv", "xlsx", "html"], "Asia/Kolkata",
                     copy_native=_copier(case, log), generated_at=GEN, actor="SI Test")
    return out, res, log


def test_layout_and_counts(full):
    out, res, _ = full
    assert res["conversations"] == 2
    assert res["rows"]["chats"] == len([1 for _ in range(6)]) + BIG
    assert res["rows"]["calls"] == 2 and res["rows"]["contacts"] == 1 and res["rows"]["locations"] == 2
    assert res["rows"]["web"] == 1 and res["rows"]["finance"] == 1 and res["rows"]["accounts"] == 1
    assert res["rows"]["other:app.usage"] == 1
    assert not any("recovered" in k for k in res["rows"])    # recovered db records are not app data
    for p in ("Chats/WhatsApp/Ravi Mehta/messages.csv", "Chats/WhatsApp/Ravi Mehta/messages.xlsx",
              "Chats/WhatsApp/Ravi Mehta/messages.html", "Chats/WhatsApp/_conversations.csv", "Chats/index.html",
              "Calls/Calls.csv", "Calls/Calls.xlsx", "Calls/Calls.html", "Locations/Locations.kml",
              "Other artifacts/app.usage/app.usage.csv", "App data.html"):
        assert os.path.isfile(os.path.join(out, p)), p
    for f in res["files"]:
        p = os.path.join(out, f["path"])
        assert f["bytes"] == os.path.getsize(p)
        assert f["sha256"] == RC.sha256_file(p)


def test_chat_csv_hindi_markers_formula(full):
    out, _, _ = full
    rows = _csv(os.path.join(out, "Chats/WhatsApp/Ravi Mehta/messages.csv"))
    head, body = rows[0], rows[1:]
    assert head[1] == "Time (Asia/Kolkata)" and len(body) == 6
    r0 = dict(zip(head, body[0]))
    assert r0["Message"] == HINDI
    assert r0["Time (Asia/Kolkata)"].startswith("2024-03-01 13:30:00 UTC+05:30")
    assert r0["Time (UTC)"] == "2024-03-01 08:00:00 UTC"
    assert r0["Tags"] == "Relevant" and r0["Key evidence (rank)"] == "1"
    assert dict(zip(head, body[1]))["Direction"] == "out"
    assert dict(zip(head, body[2]))["Message"].startswith("'=HYPERLINK")     # formula neutralised
    assert dict(zip(head, body[3]))["Deleted / recovered"].startswith("Deleted (state: Deleted)")


def test_attachments_relative(full):
    out, res, log = full
    cdir = os.path.join(out, "Chats/WhatsApp/Ravi Mehta")
    assert sorted(i for i, _ in log) == [3, 4]
    assert all(os.path.dirname(d) == os.path.join(cdir, "attachments") for _, d in log)
    with open(os.path.join(cdir, "attachments", "3_IMG-0001.jpg"), "rb") as f:
        assert f.read() == JPEG
    page = open(os.path.join(cdir, "messages.html"), encoding="utf-8").read()
    assert 'src="attachments/3_IMG-0001.jpg"' in page and 'href="attachments/4_voice.opus"' in page
    assert "NOPE.jpg" in page and "file not found in the case" in page
    assert res["attachments"] == {"linked": 2, "exported": 2, "not_exported": 0, "unresolved": 1}
    assert HINDI in page and "Key evidence #1" in page and "badge del" in page
    assert "<script" not in page and "http://" not in page.replace('http://x', '')   # offline, no remote resources
    assert any(f["kind"] == "attachment" and f["item_id"] == 3 for f in res["files"])


def test_big_chat_paged(full):
    out, _, _ = full
    cdir = os.path.join(out, "Chats/Telegram/Big group")
    pages = sorted(p for p in os.listdir(cdir) if p.endswith(".html"))
    assert pages == ["messages.html", "messages_page0002.html", "messages_page0003.html", "messages_page0004.html"]
    p1 = open(os.path.join(cdir, "messages.html"), encoding="utf-8").read()
    assert "Page 1 of 4" in p1 and 'href="messages_page0002.html"' in p1 and p1.count('class="msg ') == 5000
    p4 = open(os.path.join(cdir, "messages_page0004.html"), encoding="utf-8").read()
    assert "rows 15,001&ndash;20,000 of 20,000" in p4 and "message 19999" in p4
    rows = _csv(os.path.join(cdir, "messages.csv"))
    assert len(rows) == BIG + 1 and rows[-1][6] == "message 19999"
    from openpyxl import load_workbook
    wb = load_workbook(os.path.join(cdir, "messages.xlsx"), read_only=True)
    assert wb.sheetnames == ["Source & integrity", "Messages"]
    assert sum(1 for _ in wb["Messages"].iter_rows(values_only=True)) == BIG + 1


def test_tables_values(full):
    out, _, _ = full
    calls = _csv(os.path.join(out, "Calls/Calls.csv"))
    h = calls[0]
    by = {r[0]: dict(zip(h, r)) for r in calls[1:]}
    assert by["300"]["name"] == "रवि" and by["300"]["number"] == "+919800000001"
    assert by["301"]["number"] == "-1"                                   # plain number: not prefixed
    assert by["301"]["Deleted / recovered"] == "Deleted"
    fin = _csv(os.path.join(out, "Financial transactions/Financial transactions.csv"))
    assert dict(zip(fin[0], fin[1]))["narration"] == "'@SUM(A1:A9)"
    kml = open(os.path.join(out, "Locations/Locations.kml"), encoding="utf-8").read()
    assert kml.count("<Placemark>") == 1 and "72.8777000,19.0760000" in kml
    html = open(os.path.join(out, "Contacts/Contacts.html"), encoding="utf-8").read()
    assert "रवि मेहता" in html


def test_query_filters(case, tmp_path):
    res = R.app_data(case, {"key_evidence": True}, str(tmp_path / "ke"), ["csv"], "UTC", generated_at=GEN)
    assert res["rows"] == {"chats": 1}
    rows = _csv(str(tmp_path / "ke/Chats/WhatsApp/Ravi Mehta/messages.csv"))
    assert len(rows) == 2 and rows[1][1].startswith("2024-03-01 08:00:00 UTC")
    res = R.app_data(case, {"deleted_only": True}, str(tmp_path / "del"), ["csv"], "UTC", generated_at=GEN)
    assert res["rows"] == {"chats": 1, "calls": 1}
    res = R.app_data(case, {"types": ["web.*"]}, str(tmp_path / "web"), ["html"], "UTC")
    assert list(res["rows"]) == ["web"]
    with pytest.raises(RC.RenderError):
        R.app_data(case, {"bogus": 1}, str(tmp_path / "x"), ["csv"], "UTC")
    with pytest.raises(RC.RenderError):
        R.app_data(case, {}, str(tmp_path / "x"), ["csv"], "Mars/Base")


def test_deterministic(case, tmp_path):
    a = R.app_data(case, {"types": ["phone.call", "contact"]}, str(tmp_path / "a"), ["csv", "xlsx", "html"],
                   "Asia/Kolkata", generated_at=GEN)
    b = R.app_data(case, {"types": ["phone.call", "contact"]}, str(tmp_path / "b"), ["csv", "xlsx", "html"],
                   "Asia/Kolkata", generated_at=GEN)
    assert [(f["path"], f["sha256"]) for f in a["files"]] == [(f["path"], f["sha256"]) for f in b["files"]]


def test_no_copy_native(case, tmp_path):
    res = R.app_data(case, {"item_ids": [2]}, str(tmp_path), ["html"], "UTC")
    assert res["attachments"]["exported"] == 0 and res["attachments"]["not_exported"] == 2
    assert not os.path.exists(tmp_path / "Chats/WhatsApp/Ravi Mehta/attachments")


def test_copy_native_failure_recorded(case, tmp_path):
    def boom(item_id, dest):
        raise OSError("disk full")
    res = R.app_data(case, {"item_ids": [2]}, str(tmp_path), ["csv"], "UTC", copy_native=boom)
    rows = _csv(str(tmp_path / "Chats/WhatsApp/Ravi Mehta/messages.csv"))
    assert res["attachments"]["not_exported"] == 2 and rows[2][8] == ""


def test_cancel(case, tmp_path):
    res = R.app_data(case, {"all": True}, str(tmp_path), ["csv"], "UTC", cancel=lambda: True)
    assert res["cancelled"] is True


def test_safe_names():
    assert RC.safe_name('a<b>:c"/d\\e|f?g*') == "a_b__c__d_e_f_g_"
    assert RC.safe_name("CON") == "_CON" and RC.safe_name("nul.txt") == "_nul.txt"
    assert RC.safe_name("name. . ") == "name" and RC.safe_name("") == "unnamed"
    assert RC.safe_name("रवि मेहता") == "रवि मेहता"
    n = RC.Names()
    assert [n.take("a.csv"), n.take("A.csv"), n.take("a.csv")] == ["a.csv", "A (2).csv", "a (3).csv"]
    assert RC.csv_safe("=1+1") == "'=1+1" and RC.csv_safe("-12.5") == "-12.5" and RC.csv_safe("+91 98") == "'+91 98"


def test_deleted_db_records(case, tmp_path):
    res = R.deleted_db_records(case, {"all": True}, str(tmp_path), ["csv", "xlsx", "html"], "Asia/Kolkata",
                               generated_at=GEN)
    assert res["databases"] == 2 and res["tables"] == 2
    assert res["by_source"] == {"freelist": 1, "journal": 1, "wal": 1}
    rows = _csv(str(tmp_path / "msgstore.db (item 2)/messages.csv"))
    h = rows[0]
    assert h[:3] == ["Record ID", "Recovered from", "Method / detail"]
    assert {"_id", "key_remote_jid", "data"} <= set(h)
    recs = {r[0]: dict(zip(h, r)) for r in rows[1:]}
    assert recs["400"]["Recovered from"] == "wal" and recs["400"]["WAL frame"] == "3"
    assert recs["400"]["Byte offset"] == "4096" and recs["400"]["Complete"] == "Yes"
    assert recs["400"]["data"] == "पुराना संदेश" and recs["400"]["Sidecar file"] == "msgstore.db-wal"
    assert recs["401"]["Recovered from"] == "freelist" and recs["401"]["Method / detail"] == "freelist page"
    assert recs["401"]["Complete"] == "No" and recs["401"]["Page"] == "9"
    assert os.path.isfile(tmp_path / "contacts2.db (item 6)/raw_contacts.xlsx")
    idx = _csv(str(tmp_path / "_index.csv"))
    assert len(idx) == 3
    assert os.path.isfile(tmp_path / "index.html")
    # scope: only one source database
    res = R.deleted_db_records(case, {"item_ids": [6]}, str(tmp_path / "s"), ["csv"], "UTC")
    assert res["databases"] == 1 and list(res["rows"]) == ["contacts2.db (item 6)/raw_contacts"]
    # app data scope excludes them; nothing in scope -> empty result
    assert R.deleted_db_records(case, {"types": ["web.visit"]}, str(tmp_path / "n"), ["csv"], "UTC")["tables"] == 0


PLAN = {"request": {"mode": "category", "scope": {"all": True}, "filters": {"categories": ["Pictures"]},
                    "options": {"timezone": "Asia/Kolkata", "verify_hashes": True, "app_data": True},
                    "output": {"kind": "zip", "dest": "/mnt/export", "password": "hunter2"},
                    "title": "Production to court"},
        "counts": {"Pictures": {"export": 10, "skip": 2}, "Chats": {"export": 3}},
        "skipped": [{"reason": "overwritten (manifest only)", "count": 2}], "warnings": ["low free space"]}
RESULTS = {"manifest_sha256": "ab" * 32, "files_written": 13, "bytes_written": 123456, "verified": 13,
           "hash_mismatch": 0, "dest": "/mnt/export", "job_id": 7,
           "app_data": {"rows": {"chats": 6, "calls": 2}, "attachments": {"linked": 2, "exported": 2,
                                                                          "not_exported": 0, "unresolved": 1}}}


def _pdf_text(path):
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)


def test_summary_pdf(case, tmp_path):
    a = R.summary_pdf(PLAN, RESULTS, str(tmp_path / "a.pdf"), case=case, generated_at=GEN, actor="SI Test")
    b = R.summary_pdf(PLAN, RESULTS, str(tmp_path / "b.pdf"), case=case, generated_at=GEN, actor="SI Test")
    assert a["sha256"] == b["sha256"]                     # deterministic for a fixed generation time
    data = open(tmp_path / "a.pdf", "rb").read()
    assert data.startswith(b"%PDF-") and hashlib.sha256(data).hexdigest() == a["sha256"]
    model = R.summary_model(PLAN, RESULTS, case=case, generated_at=GEN)
    flat = json.dumps(model, ensure_ascii=False)
    assert "hunter2" not in flat and "(set - not shown)" in flat
    assert "ab" * 32 in flat and "overwritten (manifest only)" in flat and "Signature" in flat
    try:
        text = _pdf_text(str(tmp_path / "a.pdf"))
    except ImportError:
        return
    assert "Data export summary" in text and "Production to court" in text
    assert re.search(r"Pictures\s+10\s+2\s+12", text)


def test_summary_pdf_minimal_and_sign_skipped(tmp_path):
    r = R.summary_pdf({}, None, str(tmp_path / "m.pdf"), generated_at=GEN,
                      sign={"signer": {"kind": "pfx", "path": str(tmp_path / "missing.pfx")}, "pin": "123456"})
    assert os.path.getsize(tmp_path / "m.pdf") == r["bytes"]
    assert r["signed"] is None and r["sign_skipped"]


def test_summary_pdf_signed(case, tmp_path):
    pytest.importorskip("pyhanko")
    from test_signing import PIN, make_pki, write_pfx
    pki = make_pki()
    pfx = write_pfx(pki, str(tmp_path / "ex.pfx"))
    r = R.summary_pdf(PLAN, RESULTS, str(tmp_path / "s.pdf"), case=case, generated_at=GEN, actor="SI Test",
                      sign={"signer": {"kind": "pfx", "path": pfx}, "pin": PIN})
    assert r["signed"] and os.path.isfile(r["signed"]["path"]) and r["signed"]["level"] == "PAdES-B-B"
    signed = open(r["signed"]["path"], "rb").read()
    assert signed.startswith(open(tmp_path / "s.pdf", "rb").read())   # incremental update; original kept
    assert case.db.execute("SELECT COUNT(*) FROM audit WHERE action='signing.sign'").fetchone()[0] >= 1
