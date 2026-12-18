"""Redaction burn-in and productions (numbering, DAT / OPT load files, privilege log) — analyser/features/production.py."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.features import production as pr
from test_findings import demo_workspace

H = {"X-Examiner": "Reviewer One"}
DAT_REQUIRED = ["BEGDOC", "ENDDOC", "BEGATTACH", "ENDATTACH", "CUSTODIAN", "FROM", "TO", "CC", "SUBJECT", "DATESENT",
                "FILENAME", "FILEEXT", "MD5", "SHA256", "PAGECOUNT", "NATIVEPATH", "TEXTPATH"]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    db = sqlite3.connect(f"file:{os.path.join(ws, cid + '.case', 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "db": db, "ws": ws, "case": os.path.join(ws, cid + ".case")}
    db.close()


def api(env, method, path, expect=200, raw=False, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r if raw else r.json()


def q(env, sql, *p):
    return env["db"].execute(sql, p).fetchall()


def pdf_words(data: bytes) -> str:
    return "\n".join(pr.page_text(data))


def pypdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)


def text_pdf_item(env):
    """A native PDF with a text layer: (item id, a distinctive word on page 1)."""
    for (iid,) in q(env, "SELECT id FROM items WHERE category='PDF' AND stored=1 AND is_duplicate=0 ORDER BY id"):
        info = api(env, "GET", f"/review/items/{iid}/rendition")
        if info["kind"] != "pdf":
            continue
        data = api(env, "GET", f"/review/items/{iid}/rendition.pdf", raw=True).content
        words = [w for w in re.findall(r"[A-Za-z]{6,}", pr.page_text(data)[0])]
        if words:
            return iid, max(set(words), key=lambda w: (len(w), w))
    raise AssertionError("no text PDF in the demo case")


def test_rendition_kinds_and_pages(env):
    iid, _ = text_pdf_item(env)
    info = api(env, "GET", f"/review/items/{iid}/rendition")
    assert info["derived"] is False and info["kind"] == "pdf" and info["pages"] and info["pages"][0]["w"] > 100
    native = api(env, "GET", f"/items/{iid}/content", raw=True).content
    assert hashlib.sha256(native).hexdigest() == info["sha256"]
    png = api(env, "GET", f"/review/items/{iid}/rendition/page/1?width=600", raw=True)
    assert png.headers["content-type"] == "image/png" and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    api(env, "GET", f"/review/items/{iid}/rendition/page/999", expect=404)
    mail = q(env, "SELECT item_id, subject FROM emails WHERE subject IS NOT NULL AND subject<>'' ORDER BY item_id LIMIT 1")[0]
    minfo = api(env, "GET", f"/review/items/{mail[0]}/rendition")
    assert minfo["derived"] is True and minfo["kind"] == "text" and "not a" in minfo["note"]
    mtxt = pdf_words(api(env, "GET", f"/review/items/{mail[0]}/rendition.pdf", raw=True).content)
    assert "Derived rendition" in mtxt and mail[1].split()[0] in mtxt
    pic = q(env, "SELECT id FROM items WHERE category='Picture' AND stored=1 LIMIT 1")[0][0]
    pinfo = api(env, "GET", f"/review/items/{pic}/rendition")
    assert pinfo["derived"] is True and pinfo["kind"] == "image" and len(pinfo["pages"]) == 1


def test_redaction_burn_in_is_not_recoverable(env):
    iid, word = text_pdf_item(env)
    before = dict(q(env, "SELECT * FROM items WHERE id=?", iid)[0])
    original = api(env, "GET", f"/review/items/{iid}/rendition.pdf", raw=True).content
    assert word in pdf_words(original)
    found = api(env, "POST", f"/review/items/{iid}/redactions/find", json={"term": word})
    assert found["matches"] >= 1 and found["has_text_layer"]
    assert all(0 <= b["x0"] < b["x1"] <= 1 and 0 <= b["y0"] < b["y1"] <= 1 for b in found["boxes"])
    api(env, "POST", f"/review/items/{iid}/redactions", json={"boxes": found["boxes"], "reason": "Other"}, expect=400)
    api(env, "POST", f"/review/items/{iid}/redactions", json={"boxes": found["boxes"], "reason": "Nope"}, expect=400)
    api(env, "POST", f"/review/items/{iid}/redactions", expect=400,
        json={"boxes": [{"page": 99, "x0": 0.1, "y0": 0.1, "x1": 0.2, "y1": 0.2}], "reason": "Privileged"})
    saved = api(env, "POST", f"/review/items/{iid}/redactions",
                json={"boxes": found["boxes"], "reason": "Personal data", "origin": "search", "term": word})
    assert len(saved) == found["matches"] and saved[0]["created_by"] == "Reviewer One" and saved[0]["term"] == word
    red = api(env, "GET", f"/review/items/{iid}/rendition.pdf?redacted=1", raw=True).content
    assert red[:5] == b"%PDF-" and red != original
    pages = {b["page"] for b in found["boxes"]}
    for extract in (pdf_words, pypdf_text):
        assert word not in extract(red) and word.lower() not in extract(red).lower()
    assert word.encode() not in red and word.encode("utf-16-be") not in red
    texts = pr.page_text(red)
    assert all(not texts[p - 1].strip() for p in pages)                 # redacted pages carry no text at all
    assert len(texts) == len(pr.page_text(original))
    # the bitmap really is black where the box was, and the page is otherwise still there
    b0 = found["boxes"][0]
    img = pr.render_page(red, b0["page"], 1000).convert("L")
    W, Hh = img.size
    cx, cy = int((b0["x0"] + b0["x1"]) / 2 * W), int((b0["y0"] + b0["y1"]) / 2 * Hh)
    assert img.getpixel((cx, cy)) < 30 and img.getextrema()[1] > 200
    # originals untouched; redaction set is data; everything audited
    assert dict(q(env, "SELECT * FROM items WHERE id=?", iid)[0]) == before
    assert api(env, "GET", f"/review/items/{iid}/rendition.pdf", raw=True).content == original
    assert hashlib.sha256(api(env, "GET", f"/items/{iid}/content", raw=True).content).hexdigest() == before["sha256"]
    # direct unit check of burn(): verified flag and unredacted pages keep their text
    out, info = pr.burn(original, saved)
    assert info["verified"] and info["redacted_pages"] == sorted(pages)
    upd = api(env, "PUT", f"/review/redactions/{saved[0]['id']}", json={"reason": "Privileged"})
    assert upd[0]["reason"] == "Privileged"
    extra = api(env, "POST", f"/review/items/{iid}/redactions", json={
        "boxes": [{"page": 1, "x0": 0.05, "y0": 0.9, "x1": 0.3, "y1": 0.95}], "reason": "Other", "note": "internal ref"})
    left = api(env, "DELETE", f"/review/redactions/{extra[-1]['id']}") if extra[-1]["note"] else extra
    gone = [x for x in extra if x["note"] == "internal ref"][0]["id"]
    if any(x["id"] == gone for x in left):
        left = api(env, "DELETE", f"/review/redactions/{gone}")
    assert all(x["id"] != gone for x in left)
    assert q(env, "SELECT deleted_by FROM review_redactions WHERE id=?", gone)[0][0] == "Reviewer One"   # soft delete
    acts = [r[0] for r in q(env, "SELECT action FROM audit WHERE action LIKE 'review.redaction.%' AND target=?", f"item:{iid}")]
    env["client"].app.state.ca.audit_flush()
    acts = [r[0] for r in q(env, "SELECT action FROM audit WHERE action LIKE 'review.redaction.%' AND target=?", f"item:{iid}")]
    assert {"review.redaction.add", "review.redaction.update", "review.redaction.delete", "review.redaction.render"} <= set(acts)


def test_redacted_text_and_regex(env):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    c.drawString(72, 700, "Account holder Jane Roe, IBAN DE28999888770123456789, phone 020 7946 0000.")
    c.drawString(72, 680, "Nothing sensitive on this line.")
    c.showPage()
    c.drawString(72, 700, "Second page stays readable.")
    c.showPage()
    c.save()
    pdf = buf.getvalue()
    boxes = pr.find_boxes(pdf, re.compile(r"DE\d{20}"))
    assert len(boxes) == 1 and boxes[0]["text"] == "DE28999888770123456789" and boxes[0]["page"] == 1
    assert 0.1 < boxes[0]["y0"] < 0.2            # 700pt from the bottom of an 842pt page, origin top-left
    out, info = pr.burn(pdf, [dict(boxes[0], reason="Personal data")])
    assert info == {"pages": 2, "redacted_pages": [1], "rasterised_pages": [1], "boxes": 1, "dpi": 200, "verified": True}
    t = pr.page_text(out)
    assert t[0].strip() == "" and "Second page stays readable." in t[1]
    assert b"DE28999888770123456789" not in out
    txt = pr.redacted_text(pdf, boxes)
    assert "DE28999888770123456789" not in txt and "[REDACTED]" in txt and "Jane Roe" in txt and "Second page" in txt
    assert "Nothing sensitive" in txt


def _code(env, ids, **values):
    api(env, "POST", "/review/code", json={"item_ids": ids, "values": values})


@pytest.fixture(scope="module")
def produced(env):
    """A production with a family, a privileged (withheld) document, a redacted PDF and a native spreadsheet."""
    fam = q(env, "SELECT family_id, COUNT(*) n FROM items WHERE is_dir=0 AND family_id IS NOT NULL GROUP BY family_id "
                 "HAVING n > 1 AND family_id IN (SELECT item_id FROM emails) ORDER BY family_id LIMIT 1")[0][0]
    fam_ids = [r[0] for r in q(env, "SELECT id FROM items WHERE is_dir=0 AND (family_id=? OR id=?) ORDER BY id", fam, fam)]
    pdf_id, word = text_pdf_item(env)
    used = set(fam_ids) | {pdf_id}
    sheet = [r[0] for r in q(env, "SELECT id FROM items WHERE category='Spreadsheet' AND stored=1 AND is_duplicate=0 ORDER BY id")
             if r[0] not in used][0]
    mails = [r[0] for r in q(env, "SELECT item_id FROM emails ORDER BY item_id DESC") if r[0] not in used][:3]
    priv, plain = mails[0], mails[1:]
    ids = fam_ids + [pdf_id, sheet] + mails
    _code(env, ids, relevance="Relevant", privilege="None")
    _code(env, [priv], privilege="Privileged", note="internal: legal advice from counsel")
    _code(env, [pdf_id], privilege="Partially privileged", issues=["Payments"], hot=True)
    for old in api(env, "GET", f"/review/items/{pdf_id}/redactions"):
        api(env, "DELETE", f"/review/redactions/{old['id']}")
    found = api(env, "POST", f"/review/items/{pdf_id}/redactions/find", json={"term": word})
    api(env, "POST", f"/review/items/{pdf_id}/redactions", json={"boxes": found["boxes"], "reason": "Privileged", "note": "Legal advice"})
    draft = api(env, "POST", "/review/productions", json={
        "name": "Vol 1", "settings": {"prefix": "SH", "padding": 6, "confidentiality": "CONFIDENTIAL - SUBJECT TO PROTECTIVE ORDER"}})
    nat = q(env, f"SELECT COUNT(*) FROM items WHERE category='Spreadsheet' AND id IN ({','.join('?' * len(ids))})", *ids)[0][0]
    assert draft["status"] == "draft" and draft["counts"] == {
        "documents": len(ids), "withheld": 1, "natives": nat, "redacted": 1, "pages": None} and draft["next_start"] == 1
    run = api(env, "POST", f"/review/productions/{draft['id']}/run", json={"wait": True})
    return {"id": draft["id"], "run": run, "ids": ids, "fam": fam, "fam_ids": fam_ids, "pdf": pdf_id, "word": word,
            "sheet": sheet, "priv": priv, "plain": plain,
            "dir": os.path.join(env["case"], "exports", f"production-{draft['id']}")}


def test_production_numbering_and_files(env, produced):
    res, d = produced["run"]["result"], produced["dir"]
    prod = api(env, "GET", f"/review/productions/{produced['id']}")
    assert prod["status"] == "locked" and prod["first"] == "SH000001" and res["first"] == "SH000001"
    docs = prod["documents"]
    assert len(docs) == len(produced["ids"])
    # continuity: page-level numbers are consecutive without gaps or overlaps
    n = 1
    for doc in docs:
        assert doc["begdoc"] == f"SH{n:06d}" and doc["enddoc"] == f"SH{n + doc['pages'] - 1:06d}"
        n += doc["pages"]
        data = open(os.path.join(d, "PDF", doc["begdoc"] + ".pdf"), "rb").read()
        texts = pr.page_text(data)
        assert len(texts) == doc["pages"]
        for k, t in enumerate(texts):                         # endorsement on every page
            assert f"SH{int(doc['begdoc'][2:]) + k:06d}" in t and "CONFIDENTIAL - SUBJECT TO PROTECTIVE ORDER" in t
    assert prod["last"] == f"SH{n - 1:06d}" == res["last"] and res["pages"] == n - 1
    by = {x["item_id"]: x for x in docs}
    # family is contiguous, parent first
    pos = [i for i, x in enumerate(docs) if x["item_id"] in produced["fam_ids"]]
    assert pos == list(range(pos[0], pos[0] + len(pos))) and docs[pos[0]]["item_id"] == produced["fam"]
    # withheld privileged document: slip sheet only
    w = by[produced["priv"]]
    assert w["withheld"] and w["pages"] == 1
    wt = pr.page_text(open(os.path.join(d, "PDF", w["begdoc"] + ".pdf"), "rb").read())[0]
    assert "DOCUMENT WITHHELD" in wt
    assert not os.path.exists(os.path.join(d, "TEXT", w["begdoc"] + ".txt"))
    # redacted PDF: word gone from PDF and from the text file
    r = by[produced["pdf"]]
    assert r["redacted"] and not r["withheld"]
    rp = open(os.path.join(d, "PDF", r["begdoc"] + ".pdf"), "rb").read()
    assert produced["word"] not in "\n".join(pr.page_text(rp)) and produced["word"].encode() not in rp
    rt = open(os.path.join(d, "TEXT", r["begdoc"] + ".txt"), encoding="utf-8").read()
    assert produced["word"] not in rt and "[REDACTED]" in rt
    # native spreadsheet: byte-identical native + slip sheet
    s = by[produced["sheet"]]
    row = q(env, "SELECT ext, sha256 FROM items WHERE id=?", produced["sheet"])[0]
    native = open(os.path.join(d, "NATIVES", f"{s['begdoc']}.{row['ext']}"), "rb").read()
    assert s["native"] and hashlib.sha256(native).hexdigest() == row["sha256"]
    assert "NATIVE FORMAT" in pr.page_text(open(os.path.join(d, "PDF", s["begdoc"] + ".pdf"), "rb").read())[0]
    # manifest lists every file with its sha256
    man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    on_disk = sorted(os.path.relpath(os.path.join(r_, f), d).replace(os.sep, "/")
                     for r_, _d, fs in os.walk(d) for f in fs if f != "manifest.json")
    assert [f["path"] for f in man["files"]] == on_disk
    for f in man["files"]:
        assert hashlib.sha256(open(os.path.join(d, f["path"]), "rb").read()).hexdigest() == f["sha256"]
    md = {x["item_id"]: x for x in man["documents"]}
    assert md[produced["pdf"]]["redaction_verified"] is True and md[produced["pdf"]]["source_sha256"]
    assert md[produced["plain"][0]]["derived_rendition"] is True and md[produced["plain"][0]]["vpath"].startswith("ev")
    assert hashlib.sha256(open(os.path.join(d, "manifest.json"), "rb").read()).hexdigest() == res["manifest_sha256"]
    aud = q(env, "SELECT actor, detail FROM audit WHERE action='production.create' AND target=?", f"production:{produced['id']}")
    assert len(aud) == 1 and aud[0]["actor"] == "Reviewer One" and json.loads(aud[0]["detail"])["first"] == "SH000001"
    got = api(env, "GET", f"/review/productions/{produced['id']}/file?path=DATA/Vol_1.opt", raw=True)
    assert got.content == open(os.path.join(d, "DATA", "Vol_1.opt"), "rb").read()
    api(env, "GET", f"/review/productions/{produced['id']}/file?path=../../case.db", expect=404)


def test_dat_opt_and_csv_format(env, produced):
    d = produced["dir"]
    raw = open(os.path.join(d, "DATA", "Vol_1.dat"), "rb").read()
    assert raw[:3] == b"\xef\xbb\xbf"                                   # UTF-8 BOM
    text = raw[3:].decode("utf-8")
    lines = text.split("\r\n")
    assert lines[-1] == "" and all("\n" not in ln for ln in lines)
    assert lines[0].startswith("\u00feBEGDOC\u00fe\x14\u00feENDDOC\u00fe\x14")     # þ qualifier, ASCII 20 separator
    head, rows = pr.parse_dat(os.path.join(d, "DATA", "Vol_1.dat"))
    assert head[:len(pr.DAT_FIELDS)] == pr.DAT_FIELDS and set(DAT_REQUIRED) <= set(head)
    assert {"RELEVANCE", "PRIVILEGE", "ISSUES", "HOT"} <= set(head) and "NOTE" not in head     # notes stay internal
    prod = api(env, "GET", f"/review/productions/{produced['id']}")
    assert [(r["BEGDOC"], r["ENDDOC"], int(r["PAGECOUNT"])) for r in rows] == \
        [(x["begdoc"], x["enddoc"], x["pages"]) for x in prod["documents"]]
    by = {x["begdoc"]: x["item_id"] for x in prod["documents"]}
    rec = {by[r["BEGDOC"]]: r for r in rows}
    # family range
    fam_rows = [rec[i] for i in produced["fam_ids"]]
    assert {r["BEGATTACH"] for r in fam_rows} == {fam_rows[0]["BEGDOC"]}
    assert {r["ENDATTACH"] for r in fam_rows} == {max(r["ENDDOC"] for r in fam_rows)}
    lone = rec[produced["plain"][0]]
    assert lone["BEGATTACH"] == "" and lone["ENDATTACH"] == ""
    # metadata of an e-mail
    em = q(env, "SELECT * FROM emails WHERE item_id=?", produced["plain"][0])[0]
    it = q(env, "SELECT i.*, c.name AS cust FROM items i LEFT JOIN custodians c ON c.id=i.custodian_id WHERE i.id=?", produced["plain"][0])[0]
    assert lone["FROM"] == em["from_addr"] and lone["TO"] == "; ".join(json.loads(em["to_addrs"]))
    assert lone["SUBJECT"] == (em["subject"] or "") and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", lone["DATESENT"])
    assert lone["FILENAME"] == it["name"] and lone["FILEEXT"] == it["ext"] and lone["CUSTODIAN"] == it["cust"]
    assert lone["MD5"] == it["md5"] and lone["SHA256"] == it["sha256"] and lone["RELEVANCE"] == "Relevant"
    assert lone["TEXTPATH"] == f".\\TEXT\\{lone['BEGDOC']}.txt" and lone["NATIVEPATH"] == ""
    assert os.path.isfile(os.path.join(d, "TEXT", lone["BEGDOC"] + ".txt"))
    sheet = rec[produced["sheet"]]
    assert sheet["NATIVEPATH"] == f".\\NATIVES\\{sheet['BEGDOC']}.{sheet['FILEEXT']}"
    w = rec[produced["priv"]]
    assert w["WITHHELD"] == "Y" and w["SUBJECT"] == "" and w["FILENAME"] == "" and w["SHA256"] == "" and w["TEXTPATH"] == ""
    assert w["PRIVILEGE"] == "Privileged"
    red = rec[produced["pdf"]]
    assert red["REDACTED"] == "Y" and red["ISSUES"] == "Payments" and red["HOT"] == "Y"
    assert "internal: legal advice" not in text
    # OPT: ImageKey,Volume,Path,DocBreak,FolderBreak,BoxBreak,PageCount
    opt = open(os.path.join(d, "DATA", "Vol_1.opt"), encoding="utf-8", newline="").read()
    olines = [ln.split(",") for ln in opt.split("\r\n") if ln]
    assert len(olines) == len(rows) and all(len(o) == 7 for o in olines)
    for o, r in zip(olines, rows):
        assert o[0] == r["BEGDOC"] and o[1] == "VOL001" and o[2] == f".\\PDF\\{r['BEGDOC']}.pdf" and o[3] == "Y"
        assert o[4] == "" and o[5] == "" and o[6] == r["PAGECOUNT"]
        assert os.path.isfile(os.path.join(d, "PDF", r["BEGDOC"] + ".pdf"))
    with open(os.path.join(d, "DATA", "Vol_1.csv"), encoding="utf-8-sig", newline="") as f:
        crow = list(csv.DictReader(f))
    assert [dict(r) for r in crow] == rows
    # a value containing a newline round-trips through the ® convention
    p = os.path.join(d, "..", "nl-test.dat")
    pr.write_dat(p, ["A", "B"], [{"A": "line1\nline2", "B": "x\u00fey"}])
    assert "\u00ae" in open(p, encoding="utf-8-sig").read()
    assert pr.parse_dat(p)[1] == [{"A": "line1\nline2", "B": "xy"}]
    os.remove(p)


def test_privilege_log(env, produced):
    d = produced["dir"]
    with open(os.path.join(d, "privilege-log.csv"), encoding="utf-8-sig", newline="") as f:
        log = list(csv.DictReader(f))
    assert len(log) == 2 == produced["run"]["result"]["privilege_log_entries"]
    _, rows = pr.parse_dat(os.path.join(d, "DATA", "Vol_1.dat"))
    wrow = next(r for r in rows if r["WITHHELD"] == "Y")
    rrow = next(r for r in rows if r["REDACTED"] == "Y")
    w = next(x for x in log if x["TREATMENT"] == "Withheld in full")
    r = next(x for x in log if x["TREATMENT"] == "Produced with redactions")
    em = q(env, "SELECT * FROM emails WHERE item_id=?", produced["priv"])[0]
    assert w["CONTROL NUMBER"] == wrow["BEGDOC"] and w["AUTHOR"] == em["from_addr"]
    assert json.loads(em["to_addrs"])[0] in w["RECIPIENTS"] and w["DATE"] == wrow["DATESENT"] and w["DATE"]
    assert w["DOCUMENT TYPE"].startswith("Email") and "Privileged" in w["PRIVILEGE / REDACTION REASON"]
    assert "legal advice from counsel" not in json.dumps(log)                     # reviewer notes are never disclosed
    assert r["CONTROL NUMBER"].startswith(rrow["BEGDOC"]) and r["DOCUMENT TYPE"].startswith("PDF")
    assert "Privileged (" in r["PRIVILEGE / REDACTION REASON"] and "Legal advice" in r["PRIVILEGE / REDACTION REASON"]
    assert "Partially privileged" in r["PRIVILEGE / REDACTION REASON"]
    from docx import Document
    doc = Document(os.path.join(d, "privilege-log.docx"))
    cells = [[c.text for c in row.cells] for row in doc.tables[0].rows]
    assert len(cells) == 3 and cells[0][0] == "Control Number"
    assert {c[0] for c in cells[1:]} == {w["CONTROL NUMBER"], r["CONTROL NUMBER"]}
    assert any("Withheld in full" in c for c in cells[1]) or any("Withheld in full" in c for c in cells[2])


def test_locked_rerun_is_identical_and_numbers_continue(env, produced):
    pid, d = produced["id"], produced["dir"]
    before = api(env, "GET", f"/review/productions/{pid}")
    dat = open(os.path.join(d, "DATA", "Vol_1.dat"), "rb").read()
    opt = open(os.path.join(d, "DATA", "Vol_1.opt"), "rb").read()
    names = sorted(os.listdir(os.path.join(d, "PDF")))
    # changes made after the lock do not leak into a re-run
    _code(env, [produced["plain"][0]], privilege="Privileged")
    for old in api(env, "GET", f"/review/items/{produced['pdf']}/redactions"):
        api(env, "DELETE", f"/review/redactions/{old['id']}")
    api(env, "PUT", f"/review/productions/{pid}", json={"settings": {"prefix": "ZZ"}}, expect=409)
    api(env, "DELETE", f"/review/productions/{pid}", expect=409)
    again = api(env, "POST", f"/review/productions/{pid}/run", json={"wait": True})
    assert again["result"]["rerun"] is True
    after = api(env, "GET", f"/review/productions/{pid}")
    assert after["documents"] == before["documents"] and (after["first"], after["last"]) == (before["first"], before["last"])
    assert open(os.path.join(d, "DATA", "Vol_1.dat"), "rb").read() == dat
    assert open(os.path.join(d, "DATA", "Vol_1.opt"), "rb").read() == opt
    assert sorted(os.listdir(os.path.join(d, "PDF"))) == names
    red = next(x for x in after["documents"] if x["item_id"] == produced["pdf"])
    rp = open(os.path.join(d, "PDF", red["begdoc"] + ".pdf"), "rb").read()
    assert produced["word"] not in "\n".join(pr.page_text(rp))                  # the locked redaction snapshot still applies
    assert len(q(env, "SELECT 1 FROM audit WHERE action='production.rerun' AND target=?", f"production:{pid}")) == 1
    # next production with the same prefix continues after the last number; per-document numbering
    last = int(before["last"][2:])
    assert api(env, "GET", "/review/productions/next-number?prefix=SH")["next"] == last + 1
    p2 = api(env, "POST", "/review/productions", json={
        "name": "Vol 2", "source": {"type": "items", "item_ids": produced["ids"][:4]},
        "settings": {"prefix": "SH", "padding": 6, "numbering": "document", "privileged": "produce", "natives": "none",
                     "endorse_number": True}})
    assert p2["next_start"] == last + 1
    r2 = api(env, "POST", f"/review/productions/{p2['id']}/run", json={"wait": True})
    docs2 = r2["production"]["first"], r2["production"]["last"]
    assert docs2 == (f"SH{last + 1:06d}", f"SH{last + 4:06d}")
    _, rows2 = pr.parse_dat(os.path.join(env["case"], "exports", f"production-{p2['id']}", "DATA", "Vol_2.dat"))
    assert [r["BEGDOC"] for r in rows2] == [f"SH{last + 1 + k:06d}" for k in range(4)]
    assert all(r["BEGDOC"] == r["ENDDOC"] for r in rows2)
    # an explicit start that collides with issued numbers is refused; an empty set is refused
    p3 = api(env, "POST", "/review/productions", json={"source": {"type": "items", "item_ids": produced["ids"][:2]},
                                                       "settings": {"prefix": "SH", "padding": 6, "start": 2}})
    api(env, "POST", f"/review/productions/{p3['id']}/run", json={"wait": True}, expect=409)
    assert api(env, "GET", f"/review/productions/{p3['id']}")["status"] == "draft"
    api(env, "DELETE", f"/review/productions/{p3['id']}")
    api(env, "POST", "/review/productions", json={"settings": {"prefix": "bad prefix!"}}, expect=400)
    # async job path
    p4 = api(env, "POST", "/review/productions", json={"source": {"type": "items", "item_ids": produced["ids"][:2]},
                                                       "settings": {"prefix": "JOB"}})
    job = api(env, "POST", f"/review/productions/{p4['id']}/run", json={})
    import time
    for _ in range(300):
        j = api(env, "GET", f"/jobs/{job['job_id']}")
        if j["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert j["status"] == "done" and j["result"]["first"] == "JOB0000001"
