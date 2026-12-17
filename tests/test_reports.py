"""Report builder (docs/FEATURES_B1.md §8): one model -> HTML / PDF / DOCX.

Fixture case built directly through the schema (findings, links, folders, hash hits, keyword list, audit) with real
CAS blobs: a JPEG picture with a JPEG thumbnail, Hindi text and a binary file for a hex excerpt.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import TOOL_VERSION, Case
from analyser.features import reports as reports_mod
from analyser.features.report_render import build_model, iter_headings, normalise_settings, render
from analyser.features.report_render.common import fmt_utc

T0 = 1710000000.0            # 2024-03-09T16:00:00Z
GEN = T0 + 30 * 86400        # fixed generation time (2024-04-08T16:00:00Z) for determinism checks;
#                              audit entries written later (report.create) fall outside the report
CID = "Operation-Silver-Harbour"
HINDI = ("भुगतान 5 लाख रुपये हवाला के ज़रिए किया जाएगा। शिपमेंट मंगलवार को पहुंचेगा।")
TEXT3 = ("Notes from the meeting on Tuesday.\n" + HINDI + "\nAccount: DE28 9999 0000 1234 5678 90 "
         "contact +91 98765 43210.")
PASSWORD = "Sup3rSecretPw!"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _hashes(b: bytes):
    return hashlib.md5(b).hexdigest(), hashlib.sha1(b).hexdigest(), hashlib.sha256(b).hexdigest()


def _jpeg(w: int, h: int, color=(40, 90, 160)) -> bytes:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(im)
    for i in range(0, w, max(1, w // 8)):
        d.line([(i, 0), (w - i, h)], fill=(240, 200, 60), width=max(1, w // 60))
    d.rectangle([w // 4, h // 4, 3 * w // 4, 3 * h // 4], outline=(255, 255, 255), width=max(1, w // 80))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _utf16_offsets(text: str, sub: str) -> tuple[int, int]:
    i = text.index(sub)
    start = len(text[:i].encode("utf-16-le")) // 2
    return start, start + len(sub.encode("utf-16-le")) // 2


def build_case(workspace: str) -> str:
    case = Case.create(workspace, "Operation Silver Harbour", "Money-laundering investigation (hawala network).",
                       "Insp. Priya Sharma")
    db = case.db
    for k, v in (("case_number", "CR-2024/0417"), ("agency", "Cyber Crime Cell"), ("unit", "Digital Forensics Unit"),
                 ("offence", "Money laundering (PMLA s.3)"), ("timezone", "Asia/Kolkata")):
        case.set_info(k, v)
    ravi = case.custodian_id("Ravi Mehta")
    laura = case.custodian_id("Laura Finch")
    opts = {"expand_archives": True, "store_natives": True, "passwords": [PASSWORD], "ocr": True,
            "ocr_langs": "eng+hin", "ocr_engine": "auto", "notes": "Seized under warrant W-17/2024"}
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, added_by, status, options, "
               "item_count, total_bytes, manifest_sha256) VALUES (1, 'Laptop image', 'E:\\Evidence\\Laptop', ?, ?, "
               "'Insp. Priya Sharma', 'done', ?, 11, 123456, ?)", (ravi, T0, json.dumps(opts), "ab" * 32))
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, options, item_count, "
               "total_bytes, manifest_sha256) VALUES (2, 'Phone extraction', '/mnt/phone', ?, ?, 'done', ?, 0, 0, ?)",
               (laura, T0 + 50, json.dumps({"expand_archives": False, "ocr": False}), "cd" * 32))
    db.execute("INSERT INTO jobs(kind, status, params, started_at, finished_at) VALUES ('ingest', 'done', ?, ?, ?)",
               (json.dumps({"evidence_id": 1}), T0 + 10, T0 + 900))
    db.execute("INSERT INTO jobs(kind, status, params, result, started_at, finished_at) VALUES "
               "('verify', 'done', '{}', ?, ?, ?)", (json.dumps({"checked": 9, "ok": 9, "failed": []}), T0 + 1000,
                                                     T0 + 1010))
    photo = _jpeg(640, 480)
    thumb = _jpeg(256, 192)
    text3 = TEXT3.encode("utf-8")
    eml = b"From: ravi@example.in\r\nTo: laura@example.co.uk\r\nSubject: Invoice\r\n\r\nPlease see the invoice."
    pdf = b"%PDF-1.4 invoice 2024-117 for 500000 INR " + bytes(range(256)) * 4
    binf = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00" + b"This program cannot be run in DOS mode." \
        + bytes(range(256)) * 2
    hindi_name = "रिपोर्ट.txt".encode()
    blobs = {"photo": photo, "thumb": thumb, "text3": text3, "eml": eml, "pdf": pdf, "bin": binf}
    sha = {k: case.cas.put_bytes(v) for k, v in blobs.items()}
    H = {k: _hashes(v) for k, v in blobs.items()}
    cols = ("id, parent_id, family_id, custodian_id, evidence_id, vpath, name, ext, is_dir, is_container, "
            "archive_depth, size, mime, category, ctime, mtime, atime, doc_time, md5, sha1, sha256, stored, "
            "thumb_sha256, is_duplicate, dup_of, text_len, meta")
    rows = [
        (1, None, None, ravi, 1, "ev1:/", "Laptop image", "", 1, 0, 0, None, None, "Folder", T0, T0, None, None,
         None, None, None, 0, None, 0, None, 0, None),
        (2, 1, None, ravi, 1, "ev1:/Documents", "Documents", "", 1, 0, 0, None, None, "Folder", T0, T0, None, None,
         None, None, None, 0, None, 0, None, 0, None),
        (3, 2, 3, ravi, 1, "ev1:/Documents/hawala_notes.txt", "hawala_notes.txt", "txt", 0, 0, 0, len(text3),
         "text/plain", "Text", T0 + 60, T0 + 120, T0 + 130, None, *H["text3"], 1, None, 0, None, len(TEXT3), None),
        (4, 1, None, ravi, 1, "ev1:/Mail/inbox.mbox", "inbox.mbox", "mbox", 0, 1, 0, 9000, "application/mbox",
         "Mail Store", T0, T0, None, None, None, None, _sha(b"mbox"), 0, None, 0, None, 0, None),
        (5, 4, 5, ravi, 1, "ev1:/Mail/inbox.mbox!/msg-001.eml", "msg-001.eml", "eml", 0, 1, 1, len(eml),
         "message/rfc822", "Email", T0 + 5, T0 + 5, None, T0 + 3, *H["eml"], 1, None, 0, None, 30, None),
        (6, 5, 5, ravi, 1, "ev1:/Mail/inbox.mbox!/msg-001.eml!/invoice.pdf", "invoice.pdf", "pdf", 0, 0, 2,
         len(pdf), "application/pdf", "PDF", T0 + 5, T0 + 5, None, T0 + 2, *H["pdf"], 1, None, 0, None, 40,
         json.dumps({"ocr": {"engine": "tesseract", "engine_version": "5.3.4", "langs": ["eng", "hin"],
                             "pages_ocr": 2, "avg_confidence": 91.5}})),
        (7, 1, 7, laura, 1, "ev1:/Pictures/IMG_0042.jpg", "IMG_0042.jpg", "jpg", 0, 0, 0, len(photo), "image/jpeg",
         "Picture", T0 + 200, T0 + 300, None, T0 + 100, *H["photo"], 1, sha["thumb"], 0, None, 0, None),
        (8, 1, 8, laura, 1, "ev1:/Phone/WhatsApp/chat.txt", "chat.txt", "txt", 0, 0, 0, 2000, "text/plain", "Chat",
         T0, T0 + 400, None, None, None, None, _sha(b"chat"), 0, None, 0, None, 200, None),
        (9, 1, 9, ravi, 1, "ev1:/Tools/payload.bin", "payload.bin", "bin", 0, 0, 0, len(binf),
         "application/x-msdownload", "Executable", T0, T0 + 500, None, None, *H["bin"], 1, None, 0, None, 0, None),
        (10, 1, 10, laura, 1, "ev1:/Pictures/IMG_0042 (copy).jpg", "IMG_0042 (copy).jpg", "jpg", 0, 0, 0,
         len(photo), "image/jpeg", "Picture", T0 + 900, T0 + 900, None, T0 + 100, *H["photo"], 1, sha["thumb"], 1, 7,
         0, None),
        (11, 2, 11, ravi, 1, "ev1:/Documents/" + hindi_name.decode(), hindi_name.decode(), "txt", 0, 0, 0, 120,
         "text/plain", "Text", T0, T0 + 600, None, None, None, None, _sha(b"hindi"), 0, None, 0, None, 30, None),
    ]
    db.executemany(f"INSERT INTO items({cols}) VALUES ({','.join('?' * len(cols.split(',')))})", rows)
    db.executemany("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", [
        (3, "hawala_notes.txt", TEXT3, ""), (5, "msg-001.eml", "Please see the invoice.", "Invoice"),
        (6, "invoice.pdf", "invoice 2024-117 for 500000 INR", ""), (11, hindi_name.decode(), HINDI, "")])
    db.execute("INSERT INTO emails(item_id, message_id, thread_id, subject, from_addr, from_name, to_addrs, sent_at, "
               "attachment_count) VALUES (5, '<m1@example.in>', 1, 'Invoice', 'ravi@example.in', 'Ravi Mehta', "
               "'[\"laura@example.co.uk\"]', ?, 1)", (T0 + 3,))
    chat = [(1, T0 + 3600, "Ravi", "Shipment arrives Tuesday"), (2, T0 + 3700, "Laura", "हवाला से पैसा भेजो"),
            (3, T0 + 3800, "Ravi", "OK, 5 lakh tomorrow"), (4, T0 + 3900, "Laura", "Use the usual account")]
    db.executemany("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   [(i, 8, "chat.message", "Chat", ts, f"{s}: {t}",
                     json.dumps({"chat": "Ravi & Laura", "sender": s, "text": t, "ts": ts, "app": "WhatsApp"},
                                ensure_ascii=False), f"line={i * 3}") for i, ts, s, t in chat])
    db.executemany("INSERT INTO entities(id, type, value, display) VALUES (?,?,?,?)", [
        (1, "iban", "DE28999900001234567890", "DE28 9999 0000 1234 5678 90"),
        (2, "phone", "+919876543210", "+91 98765 43210"), (3, "email", "ravi@example.in", "ravi@example.in")])
    db.executemany("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)",
                   [(1, 3, 1), (1, 6, 1), (2, 3, 1), (3, 5, 1)])
    db.execute("INSERT INTO keyword_lists(id, name, created_at, last_run) VALUES (1, 'Operation keywords', ?, ?)",
               (T0, T0 + 2000))
    db.executemany("INSERT INTO keywords(id, list_id, term) VALUES (?, 1, ?)",
                   [(1, "hawala"), (2, "shipment"), (3, "invoice"), (4, "हवाला")])
    db.executemany("INSERT INTO keyword_hits(keyword_id, item_id, count, snippet) VALUES (?,?,?,?)",
                   [(1, 3, 1, None), (2, 3, 1, None), (2, 8, 2, None), (3, 5, 1, None), (3, 6, 2, None),
                    (4, 3, 1, None), (4, 8, 1, None)])
    # ---- findings
    now = T0 + 5000
    db.executemany("INSERT INTO finding_folders(id, parent_id, name, description, position, created_at, created_by) "
                   "VALUES (?,?,?,?,?,?,?)", [
                       (1, None, "Financial transactions", "Evidence of hawala payments and invoices.", 0, now, "PS"),
                       (2, None, "Communications", None, 1, now, "PS"),
                       (3, None, "Images", "Pictures of interest.", 2, now, "PS"),
                       (4, 1, "Hawala network", "Sub-folder: the payment chain.", 0, now, "PS"),
                       (5, None, "Empty folder", None, 3, now, "PS")])

    def prov(iid, **extra):
        r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        p = {"item_id": iid, "vpath": r["vpath"], "name": r["name"], "size": r["size"], "md5": r["md5"],
             "sha1": r["sha1"], "sha256": r["sha256"], "mime": r["mime"], "category": r["category"],
             "evidence": {"id": 1, "label": "Laptop image", "source_root": "E:\\Evidence\\Laptop",
                          "manifest_sha256": "ab" * 32},
             "custodian": "Ravi Mehta" if r["custodian_id"] == ravi else "Laura Finch",
             "times": {"mtime": fmt_iso(r["mtime"]), "ctime": r["ctime"], "atime": r["atime"],
                       "doc_time": r["doc_time"]},
             "captured_at": now, "tool_version": TOOL_VERSION}
        p.update(extra)
        return json.dumps(p, ensure_ascii=False)

    excerpt_text = HINDI
    s16, e16 = _utf16_offsets(TEXT3, excerpt_text)
    ex1 = {"type": "text", "start": s16, "end": e16, "text": excerpt_text, "sha256": _sha(excerpt_text.encode())}
    chat_text = "\n".join(f"{s}: {t}" for _, _, s, t in chat[:3])
    ex3 = {"type": "chat", "artifact_ids": [1, 2, 3], "text": chat_text, "sha256": _sha(chat_text.encode())}
    ex6 = {"type": "hex", "offset": 16, "length": 48, "sha256": _sha(binf[16:64])}
    F = [
        (1, 1, 0, "Hawala payment instruction (Hindi)", "Instruction to pay 5 lakh via hawala.\nCorroborates F2.",
         "key", "excerpt", 3, None, None, json.dumps(ex1, ensure_ascii=False),
         prov(3, excerpt_sha256=ex1["sha256"], locator=f"utf16={s16}-{e16}")),
        (2, 4, 0, "Invoice 2024-117 attached to email", "Invoice amount matches the hawala instruction.",
         "supporting", "item", 6, None, None, None, prov(6, sent_at=T0 + 3)),
        (3, 2, 0, "WhatsApp: shipment and payment", "Ravi and Laura discuss shipment & payment.", "key", "excerpt", 8,
         None, None, json.dumps(ex3, ensure_ascii=False), prov(8, excerpt_sha256=ex3["sha256"])),
        (4, 2, 1, "Message about the usual account", None, "review", "artifact", 8, 4, None, None,
         prov(8, artifact={"type": "chat.message", "locator": "line=12", "ts": T0 + 3900})),
        (5, 3, 0, "Photograph of the warehouse", "Photo shows the storage unit <B-12>.", "key", "item", 7, None,
         None, None, prov(7)),
        (6, None, 0, "MZ header in payload.bin", "Windows executable disguised as data.", "review", "excerpt", 9,
         None, None, json.dumps(ex6), prov(9, excerpt_sha256=ex6["sha256"], locator="offset=16;length=48")),
        (7, None, 1, "IBAN DE28 9999 0000 1234 5678 90", "Account used for transfers.", "supporting", "entity", None,
         None, 1, None, json.dumps({"entity": {"type": "iban", "value": "DE28999900001234567890"},
                                    "captured_at": now, "tool_version": TOOL_VERSION})),
    ]
    db.executemany("INSERT INTO findings(id, folder_id, position, title, comment, significance, target_kind, item_id, "
                   "artifact_id, entity_id, excerpt, provenance, created_at, created_by) VALUES "
                   "(?,?,?,?,?,?,?,?,?,?,?,?,?,'Insp. Priya Sharma')", [f + (now,) for f in F])
    links = [
        (1, 1, "identifier", None, None, 1, "IBAN DE28 9999 … — also in 2 items (1 custodian)", "auto", 1),
        (2, 1, "connected", 6, None, None, "Shares IBAN", "auto", 1),
        (3, 1, "related", 11, None, None, "Hindi report file", "examiner", 1),
        (4, 1, "connected", 9, None, None, "EXCLUDED-LINK-LABEL", "auto", 0),
        (5, 2, "family", 5, None, None, "Parent email", "auto", 1),
        (6, 3, "conversation", None, 4, None, None, "auto", 1),
        (7, 5, "duplicate", 10, None, None, "Same SHA-256", "auto", 1),
        (8, 7, "identifier", 3, None, None, "Found in hawala_notes.txt", "auto", 1),
    ]
    db.executemany("INSERT INTO finding_links(id, finding_id, kind, item_id, artifact_id, entity_id, label, source, "
                   "included, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", [lk + (now,) for lk in links])
    db.executemany("INSERT INTO hash_hits(item_id, set_uid, set_name, category, matched_on, label, matched_at) "
                   "VALUES (?,?,?,?,?,?,?)", [
                       (7, "u-vic", "Project VIC 2026-11", "known_bad", "sha1", "Category 1", now),
                       (9, "u-mal", "Malware tools", "alert", "sha256", None, now),
                       (3, "u-nsrl", "NSRL RDS 2026.09", "known_good", "md5", None, now)])
    for i in range(1, 8):
        case.audit("finding.create", actor="Insp. Priya Sharma", target=str(i), detail={"finding_id": i})
    db.execute("UPDATE audit SET at=? WHERE action='finding.create'", (now,))
    case.audit("finding.update", actor="Insp. Priya Sharma", target="1",
               detail={"before": {"significance": "supporting"}, "after": {"significance": "key"}})
    db.execute("UPDATE audit SET at=? WHERE action='finding.update'", (now + 10,))
    db.execute("UPDATE audit SET at=? WHERE action='case.create'", (T0 - 100,))
    db.commit()
    path = case.path
    case.close()
    return path


def fmt_iso(t):
    from analyser.api.util import iso
    return iso(t)


SETTINGS = {"title": "Forensic examination report", "include": {"search_terms": 1, "notes": "Prepared for the "
            "Sessions Court.\n\nAll findings were verified against the originals."},
            "formats": ["html", "pdf", "docx"], "examiner": "Insp. Priya Sharma"}


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)


def pdf_headings(data: bytes) -> list[str]:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    out = []

    def walk(items):
        for it in items:
            if isinstance(it, list):
                walk(it)
            else:
                out.append(it.title)
    walk(r.outline)
    return out


def html_headings(data: bytes) -> list[str]:
    import html as h
    return [h.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
            for m in re.finditer(r'<h([123]) id="[^"]*">(.*?)</h\1>', data.decode("utf-8"))]


def docx_headings(data: bytes) -> list[str]:
    import docx
    d = docx.Document(io.BytesIO(data))
    return [p.text for p in d.paragraphs if p.style.name in ("Heading 1", "Heading 2", "Heading 3")]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    ws = str(tmp_path_factory.mktemp("ws"))
    path = build_case(ws)
    case = Case(path)
    try:
        settings = normalise_settings(SETTINGS)
        res = reports_mod.generate(case, settings, actor="Insp. Priya Sharma", generated_at=GEN)
    finally:
        case.close()
    files = {f["format"]: f for f in res["files"]}
    data = {}
    for fmt, f in files.items():
        with open(os.path.join(path, "exports", f["file"]), "rb") as fh:
            data[fmt] = fh.read()
    return {"ws": ws, "path": path, "res": res, "files": files, "data": data, "settings": settings}


# ===================================================================================== tests
def test_files_written_and_hashed(built):
    res, files, data = built["res"], built["files"], built["data"]
    assert set(files) == {"html", "pdf", "docx"}
    for fmt, f in files.items():
        assert re.fullmatch(rf"report-{res['report_id']}-forensic-examination-report\.{fmt}", f["file"])
        assert f["sha256"] == _sha(data[fmt]) and f["bytes"] == len(data[fmt])
    assert data["pdf"].startswith(b"%PDF-")
    assert zipfile.ZipFile(io.BytesIO(data["docx"])).testzip() is None
    case = Case(built["path"], readonly=True)
    try:
        r = case.db.execute("SELECT * FROM reports WHERE id=?", (res["report_id"],)).fetchone()
        assert json.loads(r["files"]) == res["files"] and r["created_by"] == "Insp. Priya Sharma"
        a = case.db.execute("SELECT actor, target, detail FROM audit WHERE action='report.create'").fetchone()
        det = json.loads(a["detail"])
        assert a["actor"] == "Insp. Priya Sharma" and a["target"] == str(res["report_id"])
        assert {f["format"]: f["sha256"] for f in det["files"]} == {k: v["sha256"] for k, v in files.items()}
    finally:
        case.close()


def test_html_content(built):
    h = built["data"]["html"].decode("utf-8")
    assert h.startswith("<!DOCTYPE html>") and "<script" not in h and "http://" not in h.replace(
        "http://www.w3.org", "")
    photo_sha = _sha(_jpeg(640, 480))
    for s in ("Operation Silver Harbour", "CR-2024/0417", "Cyber Crime Cell", "Insp. Priya Sharma",
              f"Case Analyser {TOOL_VERSION}", "R-0001", "CONFIDENTIAL \u2014 LAW ENFORCEMENT SENSITIVE",
              "2024-04-08 16:00:00 UTC", "2024-04-08 21:30:00 UTC+05:30 (Asia/Kolkata)", HINDI, photo_sha, "data:image/jpeg;base64,",
              "Matches the hash recorded when the finding was created.", "Project VIC 2026-11",
              "Hindi report file", "Photo shows the storage unit &lt;B-12&gt;.", "MD5, SHA-1 and SHA-256",
              "All times in this report are shown in Coordinated Universal Time (UTC) unless stated otherwise.",
              "Derived data", "Prepared for the Sessions Court.", "54 68 69 73 20 70 72 6f", "|This program can", "हवाला से पैसा भेजो",
              "finding.update", "1 password(s) were supplied", "Unfiled", "Hawala network", "Appendix D \u2014 File index"):
        assert s in h, s
    assert PASSWORD not in h                       # never leak container passwords
    assert "EXCLUDED-LINK-LABEL" not in h          # excluded links stay out
    assert "Empty folder" not in h                 # folders without findings are omitted
    assert "NSRL RDS 2026.09" in h                 # known-good set summarised ...
    file_index = h[h.index('id="sec-file-index"'):]
    assert "ev1:/Documents/रिपोर्ट.txt" in file_index and photo_sha in file_index
    assert "ev1:/Mail/inbox.mbox!/msg-001.eml" in file_index   # link + family items are indexed


def test_heading_order_identical_across_formats(built):
    data = built["data"]
    hh, dh, ph = html_headings(data["html"]), docx_headings(data["docx"]), pdf_headings(data["pdf"])
    assert hh == dh == ph
    assert hh[0] == "1. Case summary" and hh[-1] == "Appendix D \u2014 File index"
    assert hh.index("4. Examiner notes") < hh.index("5. Findings") < hh.index("5.1 Financial transactions") \
        < hh.index("5.1.1 Hawala network") < hh.index("5.2 Communications") < hh.index("5.4 Unfiled")
    assert [x for x in hh if x.startswith("Finding ")] == [
        "Finding 1 \u2014 Hawala payment instruction (Hindi)", "Finding 2 \u2014 Invoice 2024-117 attached to email",
        "Finding 3 \u2014 WhatsApp: shipment and payment", "Finding 4 \u2014 Message about the usual account",
        "Finding 5 \u2014 Photograph of the warehouse", "Finding 6 \u2014 MZ header in payload.bin",
        "Finding 7 \u2014 IBAN DE28 9999 0000 1234 5678 90"]
    assert [x for x in hh if x.startswith("Appendix")] == [
        "Appendix A \u2014 Search term report", "Appendix B \u2014 Hash-set matches", "Appendix C \u2014 Audit summary",
        "Appendix D \u2014 File index"]


def test_pdf_text_hashes_and_hindi(built):
    data = built["data"]["pdf"]
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    assert len(r.pages) >= 8
    txt = pdf_text(data)
    flat = _norm(txt)
    photo_sha = _sha(_jpeg(640, 480))
    for s in (photo_sha, _sha(HINDI.encode()), "ab" * 32, "CR-2024/0417", "Operation Silver Harbour",
              "Insp. Priya Sharma", "Page1of", "CONFIDENTIAL", "R-0001"):
        assert _norm(s) in flat, s
    n = len(r.pages)
    assert f"Page {n} of {n}" in txt
    # Hindi is set in the bundled Devanagari face (no missing-glyph boxes) and stays searchable
    fonts = set()
    for p in r.pages:
        res = p.get("/Resources") or {}
        for f in (res.get("/Font") or {}).values():
            fonts.add(str(f.get_object().get("/BaseFont")))
    assert any("NotoSansDevanagari" in f for f in fonts), fonts
    assert any("NotoSans-Regular" in f for f in fonts) and any("NotoSansMono" in f for f in fonts)
    for word in ("भुगतान", "हवाला", "भेजो"):
        assert word in txt, word
    assert not re.search(r"\[U\+(?!2705\])", txt)    # every fixture character is covered by the fonts
    assert r.metadata.title.startswith("Forensic examination report")
    assert r.metadata.creator == f"Case Analyser {TOOL_VERSION}"
    assert PASSWORD not in txt and "EXCLUDED-LINK-LABEL" not in txt


def test_pdf_pages_render(built, tmp_path):
    """Rasterise a few pages (catches broken content streams / fonts)."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(built["data"]["pdf"])
    try:
        for i in (0, 1, len(pdf) - 1):
            bmp = pdf[i].render(scale=0.5).to_pil()
            assert bmp.size[0] > 200 and bmp.getextrema() != ((255, 255), (255, 255), (255, 255))
    finally:
        pdf.close()


