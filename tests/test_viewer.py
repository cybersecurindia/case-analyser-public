"""Native item viewer (analyser/features/viewer.py): typed render payloads per format, sanitisation (no scripts,
no handlers, no external loads), PDF page images / find, SQLite browsing, natives read from the case store only."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from analyser.api.app import create_app
from analyser.features.viewer_render.numfmt import format_value
from analyser.features.viewer_render.sanitize import sanitise_html
from analyser.features.viewer_render.doc import rtf_to_html

ROOT = Path(__file__).resolve().parents[1]


def _png(color=(200, 30, 30), size=(40, 30)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def make_xlsx() -> bytes:
    import datetime as dt
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws["A1"], ws["B1"], ws["C1"], ws["D1"] = "Date", "Payee", "Amount", "Note"
    for c in "ABCD":
        ws[f"{c}1"].font = Font(bold=True, color="FFFFFF")
        ws[f"{c}1"].fill = PatternFill("solid", fgColor="1F4E78")
    ws["A2"] = dt.datetime(2024, 3, 14)
    ws["A2"].number_format = "dd/mm/yyyy"
    ws["B2"] = "Baltic Rotor"
    ws["C2"] = 1234.5
    ws["C2"].number_format = "#,##0.00"
    ws["A3"] = dt.datetime(2024, 3, 15)
    ws["A3"].number_format = "dd/mm/yyyy"
    ws["B3"] = "Orwell"
    ws["C3"] = 0.25
    ws["C3"].number_format = "0.0%"
    ws["C4"] = "=SUM(C2:C3)"
    ws["B4"] = "Total"
    ws["B4"].font = Font(italic=True)
    ws["D2"] = "merged note"
    ws.merge_cells("D2:D3")
    ws["D2"].alignment = Alignment(wrap_text=True)
    ws.column_dimensions["B"].width = 30
    ws.column_dimensions["E"].hidden = True
    ws["E1"] = "secret"
    ws.row_dimensions[5].hidden = True
    ws["A5"] = "hidden row"
    ws.freeze_panes = "A2"
    ws2 = wb.create_sheet("Payments")
    ws2.append(["Ref", "GBP"])
    ws2.append(["SH-04", 148200])
    ws3 = wb.create_sheet("Hidden")
    ws3.sheet_state = "hidden"
    ws3["A1"] = "x"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def make_docx() -> bytes:
    import docx
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "CONFIDENTIAL HEADER"
    d.sections[0].footer.paragraphs[0].text = "Page footer text"
    d.add_heading("Supply Agreement", level=1)
    p = d.add_paragraph("This agreement is ")
    p.add_run("binding").bold = True
    p.add_run(" and ")
    p.add_run("confidential").italic = True
    d.add_heading("Schedule", level=2)
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Item", "Price"
    t.cell(1, 0).text, t.cell(1, 1).text = "Rotor", "900"
    d.add_paragraph("First bullet", style="List Bullet")
    img = io.BytesIO(_png())
    d.add_picture(img)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def make_pptx() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Growth Plan"
    s.placeholders[1].text = "Confidential"
    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s2.shapes.title.text = "Corridor"
    tf = s2.placeholders[1].text_frame
    tf.text = "Jebel Ali"
    p = tf.add_paragraph()
    p.text = "Felixstowe"
    p.level = 1
    s2.shapes.add_picture(io.BytesIO(_png((20, 120, 20))), Inches(6), Inches(5), Inches(1), Inches(0.75))
    s2.notes_slide.notes_text_frame.text = "Do not mention the doctor"
    b = io.BytesIO()
    prs.save(b)
    return b.getvalue()


def make_pdf() -> bytes:
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=(595, 842))
    c.drawString(72, 760, "INVOICE MST-INV-2024-0031")
    c.drawString(72, 740, "Pay to IBAN GB07 TEST 4005")
    c.showPage()
    c.drawString(72, 760, "Second page invoice footer")
    c.showPage()
    c.save()
    return b.getvalue()


def make_eml() -> bytes:
    m = EmailMessage()
    m["From"] = "Laura Finch <laura@northgate.test>"
    m["To"] = "ravi@meridian.test"
    m["Subject"] = "Ledger attached"
    m["Date"] = "Mon, 26 Feb 2024 14:11:00 +0000"
    m.set_content("Plain version of the body")
    m.add_alternative(
        '<html><head><script>alert(1)</script><link rel="stylesheet" href="https://evil.test/a.css"></head>'
        '<body onload="steal()"><p style="color:red;background:url(https://evil.test/bg.png)">Hello <b>Ravi</b></p>'
        '<img src="https://tracker.evil.test/pixel.gif" alt="track"><img src="cid:logo123">'
        '<a href="javascript:alert(2)" onclick="x()">click</a><a href="https://bank.test/login">bank</a>'
        '<iframe src="https://evil.test/frame"></iframe><form action="https://evil.test/post"><input name=p></form>'
        '</body></html>', subtype="html")
    m.get_payload()[1].add_related(_png((0, 0, 255)), maintype="image", subtype="png", cid="<logo123>")
    m.add_attachment(b"col1,col2\n1,2\n", maintype="text", subtype="csv", filename="ledger.csv")
    return bytes(m)


def make_rtf() -> bytes:
    return (rb"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Calibri;}}{\colortbl;\red255\green0\blue0;}"
            rb"{\info{\title T}}\f0 {\b Bold title}\par Normal \cf1 red\cf0  text caf\'e9 \u8364? end\par}")


def make_sqlite(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, visits INTEGER, icon BLOB)")
    for i in range(250):
        con.execute("INSERT INTO urls (url, visits, icon) VALUES (?,?,?)", (f"https://site{i}.test/", i, b"\x89PNG"))
    con.commit()
    con.close()


def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


@pytest.fixture(scope="module")
def vc(tmp_path_factory):
    base = tmp_path_factory.mktemp("viewer")
    src, ws = base / "Evidence", base / "ws"
    src.mkdir()
    files = {
        "ledger.xlsx": make_xlsx(), "contract.docx": make_docx(), "deck.pptx": make_pptx(), "invoice.pdf": make_pdf(),
        "mail.eml": make_eml(), "profile.rtf": make_rtf(), "rates.csv": b"Ref;GBP\nA;1,5\nB;2\n",
        "page.html": b'<html><body><h1>Shop</h1><script>evil()</script><img src="http://x.test/a.png">'
                     b'<p onclick="x()">Buy</p></body></html>',
        "data.json": b'{"a": [1, 2, {"b": "c"}]}', "notes.txt": b"line one\nline two\n",
        "scan.tif": b"", "old.doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504,
    }
    buf = io.BytesIO()
    Image.new("L", (60, 40), 128).save(buf, "TIFF")
    files["scan.tif"] = buf.getvalue()
    for n, d in files.items():
        (src / n).write_bytes(d)
    make_sqlite(src / "places.sqlite")
    with zipfile.ZipFile(src / "pack.zip", "w") as z:
        z.writestr("inner/a.txt", "alpha")
        z.writestr("b.txt", "beta")
    cid = _run("create-case", "--workspace", str(ws), "--name", "Viewer", "--examiner", "DC Test").strip()
    _run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--no-ocr", "--custodian", "Sam Okoro")
    shutil.rmtree(src)   # the case must be self-contained: the viewer reads natives from the case store only
    con = sqlite3.connect(ws / f"{cid}.case" / "case.db")
    ids = {n: i for i, n in con.execute("SELECT id, name FROM items WHERE archive_depth=0 AND is_dir=0")}
    att = con.execute("SELECT id FROM items WHERE name='ledger.csv'").fetchone()
    con.close()
    with TestClient(create_app(str(ws))) as client:
        yield {"c": client, "cid": cid, "ids": ids, "att": att[0] if att else None}


def get(vc, name, **params):
    r = vc["c"].get(f"/api/cases/{vc['cid']}/items/{vc['ids'][name]}/render", params=params)
    assert r.status_code == 200, r.text
    return r


def assert_safe(html: str):
    low = html.lower()
    assert "<script" not in low and "<iframe" not in low and "<form" not in low and "<link" not in low
    assert not re.search(r"\son[a-z]+\s*=", low), "event handler survived"
    assert "javascript:" not in low
    assert not re.search(r"""\s(src|href)\s*=\s*["']?(https?:|//)""", low), "external URL survived as src/href"
    assert "url(" not in low


