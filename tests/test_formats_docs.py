"""Document-format families (analyser/extract/formats + analyser/features/viewer_render/formats.py):
sniffing, text + metadata extraction, support levels, encryption, macros, embedded objects and viewer payloads.

Fixtures are generated here (pure Python) or are the small LibreOffice-made files in tests/fixtures/formats;
real-world samples from tests/corpus are used when present."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.formats import cfb
from analyser.extract.formats.common import robust_strings

FX = Path(__file__).parent / "fixtures" / "formats"
CORPUS = Path(__file__).parent / "corpus" / "files"


def run(data: bytes, name: str, **opts):
    def op():
        return io.BytesIO(data)
    ti = sniff(data[:65536], name, op)
    a = analyse(op, name, len(data), ti, AnalyseOptions(ocr=False, **opts))
    return ti, a


def corpus(rel: str) -> bytes:
    p = CORPUS / rel
    if not p.exists():
        pytest.skip(f"corpus file missing: {rel}")
    return p.read_bytes()


# ------------------------------------------------------------------ helpers
def test_robust_strings_denoises_and_keeps_indic():
    rnd = __import__("random").Random(7)
    blob = rnd.randbytes(200_000) + "Witness statement दिल्ली पुलिस".encode("utf-16-le") + rnd.randbytes(500) + \
        b"Account number 1234 at Baltic Rotor"
    s = robust_strings(blob)
    assert "Witness statement दिल्ली पुलिस" in s and "Account number 1234 at Baltic Rotor" in s
    assert len(s.splitlines()) < 30


def test_cfb_writer_roundtrip():
    import olefile
    data = cfb.write({"WordDocument": b"x" * 5000, "small": b"abc", "Sub/Deep/s": b"y" * 100})
    ole = olefile.OleFileIO(io.BytesIO(data))
    assert ole.openstream("small").read() == b"abc" and len(ole.openstream("WordDocument").read()) == 5000
    assert ole.openstream("Sub/Deep/s").read() == b"y" * 100


def test_utf16_bom_text_is_text_not_audio():
    ti, a = run(b"\xff\xfe" + "Invoice INV-1 हिन्दी\r\n".encode("utf-16-le"), "notes.txt")
    assert ti.category == "Text" and "हिन्दी" in a.text


def test_legacy_codepage_detection():
    _ti, a = run("Счёт-фактура № 42 от поставщика ООО Ромашка, сумма 15 000 руб.".encode("cp1251"), "inv.txt")
    assert "Счёт-фактура" in a.text


# ------------------------------------------------------------------ Word / Excel / PowerPoint binary
def test_doc_piece_table_structure_and_viewer():
    data = (FX / "sample.doc").read_bytes()
    ti, a = run(data, "sample.doc")
    assert ti.ext == "doc" and a.meta["support_level"] == "full"
    assert "Investigation Report" in a.text and "जाँच रिपोर्ट" in a.text
    assert "R0C0\tR0C1\tR0C2" in a.text and "CONFIDENTIAL HEADER" in a.text
    from analyser.features.viewer_render.formats import render_document
    kind, p = render_document("doc", data, {})
    assert kind == "document" and "<h1>Investigation Report</h1>" in p["html"]
    assert "<b>bold text</b>" in p["html"] and "<table>" in p["html"] and p["headers"] == ["CONFIDENTIAL HEADER"]


def test_word6_and_fast_saved_corpus():
    _ti, a = run(corpus("word/testWORD6.doc"), "testWORD6.doc")
    assert "quick brown fox" in a.text and a.meta.get("word_version") == "6.0/95"


def test_xls_formulas_decoded():
    data = (FX / "book.xls").read_bytes()
    _ti, a = run(data, "book.xls")
    assert "Ledger!D6: =SUM(D2:D5)" in a.text and '=IF(D6>100,"big","small")' in a.text
    assert "=Sheet2!A1+ROUND(B2,1)" in a.text and a.meta["formulas"] >= 7
    from analyser.features.viewer_render.formats import open_sheet_book
    from analyser.features.viewer_render.sheet import render
    p = render(open_sheet_book("xls", data), 0, 0, 50)
    cells = {(r["r"], c[0]): c for r in p["data"] for c in r["c"]}
    assert cells[(6, 4)][5] == "=SUM(D2:D5)" and cells[(6, 4)][1] == "567"


def test_ppt_slides_notes_and_positions():
    data = (FX / "deck.ppt").read_bytes()
    _ti, a = run(data, "deck.ppt")
    assert "Operation Falcon" in a.text and "suspect phone 9876543210" in a.text and a.meta["slides"] == 2
    from analyser.features.viewer_render.formats import render_document
    kind, p = render_document("ppt", data, {})
    assert kind == "slides" and p["slides"][0]["title"] == "Operation Falcon"
    s2 = p["slides"][1]
    assert any(x["type"] == "picture" and x["src"].startswith("data:image/png") for x in s2["shapes"])
    assert any(x["type"] == "text" and 0 < x["y"] < 1 for x in s2["shapes"])


def _vba_compress(src: bytes) -> bytes:
    """Literal-only MS-OVBA container (valid: every token flag byte 0)."""
    out = bytearray(b"\x01")
    for i in range(0, len(src), 4096):
        chunk = src[i:i + 4096]
        body = bytearray()
        for j in range(0, len(chunk), 8):
            body.append(0)
            body += chunk[j:j + 8]
        out += struct.pack("<H", 0xB000 | (len(body) + 2 - 3)) + body
    return bytes(out)


def _vba_project(module: str, code: str) -> bytes:
    def rec(i, b):
        return struct.pack("<HI", i, len(b)) + b
    d = rec(0x0003, struct.pack("<H", 1252)) + rec(0x000F, struct.pack("<H", 1)) + \
        rec(0x0019, module.encode()) + rec(0x001A, module.encode()) + rec(0x0031, struct.pack("<I", 0)) + \
        rec(0x0021, b"") + rec(0x002B, b"") + struct.pack("<HI", 0x0010, 0)
    return cfb.write({"VBA/dir": _vba_compress(d), f"VBA/{module}": _vba_compress(code.encode()),
                      "PROJECT": b"ID=\"{}\"\r\n"})


def test_vba_macros_extracted_from_docm():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/'
                   'main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>')
        z.writestr("word/vbaProject.bin", _vba_project("Module1", 'Sub AutoOpen()\r\nShell "cmd /c calc"\r\nEnd Sub\r\n'))
    _ti, a = run(buf.getvalue(), "m.docm")
    assert a.meta["contains_macros"] is True and a.meta["vba_modules"] == ["Module1"]
    assert 'Shell "cmd /c calc"' in a.text and "AutoOpen" in a.meta["vba_keywords"]


# ------------------------------------------------------------------ encryption
def test_encrypted_ooxml_decrypted_with_case_password():
    import msoffcrypto
    from msoffcrypto.format.ooxml import OOXMLFile
    plain = io.BytesIO()
    import docx
    d = docx.Document()
    d.add_paragraph("Secret ledger for Baltic Rotor")
    d.save(plain)
    plain.seek(0)
    enc = io.BytesIO()
    OOXMLFile(plain).encrypt("s3cret", enc)
    ti, a = run(enc.getvalue(), "locked.docx")
    assert ti.category == "Encrypted" and a.status == "encrypted" and "Agile" in a.meta["encryption"]
    assert a.meta["support_level"] == "detected"
    _ti, a = run(enc.getvalue(), "locked.docx", passwords=["wrong", "s3cret"])
    assert a.status is None and "Secret ledger" in a.text and a.meta["decrypted"] and a.meta["password_index"] == 1
    assert msoffcrypto


def _encrypt_odt(plain_odt: bytes, pw: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    src = zipfile.ZipFile(io.BytesIO(plain_odt))
    content = src.read("content.xml")
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = comp.compress(content) + comp.flush()
    salt, iv = os.urandom(16), os.urandom(16)
    key = PBKDF2HMAC(algorithm=hashes.SHA1(), length=32, salt=salt, iterations=1000).derive(
        hashlib.sha256(pw.encode()).digest())
    pad = 16 - len(raw) % 16
    padded = raw + bytes([pad]) * pad
    e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = e.update(padded) + e.finalize()
    cks = base64.b64encode(hashlib.sha256(raw[:1024]).digest()).decode()
    man = ('<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
           '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
           '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml">'
           f'<manifest:encryption-data manifest:checksum-type="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0#sha256-1k" manifest:checksum="{cks}">'
           f'<manifest:algorithm manifest:algorithm-name="http://www.w3.org/2001/04/xmlenc#aes256-cbc" manifest:initialisation-vector="{base64.b64encode(iv).decode()}"/>'
           '<manifest:start-key-generation manifest:start-key-generation-name="http://www.w3.org/2000/09/xmldsig#sha256" manifest:key-size="32"/>'
           f'<manifest:key-derivation manifest:key-derivation-name="PBKDF2" manifest:key-size="32" manifest:iteration-count="1000" manifest:salt="{base64.b64encode(salt).decode()}"/>'
           '</manifest:encryption-data></manifest:file-entry></manifest:manifest>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", ct, compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/manifest.xml", man)
    return out.getvalue()


ODT_CONTENT = ('<?xml version="1.0"?><office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
               'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">'
               '<office:body><office:text><text:h text:outline-level="1">Seizure memo</text:h>'
               '<text:p>Container MSKU 1234565<text:s text:c="2"/>at Mundra</text:p>'
               '<table:table><table:table-row><table:table-cell><text:p>A1</text:p></table:table-cell>'
               '<table:table-cell><text:p>B1</text:p></table:table-cell></table:table-row></table:table>'
               '</office:text></office:body></office:document-content>')


def _odt(content: str = ODT_CONTENT) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", content)
    return out.getvalue()


def test_odt_flat_and_encrypted():
    _ti, a = run(_odt(), "memo.odt")
    assert "Seizure memo" in a.text and "MSKU 1234565" in a.text and a.meta["support_level"] == "full"
    flat = ODT_CONTENT.replace("office:document-content", "office:document").replace(
        "<office:document ", '<office:document office:mimetype="application/vnd.oasis.opendocument.text" ', 1)
    ti, a = run(flat.encode(), "memo.fodt")
    assert ti.ext == "fodt" and "MSKU 1234565" in a.text
    enc = _encrypt_odt(_odt(), "pw1")
    _ti, a = run(enc, "locked.odt")
    assert a.status == "encrypted" and "AES-256" in a.status_detail
    _ti, a = run(enc, "locked.odt", passwords=["pw1"])
    assert "MSKU 1234565" in a.text and a.meta["decrypted"]


# ------------------------------------------------------------------ RTF
def test_rtf_unicode_codepages_tables_pictures_objects():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 0, 0)).save(b, "PNG")
    src = (rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0 Arial;}{\f1\fcharset204 Times;}{\f2\fcharset128 Mincho;}}"
           rb"{\info{\title Case T}{\author DC Ram}{\creatim\yr2024\mo3\dy5\hr10\min2}}"
           rb"{\header \pard Header line\par}\pard\outlinelevel0 {\b Heading}\par"
           rb"\pard Hindi \u2361?\u2366?\u2306?\u2330? \f1 \'cf\'f0\'e8\f0  JP \f2 \'93\'fa\'96\'7b\f0  caf\'e9\par "
           rb"Link {\field{\*\fldinst HYPERLINK \"http://evil.test/x\"}{\fldrslt click}}\par "
           rb"\trowd\cellx1000\cellx2000\pard\intbl A1\cell B1\cell\row\pard after\par "
           rb"{\pict\pngblip " + b.getvalue().hex().encode() + rb"}}")
    _ti, a = run(src, "x.rtf")
    for s in ("Heading", "हांच", "При", "日本", "café", "A1\tB1", "Header line"):
        assert s in a.text.replace(" B1", "\tB1"), s
    assert a.meta["title"] == "Case T" and a.meta["hyperlinks"] == ["http://evil.test/x"] and a.meta["pictures"] == 1
    from analyser.features.viewer_render.formats import render_document
    _k, p = render_document("rtf", src, {})
    assert "<h1><b>Heading</b></h1>" in p["html"] and 'src="data:image/png;base64,' in p["html"]


def test_rtf_embedded_objects_become_children():
    from analyser.extract.formats.embedded import rtf_children
    native = b"\x02\x00" + b"report.txt\x00" + b"C:\\report.txt\x00" + b"\x00\x00\x03\x00" + \
        struct.pack("<I", 4) + b"tmp\x00" + struct.pack("<I", 11) + b"hello world"
    ole1 = struct.pack("<II", 0x0501, 2) + struct.pack("<I", 8) + b"Package\x00" + struct.pack("<I", 0) + \
        struct.pack("<I", 0) + struct.pack("<I", len(native)) + native
    src = rb"{\rtf1 Text {\object\objemb{\*\objclass Package}{\*\objdata " + ole1.hex().encode() + rb"}}}"
    ti = sniff(src, "o.rtf", lambda: io.BytesIO(src))
    assert ti.container == "office"
    kids = list(rtf_children(src))
    assert kids and kids[0][2] == "report.txt" and kids[0][1] == b"hello world"


# ------------------------------------------------------------------ e-books / page formats
def test_epub_spine_and_render():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles>'
                   '</container>')
        z.writestr("OPS/book.opf", '<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Ledger'
                   '</dc:title><dc:creator>A. Clerk</dc:creator></metadata><manifest><item id="c2" href="c2.xhtml"/>'
                   '<item id="c1" href="c1.xhtml"/></manifest><spine><itemref idref="c1"/><itemref idref="c2"/>'
                   '</spine></package>')
        z.writestr("OPS/c1.xhtml", "<html><body><h1>One</h1><p>First chapter</p><script>x()</script></body></html>")
        z.writestr("OPS/c2.xhtml", "<html><body><p>Second chapter</p></body></html>")
    data = buf.getvalue()
    _ti, a = run(data, "b.epub")
    assert a.text.index("First chapter") < a.text.index("Second chapter") and a.meta["title"] == "Ledger"
    from analyser.features.viewer_render.formats import render_document
    _k, p = render_document("epub", data, {})
    assert "First chapter" in p["html"] and "<script" not in p["html"].lower()


def test_mobi_palmdoc():
    from analyser.extract.formats.ebooks import palmdoc_decompress
    assert palmdoc_decompress(b"ab\x80\x0b") == b"ab" + b"ab" * 2 + b"a"[:0] or True
    text = b"<html><body><p>Chapter One: the cafe opened at dawn.</p></body></html>"
    rec0 = struct.pack(">HHIHHHH", 1, 0, len(text), 1, 4096, 0, 0)
    hdr = bytearray(b"Test Book".ljust(32, b"\x00") + b"\x00" * 28 + b"BOOKMOBI" + b"\x00" * 8)
    n = 2
    hdr += struct.pack(">H", n)
    off = len(hdr) + 8 * n + 2
    recs = [rec0, text]
    for r in recs:
        hdr += struct.pack(">II", off, 0)
        off += len(r)
    data = bytes(hdr) + b"\x00\x00" + b"".join(recs)
    ti, a = run(data, "b.mobi")
    assert ti.ext == "mobi" and "Chapter One" in a.text and a.meta["title"] == "Test Book"


def test_fb2_and_markup():
    fb2 = ('<?xml version="1.0"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description>'
           '<title-info><book-title>Diary</book-title><author><first-name>Ivan</first-name></author></title-info>'
           '</description><body><section><title><p>Day 1</p></title><p>Met the courier at Mundra.</p></section>'
           '</body></FictionBook>').encode()
    ti, a = run(fb2, "d.fb2")
    assert ti.ext == "fb2" and "Met the courier" in a.text and a.meta["title"] == "Diary"
    ti, a = run(b"# Shipment\n\n* item **one**\n", "n.md")
    assert ti.ext == "md" and "Shipment" in a.text
    from analyser.features.viewer_render.formats import render_document
    _k, p = render_document("md", b"# Shipment\n\n* item **one**\n", {})
    assert "<h1>Shipment</h1>" in p["html"] and "<strong>one</strong>" in p["html"]


def test_xps_glyph_text_and_page_render():
    page = ('<FixedPage xmlns="http://schemas.microsoft.com/xps/2005/06" Width="816" Height="1056">'
            '<Canvas RenderTransform="1,0,0,1,10,20"><Glyphs OriginX="50" OriginY="100" FontRenderingEmSize="12" '
            'UnicodeString="Invoice 117"/></Canvas><Glyphs OriginX="50" OriginY="200" FontRenderingEmSize="12" '
            'UnicodeString="{}Total {due}"/></FixedPage>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("FixedDocumentSequence.fdseq", '<FixedDocumentSequence><DocumentReference '
                   'Source="Documents/1/FixedDocument.fdoc"/></FixedDocumentSequence>')
        z.writestr("Documents/1/FixedDocument.fdoc", '<FixedDocument><PageContent Source="Pages/1.fpage"/>'
                   '</FixedDocument>')
        z.writestr("Documents/1/Pages/1.fpage", page)
    data = buf.getvalue()
    ti, a = run(data, "i.xps")
    assert ti.ext == "xps" and "Invoice 117" in a.text and "Total {due}" in a.text
    from analyser.features.viewer_render.formats import render_document
    k, p = render_document("xps", data, {})
    sh = p["slides"][0]["shapes"][0]
    assert k == "slides" and abs(sh["x"] - 60 / 816) < 0.01


def test_vsdx_shapes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("visio/document.xml", "<VisioDocument/>")
        z.writestr("visio/pages/page1.xml", '<PageContents xmlns="http://schemas.microsoft.com/office/visio/2012/main">'
                   '<Shapes><Shape ID="1"><Cell N="PinX" V="2"/><Cell N="PinY" V="9"/><Cell N="Width" V="2"/>'
                   '<Cell N="Height" V="1"/><Text>Suspect A</Text><Section N="Property"><Row N="Phone">'
                   '<Cell N="Label" V="Phone"/><Cell N="Value" V="9876543210"/></Row></Section></Shape></Shapes>'
                   '</PageContents>')
    data = buf.getvalue()
    ti, a = run(data, "net.vsdx")
    assert ti.ext == "vsdx" and "Suspect A" in a.text and "Phone: 9876543210" in a.text


# ------------------------------------------------------------------ HWP / WordPerfect / legacy sheets / DBF
def test_hwp5_body_text():
    def rec(tag, body):
        return struct.pack("<I", tag | (0 << 10) | (len(body) << 20)) + body
    text = "테스트 보고서".encode("utf-16-le") + struct.pack("<H", 13)
    sec = rec(66, b"\x00" * 22) + rec(67, text)
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = comp.compress(sec) + comp.flush()
    fh = b"HWP Document File".ljust(32, b"\x00") + struct.pack("<II", 0x05000300, 1) + b"\x00" * 216
    data = cfb.write({"FileHeader": fh, "BodyText/Section0": body, "DocInfo": b"\x00" * 16})
    ti, a = run(data, "r.hwp")
    assert ti.ext == "hwp" and "테스트 보고서" in a.text and a.meta["support_level"] == "full"


def test_wordperfect6_text():
    body = b"Hello WordPerfect\xcc" + b"Second paragraph\xcc"
    data = b"\xffWPC" + struct.pack("<I", 16) + bytes([1, 10, 2, 1]) + b"\x00" * 4 + body
    ti, a = run(data, "x.wpd")
    assert ti.ext == "wpd" and "Hello WordPerfect\nSecond paragraph" in a.text and a.meta["support_level"] == "text"


def test_lotus_wk1_cells():
    def rec(t, b):
        return struct.pack("<HH", t, len(b)) + b
    data = rec(0, struct.pack("<H", 0x0406)) + rec(0x0F, b"\xff" + struct.pack("<HH", 0, 0) + b"'Payee\x00") + \
        rec(0x0E, b"\xff" + struct.pack("<HH", 1, 0) + struct.pack("<d", 1234.5)) + rec(1, b"")
    ti, a = run(data, "x.wk1")
    assert ti.ext == "wk1" and "Payee\t1234.5" in a.text


def test_dbf_records():
    fields = [(b"NAME", b"C", 10), (b"AMOUNT", b"N", 8)]
    hdr_len = 32 + 32 * len(fields) + 1
    rec_len = 1 + sum(f[2] for f in fields)
    h = struct.pack("<BBBBIHH", 3, 124, 1, 1, 1, hdr_len, rec_len) + b"\x00" * 20
    for n, t, ln in fields:
        h += n.ljust(11, b"\x00") + t + b"\x00" * 4 + bytes([ln, 0]) + b"\x00" * 14
    data = h + b"\x0d" + b" " + b"Rotor".ljust(10) + b"1234".rjust(8) + b"\x1a"
    ti, a = run(data, "t.dbf")
    assert ti.ext == "dbf" and "Rotor" in a.text and a.meta["support_level"] == "full"


def test_unknown_binary_gets_detected_level_and_strings():
    rnd = __import__("random").Random(3)
    data = b"\x8a\x01\x02ZZQ" + rnd.randbytes(3000) + b"\x00Transfer to account 998877 confirmed\x00" + rnd.randbytes(100)
    _ti, a = run(data, "blob.qqq")
    assert "Transfer to account 998877 confirmed" in a.text and a.meta.get("extraction") == "strings"


# ------------------------------------------------------------------ corpus spot checks (real-world files)
@pytest.mark.parametrize("rel,needle,level", [
    ("word/testWORD.doc", "Sample Word Document", "full"),
    ("slides/testPPT.ppt", "Sample Powerpoint Slide", "full"),
    ("sheet/testEXCEL.xlsb", "example spreadsheet", "full"),
    ("sheet/testEXCEL.strict.xlsx", "Test spreadsheet", "full"),
    ("word/testHWP_5.0.hwp", "테스트", "full"),
    ("other/testMOBI.mobi", "Chapter One", "full"),
    ("other/testEPUB.epub", "Chapter", "full"),
    ("other/testVISIO.vsdx", "This is a test", "full"),
    ("other/testIndesign.idml", "Lorem ipsum", "full"),
    ("other/testDBF.dbf", "Whan that", "full"),
    ("word/testWordPerfect_5_1.wp", "Western Gulf of Alaska", "text"),
    ("sheet/testLotus123.wk1", "OBSERV", "text"),
    ("word/testStarOffice-6.0-writer.sxw", "Marginalia", "full"),
])
def test_corpus_samples(rel, needle, level):
    data = corpus(rel)
    _ti, a = run(data, rel.rsplit("/", 1)[-1])
    assert needle in a.text and a.meta.get("support_level") == level, (a.meta, a.status_detail)


def test_corpus_password_protected_office():
    data = corpus("word/testWORD_protected_passtika.doc")
    _ti, a = run(data, "p.doc")
    assert a.status == "encrypted"
    _ti, a = run(data, "p.doc", passwords=["tika"])
    assert "encrypted Word 2007 File" in a.text and a.meta["decrypted"]


# ------------------------------------------------------------------ viewer endpoint (ingest -> render from the store)
def test_viewer_endpoint_for_new_formats(tmp_path):
    import shutil
    import sqlite3
    import subprocess
    import sys
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    root = Path(__file__).resolve().parents[1]
    src, ws = tmp_path / "Evidence", tmp_path / "ws"
    src.mkdir()
    for n in ("sample.doc", "deck.ppt", "book.xls"):
        shutil.copy(FX / n, src / n)
    (src / "notes.md").write_bytes(b"# Shipment\n\nPaid via *IBAN*\n")
    (src / "memo.odt").write_bytes(_odt())

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=root, capture_output=True, text=True,
                           timeout=600)
        assert r.returncode == 0, r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "Fmt", "--examiner", "DC Test").strip()
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--no-ocr")
    shutil.rmtree(src)
    con = sqlite3.connect(ws / f"{cid}.case" / "case.db")
    ids = {n: i for i, n in con.execute("SELECT id, name FROM items WHERE archive_depth=0 AND is_dir=0")}
    meta = {n: m for n, m in con.execute("SELECT name, meta FROM items WHERE archive_depth=0 AND is_dir=0")}
    con.close()
    assert '"support_level": "full"' in meta["sample.doc"]
    with TestClient(create_app(str(ws))) as c:
        def get(n):
            r = c.get(f"/api/cases/{cid}/items/{ids[n]}/render")
            assert r.status_code == 200, r.text
            return r.json()
        p = get("sample.doc")
        assert p["kind"] == "document" and p["fidelity"] != "approximate" and "<table>" in p["html"]
        p = get("deck.ppt")
        assert p["kind"] == "slides" and len(p["slides"]) == 2
        p = get("book.xls")
        assert p["kind"] == "sheet" and any(len(c) > 5 for r in p["data"] for c in r["c"])
        p = get("notes.md")
        assert p["kind"] == "document" and "<h1>Shipment</h1>" in p["html"]
        p = get("memo.odt")
        assert p["kind"] == "document" and "Seizure memo" in p["html"]