def test_docx_content(built):
    import docx
    d = docx.Document(io.BytesIO(built["data"]["docx"]))
    body = "\n".join(p.text for p in d.paragraphs)
    cells = "\n".join(c.text for t in d.tables for row in t.rows for c in row.cells)
    allt = body + "\n" + cells
    photo_sha = _sha(_jpeg(640, 480))
    for s in (HINDI, photo_sha, "CR-2024/0417", "Matches the hash recorded when the finding was created.",
              "Project VIC 2026-11", "हवाला से पैसा भेजो", "Appendix D \u2014 File index"):
        assert s in allt, s
    assert PASSWORD not in allt and "EXCLUDED-LINK-LABEL" not in allt
    assert len(d.inline_shapes) == 1                       # the picture thumbnail
    sec = d.sections[0]
    hdr = "\n".join(p.text for p in sec.header.paragraphs)
    ftr_xml = sec.footer._element.xml
    assert "Operation Silver Harbour" in hdr and "CONFIDENTIAL" in hdr and "R-0001" in hdr
    assert 'w:instr="PAGE"' in ftr_xml and 'w:instr="NUMPAGES"' in ftr_xml
    xml = d.element.xml
    assert "TOC \\o" in xml
    assert abs(sec.page_width.mm - 210) < 0.5 and abs(sec.page_height.mm - 297) < 0.5
    assert d.core_properties.author == "Insp. Priya Sharma" and d.core_properties.identifier == "R-0001"


