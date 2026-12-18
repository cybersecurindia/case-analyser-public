"""Mail formats: every supported mail format with synthetic fixtures (generated here) plus the corpus.

Covers sniffing, analysis (text / metadata / email row / security / events), container expansion (children,
reconciliation) and the viewer for: EML edge cases (nested rfc822, TNEF, uuencode, yEnc, broken boundaries,
8-bit / unknown / ISCII charsets, RFC 2047 / 2231 names, calendar invites, Gmail labels, Maildir flags),
.emlx / .partial.emlx, S/MIME (opaque / detached signed, tampered, enveloped, .p7m files), PGP/MIME + inline,
MSG / OFT (own MS-OXMSG parser: Unicode + ANSI, recipients, attachments, embedded MSG, OLE objects, compressed
RTF bodies, appointments, contacts, tasks, sticky notes, read receipts), TNEF, DBX (+ recovered messages,
Folders.dbx), OE4 .mbx, Foxmail .box, NSF (best-effort), EDB (fallback), GroupWise (detected), Eudora .toc,
Thunderbird .msf, mbox reconciliation, OLM hardening, PST embedded items + folder reconciliation.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import io
import json
import os
import struct
import tempfile
import zipfile

import pytest

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.mailformats import lzfu
from analyser.extract.mailformats.msgwrite import build_msg
from analyser.ingest.containers import ChildSink, Source, expand
from analyser.ingest.options import normalise_options

ROOT = os.path.dirname(__file__)
CORPUS = os.path.join(ROOT, "corpus", "files")
PSTDIR = os.path.join(ROOT, "fixtures", "containers", "pst")
UTC = dt.timezone.utc
PSETID_APPT = "00062002-0000-0000-c000-000000000046"
PSETID_TASK = "00062003-0000-0000-c000-000000000046"
PSETID_ADDR = "00062004-0000-0000-c000-000000000046"
PSETID_NOTE = "0006200e-0000-0000-c000-000000000046"


def run(data: bytes, name: str):
    ti = sniff(data[:65536], name, lambda: io.BytesIO(data))
    a = analyse(lambda: io.BytesIO(data), name, len(data), ti, AnalyseOptions(ocr=False, thumbnails=False))
    return ti, a


def kids(data: bytes, name: str, kind: str | None = None):
    if kind is None:
        kind = sniff(data[:65536], name, lambda: io.BytesIO(data)).container
    s = ChildSink(tempfile.mkdtemp(), normalise_options({}), 10 ** 10, len(data))
    expand(kind, Source(data=data), s, name)
    return s


def eml(headers: str, body: bytes | str) -> bytes:
    b = body.encode() if isinstance(body, str) else body
    return headers.replace("\n", "\r\n").encode("utf-8") + b"\r\n\r\n" + b


# ====================================================================== EML edge cases
def test_eml_nested_uuencode_yenc_rfc2231_iscii_calendar():
    uu = binascii.b2a_uu(b"uuencoded secret payload").decode()
    payload = b"yenc data \x00\xff"
    yenc = "".join(chr((c + 42) % 256) if ((c + 42) % 256) not in (0, 10, 13, 61) else
                   "=" + chr(((c + 42) % 256 + 64) % 256) for c in payload)
    body = (
        "--B1\nContent-Type: text/plain; charset=x-iscii-de\n\n").encode() + \
        b"\xb3\xdb\xcf\xe8 report\n" + \
        f"begin 644 secret.txt\n{uu}`\nend\n=ybegin line=128 size={len(payload)} name=y.bin\n".encode() + \
        yenc.encode("latin-1") + b"\n=yend size=9\n" + (
            "--B1\nContent-Type: application/pdf; name*=utf-8''%E0%A4%B0%E0%A4%BF%E0%A4%AA.pdf\n"
            "Content-Disposition: attachment; filename*=utf-8''%E0%A4%B0%E0%A4%BF%E0%A4%AA.pdf\n"
            "Content-Transfer-Encoding: base64\n\nJVBERi0xLjQK\n"
            "--B1\nContent-Type: message/rfc822\n\nFrom: inner@x.com\nSubject: =?utf-8?q?Inner_=E2=82=B9?=\n\n"
            "inner body\n"
            "--B1\nContent-Type: text/calendar; method=REQUEST; charset=utf-8\n\nBEGIN:VCALENDAR\nMETHOD:REQUEST\n"
            "BEGIN:VEVENT\nDTSTART:20250301T100000Z\nDTEND:20250301T110000Z\nSUMMARY:Raid planning\n"
            "LOCATION:HQ\nEND:VEVENT\nEND:VCALENDAR\n--B1--\n").encode()
    data = eml("From: Asha <asha@x.in>\nTo: bob@y.com\nSubject: =?utf-8?b?4KSw4KS/4KSq4KWL4KSw4KWN4KSf?=\n"
               "Date: Mon, 3 Feb 2025 09:00:00 +0000\nMessage-ID: <m1@x>\nX-Gmail-Labels: Inbox,\"Work, urgent\"\n"
               "Received: from a by b; Mon, 3 Feb 2025 09:00:00 +0000\nX-Custom-Thing: kept\n"
               "Content-Type: multipart/mixed; boundary=B1", body)
    ti, a = run(data, "1700000000.M1P2.host:2,RS")
    assert ti.container == "eml" and a.status is None
    assert "रिपोर्ट" in a.text and "किर्" in a.text
    m = a.meta
    assert m["labels"] == ["Inbox", "Work, urgent"] and m["maildir"]["flags"] == ["replied", "seen"]
    assert "X-Custom-Thing: kept" in m["raw_headers"] and m["header_source"].startswith("transport")
    assert m["calendar_events"][0]["summary"] == "Raid planning" and m["calendar_events"][0]["method"] == "REQUEST"
    assert any(x["type"] == "calendar.event" for x in a.artifacts)
    assert set(m["mail_formats"]) >= {"uuencode", "yenc"} and "iscii-dev" in m["charsets"]
    names = {c["name"]: c["data"] for c in kids(data, "x.eml").children}
    assert names["secret.txt"] == b"uuencoded secret payload" and names["y.bin"] == payload
    assert names["रिप.pdf"].startswith(b"%PDF") and "invite.ics" in names
    inner = [n for n in names if n.endswith(".eml")]
    assert inner == ["Inner ₹.eml"]


def test_eml_broken_boundary_8bit_and_unknown_charset():
    data = (b"From: a@x.com\r\nTo: b@x.com\r\nSubject: caf\xc3\xa9 r\xe9sum\xe9\r\nContent-Type: multipart/mixed; "
            b"boundary=\"WRONG\"\r\n\r\n--REAL\r\nContent-Type: text/plain; charset=x-unknown-thing\r\n\r\n"
            b"na\xefve body text\r\n--REAL\r\nContent-Type: application/octet-stream\r\nContent-Disposition: "
            b"attachment; filename=\"r\xc3\xa9sum\xc3\xa9.doc\"\r\nContent-Transfer-Encoding: base64\r\n\r\n"
            b"aGVsbG8=\r\n--REAL")
    _, a = run(data, "broken.eml")
    assert "naïve body text" in a.text
    assert any("guessed" in d for d in a.meta["mime_defects"])
    ch = kids(data, "broken.eml").children
    assert [c["name"] for c in ch] == ["résumé.doc"] and ch[0]["data"] == b"hello"


def test_tnef_inside_eml_and_standalone():
    from analyser.extract.mailformats.tnef import build_tnef
    rtf = lzfu.compress(rb"{\rtf1\ansi\ansicpg1252\fromhtml1 {\*\htmltag19 <html>}{\*\htmltag64 <p>}"
                        rb"Winmail HTML BODYWORD{\*\htmltag72 </p>}{\*\htmltag27 </html>}}")
    inner = build_tnef("embedded one", [(0x1000, 0x1F, "inner text".encode("utf-16-le"))], [("deep.txt", b"deep")])
    t = build_tnef("Winmail subject", [(0x1009, 0x102, rtf)], [("report.pdf", b"%PDF-1.4 x"), ("a.txt", b"hi")],
                   embedded=inner)
    ti, a = run(t, "winmail.dat")
    assert ti.container == "tnef" and ti.category == "Email"
    assert "BODYWORD" in a.text and a.meta["message_class"] == "IPM.Microsoft Mail.Note"
    names = sorted(c["name"] for c in kids(t, "winmail.dat").children)
    assert names == ["a.txt", "embedded one.eml", "report.pdf"]
    outer = eml("From: a@x.com\nTo: b@x.com\nSubject: with winmail\nContent-Type: multipart/mixed; boundary=Q",
                "--Q\nContent-Type: text/plain\n\nsee attached\n--Q\nContent-Type: application/ms-tnef; "
                "name=winmail.dat\nContent-Transfer-Encoding: base64\n\n" + base64.encodebytes(t).decode() + "--Q--\n")
    _, a = run(outer, "o.eml")
    assert "report.pdf" in a.meta["attachments"] and "tnef" in a.meta["mail_formats"]
    names = sorted(c["name"] for c in kids(outer, "o.eml").children)
    assert names == ["a.txt", "embedded one.eml", "report.pdf"]


# ====================================================================== S/MIME
@pytest.fixture(scope="module")
def cert():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Inspector Rao"),
                      x509.NameAttribute(NameOID.EMAIL_ADDRESS, "rao@police.example")])
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
         .serial_number(0x1234AB).not_valid_before(dt.datetime(2024, 1, 1)).not_valid_after(dt.datetime(2040, 1, 1))
         .sign(key, hashes.SHA256()))
    return c, key


def _smime(cert, content: bytes, opts) -> bytes:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.serialization import pkcs7
    c, k = cert
    return pkcs7.PKCS7SignatureBuilder().set_data(content).add_signer(c, k, hashes.SHA256()).sign(
        serialization.Encoding.SMIME, opts)


def test_smime_detached_opaque_tampered_and_p7m(cert):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.serialization import pkcs7
    inner = b"Content-Type: text/plain\r\n\r\nSigned SECRETWORD body\r\n"
    hdr = b"From: rao@police.example\r\nTo: b@x.com\r\nSubject: signed\r\n"
    det = hdr + _smime(cert, inner, [pkcs7.PKCS7Options.DetachedSignature])
    _, a = run(det, "d.eml")
    sec = a.meta["security"][0]
    assert sec["type"] == "signed" and sec["signature_valid"] is True and "SECRETWORD" in a.text
    s0 = sec["signers"][0]
    assert s0["serial"] == "1234ab" and "Inspector Rao" in s0["subject"] and s0["email"] == ["rao@police.example"]
    assert s0["not_after"].startswith("2040")
    _, a = run(det.replace(b"SECRETWORD", b"SECRETW0RD"), "t.eml")
    assert a.meta["security"][0]["signature_valid"] is False
    opaque = hdr + _smime(cert, inner, [])
    _, a = run(opaque, "o.eml")
    assert a.meta["security"][0]["signature_valid"] is True and "SECRETWORD" in a.text
    der = pkcs7.PKCS7SignatureBuilder().set_data(hdr + inner).add_signer(cert[0], cert[1], hashes.SHA256()).sign(
        serialization.Encoding.DER, [])
    ti, a = run(der, "smime.p7m")
    assert ti.category == "Email" and a.email["subject"] == "signed" and "SECRETWORD" in a.text
    pdf_signed = pkcs7.PKCS7SignatureBuilder().set_data(b"%PDF-1.4 signed invoice").add_signer(
        cert[0], cert[1], hashes.SHA256()).sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])
    ti, a = run(pdf_signed, "invoice.pdf.p7m")
    assert ti.container == "p7m" and a.meta["security"][0]["signature_valid"] is True
    ch = kids(pdf_signed, "invoice.pdf.p7m").children
    assert ch[0]["name"] == "invoice.pdf" and ch[0]["data"].startswith(b"%PDF")


def test_smime_encrypted(cert):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs7
    env = pkcs7.PKCS7EnvelopeBuilder().set_data(b"Content-Type: text/plain\r\n\r\nhidden").add_recipient(
        cert[0]).encrypt(serialization.Encoding.SMIME, [])
    data = b"From: a@x.com\r\nTo: rao@police.example\r\nSubject: sealed\r\n" + env
    _, a = run(data, "e.eml")
    assert a.status == "encrypted" and a.email["subject"] == "sealed"
    r = a.meta["security"][0]["recipients"][0]
    assert r["serial"] == "1234ab" and "Inspector Rao" in r["issuer"] and a.meta["support_level"] == "partial"
    der = pkcs7.PKCS7EnvelopeBuilder().set_data(b"x").add_recipient(cert[0]).encrypt(serialization.Encoding.DER, [])
    ti, a = run(der, "file.p7m")
    assert ti.ext == "p7m" and a.status == "encrypted" and a.meta["security"][0]["content_encryption"]


# ====================================================================== PGP
def _pkt(tag: int, body: bytes) -> bytes:
    return bytes([0xC0 | tag, len(body)]) + body


def _armor(kind: str, data: bytes) -> str:
    return f"-----BEGIN PGP {kind}-----\n\n" + base64.encodebytes(data).decode() + f"=AAAA\n-----END PGP {kind}-----\n"


def test_pgp_mime_and_inline():
    kid = bytes.fromhex("1122334455667788")
    pkesk = _pkt(1, b"\x03" + kid + b"\x01" + b"\x00" * 10)
    sub = bytes([9, 16]) + kid  # issuer subpacket
    sig = _pkt(2, b"\x04\x00\x01\x08" + struct.pack(">H", len(sub)) + sub + b"\x00\x00" + b"\xab\xcd")
    enc = eml("From: a@x.com\nTo: b@x.com\nSubject: pgp enc\nContent-Type: multipart/encrypted; "
              "protocol=\"application/pgp-encrypted\"; boundary=P",
              "--P\nContent-Type: application/pgp-encrypted\n\nVersion: 1\n--P\nContent-Type: "
              "application/octet-stream\n\n" + _armor("MESSAGE", pkesk + _pkt(18, b"\x01junk")) + "--P--\n")
    _, a = run(enc, "e.eml")
    assert a.status == "encrypted"
    assert a.meta["security"][0]["recipient_key_ids"][0]["key_id"] == "1122334455667788"
    signed = eml("From: a@x.com\nTo: b@x.com\nSubject: pgp signed\nContent-Type: multipart/signed; "
                 "protocol=\"application/pgp-signature\"; boundary=S",
                 "--S\nContent-Type: text/plain\n\nSIGNEDTEXT here\n--S\nContent-Type: application/pgp-signature\n\n"
                 + _armor("SIGNATURE", sig) + "--S--\n")
    _, a = run(signed, "s.eml")
    assert "SIGNEDTEXT" in a.text and a.meta["security"][0]["key_ids"] == ["1122334455667788"]
    inline = eml("From: a@x.com\nTo: b@x.com\nSubject: clear",
                 "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n- From the desk\nCLEARTEXT\n"
                 + _armor("SIGNATURE", sig))
    _, a = run(inline, "c.eml")
    assert "CLEARTEXT" in a.text and a.meta["security"][0]["type"] == "signed"
    ti, a = run((_armor("MESSAGE", pkesk + _pkt(18, b"\x01junk"))).encode(), "secret.asc")
    assert ti.ext == "pgp" and a.status == "encrypted"
    ti, a = run(pkesk + _pkt(18, b"\x01junk"), "secret.gpg")
    assert ti.ext == "pgp" and a.meta["security"][0]["recipient_key_ids"][0]["key_id"] == "1122334455667788"


# ====================================================================== emlx / partial emlx
def test_emlx_and_partial():
    msg = b"From: a@x.com\nTo: b@x.com\nSubject: apple\n\nemlx body"
    plist = (b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>flags</key>'
             b'<integer>8590195713</integer></dict></plist>')
    data = b"%d\n" % len(msg) + msg + plist
    ti, a = run(data, "123.emlx")
    assert ti.ext == "eml" and "emlx body" in a.text and "read" in a.meta["emlx"]["flags"]
    _, a = run(data, "123.partial.emlx")
    assert a.meta["support_level"] == "partial" and "Attachments" in a.meta["support_note"]


# ====================================================================== MSG (own parser)
def _base_props(extra: dict | None = None):
    p = {0x001A: "IPM.Note", 0x0037: "Quarterly ledger ₹", 0x0C1A: "Asha Rao", 0x0C1F: "asha@example.in",
         0x5D01: "asha@example.in", 0x0039: dt.datetime(2025, 3, 1, 10, 0, tzinfo=UTC), 0x1035: "<abc@example.in>",
         0x1000: "Plain body MSGWORD"}
    p.update(extra or {})
    return p


def test_msg_full_featured():
    ole_tree = {"\x01Ole10Native": struct.pack("<I", 0) + b"\x02\x00" + b"label.txt\x00C:\\tmp\\packed.txt\x00"
                + b"\x00\x00\x03\x00" + struct.pack("<I", 4) + b"tmp\x00" + struct.pack("<I", 6) + b"PACKED",
                "\x01CompObj": b"\x00" * 20}
    word_tree = {"WordDocument": b"\xec\xa5" + b"\x00" * 600, "\x01CompObj": b"\x00" * 20}
    th = ("Received: from mx by relay; Sat, 1 Mar 2025 10:00:00 +0000\r\nX-Original-Thing: yes\r\n"
          "Message-ID: <transport@x>\r\n")
    data = build_msg(_base_props({0x007D: th}),
                     [{"type": 1, "name": "Bob", "smtp": "bob@x.com"}, {"type": 2, "name": "Cee", "email": "cee@x.com"},
                      {"type": 3, "name": "Dee", "smtp": "dee@x.com"}],
                     [{"name": "note.txt", "data": b"attached text", "mime": "text/plain"},
                      {"name": "logo.png", "data": b"\x89PNG\r\n\x1a\nxx", "mime": "image/png", "cid": "logo1",
                       "hidden": True},
                      {"name": "Fwd item", "embedded": {"props": {0x001A: "IPM.Note", 0x0037: "Inner msg",
                                                                  0x1000: "inner body", 0x0C1A: "Z",
                                                                  0x0C1F: "z@z.com"},
                                                        "attachments": [{"name": "deep.txt", "data": b"deep"}]}},
                      {"name": "Package", "ole": ole_tree},
                      {"name": "Embedded Word", "ole": word_tree}])
    ti, a = run(data, "mail.msg")
    assert ti.container == "msg" and a.status is None
    e = a.email
    assert e["subject"] == "Quarterly ledger ₹" and e["from_addr"] == "asha@example.in"
    assert json.loads(e["to_addrs"]) == ["bob@x.com"] and json.loads(e["cc_addrs"]) == ["cee@x.com"]
    assert json.loads(e["bcc_addrs"]) == ["dee@x.com"] and e["message_id"] == "<transport@x>"
    assert "MSGWORD" in a.text
    m = a.meta
    assert "X-Original-Thing: yes" in m["raw_headers"] and m["header_source"] == "transport+properties"
    assert "From" in m["derived_headers"] and m["parser"].startswith("case-analyser")
    assert [r["type"] for r in m["recipients"]] == ["To", "Cc", "Bcc"]
    ch = {c["name"]: c["data"] for c in kids(data, "mail.msg").children}
    assert ch["note.txt"] == b"attached text" and ch["logo.png"].startswith(b"\x89PNG")
    assert ch["packed.txt"] == b"PACKED"
    assert ch["Embedded Word.ole"][:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    assert sniff(ch["Embedded Word.ole"][:65536], "Embedded Word.ole",
                 lambda: io.BytesIO(ch["Embedded Word.ole"])).ext == "doc"
    inner = ch["Inner msg.eml"]
    ti2, a2 = run(inner, "Inner msg.eml")
    assert a2.email["subject"] == "Inner msg" and "deep.txt" in a2.meta["attachments"]
    assert [c["name"] for c in kids(inner, "Inner msg.eml").children] == ["deep.txt"]
    from analyser.features.viewer_render.mail import render_msg
    p = render_msg(data)
    assert p["subject"] == "Quarterly ledger ₹" and any(x["name"] == "note.txt" for x in p["attachments"])


def test_msg_ansi_codepage_and_rtf_only_body():
    rtf = lzfu.compress(rb"{\rtf1\ansi\ansicpg1251{\fonttbl{\f0 Arial;}}\f0 \'cf\'f0\'e8\'e2\'e5\'f2 RTFONLY\par}")
    props = {0x001A: "IPM.Note", 0x0037: "Привет", 0x0C1A: "Иван", 0x0C1F: "ivan@x.ru", 0x3FFD: 1251,
             0x1009: rtf}
    data = build_msg(props, [{"type": 1, "name": "Пётр", "smtp": "p@x.ru"}], unicode=False, codepage="cp1251")
    _, a = run(data, "ansi.msg")
    assert a.email["subject"] == "Привет" and "Привет RTFONLY" in a.text
    assert a.meta["property_encoding"].startswith("ANSI") and a.meta["body_source"] == "rtf"
    html_rtf = lzfu.compress(rb"{\rtf1\ansi\fromhtml1 {\*\htmltag19 <html>}\htmlrtf {\htmlrtf0 HTMLRTFWORD"
                             rb"\htmlrtf }\htmlrtf0 {\*\htmltag27 </html>}}")
    _, a = run(build_msg({0x001A: "IPM.Note", 0x0037: "html in rtf", 0x1009: html_rtf}), "h.msg")
    assert "HTMLRTFWORD" in a.text and a.meta["body_source"] == "rtf (encapsulated HTML)"


def test_msg_item_classes():
    named = {0x8001: (PSETID_APPT, 0x820D), 0x8002: (PSETID_APPT, 0x820E), 0x8003: (PSETID_APPT, 0x8208),
             0x8004: (PSETID_ADDR, 0x8083), 0x8005: (PSETID_TASK, 0x8101), 0x8006: (PSETID_TASK, 0x8105),
             0x8007: (PSETID_NOTE, 0x8B00)}
    appt = build_msg({0x001A: "IPM.Appointment", 0x0037: "Raid briefing", 0x0C1A: "Asha", 0x0C1F: "a@x.in",
                      0x8001: dt.datetime(2025, 4, 1, 9, 0, tzinfo=UTC), 0x8002: dt.datetime(2025, 4, 1, 10, 0, tzinfo=UTC),
                      0x8003: "Room 4", 0x1000: "agenda"}, [{"type": 1, "name": "Bob", "smtp": "bob@x.com"}],
                     named=named)
    _, a = run(appt, "appt.msg")
    ev = a.meta["event"]
    assert ev["location"] == "Room 4" and ev["start"].startswith("2025-04-01T09:00") and a.email is None
    assert any(x["type"] == "calendar.event" for x in a.artifacts) and a.doc_time
    contact = build_msg({0x001A: "IPM.Contact", 0x3001: "Ravi Kumar", 0x3A1C: "+91 98765 43210", 0x8004: "ravi@x.in"},
                        named=named)
    _, a = run(contact, "c.msg")
    assert any(x["type"] == "contact" for x in a.artifacts) and "ravi@x.in" in a.text
    task = build_msg({0x001A: "IPM.Task", 0x0037: "File the chargesheet", 0x8005: 1,
                      0x8006: dt.datetime(2025, 5, 1, tzinfo=UTC)}, named=named)
    _, a = run(task, "t.msg")
    assert "Status: In progress" in a.text and "Due: 2025-05-01" in a.text and a.meta["item_type"] == "task"
    note = build_msg({0x001A: "IPM.StickyNote", 0x0037: "call informant", 0x1000: "call informant at 5", 0x8007: 3},
                     named=named)
    _, a = run(note, "n.msg")
    assert "Colour: yellow" in a.text and a.meta["item_type"] == "sticky note"
    rr = build_msg({0x001A: "REPORT.IPM.Note.IPNRN", 0x0037: "Read: plan", 0x0C1A: "Bob", 0x0C1F: "bob@x.com"})
    _, a = run(rr, "r.msg")
    assert a.meta["item_type"] == "read receipt" and a.email["subject"] == "Read: plan"
    oft = build_msg({0x001A: "IPM.Note", 0x0037: "Template", 0x0E07: 8})
    _, a = run(oft, "form.oft")
    assert a.meta["template"] is True and "unsent/draft" in a.meta["flags"]


@pytest.mark.parametrize("fn", ["testMSG.msg", "testMSG_chinese.msg", "testMSG_att_msg.msg",
                                "testMSG_Appointment.msg", "testMSG_Contact.msg", "testMSG_nativeBodyRtf.msg",
                                "test-outlook2003.msg", "cyrillic_message.msg"])
def test_msg_corpus(fn):
    p = os.path.join(CORPUS, "mail", fn)
    if not os.path.exists(p):
        pytest.skip("corpus file missing")
    data = open(p, "rb").read()
    ti, a = run(data, fn)
    assert ti.container == "msg" and a.status is None and a.text.strip()
    if fn == "testMSG_chinese.msg":
        assert "格式測試" in a.text
    if fn == "testMSG_nativeBodyRtf.msg":
        assert "Converted RTF body" in a.text
    if fn == "testMSG_att_msg.msg":
        names = [c["name"] for c in kids(data, fn).children]
        assert any(n.endswith(".eml") for n in names) and any(n.endswith(".pdf") for n in names)


# ====================================================================== DBX / OE4 / Foxmail / NSF / EDB / GroupWise
def test_dbx_messages_recovered_and_folders():
    from analyser.extract.mailformats.dbx import build_dbx
    m1 = b"From: a@x.com\r\nTo: b@x.com\r\nSubject: first\r\nDate: Sun, 2 Jan 2005 10:00:00 +0000\r\n\r\n" + b"x" * 1500
    m2 = b"From: b@x.com\r\nSubject: second\r\n\r\nshort DBXWORD"
    gone = b"From: c@x.com\r\nSubject: deleted one\r\n\r\nDELETEDWORD"
    data = build_dbx([{"raw": m1, "subject": "first", "received": dt.datetime(2005, 1, 2, tzinfo=UTC)},
                      {"raw": m2, "subject": "second"}], [gone])
    ti, _ = run(data, "Inbox.dbx")
    assert ti.container == "dbx" and ti.category == "Mail Store"
    s = kids(data, "Inbox.dbx")
    names = [c["member"] for c in s.children]
    assert names == ["0001 first.eml", "0002 second.eml", "[Recovered]/0001 deleted one.eml"]
    assert s.children[0]["data"].endswith(m1) and s.children[2]["data"].endswith(gone)
    rec = s.item_meta["mail_reconciliation"]
    assert rec["expected"] == 2 and rec["extracted"] == 2 and rec["recovered_items"] == 1
    f = build_dbx([{"name": "Inbox", "file": "Inbox.dbx", "id": 1}], folders=True)
    s = kids(f, "Folders.dbx")
    assert s.item_meta["dbx_folders"][0]["name"] == "Inbox" and not s.children


def test_oe4_foxmail_nsf_edb_groupwise():
    m = b"From: a@x.com\r\nTo: b@x.com\r\nSubject: oe4 mail\r\n\r\nOE4WORD"
    oe4 = b"JMF6" + b"\x00" * 0x50 + struct.pack("<IIII", 0x7F007F00, 1, 16 + len(m), len(m)) + m
    ti, _ = run(oe4, "Inbox.mbx")
    assert ti.container == "oe4"
    assert kids(oe4, "Inbox.mbx").children[0]["data"] == m
    sep = b"\x10" * 7 + b"\x11" * 6 + b"S\r\n"
    fox = sep + b"From: a@x.com\r\nSubject: fox one\r\n\r\nbody1\r\n" + sep + b"From: b@x.com\r\nSubject: fox two\r\n\r\nb2"
    s = kids(fox, "in.box")
    assert [c["name"] for c in s.children] == ["0001 fox one.eml", "0002 fox two.eml"]
    assert s.item_meta["mail_reconciliation"]["status"] == "complete"
    nsf = (b"\x1a\x00" + b"\x00" * 4 + struct.pack("<H", 43) + b"\x00" * 200 + b"$Body\x00" + b"\x00" * 50 +
           b"Received: from notes\r\nFrom: lotus@x.com\r\nTo: b@x.com\r\nSubject: notes mime\r\n\r\nNOTESWORD body"
           + b"\x00" * 16 + "Notes rich text UTF16".encode("utf-16-le") + b"\x00" * 8)
    ti, _ = run(nsf, "mail.nsf")
    assert ti.container == "nsf"
    s = kids(nsf, "mail.nsf")
    assert s.item_meta["support_level"] == "partial" and s.item_meta["nsf"]["notes_release"] == "R6/R7"
    ch = {c["member"]: c["data"] for c in s.children}
    assert b"NOTESWORD" in ch["[Carved MIME messages]/0001.eml"]
    assert "Notes rich text UTF16" in ch["[NSF extracted text].txt"].decode()
    edb = b"\x00" * 4 + b"\xef\xcd\xab\x89" + b"\x00" * 4000 + b"Subject: exchange leftover EDBWORD" + b"\x00" * 100
    ti, _ = run(edb, "priv1.edb")
    assert ti.container == "edb"
    s = kids(edb, "priv1.edb")
    assert s.item_meta["support_level"] == "partial" and s.status is None
    assert any(b"EDBWORD" in (c["data"] or b"") for c in s.children)
    gw = b"\xffWPC" + b"\x00" * 100 + b"GroupWise message GWWORD text" + b"\x00" * 10
    ti, _ = run(gw, "ngwguard.db")
    assert ti.container == "groupwise"
    s = kids(gw, "ngwguard.db")
    assert s.item_meta["support_level"] == "detected" and b"GWWORD" in s.children[-1]["data"]


def test_eudora_toc_and_msf():
    toc = bytearray(104)
    toc[0:2] = b"\x00\x01"
    toc[2:7] = b"In\x00\x00\x00"
    for off, frm, subj in ((0, b"Asha <a@x.in>", b"Shipment"), (300, b"Bob <b@x.com>", b"Invoice")):
        e = bytearray(218)
        struct.pack_into("<II", e, 0, off, 300)
        e[20:20 + len(frm)] = frm
        e[100:100 + len(subj)] = subj
        toc += e
    ti, a = run(bytes(toc), "In.toc")
    assert ti.ext == "toc" and a.meta["messages_indexed"] == 2 and "Invoice" in a.text
    msf = (b'// <!-- <mdb:mork:z v="1.4"/> -->\n< <(a=c)> // (f=iso-8859-1)\n  (B8=subject)(B9=sender)>\n'
           b"<(80=Shipment schedule)(81=asha@example.org)>\n{1:^80 {(k^BF:c)(s=9)} [1(^B8^80)(^B9^81)]}\n")
    ti, a = run(msf, "Inbox.msf")
    assert a.meta["messages_indexed"] == 1 and "Shipment schedule" in a.text


# ====================================================================== mbox / OLM / PST
def test_mbox_reconciliation_and_olm_hardening():
    mb = b"From a@x Mon Feb  3 09:00:00 2025\nFrom: a@x\nSubject: one\n\nb1\n\nFrom b@x Mon Feb  3 10:00:00 2025\n" \
         b"From: b@x\nSubject: two\n\nb2\n"
    s = kids(mb, "box.mbox", "mbox")
    assert len(s.children) == 2 and s.item_meta["mail_reconciliation"]["extracted"] == 2
    good = (b'<?xml version="1.0"?><emails><email><OPFMessageCopySubject>ok &amp; fine</OPFMessageCopySubject>'
            b'<OPFMessageCopyBody>body</OPFMessageCopyBody></email></emails>')
    bad = (b'<?xml version="1.0"?><emails><email><OPFMessageCopySubject>bad \x01 R&D</OPFMessageCopySubject>'
           b'<OPFMessageCopyBody>OLMWORD</OPFMessageCopyBody></email></emails>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Accounts/a@x/com.microsoft.__Messages/Inbox/message_00001.xml", good)
        z.writestr("Accounts/a@x/com.microsoft.__Messages/Inbox/message_00002.xml", bad)
    s = kids(buf.getvalue(), "x.olm", "olm")
    rec = s.item_meta["mail_reconciliation"]
    assert rec["expected"] == 2 and rec["extracted"] == 2 and s.item_meta["olm_messages"] == 2
    assert any(b"OLMWORD" in base64.b64decode(c["data"].split(b"\r\n\r\n")[-1].strip() or b"") or
               b"OLMWORD" in c["data"] for c in s.children)


def _need_pff():
    try:
        import pypff  # noqa: F401
    except ImportError:
        pytest.skip("libpff-python not installed")


def test_pst_embedded_items_and_reconciliation():
    _need_pff()
    data = open(os.path.join(PSTDIR, "dist-list.pst"), "rb").read()
    s = kids(data, "dist-list.pst", "pst")
    rec = s.item_meta["mail_reconciliation"]
    assert rec["expected"] == rec["extracted"] == 4 and rec["status"] == "complete"
    emb = [c for c in s.children if "(attachments)/" in c["member"] and c["member"].endswith(".eml")]
    assert len(emb) == 2
    _, a = run(emb[0]["data"], "x.eml")
    assert "This is the appointment at 9" in a.text and a.meta["header_source"] == "properties"


def test_pst_corpus_bodies_become_emails():
    _need_pff()
    p = os.path.join(CORPUS, "mail", "testPST_variousBodyTypes.pst")
    if not os.path.exists(p):
        pytest.skip("corpus file missing")
    s = kids(open(p, "rb").read(), "v.pst", "pst")
    for c in s.children:
        ti, a = run(c["data"], c["name"])
        assert ti.category == "Email" and a.email is not None, c["name"]


# ====================================================================== sniff + viewer + licences
def test_sniff_mail_kinds_and_viewer(cert):
    from analyser.features.viewer_render.mail import render_eml
    data = eml("X-MS-Exchange-Organization-MessageDirectionality: Originating\nFrom: a@x.com\nTo: b@x.com\n"
               "Subject: long header names\nMessage-ID: <q@x>", "body")
    ti, a = run(data, "0001 item.eml")
    assert ti.ext == "eml" and a.email["subject"] == "long header names"
    ti, _ = run(data, "noext")
    assert ti.category == "Email"
    p = render_eml(b"From: a@x.com\r\nSubject: v\r\nContent-Type: text/html\r\n\r\n<p>Hi <img src='http://x/t.gif'></p>")
    assert p["blocked_count"] >= 1 and "Hi" in p["html"]


def test_no_gpl_mail_dependency():
    req = open(os.path.join(ROOT, "..", "requirements.txt"), encoding="utf-8").read().lower()
    assert "extract-msg" not in req and "extract_msg" not in req and "tnefparse" not in req
    import ast
    base = os.path.join(ROOT, "..", "analyser")
    for dp, _dn, fns in os.walk(base):
        for fn in fns:
            if fn.endswith(".py"):
                src = open(os.path.join(dp, fn), encoding="utf-8").read()
                for node in ast.walk(ast.parse(src)):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        names = [n.name for n in node.names] + [getattr(node, "module", "") or ""]
                        assert not any(n.startswith(("extract_msg", "RTFDE", "tnefparse")) for n in names), fn