# ------------------------------------------------------------------ unit
def test_number_formats():
    import datetime as dt
    assert format_value(1234.5, "#,##0.00") == ("1,234.50", "n")
    assert format_value(-5, "#,##0;[Red](#,##0)")[0] == "(5)"
    assert format_value(0.125, "0.0%")[0] == "12.5%"
    assert format_value(dt.datetime(2024, 3, 5, 14, 7), "dd/mm/yyyy hh:mm")[0] == "05/03/2024 14:07"
    assert format_value(dt.datetime(2024, 3, 5), "d-mmm-yy")[0] == "5-Mar-24"
    assert format_value(1234.5, '[$£-809]#,##0.00')[0] == "£1,234.50"
    assert format_value(7, "000")[0] == "007"
    assert format_value(None, None) == ("", "z")


def test_sanitiser_strips_active_and_remote_content():
    s = sanitise_html('<p onclick="a()" style="x:expression(1);color:red">t</p><script>bad()</script>'
                      '<img src="https://e.test/x.png"><img srcset="https://e.test/y.png 2x" src="data:image/png;base64,AAAA">'
                      '<svg onload="x()"><script>1</script></svg><a href="vbscript:x">v</a><style>@import url(https://e/x.css);'
                      'p{background:url(https://e/b.png)}</style><object data="x.swf"></object><base href="https://e/">')
    h = s["html"]
    assert_safe(h)
    assert "remote image blocked" in h and "https://e.test/x.png" in s["blocked"]
    assert 'src="data:image/png;base64,AAAA"' in h and "srcset" not in h
    assert "script" in s["removed"] and "svg" in s["removed"]
    assert "color:red" in h


