"""Document / mail / financial carvers (analyser/image/carve/carvers_docs.py).

Every sample is generated here (hand-built structures following the published format descriptions, Python
libraries, or the repository's own writers); the PST/OST checks additionally use the Apache-licensed sample stores
already in tests/fixtures/containers/pst. Samples are planted in noise / zero-filled "unallocated" space at sector
boundaries; ground truth (offset, length, sha256) comes from the builder, never from the carver."""
from __future__ import annotations

import hashlib
import io
import lzma
import os
import plistlib
import random
import struct
import zlib

import pytest

from analyser.image.carve import carve_ranges, carvers
from analyser.image.carve import carvers_docs as D
from analyser.image.carve.reader import Reader

PST_FIX = os.path.join(os.path.dirname(__file__), "fixtures", "containers", "pst")
DOC_TYPES = list(D.ALL_TYPES)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _carve(buf: bytes, **opts):
    opts.setdefault("types", DOC_TYPES)
    return carve_ranges(lambda o, n: buf[o:o + n], len(buf), [(0, len(buf))], opts)


def _reader(buf: bytes) -> Reader:
    return Reader(lambda o, n: buf[o:o + n], len(buf))


def _embed(data: bytes, lead: int = 8192, tail: int = 20000, seed: int = 1, zeros: bool = False) -> bytes:
    r = random.Random(seed)
    if zeros:
        return bytes(lead) + data + bytes(tail)
    return r.randbytes(lead) + data + r.randbytes(tail)


def _crc(b: bytes) -> int:
    return zlib.crc32(b, 0xFFFFFFFF) ^ 0xFFFFFFFF


# ============================================================================ sample builders
def rtf_doc() -> bytes:
    body = (rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0\fswiss Arial;}{\f1\froman Times New Roman;}}"
            rb"{\info{\title Sale agreement}{\author R. Sharma}}"
            rb"\pard\f0\fs24 Received Rs. 2,50,000 \{advance\} from Mr. Iyer \\ Pune.\par "
            rb"{\*\shppict{\pict\pngblip\picw10\pich10 ") + b"\\bin12 " + b"}{}\x00\x01{{}\x7f\x02{{" + \
        rb"}}\pard Balance on registration.\par}"
    return body + b"\r\n"


def html_doc() -> bytes:
    return (b"<!DOCTYPE html>\n<html lang=\"en\">\n<head><meta charset=\"utf-8\"><title>Order 4471 - Invoice</title>"
            b"</head>\n<body><h1>Invoice</h1><p>Consignee: Sharma Agencies, Nagpur</p>"
            b"<script>var s = '<html>'; </script><table><tr><td>Total</td><td>18,450.00</td></tr></table>"
            b"</body>\n</html>\n")


def xml_doc() -> bytes:
    return (b'<?xml version="1.0" encoding="UTF-8"?>\n<orders xmlns="urn:example:orders">\n'
            + b"".join(b'  <order id="%d"><party>Agency %d</party><amount>%d.00</amount></order>\n' % (i, i, i * 100)
                       for i in range(40)) + b"</orders>\n")


