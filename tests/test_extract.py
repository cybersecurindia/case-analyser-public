import io
import json
import os
import pickle
import random
import sqlite3
import tarfile
import zipfile

import pytest

from analyser.extract import AnalyseOptions, Analysis, TypeInfo, analyse, sniff
from analyser.extract.entities import extract_entities, norm_phone
from analyser.extract.keywords import Matcher
from analyser.extract.simhash import group_near_duplicates, hamming, simhash
from analyser.extract.lang import detect_lang


def run(data: bytes, name: str, opts=None):
    ti = sniff(data[:65536], name, lambda: io.BytesIO(data))
    a = analyse(lambda: io.BytesIO(data), name, len(data), ti, opts or AnalyseOptions())
    return ti, a


def ents(a, t):
    return {e["value"] for e in a.entities if e["type"] == t}


# ------------------------------------------------------------------ fixtures

def make_pdf(text="Hello PDF world invoice 4711", author="Alice"):
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        None,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Author (" + author.encode() + b") /Title (Test Doc) /CreationDate (D:20230102030405Z) >>",
    ]
    stream = b"BT /F1 12 Tf 72 720 Td (" + text.encode() + b") Tj ET"
    objs[3] = b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + o + b"\nendobj\n")
    x = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for o in offs:
        out.write(f"{o:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{x}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx():
    import docx
    d = docx.Document()
    d.add_paragraph("Confidential shipment schedule for Mumbai port")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "Container"
    t.cell(0, 1).text = "MSCU1234567"
    d.core_properties.author = "Rajesh Kumar"
    d.core_properties.title = "Shipment"
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def make_xlsx():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Payments"
    ws.append(["Date", "Payee", "Amount"])
    ws.append(["2023-01-05", "Shell Corp Ltd", 150000])
    wb.create_sheet("Notes").append(["hawala route via Dubai"])
    wb.properties.creator = "Bob"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def make_pptx():
    from pptx import Presentation
    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Quarterly plan"
    s.placeholders[1].text = "Move the consignment on Friday"
    b = io.BytesIO()
    p.save(b)
    return b.getvalue()


def make_gps_jpeg():
    from PIL import Image
    im = Image.new("RGB", (640, 480), (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = "Apple"
    exif[0x0110] = "iPhone 12"
    exif.get_ifd(0x8769)[0x9003] = "2023:05:01 10:20:30"
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (19.0, 4.0, 30.0)
    gps[3] = "E"
    gps[4] = (72.0, 52.0, 3.0)
    b = io.BytesIO()
    im.save(b, "JPEG", exif=exif)
    return b.getvalue()


def make_chrome_history(path):
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR);
    CREATE TABLE urls(id INTEGER PRIMARY KEY AUTOINCREMENT,url LONGVARCHAR,title LONGVARCHAR,
      visit_count INTEGER DEFAULT 0 NOT NULL,typed_count INTEGER DEFAULT 0 NOT NULL,
      last_visit_time INTEGER NOT NULL,hidden INTEGER DEFAULT 0 NOT NULL);
    CREATE TABLE visits(id INTEGER PRIMARY KEY AUTOINCREMENT,url INTEGER NOT NULL,visit_time INTEGER NOT NULL,
      from_visit INTEGER,transition INTEGER DEFAULT 0 NOT NULL,segment_id INTEGER,visit_duration INTEGER DEFAULT 0 NOT NULL);
    CREATE TABLE keyword_search_terms (keyword_id INTEGER NOT NULL,url_id INTEGER NOT NULL,term LONGVARCHAR NOT NULL,
      normalized_term LONGVARCHAR NOT NULL);
    CREATE TABLE downloads (id INTEGER PRIMARY KEY,guid VARCHAR NOT NULL,current_path LONGVARCHAR NOT NULL,
      target_path LONGVARCHAR NOT NULL,start_time INTEGER NOT NULL,received_bytes INTEGER NOT NULL,
      total_bytes INTEGER NOT NULL,state INTEGER NOT NULL,danger_type INTEGER NOT NULL,interrupt_reason INTEGER NOT NULL,
      hash BLOB NOT NULL,end_time INTEGER NOT NULL,opened INTEGER NOT NULL,last_access_time INTEGER NOT NULL,
      transient INTEGER NOT NULL,referrer VARCHAR NOT NULL,site_url VARCHAR NOT NULL,tab_url VARCHAR NOT NULL,
      tab_referrer_url VARCHAR NOT NULL,http_method VARCHAR NOT NULL,by_ext_id VARCHAR NOT NULL,
      by_ext_name VARCHAR NOT NULL,etag VARCHAR NOT NULL,last_modified VARCHAR NOT NULL,mime_type VARCHAR(255) NOT NULL,
      original_mime_type VARCHAR(255) NOT NULL);
    CREATE TABLE downloads_url_chains (id INTEGER NOT NULL,chain_index INTEGER NOT NULL,url LONGVARCHAR NOT NULL,
      PRIMARY KEY (id, chain_index));
    """)
    wk = lambda unix: int((unix + 11644473600) * 1_000_000)  # noqa: E731
    c.execute("INSERT INTO urls VALUES (1,'https://www.google.com/search?q=how+to+launder+money','how to launder money - Google Search',1,0,?,0)", (wk(1672531200),))
    c.execute("INSERT INTO urls VALUES (2,'https://mail.example.org/inbox','Inbox',3,1,?,0)", (wk(1672534800),))
    c.execute("INSERT INTO visits VALUES (1,1,?,0,1,0,0)", (wk(1672531200),))
    c.execute("INSERT INTO visits VALUES (2,2,?,0,1,0,0)", (wk(1672534800),))
    c.execute("INSERT INTO keyword_search_terms VALUES (2,1,'how to launder money','how to launder money')")
    c.execute("INSERT INTO downloads VALUES (1,'g','C:\\Users\\x\\Downloads\\ledger.xlsx','C:\\Users\\x\\Downloads\\ledger.xlsx',?,10,2048,1,0,0,x'',?,0,0,0,'','','https://files.example.org/','', 'GET','','','','','application/vnd.ms-excel','')", (wk(1672538400), wk(1672538401)))
    c.execute("INSERT INTO downloads_url_chains VALUES (1,0,'https://files.example.org/ledger.xlsx')")
    c.commit()
    c.close()


WA_ANDROID = """12/03/2023, 21:41 - Messages and calls are end-to-end encrypted. No one outside of this chat can read them.
12/03/2023, 21:42 - Ravi: Did you send the money?
12/03/2023, 21:43 - +91 98765 43210: Yes, sent 2 lakh to account
GB82 WEST 1234 5698 7654 32
check it
13/03/2023, 09:05 - Ravi: IMG-20230313-WA0001.jpg (file attached)
"""

WA_IOS = """[25/12/22, 10:01:02 PM] Anil: Meet at the warehouse
[25/12/22, 10:02:10 PM] Sunita: ok, bring the docs
[26/12/22, 8:00:00 AM] Anil: \u200e<attached: 00000012-PHOTO-2022-12-26.jpg>
"""

EML = b"""Return-Path: <alice@example.com>
Message-ID: <abc123@mail.example.com>
Date: Tue, 03 Jan 2023 10:15:00 +0530
From: Alice Smith <Alice@Example.com>
To: Bob <bob@example.org>, carol@example.net
Cc: Dave <dave@example.org>
Subject: =?utf-8?q?Invoice_=E2=82=AC500?=
In-Reply-To: <prev1@mail.example.com>
References: <root@mail.example.com> <prev1@mail.example.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="XX"

--XX
Content-Type: text/plain; charset=utf-8

Please pay to IBAN GB82 WEST 1234 5698 7654 32 today. Call +44 20 7946 0958.

--XX
Content-Type: application/pdf; name="inv.pdf"
Content-Disposition: attachment; filename="inv.pdf"
Content-Transfer-Encoding: base64

JVBERi0xLjQK
--XX--
"""


# ------------------------------------------------------------------ sniff

def test_sniff_main_types(tmp_path):
    cases = {
        "a.pdf": (make_pdf(), "pdf", "PDF"),
        "a.docx": (make_docx(), "docx", "Word Processing"),
        "a.xlsx": (make_xlsx(), "xlsx", "Spreadsheet"),
        "a.pptx": (make_pptx(), "pptx", "Presentation"),
        "a.jpg": (make_gps_jpeg(), "jpg", "Picture"),
        "a.eml": (EML, "eml", "Email"),
        "a.html": (b"<!DOCTYPE html><html><head><title>T</title></head><body>x</body></html>", "html", "Web Page"),
        "a.json": (b'{"a": 1, "b": [1,2]}', "json", "Data File"),
        "a.xml": (b'<?xml version="1.0"?><root><a>1</a></root>', "xml", "Data File"),
        "a.csv": (b"a,b,c\n1,2,3\n4,5,6\n7,8,9\n", "csv", "Spreadsheet"),
        "a.vcf": (b"BEGIN:VCARD\nVERSION:3.0\nFN:Ravi\nTEL:+919876543210\nEND:VCARD\n", "vcf", "Contacts"),
        "a.ics": (b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Meet\nDTSTART:20230101T100000Z\nEND:VEVENT\nEND:VCALENDAR\n",
                  "ics", "Calendar"),
        "a.rtf": (rb"{\rtf1\ansi\ansicpg1252 Hello \b bold\b0 world\par}", "rtf", "Word Processing"),
        "a.txt": ("plain text héllo".encode("utf-8"), "txt", "Text"),
        "b.txt": ("\ufeffutf16 text".encode("utf-16"), "txt", "Text"),
        "a.exe": (b"MZ" + b"\x00" * 200, "exe", "Executable"),
        "a.mbox": (b"From alice@example.com Mon Jan  2 10:00:00 2023\nFrom: alice@example.com\nSubject: x\nTo: b@c.d\n\nhi\n",
                   "mbox", "Mail Store"),
        "a.gz": (b"\x1f\x8b\x08\x00" + b"\x00" * 20, "gz", "Archive"),
        "a.7z": (b"7z\xbc\xaf\x27\x1c\x00\x04" + b"\x00" * 30, "7z", "Archive"),
        "a.png": (b"\x89PNG\r\n\x1a\n" + b"\x00" * 30, "png", "Picture"),
        "a.mp4": (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom", "mp4", "Video"),
        "a.mov": (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ", "mov", "Video"),
        "a.pst": (b"!BDN" + b"\x00" * 100, "pst", "Mail Store"),
    }
    for name, (data, ext, cat) in cases.items():
        ti = sniff(data[:65536], name, lambda d=data: io.BytesIO(d))
        assert (ti.ext, ti.category) == (ext, cat), (name, ti)
        assert not ti.ext_mismatch, (name, ti)
    # zip / tar / container + mismatch
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("x.txt", "hello")
    ti = sniff(zb.getvalue(), "photo.jpg", lambda: io.BytesIO(zb.getvalue()))
    assert ti.ext == "zip" and ti.container == "zip" and ti.ext_mismatch
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w") as t:
        info = tarfile.TarInfo("a.txt")
        info.size = 2
        t.addfile(info, io.BytesIO(b"hi"))
    ti = sniff(tb.getvalue(), "a.tar")
    assert ti.ext == "tar" and ti.container == "tar"
    # renamed pdf
    assert sniff(make_pdf(), "holiday.jpg").ext_mismatch
    # text vs log/txt is not a mismatch
    assert not sniff(b"a,b\n1,2\n3,4\n", "data.txt").ext_mismatch
    # whatsapp chat detected as Chat
    ti = sniff(WA_ANDROID.encode(), "WhatsApp Chat with Ravi.txt")
    assert ti.category == "Chat" and ti.ext == "txt"
    # chrome history -> Web History
    p = tmp_path / "History"
    make_chrome_history(str(p))
    ti = sniff(p.read_bytes()[:65536], "History")
    assert ti.ext == "sqlite" and ti.category == "Web History"
    assert isinstance(pickle.loads(pickle.dumps(ti)), TypeInfo)


def test_sniff_never_raises():
    for blob in (b"", b"\x00", os.urandom(100), b"PK\x03\x04garbage", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1junk"):
        ti = sniff(blob, "x.bin", lambda b=blob: io.BytesIO(b))
        assert isinstance(ti, TypeInfo)


def test_encrypted_zip_flag():
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("a.txt", "x")
    b = bytearray(zb.getvalue())
    b[6] |= 1  # local header encrypted flag
    cd = b.find(b"PK\x01\x02")
    b[cd + 8] |= 1
    ti = sniff(bytes(b), "a.zip", lambda: io.BytesIO(bytes(b)))
    assert ti.encrypted and ti.category == "Archive"


# ------------------------------------------------------------------ documents

def test_pdf_text_and_meta():
    ti, a = run(make_pdf(), "doc.pdf")
    assert a.status is None, a.status_detail
    assert "invoice 4711" in a.text
    assert a.meta["author"] == "Alice" and a.meta["pages"] == 1
    assert a.doc_time == pytest.approx(1672628645)


def test_office_docs():
    _, a = run(make_docx(), "s.docx")
    assert "Mumbai port" in a.text and "MSCU1234567" in a.text
    assert a.meta["author"] == "Rajesh Kumar" and a.meta["title"] == "Shipment"
    _, a = run(make_xlsx(), "p.xlsx")
    assert "=== Sheet: Payments ===" in a.text and "Shell Corp Ltd\t150000" in a.text
    assert "hawala" in a.text and a.meta["sheets"] == ["Payments", "Notes"]
    _, a = run(make_pptx(), "p.pptx")
    assert "consignment" in a.text and a.meta["slides"] == 1


def test_rtf_html_json_csv():
    _, a = run(rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 Secret \'e9t\'e9 plan\par Next line}", "x.rtf")
    assert "Secret été plan" in a.text and "Arial" not in a.text
    _, a = run(b"<html><head><title>Bank</title><script>var x=1</script></head><body><p>Transfer done</p></body></html>",
               "x.html")
    assert "Transfer done" in a.text and "var x" not in a.text and a.meta["title"] == "Bank"
    _, a = run(b'{"user": {"name": "Ravi", "phone": "+91 98765 43210"}}', "x.json")
    assert "name: Ravi" in a.text and "+919876543210" in ents(a, "phone")


def test_vcf_ics():
    vcf = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ravi Kumar\r\nTEL;TYPE=CELL:+91 98765 43210\r\nEMAIL:ravi@example.in\r\nEND:VCARD\r\n"
    _, a = run(vcf, "c.vcf")
    assert a.artifacts[0]["type"] == "contact" and a.artifacts[0]["data"]["name"] == "Ravi Kumar"
    ics = b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Handover\nDTSTART:20230101T100000Z\nLOCATION:Pier 4\nEND:VEVENT\nEND:VCALENDAR\n"
    _, a = run(ics, "c.ics")
    ev = a.artifacts[0]
    assert ev["type"] == "calendar.event" and ev["ts"] == 1672567200 and ev["data"]["location"] == "Pier 4"


# ------------------------------------------------------------------ email

def test_eml():
    ti, a = run(EML, "mail.eml")
    assert ti.container == "eml"
    e = a.email
    assert e["from_addr"] == "alice@example.com" and e["from_name"] == "Alice Smith"
    assert json.loads(e["to_addrs"]) == ["bob@example.org", "carol@example.net"]
    assert json.loads(e["cc_addrs"]) == ["dave@example.org"]
    assert e["subject"] == "Invoice €500" and e["message_id"] == "<abc123@mail.example.com>"
    assert e["in_reply_to"] == "<prev1@mail.example.com>" and e["refs"].count("<") == 2
    assert e["attachment_count"] == 1 and len(e["msg_hash"]) == 64
    assert e["sent_at"] == pytest.approx(1672721100)
    assert a.doc_time == e["sent_at"]
    assert a.text.startswith("From: Alice Smith <alice@example.com>") and "Please pay" in a.text
    assert {(c["sender"], c["recipient"]) for c in a.comms} == {
        ("alice@example.com", "bob@example.org"), ("alice@example.com", "carol@example.net"),
        ("alice@example.com", "dave@example.org")}
    assert all(c["channel"] == "email" and c["artifact_index"] is None for c in a.comms)
    assert "GB82WEST12345698765432" in ents(a, "iban")
    assert "+442079460958" in ents(a, "phone")
    assert "bob@example.org" in ents(a, "email")


# ------------------------------------------------------------------ media

def test_exif_gps_and_thumb():
    _, a = run(make_gps_jpeg(), "IMG_0001.jpg")
    assert a.status is None, a.status_detail
    gps = [x for x in a.artifacts if x["type"] == "media.gps"]
    assert gps and gps[0]["category"] == "Picture"
    d = gps[0]["data"]
    assert d["lat"] == pytest.approx(19.075, abs=1e-4) and d["lon"] == pytest.approx(72.8675, abs=1e-4)
    assert d["make"] == "Apple" and d["model"] == "iPhone 12"
    assert a.doc_time == pytest.approx(1682936430)
    assert a.thumb and a.thumb[:3] == b"\xff\xd8\xff"
    from PIL import Image
    assert max(Image.open(io.BytesIO(a.thumb)).size) <= 256
    assert "iPhone 12" in a.text


# ------------------------------------------------------------------ artifacts

def test_chrome_history(tmp_path):
    p = tmp_path / "History"
    make_chrome_history(str(p))
    data = p.read_bytes()
    ti, a = run(data, "History")
    assert a.status is None, a.status_detail
    types = [x["type"] for x in a.artifacts]
    assert types.count("web.visit") == 2 and "web.search" in types and "web.download" in types
    v = [x for x in a.artifacts if x["type"] == "web.visit"][0]
    assert v["data"]["visit_time"] == pytest.approx(1672531200) and v["category"] == "Web History"
    dl = [x for x in a.artifacts if x["type"] == "web.download"][0]["data"]
    assert dl["url"] == "https://files.example.org/ledger.xlsx" and dl["total_bytes"] == 2048
    assert [x for x in a.artifacts if x["type"] == "web.search"][0]["data"]["term"] == "how to launder money"
    assert any(x["type"] == "db.table" and x["data"]["table"] == "urls" for x in a.artifacts)
    assert a.meta["tables"]["urls"] == 2
    assert "mail.example.org" in ents(a, "domain")


def test_whatsapp_android_and_ios():
    _, a = run(WA_ANDROID.encode(), "WhatsApp Chat with Ravi.txt")
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert len(msgs) == 4
    m2 = msgs[2]["data"]
    assert m2["sender"] == "+919876543210" and "check it" in m2["text"] and "GB82" in m2["text"]
    assert msgs[1]["ts"] == pytest.approx(1678657320)  # 12 Mar 2023 21:42 (day-first)
    assert msgs[3]["data"]["attachment"] == "IMG-20230313-WA0001.jpg"
    assert {(c["sender"], c["recipient"]) for c in a.comms} == {("Ravi", "+919876543210"), ("+919876543210", "Ravi")}
    for c in a.comms:
        assert a.artifacts[c["artifact_index"]]["type"] == "chat.message"
    _, b = run(WA_IOS.encode(), "_chat.txt")
    msgs = [x for x in b.artifacts if x["type"] == "chat.message"]
    assert len(msgs) == 3 and msgs[0]["data"]["sender"] == "Anil"
    assert msgs[0]["ts"] == pytest.approx(1672005662)  # 25 Dec 2022 22:01:02
    assert msgs[2]["data"]["attachment"] == "00000012-PHOTO-2022-12-26.jpg"


def test_telegram_json():
    obj = {"name": "Boss", "type": "personal_chat", "id": 42, "messages": [
        {"id": 1, "type": "message", "date": "2023-02-01T10:00:00", "date_unixtime": "1675245600",
         "from": "Boss", "from_id": "user1", "text": "Ship it tonight"},
        {"id": 2, "type": "message", "date": "2023-02-01T10:01:00", "date_unixtime": "1675245660",
         "from": "Me", "from_id": "user2", "text": ["ok ", {"type": "bold", "text": "done"}]}]}
    data = json.dumps(obj).encode()
    ti, a = run(data, "result.json")
    assert ti.category == "Chat"
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert len(msgs) == 2 and msgs[1]["data"]["text"] == "ok done"
    assert ("Boss", "Me") in {(c["sender"], c["recipient"]) for c in a.comms}
    assert "Ship it tonight" in a.text


# ------------------------------------------------------------------ entities

def test_entities():
    text = """
    valid iban GB82 WEST 1234 5698 7654 32 and invalid GB82 WEST 1234 5698 7654 33.
    DE89370400440532013000.
    card 4111 1111 1111 1111 ok, bad 4111 1111 1111 1112, amex 378282246310005.
    phones: +91 98765 43210, 9876543210, (212) 555-0147, +44 7700 900123, 07700 900123
    not phones: 2023-01-15 12:30, 1,234,567.89, 1699999999, order 1234567890123, 192.168.10.200
    ip 10.0.0.1 and 999.1.1.1 and version 1.2.3.4
    btc 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa and fake 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNb
    bech bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq eth 0x52908400098527886E0F7030069857D2E4169EE7
    mail Ravi.K@Example.IN url https://www.example.com/path?q=1).
    """
    e = extract_entities(text)
    got = {}
    for x in e:
        got.setdefault(x["type"], set()).add(x["value"])
    assert got["iban"] == {"GB82WEST12345698765432", "DE89370400440532013000"}
    assert got["card"] == {"4111111111111111", "378282246310005"}
    assert {"+919876543210", "2125550147", "+447700900123", "07700900123"} <= got["phone"]
    assert "9876543210" not in got["phone"]                     # Indian mobiles are one entity: +91XXXXXXXXXX
    assert not any(p in got["phone"] for p in ("1699999999", "1234567890123", "202301151230"))
    assert got["ip"] == {"10.0.0.1", "192.168.10.200"}
    assert got["btc"] == {"1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"}
    assert got["eth"] == {"0x52908400098527886e0f7030069857d2e4169ee7"}
    assert "ravi.k@example.in" in got["email"]
    assert "https://www.example.com/path?q=1" in got["url"]
    assert {"example.com", "example.in"} <= got["domain"]
    assert norm_phone("12/03/2023") is None


def test_entity_cap():
    text = " ".join(f"user{i}@example.com" for i in range(2000))
    assert len(extract_entities(text, limit=500)) == 500


# ------------------------------------------------------------------ keywords

def test_matcher():
    m = Matcher([
        {"id": 1, "term": "cocaine", "is_regex": 0, "case_sensitive": 0},
        {"id": 2, "term": "launder*", "is_regex": 0, "case_sensitive": 0},
        {"id": 3, "term": "ABC", "is_regex": 0, "case_sensitive": 1},
        {"id": 4, "term": r"\b\d{4}-\d{4}\b", "is_regex": 1, "case_sensitive": 0},
        {"id": 5, "term": "([unclosed", "is_regex": 1, "case_sensitive": 0},
        {"id": 6, "term": "hawala route", "is_regex": 0, "case_sensitive": 0},
        {"id": 7, "term": "pin", "is_regex": 0, "case_sensitive": 0},
    ])
    text = ("Cocaine shipment. They laundered and are laundering cash. abc ABC. Code 1234-5678. "
            "Use the HAWALA ROUTE. spinning shopping")
    res = {k: (c, s) for k, c, s in m.scan(text)}
    assert res[1][0] == 1 and "Cocaine" in res[1][1]
    assert res[2][0] == 2
    assert res[3][0] == 1
    assert res[4][0] == 1 and "1234-5678" in res[4][1]
    assert 5 not in res and 5 in m.errors
    assert res[6][0] == 1
    assert 7 not in res  # 'pin' embedded in 'spinning'
    assert len(res[1][1]) <= 170
    assert Matcher([]).scan("anything") == []


# ------------------------------------------------------------------ simhash

def test_simhash_grouping():
    random.seed(1)
    words = [f"w{i}" for i in range(400)]
    base = " ".join(random.choice(words) for _ in range(600))
    near = base.replace(base.split()[300], "changed", 1)
    other = " ".join(random.choice(words) for _ in range(600))
    h1, h2, h3 = simhash(base), simhash(near), simhash(other)
    assert len(h1) == 16
    assert hamming(h1, h2) <= 3 < hamming(h1, h3)
    g = group_near_duplicates([(10, h1), (5, h2), (7, h3), (8, h1)])
    assert g == {10: 5, 5: 5, 8: 5}
    # scale smoke test
    rows = [(i, "%016x" % random.getrandbits(64)) for i in range(50000)]
    rows.append((99999, rows[0][1][:-1] + ("0" if rows[0][1][-1] != "0" else "1")))
    out = group_near_duplicates(rows)
    assert out.get(99999) == 0


def test_lang():
    assert detect_lang("The quick brown fox jumps over the lazy dog and the cat is in the house with a hat") == "en"
    assert detect_lang("यह एक परीक्षण वाक्य है जिसमें हिंदी के शब्द हैं और कुछ और भी") == "hi"
    assert detect_lang("Это тестовое предложение на русском языке для проверки") == "ru"
    assert detect_lang("هذه جملة اختبار باللغة العربية للتحقق من الكشف") == "ar"


# ------------------------------------------------------------------ robustness

def test_analyse_never_raises_and_picklable():
    for name, blob in (("x.pdf", b"%PDF-1.4 broken"), ("x.docx", b"PK\x03\x04broken"), ("x.jpg", b"\xff\xd8\xffbroken"),
                       ("x.db", b"SQLite format 3\x00broken"), ("x.eml", b"From: a\n\n"), ("x.bin", os.urandom(4096))):
        ti, a = run(blob, name)
        assert isinstance(a, Analysis)
        pickle.loads(pickle.dumps(a))
    ti, a = run(make_pdf(), "x.pdf", AnalyseOptions(max_text_chars=10))
    assert len(a.text) <= 10


def test_simhash_and_lang_set_on_long_text():
    txt = ("The suspect transferred the funds to the offshore account on Monday morning. " * 10).encode()
    ti, a = run(txt, "note.txt")
    assert a.simhash and len(a.simhash) == 16 and a.lang == "en"


# ------------------------------------------------------------------ OLE (minimal compound-file writer)

def make_ole(streams: dict) -> bytes:
    import struct
    SEC = 512
    END, FREE, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    fat = [FATSECT, END]
    data = b""
    entries = []
    next_sec = 2
    for name, payload in streams.items():
        payload = payload.ljust(4096, b"\x00")
        n = (len(payload) + SEC - 1) // SEC
        payload = payload.ljust(n * SEC, b"\x00")
        entries.append((name, next_sec, len(payload)))
        fat += list(range(next_sec + 1, next_sec + n)) + [END]
        next_sec += n
        data += payload
    fat += [FREE] * (128 - len(fat))

    def dirent(name, typ, child, right, start, size):
        nm = name.encode("utf-16-le") + b"\x00\x00"
        return (nm.ljust(64, b"\x00") + struct.pack("<HBB", len(nm), typ, 1) +
                struct.pack("<III", NOSTREAM, right, child) + b"\x00" * 16 + b"\x00" * 4 + b"\x00" * 16 +
                struct.pack("<III", start, size, 0))
    d = dirent("Root Entry", 5, 1 if entries else NOSTREAM, NOSTREAM, END, 0)
    for i, (name, start, size) in enumerate(entries, 1):
        d += dirent(name, 2, NOSTREAM, i + 1 if i < len(entries) else NOSTREAM, start, size)
    d = d.ljust(SEC, b"\x00")
    hdr = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) +
           b"\x00" * 6 + struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, END, 0, END, 0))
    hdr += struct.pack("<I", 0) + struct.pack("<I", FREE) * 108
    return hdr + struct.pack("<128I", *fat) + d + data


def test_ole_sniff():
    doc = make_ole({"WordDocument": b"\xec\xa5" + b"\x00" * 100 + "secret plan text".encode("utf-16-le")})
    for opener in (lambda: io.BytesIO(doc), None):
        ti = sniff(doc[:65536], "a.doc", opener)
        assert ti.ext == "doc" and ti.category == "Word Processing", ti
    _, a = run(doc, "a.doc")
    assert "secret plan text" in a.text  # strings fallback when FIB is not parseable
    msg = make_ole({"__substg1.0_0037001F": "Subject".encode("utf-16-le")})
    ti = sniff(msg[:65536], "x.msg", lambda: io.BytesIO(msg))
    assert ti.ext == "msg" and ti.container == "msg" and ti.category == "Email"
    enc = make_ole({"EncryptionInfo": b"\x04\x00", "EncryptedPackage": b"\x00" * 10})
    ti = sniff(enc[:65536], "secret.docx", lambda: io.BytesIO(enc))
    assert ti.category == "Encrypted" and ti.encrypted and not ti.ext_mismatch
    _, a = run(enc, "secret.docx")
    assert a.status == "encrypted"


def test_encrypted_pdf():
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(make_pdf("top secret ledger"))))
    w.encrypt(user_password="s3cret", owner_password="own", algorithm="RC4-128")
    b = io.BytesIO()
    w.write(b)
    data = b.getvalue()
    ti, a = run(data, "locked.pdf")
    assert ti.encrypted and a.status == "encrypted"
    _, a = run(data, "locked.pdf", AnalyseOptions(passwords=["nope", "s3cret"]))
    assert a.status is None and "top secret ledger" in a.text


# ------------------------------------------------------------------ regressions (demo dataset findings)

def test_iban_groups_never_cards():
    for text in ("Pay to DE89 3704 0044 0532 0130 00 today",
                 "IBAN: GB82 WEST 1234 5698 7654 32",
                 "acct DE89 3704 0044 0532 0130 00 4111 1111 1111 1111",
                 "ref X4111111111111111 and 4111111111111111Y"):
        got = {(e["type"], e["value"]) for e in extract_entities(text)}
        cards = {v for t, v in got if t == "card"}
        if "acct" in text:
            assert cards == {"4111111111111111"} and ("iban", "DE89370400440532013000") in got
        else:
            assert not cards, (text, cards)
    # Luhn-valid 16-digit run inside a DE IBAN written in groups of 4
    iban = "DE75 5121 0800 1245 1261 99"
    assert {e["type"] for e in extract_entities(f"Konto {iban}.")} == {"iban"}


def test_lang_script_first():
    hindi_email = ("From: Ravi Mehta <ravi.mehta@meridianspares.test>\nTo: Priya Nair <priya.nair@ledgerwise.test>\n"
                   "Date: 2024-03-18T20:15:00Z\nSubject: हिसाब - March\n\nPriya ji,\n\nमार्च का हिसाब भेज रहा हूँ। "
                   "नकद (cash) लगभग 38,000 पाउंड है, इसे अलग खाते में मत दिखाना। Machine parts sales के रूप में बुक करना।\n\n"
                   "Regards,\nRavi Mehta\nManaging Director\nMeridian Spares Trading LLP\nUnit 4, Orwell Business Park")
    assert detect_lang(hindi_email) == "hi"
    chat = ("01/01/2024, 00:00 - Messages and calls are end-to-end encrypted. No one outside of this chat, not even "
            "WhatsApp, can read or listen to them. Tap to learn more.\n"
            "13/03/2024, 21:00 - Sam Okoro: Raju bhai kal subah 6 baje gate pe gaadi ready rakhna\n"
            "13/03/2024, 21:02 - Raju Driver: ठीक है भाई, गाड़ी 6 बजे गेट पर होगी\n"
            "13/03/2024, 21:03 - Raju Driver: माल कितना है? पूरा कंटेनर?\n")
    assert detect_lang(chat) == "hi"
    assert detect_lang("Envelope ready, usual place. Collected thanks. Company one please. Saw it. HS 8413 fine. "
                       "Landed. Green channel. Superb") == "en"
    assert detect_lang("AULU5188300 cleared. Spare parts loaded rows 14-22. Coral Duchess left Jebel Ali") == "en"
    assert detect_lang("Привет, как дела? Встреча завтра at 10am near the port, ok?") == "ru"
    assert detect_lang("El envío llegará mañana a las diez y el dinero está en la cuenta de la empresa para que "
                       "lo pagues") == "es"
    assert detect_lang("ok 12") is None