def test_rtf_converter():
    h, _ = rtf_to_html(make_rtf())
    assert "<b>Bold title</b>" in h and "café" in h and "€" in h and "color:#FF0000" in h
    assert "Calibri" not in h  # font table not leaked as text


# ------------------------------------------------------------------ endpoint
def test_spreadsheet_payload(vc):
    p = get(vc, "ledger.xlsx").json()
    assert p["kind"] == "sheet" and p["derived"] is True and "Rendered view" in p["notice"]
    assert [s["name"] for s in p["sheets"]] == ["Ledger", "Payments", "Hidden"]
    assert p["sheets"][2]["state"] == "hidden"
    assert p["frozen"] == {"rows": 1, "cols": 0}
    assert {"r1": 2, "c1": 4, "r2": 3, "c2": 4} in p["merges"]
    assert p["col_hidden"][4] is True and p["col_widths"][1] > 150
    rows = {r["r"]: {c[0]: c for c in r["c"]} for r in p["data"]}
    assert rows[1][1][1] == "Date" and p["styles"][rows[1][1][3]].get("b") == 1
    assert p["styles"][rows[1][1][3]].get("bg") == "#1F4E78" and p["styles"][rows[1][1][3]].get("fc") == "#FFFFFF"
    assert rows[2][1][1] == "14/03/2024" and rows[2][1][2] == "d"
    assert rows[2][3][1] == "1,234.50" and rows[2][3][4] == 1234.5
    assert rows[3][3][1] == "25.0%"
    assert rows[4][3][5] == "=SUM(C2:C3)"         # formula available for the cell inspector
    assert rows[5].get(1) and any(r.get("hidden") for r in p["data"] if r["r"] == 5)
    p2 = get(vc, "ledger.xlsx", sheet=1).json()
    assert p2["sheet_name"] == "Payments" and p2["data"][1]["c"][1][1] == "148200"
    pg = get(vc, "ledger.xlsx", offset=2, limit=2).json()
    assert [r["r"] for r in pg["data"]] == [3, 4]


def test_csv_as_sheet(vc):
    p = get(vc, "rates.csv").json()
    assert p["kind"] == "sheet" and p["format"] == "csv" and p["rows"] == 3
    assert p["data"][1]["c"][1][1] == "1,5"