def svg_doc() -> bytes:
    return (b'<?xml version="1.0" standalone="no"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            b'<rect width="10" height="10" fill="red"/></svg>\n')


def tally_doc(utf16: bool = False, decl: bool = False) -> bytes:
    x = ("<ENVELOPE>\r\n <HEADER>\r\n  <TALLYREQUEST>Import Data</TALLYREQUEST>\r\n </HEADER>\r\n <BODY>\r\n"
         "  <IMPORTDATA>\r\n   <REQUESTDESC>\r\n    <REPORTNAME>All Masters</REPORTNAME>\r\n"
         "    <STATICVARIABLES><SVCURRENTCOMPANY>Shree Ganesh Traders</SVCURRENTCOMPANY></STATICVARIABLES>\r\n"
         "   </REQUESTDESC>\r\n   <REQUESTDATA>\r\n    <TALLYMESSAGE xmlns:UDF=\"TallyUDF\">\r\n"
         "     <GROUP NAME=\"Sundry Debtors\" RESERVEDNAME=\"Sundry Debtors\"><PARENT>&#4; Primary</PARENT></GROUP>\r\n"
         "    </TALLYMESSAGE>\r\n    <TALLYMESSAGE xmlns:UDF=\"TallyUDF\">\r\n"
         "     <LEDGER NAME=\"Kaveri Textiles Pvt Ltd\"><PARENT>Sundry Debtors</PARENT>"
         "<PARTYGSTIN>29ABCDE1234F1Z5</PARTYGSTIN><OPENINGBALANCE>-125000.00</OPENINGBALANCE>"
         "<UDF:NOTE.LIST DESC=\"`Note`\"><UDF:NOTE>x</UDF:NOTE></UDF:NOTE.LIST></LEDGER>\r\n"
         "    </TALLYMESSAGE>\r\n    <TALLYMESSAGE xmlns:UDF=\"TallyUDF\">\r\n"
         "     <VOUCHER VCHTYPE=\"Receipt\" ACTION=\"Create\"><DATE>20240410</DATE>"
         "<VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME><VOUCHERNUMBER>7</VOUCHERNUMBER>"
         "<PARTYLEDGERNAME>Kaveri Textiles Pvt Ltd</PARTYLEDGERNAME>"
         "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Kaveri Textiles Pvt Ltd</LEDGERNAME><ISDEEMEDPOSITIVE>No"
         "</ISDEEMEDPOSITIVE><AMOUNT>50000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
         "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
         "<AMOUNT>-50000.00</AMOUNT></ALLLEDGERENTRIES.LIST></VOUCHER>\r\n"
         "    </TALLYMESSAGE>\r\n   </REQUESTDATA>\r\n  </IMPORTDATA>\r\n </BODY>\r\n</ENVELOPE>\r\n")
    if decl:
        x = '<?xml version="1.0" encoding="UTF-16"?>\r\n' + x if utf16 else '<?xml version="1.0"?>\r\n' + x
    return b"\xff\xfe" + x.encode("utf-16-le") if utf16 else x.encode("ascii")


def ps_doc(eps: bool = False) -> bytes:
    inner = (b"%%BeginDocument: logo.eps\n%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nnewpath\n%%EOF\n"
             b"%%EndDocument\n")
    first = b"%!PS-Adobe-3.0 EPSF-3.0\n" if eps else b"%!PS-Adobe-3.0\n"
    return (first + b"%%Creator: synthetic\n%%Title: (Statement)\n%%Pages: 1\n%%BoundingBox: 0 0 595 842\n"
            b"%%EndComments\n%%Page: 1 1\n/Helvetica findfont 12 scalefont setfont\n72 720 moveto\n"
            b"(Account 50100012345678 statement) show\n" + inner +
            b"%%BeginBinary: 6\n\x00%%EOF\x00\nshowpage\n%%Trailer\n%%EOF\n")


def dos_eps() -> bytes:
    ps = ps_doc(eps=True)
    tif = b"II*\x00" + bytes(200)
    hdr = b"\xc5\xd0\xd3\xc6" + struct.pack("<6IH", 30, len(ps), 0, 0, 30 + len(ps), len(tif), 0xFFFF)
    return hdr + ps + tif


def wpd_doc() -> bytes:
    body = b"\x80".join(b"Deed of partnership between the parties named herein" for _ in range(20))
    return b"\xffWPC" + struct.pack("<I", 0x200) + bytes([1, 0x0A, 2, 1]) + bytes(4) + bytes(0x200 - 16) + body


def wri_doc(with_pnmac: bool = True) -> bytes:
    text = b"Memorandum of understanding. The lender advanced Rs. 5,00,000 to the borrower.\r\n" * 12
    fc_mac = 128 + len(text)
    pn_para = (fc_mac + 127) // 128
    pn_ffntb = pn_para + 1
    pages = pn_ffntb + 1
    h = bytearray(128)
    struct.pack_into("<HHH", h, 0, 0xBE31, 0, 0xAB00)
    struct.pack_into("<I", h, 14, fc_mac)
    struct.pack_into("<6H", h, 18, pn_para, pn_ffntb, pn_ffntb, pn_ffntb, pn_ffntb, pn_ffntb)
    struct.pack_into("<H", h, 0x60, pages if with_pnmac else 0)
    data = bytearray(bytes(h) + text)
    data += bytes(pn_para * 128 - len(data))
    data += b"\x80" + bytes(127)                                   # paragraph info page (content not checked)
    ffn = struct.pack("<H", 2) + struct.pack("<HB", 7, 0x20) + b"Arial\x00" + struct.pack("<HB", 7, 0x10) + \
        b"Times\x00" + struct.pack("<H", 0)
    data += ffn + bytes(128 - len(ffn))
    assert len(data) == pages * 128
    return bytes(data)


def onenote_doc() -> bytes:
    total = 4096
    h = bytearray(total)
    h[:16] = bytes.fromhex("e4525c7b8cd8a74daeb15378d02996d3")
    h[48:64] = D.ONE_FORMAT
    struct.pack_into("<QI", h, 172, 1024, 512)
    struct.pack_into("<Q", h, 196, total)
    struct.pack_into("<Q", h, 1024, D._FNL_MAGIC)
    struct.pack_into("<Q", h, 1024 + 512 - 8, D._FNL_FOOTER)
    h[2048:2100] = b"Page title: Meeting with supplier on 12 March".ljust(52, b" ")
    return bytes(h)


def djvu_doc() -> bytes:
    info = b"INFO" + struct.pack(">I", 10) + bytes(10)
    sjbz = b"Sjbz" + struct.pack(">I", 33) + os.urandom(33) + b"\x00"
    body = b"DJVU" + info + sjbz
    return b"AT&TFORM" + struct.pack(">I", len(body)) + body


def chm_doc() -> bytes:
    total = 0x78 + 0x54 + 4000
    h = bytearray(total)
    h[:4] = b"ITSF"
    struct.pack_into("<III", h, 4, 3, 0x60, 1)
    struct.pack_into("<4Q", h, 0x38, 0x60, 0x18, 0x78, 0x54 + 4000)
    struct.pack_into("<Q", h, 0x58, total)
    struct.pack_into("<IIQ", h, 0x60, 0x1FE, 0, total)
    h[0x78:0x7C] = b"ITSP"
    return bytes(h)


def lotus_doc() -> bytes:
    recs = [(0x0000, struct.pack("<H", 0x0406)), (0x0006, bytes(8))]
    for i in range(20):
        recs.append((0x000D, struct.pack("<BHHh", 0xFF, 0, i, i * 10)))
        recs.append((0x000F, struct.pack("<BHH", 0xFF, 1, i) + b"'Party %d\x00" % i))
    recs.append((0x0001, b""))
    return b"".join(struct.pack("<HH", t, len(d)) + d for t, d in recs)


def vcf_doc() -> bytes:
    return (b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ravi Kumar\r\nN:Kumar;Ravi;;;\r\nTEL;TYPE=CELL:+91 98450 12345\r\n"
            b"END:VCARD\r\nBEGIN:VCARD\r\nVERSION:3.0\r\nFN:Meera Iyer\r\nEMAIL:meera@example.in\r\nEND:VCARD\r\n")


def ics_doc() -> bytes:
    return (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//Cal//EN\r\nBEGIN:VEVENT\r\nUID:1@example\r\n"
            b"DTSTART:20240412T103000Z\r\nSUMMARY:Handover at Andheri\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\n"
            b"END:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def pst_doc(fmt: str = "unicode", extra_pages: int = 3, client: bytes = b"SM") -> bytes:
    """Minimal PST/OST following [MS-PST] 2.2.2.6 (HEADER/ROOT) and 2.2.2.7 (pages): header CRCs, AMap, BBT and
    NBT root pages with trailers + CRCs. Page contents are filler: only what the carver validates is built."""
    ps = 4096 if fmt == "unicode4k" else 512
    first_amap = 0x22000 if ps == 4096 else 0x4400
    bbt, nbt = first_amap + ps, first_amap + 2 * ps
    total = first_amap + ps * (3 + extra_pages)
    buf = bytearray(random.Random(7).randbytes(total))

    def page(ib, ptype, bid):
        p = bytearray(buf[ib:ib + ps])
        if fmt == "ansi":
            p[500] = p[501] = ptype
            p[502:504] = b"\x00\x00"
            struct.pack_into("<I", p, 504, bid)
            struct.pack_into("<I", p, 508, _crc(bytes(p[:500])))
        elif fmt == "unicode":
            p[496] = p[497] = ptype
            p[498:500] = b"\x00\x00"
            struct.pack_into("<I", p, 500, _crc(bytes(p[:496])))
            struct.pack_into("<Q", p, 504, bid)
        else:
            p[4072] = p[4073] = ptype
            p[4074:4076] = b"\x00\x00"
            struct.pack_into("<I", p, 4076, _crc(bytes(p[:4072])))
            struct.pack_into("<QQ", p, 4080, bid, 1)
        buf[ib:ib + ps] = p

    page(first_amap, 0x84, first_amap)
    page(bbt, 0x80, 0x0C0A)
    page(nbt, 0x81, 0x0C07)
    h = bytearray(564)
    h[:4] = b"!BDN"
    h[8:10] = client
    if fmt == "ansi":
        struct.pack_into("<HH", h, 10, 14, 19)
        struct.pack_into("<IIII", h, 168, total, first_amap, 0, 0)
        struct.pack_into("<IIII", h, 184, 0x0C07, nbt, 0x0C0A, bbt)
        h[200] = 2
        h[460] = 0x80
        struct.pack_into("<I", h, 4, _crc(bytes(h[8:8 + 471])))
        h = h[:512]
    else:
        struct.pack_into("<HH", h, 10, 36 if fmt == "unicode4k" else 23, 19)
        struct.pack_into("<QQ", h, 184, total, first_amap)
        struct.pack_into("<QQQQ", h, 216, 0x0C07, nbt, 0x0C0A, bbt)
        h[248] = 2
        h[512] = 0x80
        h[513] = 1
        struct.pack_into("<I", h, 524, _crc(bytes(h[8:8 + 516])))
        struct.pack_into("<I", h, 4, _crc(bytes(h[8:8 + 471])))
    buf[:len(h)] = h
    return bytes(buf)


def dbx_doc() -> bytes:
    from analyser.extract.mailformats.dbx import build_dbx
    import datetime as dt
    m1 = b"From: a@example.in\r\nTo: b@example.in\r\nSubject: consignment\r\nDate: Mon, 1 Apr 2024 10:00:00 +0530\r\n\r\nok\r\n"
    m2 = b"From: c@example.in\r\nTo: d@example.in\r\nSubject: payment\r\nDate: Tue, 2 Apr 2024 11:00:00 +0530\r\n\r\nsent\r\n"
    data = bytearray(build_dbx([{"raw": m1, "subject": "consignment",
                                 "received": dt.datetime(2024, 4, 1, tzinfo=dt.timezone.utc)},
                                {"raw": m2, "subject": "payment"}], deleted=[m1]))
    struct.pack_into("<I", data, 0x7C, len(data))
    return bytes(data)


def _msg(i: int, multipart: bool = False) -> bytes:
    h = (b"From: Agent %d <agent%d@example.in>\nTo: boss@example.in\nSubject: lot %d\n"
         b"Date: Mon, 1 Apr 2024 10:%02d:00 +0530\nMessage-ID: <%d@example.in>\nMIME-Version: 1.0\n") % (i, i, i, i, i)
    if not multipart:
        return h + b"Content-Type: text/plain\n\nDelivered lot %d at the godown.\n" % i
    return (h + b'Content-Type: multipart/mixed; boundary="b%d"\n\n--b%d\nContent-Type: text/plain\n\nsee attached\n'
            b"--b%d\nContent-Type: application/octet-stream\nContent-Transfer-Encoding: base64\n\nAAECAwQ=\n--b%d--\n"
            ) % (i, i, i, i)


def mbox_doc(thunderbird: bool = False) -> bytes:
    sep = (b"From - Mon Apr 01 10:0%d:00 2024\n" if thunderbird else b"From agent%d@example.in Mon Apr  1 10:00:00 2024\n")
    return b"".join((sep % i) + _msg(i, multipart=(i == 2)) + b"\n" for i in range(3))


def emlx_doc() -> bytes:
    msg = _msg(5)
    pl = plistlib.dumps({"flags": 8590195713, "date-received": 1711965600})
    return b"%d\n" % len(msg) + msg + pl


def dbf_doc() -> bytes:
    fields = [(b"VCHNO", b"C", 10), (b"PARTY", b"C", 30), (b"AMOUNT", b"N", 12)]
    hlen = 32 + 32 * len(fields) + 1
    rlen = 1 + sum(f[2] for f in fields)
    rows = [(b"%d" % i, b"Party %d" % i, b"%d.00" % (i * 1000)) for i in range(25)]
    h = bytearray(32)
    h[0], h[1], h[2], h[3] = 0x03, 124, 4, 10
    struct.pack_into("<IHH", h, 4, len(rows), hlen, rlen)
    for name, t, ln in fields:
        fd = bytearray(32)
        fd[:len(name)] = name
        fd[11] = t[0]
        fd[16] = ln
        h += fd
    h += b"\x0d"
    for row in rows:
        h += b" " + b"".join(v.ljust(ln)[:ln] for v, (_, _, ln) in zip(row, fields))
    return bytes(h) + b"\x1a"


SAMPLES = {
    "rtf": (rtf_doc, "rtf"), "html": (html_doc, "html"), "xml": (xml_doc, "xml"), "svg": (svg_doc, "svg"),
    "tally": (tally_doc, "tally"), "tally16": (lambda: tally_doc(utf16=True), "tally"),
    "tally16decl": (lambda: tally_doc(utf16=True, decl=True), "tally"),
    "tallydecl": (lambda: tally_doc(decl=True), "tally"),
    "ps": (ps_doc, "ps"), "eps": (lambda: ps_doc(eps=True), "eps"), "doseps": (dos_eps, "eps"),
    "wri": (wri_doc, "wri"), "wri_nomac": (lambda: wri_doc(False), "wri"), "onenote": (onenote_doc, "onenote"),
    "djvu": (djvu_doc, "djvu"), "chm": (chm_doc, "chm"), "lotus": (lotus_doc, "lotus"), "vcf": (vcf_doc, "vcf"),
    "ics": (ics_doc, "ics"), "pst": (pst_doc, "pst"), "pst_ansi": (lambda: pst_doc("ansi"), "pst"),
    "ost4k": (lambda: pst_doc("unicode4k", client=b"SO"), "ost"), "dbx": (dbx_doc, "dbx"),
    "mbox": (mbox_doc, "mbox"), "mbox_tb": (lambda: mbox_doc(True), "mbox"),
}


# ============================================================================ intact files
@pytest.mark.parametrize("name", sorted(SAMPLES))
@pytest.mark.parametrize("zeros", [False, True])
def test_intact_file_recovered_byte_identical(name, zeros):
    make, typ = SAMPLES[name]
    data = make()
    rep = _carve(_embed(data, zeros=zeros))
    f = next((x for x in rep["files"] if x["offset"] == 8192), None)
    assert f is not None, rep["files"]
    assert f["length"] == len(data) and f["sha256"] == _sha(data), (f, len(data))
    assert f["validation"] == "valid" and f["type"] == typ, f
    assert f["method"] and "name" not in f
    assert [x for x in rep["files"] if x["offset"] != 8192] == []          # nothing else found in the noise


@pytest.mark.parametrize("name", ["rtf", "xml", "tally", "ps", "mbox", "ics", "html"])
def test_unaligned_mode(name):
    make, typ = SAMPLES[name]
    data = make()
    buf = bytes(1001) + data + bytes(3000)
    f = next(x for x in _carve(buf, alignment=1)["files"] if x["offset"] == 1001)
    assert f["sha256"] == _sha(data) and f["validation"] == "valid" and f["type"] == typ


def test_real_pst_and_ost_stores():
    """Apache-licensed sample stores (java-libpst test data): exact length from ROOT.ibFileEof, page CRCs ok."""
    pst = open(os.path.join(PST_FIX, "dist-list.pst"), "rb").read()
    with lzma.open(os.path.join(PST_FIX, "example-2013.ost.xz")) as f:
        ost = f.read()
    for data, typ in ((pst, "pst"), (ost, "ost")):
        f = next(x for x in _carve(_embed(data), types=["pst"])["files"] if x["offset"] == 8192)
        assert (f["type"], f["validation"], f["length"], f["sha256"]) == (typ, "valid", len(data), _sha(data)), f


# ============================================================================ deleted / overwritten / truncated
@pytest.mark.parametrize("name", ["rtf", "xml", "tally", "pst", "dbx", "onenote", "chm", "lotus", "wri", "ps",
                                  "mbox", "html", "ics", "vcf"])
def test_truncated_file_flagged_partial(name):
    make, typ = SAMPLES[name]
    data = make()
    if name in ("onenote", "chm", "lotus", "wri", "dbx", "pst"):
        # the unallocated range ends inside the file (length known from the header); ranges are whole sectors
        cut = max(512, (len(data) * 6 // 10) // 512 * 512, 10240 if name == "dbx" else 0)
        buf = bytes(8192) + data[:cut]
    else:
        # the rest was overwritten with zeros (mbox / vCard: cut inside the last message / card)
        cut = len(data) - 40 if name in ("mbox", "vcf") else len(data) * 6 // 10
        buf = bytes(8192) + data[:cut] + bytes(4096)
    f = next((x for x in _carve(buf)["files"] if x["offset"] == 8192), None)
    assert f is not None and f["validation"] == "partial", f
    assert buf[8192:8192 + min(f["length"], cut)] == data[:min(f["length"], cut)]


def test_pst_with_overwritten_btree_page_is_partial():
    data = bytearray(pst_doc())
    data[0x4400 + 512 + 100] ^= 0xFF                     # one byte of the BBT root page changed
    f = next(x for x in _carve(_embed(bytes(data)))["files"] if x["offset"] == 8192)
    assert f["validation"] == "partial" and "BBT root" in f["detail"] and f["length"] == len(data)


def test_pst_header_crc_mismatch_dropped():
    data = bytearray(pst_doc())
    data[20] ^= 1
    rep = _carve(_embed(bytes(data)))
    assert rep["files"] == [] and rep["stats"]["invalid_dropped"] >= 1


def test_wordperfect_is_partial_with_estimated_end():
    data = wpd_doc()
    buf = bytes(8192) + data + bytes(600) + b"\x01" * 3000 + bytes(8192)
    f = next(x for x in _carve(buf)["files"] if x["offset"] == 8192)
    assert f["type"] == "wpd" and f["validation"] == "partial" and "no total length" in f["detail"]
    assert f["length"] >= len(data) and buf[8192:8192 + len(data)] == data


def test_two_documents_back_to_back():
    a, b = html_doc(), html_doc().replace(b"4471", b"4472")
    pad = bytes(-len(a) % 512)
    buf = bytes(4096) + a + pad + b + bytes(4096)
    files = sorted(_carve(buf)["files"], key=lambda f: f["offset"])
    assert [(f["offset"], f["sha256"]) for f in files] == [(4096, _sha(a)), (4096 + len(a) + len(pad), _sha(b))]


def test_unclosed_html_ends_where_the_next_document_starts():
    a = html_doc()[:-30]                                  # no </html>
    b = html_doc()
    a_pad = a + b"\n" * (-len(a) % 512)
    buf = bytes(4096) + a_pad + b + bytes(4096)
    files = sorted(_carve(buf)["files"], key=lambda f: f["offset"])
    assert files[0]["validation"] == "partial" and files[0]["length"] == len(a_pad)
    assert files[1]["sha256"] == _sha(b) and files[1]["validation"] == "valid"


def test_mbox_last_multipart_message_without_boundary_is_partial():
    data = mbox_doc()
    cut = data.rfind(b"--b2--")
    buf = bytes(8192) + data[:cut] + bytes(8192)
    f = next(x for x in _carve(buf)["files"] if x["offset"] == 8192)
    assert f["validation"] == "partial" and "3 messages" in f["detail"]


# ============================================================================ precision
DECOYS = [b"<?xml version", b"<?xml junk without a declaration", b"<html><p>just a fragment", b"{\\rtf1 no header",
          b"!BDN" + bytes(600), b"\xffWPC" + bytes(20), b"ITSF\x03\x00\x00\x00", b"AT&TFORM\x00\x00\x00\x02DJVU",
          b"BEGIN:VCARD\r\nno end", b"From someone without a date\n", b"<ENVELOPE><X>1</X></ENVELOPE>",
          b"%!PS-Adobe-3.0\nnothing", b"\xcf\xad\x12\xfe\xc5\xfd\x74\x6f" + bytes(40)]


def test_decoys_not_reported():
    r = random.Random(4)
    buf = b"".join(d + r.randbytes(4096 - len(d)) for d in DECOYS) + r.randbytes(4096)
    assert _carve(buf)["files"] == []
    assert _carve(buf, alignment=1)["files"] == []


def test_random_and_zero_space_quiet():
    buf = random.Random(11).randbytes(4 << 20) + bytes(1 << 20)
    assert _carve(buf)["files"] == [] and _carve(buf, alignment=1)["files"] == []


def test_registration_and_defaults():
    for t in ("rtf", "xml", "tally", "pst", "dbx", "mbox", "onenote"):
        assert t in carvers.ALL_TYPES and t in carvers.DEFAULT_TYPES
    for t in ("emlx", "dbf"):                               # aligned-only signatures: not searched by default
        assert t in carvers.ALL_TYPES and t not in carvers.DEFAULT_TYPES
    assert all(s[0] in D.ALL_TYPES for s in D.SIGNATURES + D.ALIGNED_SIGNATURES)
    assert carvers.MAX_SIZE["pst"] > carvers.MAX_SIZE["zip"]          # stores can be tens of GB


# ============================================================================ aligned-only carvers + helpers
def test_emlx_carved_from_its_byte_count():
    data = emlx_doc()
    buf = _embed(data)
    f = D.carve_emlx(_reader(buf), 8192, len(buf), {"alignment": 512})
    assert f and f["length"] == len(data) and f["validation"] == "valid" and f["ext"] == "emlx"
    assert D.carve_emlx(_reader(b"12345\nnot a mail\n\n" + bytes(100)), 0, 200, {}) is None


def test_dbf_table_length_from_header():
    data = dbf_doc()
    buf = _embed(data)
    f = D.carve_dbf(_reader(buf), 8192, len(buf), {})
    assert f and f["length"] == len(data) and f["validation"] == "valid" and "3 fields" in f["detail"]
    assert D.carve_dbf(_reader(b"\x03" + os.urandom(600)), 0, 601, {}) is None


def test_improved_eml_splits_consecutive_messages():
    a, b = _msg(1), _msg(2)
    pad = b"\n" * (-len(a) % 512)
    buf = bytes(512) + a + pad + b + bytes(1024)
    r = _reader(buf)
    fa = D.carve_eml(r, 512, len(buf), {"alignment": 512})
    assert fa["length"] == len(a) + len(pad) and "next message" in fa["detail"]
    fb = D.carve_eml(r, 512 + len(a) + len(pad), len(buf), {"alignment": 512})
    assert fb["length"] == len(b) and fb["validation"] == "valid"
    m = _msg(3, multipart=True)
    fm = D.carve_eml(_reader(bytes(512) + m + b"trailing text that is not part of it\n" + bytes(512)), 512,
                     512 + len(m) + 600, {"alignment": 512})
    assert fm["length"] == len(m) and "closing MIME boundary" in fm["detail"]
    cl = b"From: x@example.in\nTo: y@example.in\nSubject: s\nContent-Length: 5\n\nabcdeMORE TEXT\n"
    assert D.carve_eml(_reader(cl + bytes(100)), 0, len(cl) + 100, {})["length"] == len(cl) - 10


def test_zip_kind_ext_and_pdf_structure():
    assert D.zip_kind_ext(["[Content_Types].xml", "Documents/1/Pages/1.fpage", "FixedDocSeq.fdseq"], None)[0] == "xps"
    assert D.zip_kind_ext(["mimetype", "content.xml"], b"application/vnd.oasis.opendocument.graphics")[0] == "odg"
    assert D.zip_kind_ext(["Index/Document.iwa", "Metadata/Properties.plist"], None)[0] == "pages"
    assert D.zip_kind_ext(["visio/document.xml"], None)[0] == "vsdx"
    assert D.zip_kind_ext(["a.txt"], None) is None
    pdf = io.BytesIO()
    objs = [b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n", b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"]
    pdf.write(b"%PDF-1.4\n")
    offs = []
    for o in objs:
        offs.append(pdf.tell())
        pdf.write(o)
    x1 = pdf.tell()
    pdf.write(b"xref\n0 3\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs) +
              b"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x1)
    x2 = pdf.tell()
    pdf.write(b"xref\n0 1\n0000000000 65535 f \ntrailer\n<< /Size 3 /Root 1 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n"
              % (x1, x2))
    ok, d = D.pdf_structure(pdf.getvalue())
    assert ok and "2 cross-reference section" in d
    ok, d = D.pdf_structure(pdf.getvalue().replace(b"/Prev %d" % x1, b"/Prev %d" % (x1 + 3)))
    assert not ok


def test_sanitize_keeps_offsets():
    s = b"<A>&#4; Primary &#65; &#x1F;</A>"
    t = D.sanitize_xml_refs(s)
    assert len(t) == len(s) and b"&#4;" not in t and b"&#65;" in t and b"&#x1F;" not in t
    u = s.decode().encode("utf-16-le")
    assert len(D.sanitize_xml_refs(u, utf16=True)) == len(u)


def test_mbox_cut_inside_the_last_header_block_is_partial():
    data = mbox_doc()
    cut = data.rfind(b"Subject: lot 2")
    buf = bytes(8192) + data[:cut] + bytes(8192)
    f = next(x for x in _carve(buf)["files"] if x["offset"] == 8192)
    assert f["validation"] == "partial" and "cut inside its headers" in f["detail"] and f["length"] == cut


# ============================================================================ deleted files on a disk image
@pytest.fixture(scope="module")
def doc_image(tmp_path_factory):
    """synth_mbr.raw with noise over the free space of p1 (NTFS) and p5 (FAT16) and generated documents written
    into unallocated clusters (deleted files); returns (path, plants)."""
    import gzip
    import shutil
    from analyser.image import open_image
    d = tmp_path_factory.mktemp("carvedocs")
    path = str(d / "docs.raw")
    with gzip.open(os.path.join(os.path.dirname(__file__), "fixtures", "images", "synth_mbr.raw.gz"), "rb") as g, \
            open(path, "wb") as o:
        shutil.copyfileobj(g, o)
    img = open_image(path)
    try:
        vols = {v.id: v for v in img.volumes()}
        free = {vid: [r for r in vols[vid].open_fs().unallocated_ranges() if r[1] >= 128 * 1024]
                for vid in ("p1", "p5")}
        base = {vid: vols[vid].offset for vid in free}
    finally:
        img.close()
    rnd = random.Random(21)
    files = [("p1", "rtf", rtf_doc()), ("p1", "tally", tally_doc(utf16=True)), ("p1", "pst", pst_doc()),
             ("p1", "onenote", onenote_doc()), ("p5", "mbox", mbox_doc()), ("p5", "vcf", vcf_doc()),
             ("p5", "xml", xml_doc()), ("p5", "dbx", dbx_doc())]
    plants = []
    with open(path, "r+b") as f:
        for vid, rs in free.items():
            for off, n in rs:
                f.seek(base[vid] + off)
                f.write(rnd.randbytes(n))
        cur = {vid: [list(r) for r in rs] for vid, rs in free.items()}
        for vid, typ, data in files:
            c = next(c for c in cur[vid] if c[1] >= len(data) + 16384)
            start = c[0] + 4096 + (-(c[0] + 4096) % 4096)
            f.seek(base[vid] + start)
            f.write(data)
            used = start + len(data) - c[0] + 4096
            c[0] += used + (-used % 4096)
            c[1] -= used + (-used % 4096)
            plants.append({"volume": vid, "offset": start, "type": typ, "sha256": _sha(data), "length": len(data)})
    return path, plants


def test_deleted_documents_recovered_from_disk_image(doc_image):
    from analyser.image import open_image
    from analyser.image.carve import carve_volume
    path, plants = doc_image
    with open(path, "rb") as fh:
        before = _sha(fh.read())
    img = open_image(path)
    try:
        found = {}
        for v in img.volumes():
            if v.id in ("p1", "p5"):
                for f in carve_volume(v, options={"types": DOC_TYPES})["files"]:
                    found[(v.id, f["offset"])] = f
    finally:
        img.close()
    for p in plants:
        f = found.get((p["volume"], p["offset"]))
        assert f and f["sha256"] == p["sha256"] and f["validation"] == "valid" and f["type"] == p["type"], (p, f)
    extra = [k for k in found if k not in {(p["volume"], p["offset"]) for p in plants}
             and found[k]["validation"] in ("valid", "partial")]
    assert extra == [], [found[k] for k in extra]
    with open(path, "rb") as fh:
        assert _sha(fh.read()) == before                     # read-only


def test_aligned_only_types_through_the_scanner():
    e, t = emlx_doc(), dbf_doc()
    buf = bytes(4096) + e + bytes(-len(e) % 512 + 512) + t + bytes(8192)
    files = _carve(buf, types=["emlx", "dbf"])["files"]
    assert [(f["type"], f["sha256"]) for f in files] == [("emlx", _sha(e)), ("dbf", _sha(t))]
    assert _carve(buf, types=["emlx", "dbf"], alignment=1)["files"] == []      # never searched byte by byte