def test_deterministic_output(built):
    """Same case + settings + report id + generation time -> byte-identical files."""
    case = Case(built["path"], readonly=True)
    try:
        m1 = build_model(case, built["settings"], 1, GEN, "Insp. Priya Sharma")
        m2 = build_model(case, built["settings"], 1, GEN, "Insp. Priya Sharma")
    finally:
        case.close()
    assert [h for h in iter_headings(m1)] == [h for h in iter_headings(m2)]
    for fmt in ("html", "docx", "pdf"):
        a, b = render(m1, fmt), render(m2, fmt)
        assert a == b, fmt
        assert _sha(a) == built["files"][fmt]["sha256"], fmt   # identical to the file written by the job


def test_settings_toggles(built):
    case = Case(built["path"], readonly=True)
    try:
        s = normalise_settings({"title": "Short", "folders": [3], "formats": ["html"],
                                "include": {"cover": False, "toc": False, "methodology": False, "thumbnails": False,
                                            "linked_data": False, "audit_summary": False, "hash_hits": False},
                                "confidentiality": "", "timezone": "+05:30"})
        m = build_model(case, s, 9, GEN)
    finally:
        case.close()
    heads = [h[2] for h in iter_headings(m)]
    assert heads == ["1. Case summary", "2. Evidence sources", "3. Findings", "3.1 Images",
                     "Finding 1 \u2014 Photograph of the warehouse", "Appendix A \u2014 File index"]
    h = render(m, "html").decode()
    assert "data:image/jpeg" not in h and "Linked data (" not in h and 'class="marking' not in h
    assert m["meta"]["generated_local"].endswith("UTC+05:30")