def test_docx_payload(vc):
    p = get(vc, "contract.docx").json()
    assert p["kind"] == "document" and p["format"] == "docx"
    h = p["html"]
    assert_safe(h)
    assert "<h1>Supply Agreement</h1>" in h and "<h2>Schedule</h2>" in h
    assert "<strong>binding</strong>" in h and "<em>confidential</em>" in h
    assert "<table>" in h and "Rotor" in h and "<li>First bullet</li>" in h
    assert 'src="data:image/png;base64,' in h
    assert p["headers"] == ["CONFIDENTIAL HEADER"] and p["footers"] == ["Page footer text"]


def test_rtf_and_legacy_doc(vc):
    p = get(vc, "profile.rtf").json()
    assert p["kind"] == "document" and p["format"] == "rtf" and "<b>Bold title</b>" in p["html"] and p["banner"]
    d = get(vc, "old.doc").json()
    assert d["kind"] == "document" and d["fidelity"] == "approximate"
    assert d["banner"].startswith("Legacy Word format: layout approximated from extracted text")


def test_pptx_payload(vc):
    p = get(vc, "deck.pptx").json()
    assert p["kind"] == "slides" and len(p["slides"]) == 2
    s1, s2 = p["slides"]
    assert s1["title"] == "Growth Plan"
    texts = [r["t"] for sh in s2["shapes"] if sh["type"] == "text" for para in sh["paras"] for r in para["runs"]]
    assert "Jebel Ali" in texts and "Felixstowe" in texts
    levels = [para["level"] for sh in s2["shapes"] if sh["type"] == "text" for para in sh["paras"]]
    assert 1 in levels
    pics = [sh for sh in s2["shapes"] if sh["type"] == "picture"]
    assert pics and pics[0]["src"].startswith("data:image/png;base64,") and 0 < pics[0]["x"] < 1
    assert s2["notes"] == "Do not mention the doctor"


def test_pdf_pages_and_find(vc):
    p = get(vc, "invoice.pdf").json()
    assert p["kind"] == "pdf" and p["pages"] == 2 and p["sizes"][0] == [595.0, 842.0]
    r = get(vc, "invoice.pdf", part="page", page=1, dpi=72)
    assert r.headers["content-type"] == "image/png"
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (595, 842)
    f = get(vc, "invoice.pdf", part="find", q="invoice").json()
    assert [h["page"] for h in f["hits"]] == [1, 2]
    x0, y0, x1, y1 = f["hits"][0]["rects"][0]
    assert 0 < x0 < x1 < 1 and 0 < y0 < y1 < 0.2      # top of the page, top-left origin
    bad = vc["c"].get(f"/api/cases/{vc['cid']}/items/{vc['ids']['invoice.pdf']}/render", params={"part": "page", "page": 9})
    assert bad.status_code == 404


def test_email_payload_is_sanitised(vc):
    p = get(vc, "mail.eml").json()
    assert p["kind"] == "email" and p["subject"] == "Ledger attached" and p["body_type"] == "html"
    h = p["html"]
    assert_safe(h)
    assert "remote image blocked" in h and "https://tracker.evil.test/pixel.gif" in p["blocked"]
    assert 'src="data:image/png;base64,' in h                          # cid: image resolved from the message
    assert "script" in p["removed"] and "iframe" in p["removed"]
    assert 'data-href="https://bank.test/login"' in h                    # link kept as inert text
    assert p["has_text_alternative"] and "Plain version" in p["text"]
    att = [a for a in p["attachments"] if a["name"] == "ledger.csv"]
    assert att and att[0].get("item_id") == vc["att"]
    assert dict(p["headers"])["From"].startswith("Laura Finch")


def test_html_page(vc):
    p = get(vc, "page.html").json()
    assert p["kind"] == "html"
    assert_safe(p["html"])
    assert "<h1>Shop</h1>" in p["html"] and p["blocked_count"] == 1
    src = get(vc, "page.html", part="source").json()
    assert any("<script>" in ln for ln in src["lines"])  # source view shows the original text


def test_text_json_pretty(vc):
    p = get(vc, "notes.txt").json()
    assert p["kind"] == "text" and p["lines"] == ["line one", "line two"] and p["total_lines"] == 2
    j = get(vc, "data.json", pretty=1).json()
    assert j["syntax"] == "json" and j["pretty"] is True and j["total_lines"] > 3


def test_image_tiff_converted(vc):
    p = get(vc, "scan.tif").json()
    assert p["kind"] == "image" and p["browser_native"] is False and (p["width"], p["height"]) == (60, 40)
    r = get(vc, "scan.tif", part="image", page=1)
    assert r.headers["content-type"] == "image/png" and Image.open(io.BytesIO(r.content)).size == (60, 40)


def test_sqlite_tables(vc):
    p = get(vc, "places.sqlite").json()
    assert p["kind"] == "sqlite" and p["tables"][0]["name"] == "urls" and p["tables"][0]["rows"] == 250
    t = get(vc, "places.sqlite", part="table", table="urls", offset=200, limit=100).json()
    assert len(t["rows"]) == 50 and t["columns"][:2] == ["id", "url"] and t["rows"][0][3]["blob"] == 4
    bad = vc["c"].get(f"/api/cases/{vc['cid']}/items/{vc['ids']['places.sqlite']}/render",
                      params={"part": "table", "table": "sqlite_master; DROP TABLE urls"})
    assert bad.status_code == 404


def test_archive_listing(vc):
    p = get(vc, "pack.zip").json()
    assert p["kind"] == "listing" and p["total"] == 2
    names = [c["name"] for c in p["children"]]
    assert "b.txt" in names


def test_unknown_part(vc):
    r = vc["c"].get(f"/api/cases/{vc['cid']}/items/{vc['ids']['notes.txt']}/render", params={"part": "nope"})
    assert r.status_code == 400


def _odf(mimetype: str, body: str, auto_styles: str = "") -> bytes:
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
          'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"')
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {ns}>'
           f'<office:automatic-styles>{auto_styles}</office:automatic-styles><office:body>{body}</office:body>'
           f'</office:document-content>')
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", mimetype)
        z.writestr("content.xml", xml)
    return b.getvalue()


def test_ods_and_odt_converters():
    from analyser.features.viewer_render import doc, sheet
    ods = _odf("application/vnd.oasis.opendocument.spreadsheet",
               '<office:spreadsheet><table:table table:name="Cash">'
               '<table:table-row><table:table-cell office:value-type="string" table:style-name="ce1"><text:p>Ref</text:p>'
               '</table:table-cell><table:table-cell office:value-type="float" office:value="12.5"><text:p>12.50</text:p>'
               '</table:table-cell></table:table-row>'
               '<table:table-row table:number-rows-repeated="2"><table:table-cell/></table:table-row>'
               '<table:table-row><table:table-cell table:number-columns-spanned="2" office:value-type="string">'
               '<text:p>merged</text:p></table:table-cell><table:covered-table-cell/></table:table-row>'
               '</table:table></office:spreadsheet>',
               '<style:style style:name="ce1"><style:text-properties fo:font-weight="bold"/></style:style>')
    p = sheet.render(sheet.open_book(ods, "ods"), 0, 0, 100)
    assert p["sheets"][0]["name"] == "Cash" and p["rows"] == 4 and p["cols"] == 2
    first = {c[0]: c for c in p["data"][0]["c"]}
    assert first[1][1] == "Ref" and p["styles"][first[1][3]] == {"b": 1} and first[2][4] == 12.5
    assert {"r1": 4, "c1": 1, "r2": 4, "c2": 2} in p["merges"]
    odt = _odf("application/vnd.oasis.opendocument.text",
               '<office:text><text:h text:outline-level="2">Minutes</text:h><text:p>Paid <text:span text:style-name="T1">'
               'cash</text:span><text:s text:c="2"/>today</text:p><text:list><text:list-item><text:p>one</text:p>'
               '</text:list-item></text:list><table:table><table:table-row><table:table-cell><text:p>A1</text:p>'
               '</table:table-cell></table:table-row></table:table></office:text>',
               '<style:style style:name="T1"><style:text-properties fo:font-weight="bold"/></style:style>')
    d = doc.render_odt(odt)
    assert "<h2>Minutes</h2>" in d["html"] and 'style="font-weight:bold">cash</span>' in d["html"]
    assert "<li><p>one</p></li>" in d["html"] and "<td><p>A1</p></td>" in d["html"]
    assert_safe(d["html"])