def test_settings_validation():
    from analyser.features.report_render import SettingsError
    with pytest.raises(SettingsError):
        normalise_settings({"formats": ["odt"]})
    with pytest.raises(SettingsError):
        normalise_settings({"folders": "1"})
    with pytest.raises(SettingsError):
        normalise_settings({"timezone": "Mars/Base"})
    s = normalise_settings({})
    assert s["formats"] == ["html", "pdf", "docx"] and s["folders"] is None and s["include"]["cover"] is True
    assert s["confidentiality"].startswith("CONFIDENTIAL")


def test_api_endpoints(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws)
    app = create_app(ws)
    with TestClient(app) as client:
        hdr = {"X-Examiner": "Insp. Priya Sharma"}
        assert client.post(f"/api/cases/{CID}/reports", json={"formats": ["xls"]}).status_code == 400
        assert client.post(f"/api/cases/{CID}/reports", json={"folders": [99]}).status_code == 404
        assert client.post(f"/api/cases/{CID}/reports", json={"include": {"search_terms": 42}}).status_code == 404
        r = client.post(f"/api/cases/{CID}/reports", json={"title": "Court report: Silver Harbour", "folders": [1, 2],
                                                           "formats": ["html", "pdf", "docx"]}, headers=hdr)
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        end = time.time() + 120
        while time.time() < end:
            j = client.get(f"/api/cases/{CID}/jobs/{job_id}").json()
            if j["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert j["status"] == "done", j
        assert j["kind"] == "report" and j["phase"] == "done"
        rid = j["result"]["report_id"]
        lst = client.get(f"/api/cases/{CID}/reports").json()
        assert lst["total"] == 1 and lst["items"][0]["id"] == rid and lst["items"][0]["status"] == "ready"
        assert lst["items"][0]["settings"]["folders"] == [1, 2]
        one = client.get(f"/api/cases/{CID}/reports/{rid}").json()
        assert [f["format"] for f in one["files"]] == ["html", "pdf", "docx"]
        for f in one["files"]:
            assert f["file"] == f"report-{rid}-court-report-silver-harbour.{f['format']}"
            assert os.path.isfile(os.path.join(path, "exports", f["file"]))
            d = client.get(f["url"])
            assert d.status_code == 200
            assert _sha(d.content) == f["sha256"] == d.headers["x-content-sha256"]
            assert f["file"] in d.headers["content-disposition"]
        h = client.get(f"/api/cases/{CID}/reports/{rid}/files/html").text
        assert "Financial transactions" in h and "Unfiled" not in h and "Images" not in h.split("sec-findings")[1]
        assert client.get(f"/api/cases/{CID}/reports/{rid}/files/odt").status_code == 404
        assert client.get(f"/api/cases/{CID}/reports/999/files/pdf").status_code == 404
        # integrity: a modified file is refused
        fp = os.path.join(path, "exports", one["files"][0]["file"])
        with open(fp, "ab") as fh:
            fh.write(b"<!-- tampered -->")
        assert client.get(f"/api/cases/{CID}/reports/{rid}/files/html").status_code == 409
        app.state.ca.audit_flush()
        audit = client.get(f"/api/cases/{CID}/audit", params={"action": "report."}).json()["items"]
        acts = [a["action"] for a in audit]
        assert "report.create" in acts and "report.download" in acts and "report.integrity_failed" in acts
        created = next(a for a in audit if a["action"] == "report.create")
        assert created["actor"] == "Insp. Priya Sharma"
        assert {f["sha256"] for f in created["detail"]["files"]} == {f["sha256"] for f in one["files"]}


@pytest.mark.slow
def test_report_on_demo_ingest(tmp_path, monkeypatch):
    """Real pipeline: demo data -> ingest -> findings through the API -> report in all formats."""
    ingest = pytest.importorskip("analyser.ingest")
    findings_mod = pytest.importorskip("analyser.features.findings")
    if not hasattr(findings_mod, "load_report_findings"):
        pytest.skip("findings feature not available")
    from demo.make_demo_data import generate as make_demo
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    src = str(tmp_path / "demo")
    make_demo(src, 1)
    ws = str(tmp_path / "ws")
    case = Case.create(ws, "Demo Report", "", "Examiner")
    path = case.path
    _, job = ingest.add_evidence(case, os.path.join(src, "Custodian_A_Ravi_Mehta"), "Custodian A", "Ravi Mehta",
                                 {"workers": 0, "ocr": False}, actor="Examiner")
    case.close()
    ingest.run_job(path, job)
    c = Case(path, readonly=True)
    try:
        con = c.db
        hindi = con.execute("SELECT id FROM items WHERE name LIKE 'हिसाब%' AND ext='txt'").fetchone()
        email = con.execute("SELECT item_id FROM emails ORDER BY sent_at, item_id LIMIT 1").fetchone()[0]
        pic = con.execute("SELECT id FROM items WHERE thumb_sha256 IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    finally:
        c.close()
    app = create_app(ws)
    with TestClient(app) as cl:
        cid = "Demo-Report"
        hdr = {"X-Examiner": "Examiner"}
        fol = cl.post(f"/api/cases/{cid}/findings/folders", json={"name": "Key evidence"}, headers=hdr).json()
        targets = [{"kind": "item", "item_id": email}]
        if hindi:
            targets.append({"kind": "excerpt", "item_id": hindi[0], "excerpt": {"type": "text", "start": 0, "end": 60}})
        if pic:
            targets.append({"kind": "item", "item_id": pic[0]})
        for t in targets:
            r = cl.post(f"/api/cases/{cid}/findings", json={"folder_id": fol["id"], "significance": "key",
                                                            "target": t}, headers=hdr)
            assert r.status_code == 200, r.text
        r = cl.post(f"/api/cases/{cid}/reports", json={"title": "Demo report"}, headers=hdr)
        assert r.status_code == 200, r.text
        end = time.time() + 180
        while time.time() < end:
            j = cl.get(f"/api/cases/{cid}/jobs/{r.json()['job_id']}").json()
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.2)
        assert j["status"] == "done", j
        data = {f["format"]: cl.get(f"/api/cases/{cid}/reports/{j['result']['report_id']}/files/{f['format']}").content
                for f in j["result"]["files"]}
    hh = html_headings(data["html"])
    assert hh == docx_headings(data["docx"]) == pdf_headings(data["pdf"])
    assert len([x for x in hh if x.startswith("Finding ")]) == len(targets)
    if hindi:
        assert "हिसाब" in data["html"].decode("utf-8")
