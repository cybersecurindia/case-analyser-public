"""Generate the synthetic / derived part of the format corpus (tests/corpus/files/synthetic/**).

Used where no permissively licensed real-world sample is reachable. Every file written here is recorded in
tests/corpus/manifest.json with source "synthetic" (made from scratch by this script) or "derived" (made by
transforming a corpus file that has its own upstream source and licence).

    python tests/corpus/make_synthetic.py            # (re)write files/synthetic/** and refresh manifest.json

Crypto material (S/MIME certificate, PGP key) is generated fresh on each run, so signed/encrypted samples get new
hashes when regenerated; the committed bytes are the reference (sha256 in manifest.json). Needs: openssl, gpg,
optionally LibreOffice (soffice) for the template conversions; anything missing is skipped with a warning.
"""
from __future__ import annotations

import email.utils
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from email.message import EmailMessage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.path.join(HERE, "files")
SYN = os.path.join(FILES, "synthetic")
T0 = 1_700_000_000          # fixed timestamps keep the generated text stable

made: list[dict] = []


def put(rel: str, data: bytes, fmt: str, kind: str = "synthetic", note: str = "", derived_from: str = ""):
    path = os.path.join(SYN, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    made.append({"path": "files/synthetic/" + rel.replace(os.sep, "/"), "format": fmt, "source": kind,
                 "licence": "CC0-1.0" if kind == "synthetic" else "see derived_from",
                 "derived_from": derived_from, "note": note})


def date(i: int = 0) -> str:
    return email.utils.formatdate(T0 + i * 3600, localtime=False)


def basic_msg(i: int, subj: str, body: str, frm="Asha Rao <asha.rao@example.org>",
              to="Vikram Singh <vikram@example.net>", extra: dict | None = None) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = frm, to, subj, date(i)
    m["Message-ID"] = f"<syn{i}.{abs(hash(subj)) % 10**8}@example.org>"
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(body)
    return m


# ------------------------------------------------------------------ text-ish documents
def docs():
    hi = "हिन्दी पाठ: खाता संख्या 1234 और भुगतान ₹50,000"
    en = "Invoice INV-2023-117 for Baltic Rotor Ltd, amount GBP 14,820.00"
    put("docs/utf16le_bom.txt", "\ufeff".encode("utf-16-le") + f"{en}\n{hi}\n".encode("utf-16-le"), "TXT (UTF-16LE BOM)")
    put("docs/utf16be_bom.txt", "\ufeff".encode("utf-16-be") + f"{en}\n{hi}\n".encode("utf-16-be"), "TXT (UTF-16BE BOM)")
    put("docs/utf16le_nobom.txt", f"{en}\r\n{en}\r\n".encode("utf-16-le"), "TXT (UTF-16LE, no BOM)")
    put("docs/hindi_utf8.txt", f"{hi}\n{en}\n".encode("utf-8"), "TXT (UTF-8 Devanagari)")
    put("docs/cyrillic_cp1251.txt", "Счёт-фактура № 42 от поставщика ООО Ромашка, сумма 15 000 руб.\n".encode("cp1251"),
        "TXT (Windows-1251)")
    put("docs/japanese_sjis.txt", "請求書番号 INV-117 株式会社サンプル 合計金額 ¥120,000\n".encode("shift_jis"),
        "TXT (Shift_JIS)")
    put("docs/ledger.tsv", b"date\tpayee\tamount\n2023-11-14\tBaltic Rotor\t14820.00\n2023-11-15\tOrwell Ltd\t220.50\n",
        "TSV")
    put("docs/ledger_semicolon.csv", "Datum;Empfänger;Betrag\n14.11.2023;Baltic Rotor;14.820,00\n".encode("cp1252"),
        "CSV (semicolon, Windows-1252)")
    put("docs/paper.tex", rb"""\documentclass{article}
\title{Shipment Analysis}\author{DC Test}
\begin{document}\maketitle
\section{Summary} Container MSKU 1234565 left Mundra on 14 Nov 2023. Contact: vikram@example.net.
\end{document}
""", "LaTeX")
    put("docs/notes.rst", b"Shipment notes\n==============\n\n* Container MSKU 1234565\n* Paid via IBAN GB33BUKB20201555555555\n",
        "reStructuredText")
    put("docs/config.yaml", b"case: shipment\nsuspects:\n  - name: Vikram Singh\n    phone: '+91 98765 43210'\n", "YAML")
    put("docs/page.xhtml", b'<?xml version="1.0" encoding="UTF-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml">'
        b"<head><title>Order page</title></head><body><h1>Order 117</h1><p>Ship to Mundra.</p></body></html>\n", "XHTML")
    put("docs/legacy_page.htm", "<html><head><meta charset=windows-1252><title>Ältere Seite</title></head>"
        "<body><p>Preis: 120 € — bezahlt</p></body></html>".encode("cp1252"), "HTML (Windows-1252)")
    put("docs/single_page.mht", b"""From: <Saved by Windows Internet Explorer 8>
Subject: Order page
Date: Tue, 14 Nov 2023 10:00:00 +0000
MIME-Version: 1.0
Content-Type: multipart/related; type="text/html"; boundary="----=_NextPart_000"

------=_NextPart_000
Content-Type: text/html; charset="utf-8"
Content-Transfer-Encoding: quoted-printable
Content-Location: http://shop.example/order/117

<html><body><h1>Order 117</h1><p>Paid GBP 14,820 to Baltic Rotor.</p><img src=3D"logo.png"></body></html>

------=_NextPart_000
Content-Type: image/png
Content-Transfer-Encoding: base64
Content-Location: http://shop.example/order/logo.png

iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==

------=_NextPart_000--
""".replace(b"\n", b"\r\n"), "MHT (web archive)")
    # password-protected PDF (user password 'secret')
    try:
        from reportlab.pdfgen import canvas
        from pypdf import PdfReader, PdfWriter
        b = io.BytesIO()
        c = canvas.Canvas(b)
        c.drawString(72, 720, "CONFIDENTIAL: transfer GBP 14,820 to Baltic Rotor")
        c.save()
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(b.getvalue())))
        w.encrypt(user_password="secret", owner_password="owner", algorithm="AES-256")
        o = io.BytesIO()
        w.write(o)
        put("docs/encrypted_userpw_secret.pdf", o.getvalue(), "PDF (AES-256, user password 'secret')")
    except Exception as e:      # noqa: BLE001
        print("skip encrypted pdf:", e)
    libreoffice_templates()


def libreoffice_templates():
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        print("skip LibreOffice conversions: soffice not found")
        return
    src = os.path.join(FILES, "word", "testOpenOffice2.odt")
    jobs = [("word/testOpenOffice2.odt", "ott", "OTT (ODF text template)"),
            ("sheet/testODSMacro.ods", "ots", "OTS (ODF spreadsheet template)"),
            ("slides/testODPMacro.odp", "otp", "OTP (ODF presentation template)"),
            ("word/testWORD.docx", "uot", "UOT (Uniform Office Format text)")]
    with tempfile.TemporaryDirectory() as td:
        for rel, ext, fmt in jobs:
            src = os.path.join(FILES, rel)
            if not os.path.exists(src):
                continue
            try:
                subprocess.run([soffice, f"-env:UserInstallation=file://{td}/profile", "--headless", "--convert-to", ext,
                                "--outdir", td, src], check=True, capture_output=True, timeout=180)
                out = os.path.join(td, os.path.splitext(os.path.basename(src))[0] + "." + ext)
                with open(out, "rb") as f:
                    put(f"docs/{os.path.splitext(os.path.basename(src))[0]}.{ext}", f.read(), fmt, "derived",
                        "converted with LibreOffice", rel)
            except Exception as e:      # noqa: BLE001
                print(f"skip {ext}: {e}")


# ------------------------------------------------------------------ mail
def run(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, **kw)


def smime():
    if not shutil.which("openssl"):
        print("skip S/MIME: openssl not found")
        return
    with tempfile.TemporaryDirectory() as td:
        key, crt = os.path.join(td, "k.pem"), os.path.join(td, "c.pem")
        run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "3650",
             "-subj", "/CN=Asha Rao/emailAddress=asha.rao@example.org"])
        body = os.path.join(td, "body.txt")
        with open(body, "wb") as f:
            f.write(b"Content-Type: text/plain; charset=utf-8\r\n\r\nThe container MSKU 1234565 leaves Mundra on Friday.\r\n")
        hdr = (f"From: Asha Rao <asha.rao@example.org>\r\nTo: Vikram Singh <vikram@example.net>\r\nDate: {date(1)}\r\n"
               f"Message-ID: <smime1@example.org>\r\n").encode()
        for name, args, fmt in (
                ("smime_signed_detached.eml", ["-sign", "-signer", crt, "-inkey", key], "EML S/MIME multipart/signed"),
                ("smime_signed_opaque.eml", ["-sign", "-nodetach", "-signer", crt, "-inkey", key],
                 "EML S/MIME opaque signed (application/pkcs7-mime)"),
                ("smime_encrypted.eml", ["-encrypt", "-aes256", crt], "EML S/MIME encrypted (enveloped-data)")):
            out = run(["openssl", "smime", "-in", body, "-subject", f"S/MIME test: {name}", *args]).stdout
            put(f"mail/{name}", hdr + out.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"), fmt)
        # bare .p7m file (what Outlook saves as smime.p7m attachment)
        out = run(["openssl", "smime", "-sign", "-nodetach", "-signer", crt, "-inkey", key, "-in", body,
                   "-outform", "DER"]).stdout
        put("mail/smime.p7m", out, "P7M (S/MIME signed-data, DER)")


def pgp():
    if not shutil.which("gpg"):
        print("skip PGP: gpg not found")
        return
    with tempfile.TemporaryDirectory() as home:
        g = ["gpg", "--homedir", home, "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", ""]
        run(g + ["--quick-gen-key", "Asha Rao <asha.rao@example.org>", "rsa2048", "sign,encrypt", "never"])
        inner = b"Content-Type: text/plain; charset=utf-8\r\n\r\nMeet at the Mundra yard, gate 4, 22:00.\r\n"
        sig = run(g + ["--armor", "--detach-sign", "--digest-algo", "SHA256"], input=inner).stdout
        enc = run(g + ["--armor", "--encrypt", "--trust-model", "always", "-r", "asha.rao@example.org"], input=inner).stdout
        clr = run(g + ["--clearsign"], input=b"Inline PGP: payment 14,820 confirmed.\n").stdout
        hdr = (f"From: Asha Rao <asha.rao@example.org>\r\nTo: Vikram Singh <vikram@example.net>\r\nDate: {date(2)}\r\n"
               "MIME-Version: 1.0\r\n").encode()
        b = b"pgpb0undary"
        signed = (hdr + b"Subject: PGP/MIME signed\r\nMessage-ID: <pgp1@example.org>\r\nContent-Type: multipart/signed; "
                  b'micalg=pgp-sha256; protocol="application/pgp-signature"; boundary="' + b + b'"\r\n\r\n--' + b +
                  b"\r\n" + inner + b"\r\n--" + b + b"\r\nContent-Type: application/pgp-signature; name=\"signature.asc\""
                  b"\r\n\r\n" + sig + b"\r\n--" + b + b"--\r\n")
        put("mail/pgp_mime_signed.eml", signed, "EML PGP/MIME signed")
        encm = (hdr + b"Subject: PGP/MIME encrypted\r\nMessage-ID: <pgp2@example.org>\r\nContent-Type: multipart/encrypted; "
                b'protocol="application/pgp-encrypted"; boundary="' + b + b'"\r\n\r\n--' + b +
                b"\r\nContent-Type: application/pgp-encrypted\r\n\r\nVersion: 1\r\n\r\n--" + b +
                b"\r\nContent-Type: application/octet-stream; name=\"encrypted.asc\"\r\n\r\n" + enc + b"\r\n--" + b + b"--\r\n")
        put("mail/pgp_mime_encrypted.eml", encm, "EML PGP/MIME encrypted")
        put("mail/pgp_inline_clearsigned.eml", hdr + b"Subject: inline PGP\r\nMessage-ID: <pgp3@example.org>\r\n"
            b"Content-Type: text/plain\r\n\r\n" + clr, "EML inline PGP (clearsigned)")


def calendars():
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Microsoft Corporation//Outlook 16.0 MIMEDIR//EN\r\nMETHOD:REQUEST\r\n"
           "BEGIN:VEVENT\r\nUID:040000008200E00074C5B7101A82E008000000001\r\nDTSTAMP:20231114T100000Z\r\n"
           "DTSTART:20231117T163000Z\r\nDTEND:20231117T173000Z\r\nSUMMARY:Handover at Mundra gate 4\r\n"
           "LOCATION:Mundra Port\r\nORGANIZER;CN=Asha Rao:mailto:asha.rao@example.org\r\n"
           "ATTENDEE;CN=Vikram Singh;RSVP=TRUE:mailto:vikram@example.net\r\nDESCRIPTION:Bring the bill of lading.\r\n"
           "END:VEVENT\r\nEND:VCALENDAR\r\n")
    put("mail/meeting.ics", ics.encode(), "ICS (iCalendar invite)")
    m = MIMEMultipart("alternative")
    m["From"], m["To"], m["Subject"], m["Date"] = "Asha Rao <asha.rao@example.org>", "vikram@example.net", \
        "Invitation: Handover at Mundra gate 4", date(3)
    m["Message-ID"] = "<invite1@example.org>"
    m.attach(MIMEText("You have been invited: Handover at Mundra gate 4, 17 Nov 2023 16:30 UTC.", "plain"))
    m.attach(MIMEText(ics, "calendar", "utf-8"))
    m.get_payload()[1].set_param("method", "REQUEST")
    put("mail/meeting_request.eml", m.as_bytes(), "EML calendar invite (text/calendar REQUEST)")
    vcf = ("BEGIN:VCARD\r\nVERSION:2.1\r\nN:Singh;Vikram\r\nFN:Vikram Singh\r\nTEL;CELL:+91 98765 43210\r\n"
           "EMAIL;INTERNET:vikram@example.net\r\nEND:VCARD\r\n"
           "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Rao;Asha;;;\r\nFN:Asha Rao\r\nORG:Baltic Rotor Ltd\r\n"
           "TEL;TYPE=WORK,VOICE:+44 20 7946 0958\r\nEMAIL;TYPE=INTERNET:asha.rao@example.org\r\n"
           "ADR;TYPE=WORK:;;1 Dock Road;London;;E16 2QU;UK\r\nEND:VCARD\r\n"
           "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:राहुल शर्मा\r\nTEL;VALUE=uri;TYPE=cell:tel:+91-22-5555-0100\r\n"
           "EMAIL:rahul@example.in\r\nEND:VCARD\r\n")
    put("mail/contacts.vcf", vcf.encode("utf-8"), "VCF (vCard 2.1/3.0/4.0)")


def mboxes():
    msgs = [basic_msg(i, s, b) for i, (s, b) in enumerate([
        ("Shipment schedule", "From the yard: the container leaves Friday.\n>From here on, use the new number."),
        ("Re: Shipment schedule", "Confirmed. Payment of GBP 14,820 sent."),
        ("Invoice 117", "Please find the invoice details below.\nFrom now on bill Baltic Rotor."),
    ])]

    def mbox(variant: str) -> bytes:
        out = []
        for i, m in enumerate(msgs):
            raw = m.as_bytes().replace(b"\r\n", b"\n")
            hdr, _, body = raw.partition(b"\n\n")
            lines = body.split(b"\n")
            if variant in ("mboxo", "mboxrd", "takeout", "eudora", "tb"):
                lines = [(b">" + ln) if (ln.startswith(b"From ") or (variant == "mboxrd" and ln.lstrip(b">").startswith(b"From ")))
                         else ln for ln in lines]
            body = b"\n".join(lines)
            if variant == "mboxcl2":
                hdr += b"\nContent-Length: %d" % len(body)
            if variant == "takeout":
                hdr = (b"X-GM-THRID: 17834%05d\nX-Gmail-Labels: Inbox,Important,Opened,Category Personal\n" % i) + hdr
            if variant == "tb":
                hdr = b"X-Mozilla-Status: 0001\nX-Mozilla-Status2: 00000000\nX-Mozilla-Keys:\n" + hdr
            sep = (b"From ???@??? " if variant == "eudora" else b"From asha.rao@example.org ") + \
                time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(T0 + i * 3600)).encode()
            out.append(sep + b"\n" + hdr + b"\n\n" + body + b"\n")
        data = b"\n".join(out)
        return data.replace(b"\n", b"\r\n") if variant in ("crlf", "eudora") else data

    put("mail/mboxo.mbox", mbox("mboxo"), "MBOX (mboxo)")
    put("mail/mboxrd.mbox", mbox("mboxrd"), "MBOX (mboxrd)")
    put("mail/mboxcl2.mbox", mbox("mboxcl2"), "MBOX (mboxcl2, Content-Length)")
    put("mail/crlf_windows.mbx", mbox("crlf"), "MBOX (CRLF, .mbx extension)")
    put("mail/Takeout/Mail/All mail Including Spam and Trash.mbox", mbox("takeout"), "Google Takeout MBOX")
    # Thunderbird profile: extension-less mbox files + .msf (Mork) summaries + .sbd subfolders
    tb = "mail/thunderbird_profile/Mail/Local Folders/"
    put(tb + "Inbox", mbox("tb"), "Thunderbird mbox (no extension)")
    mork = b"// <!-- <mdb:mork:z v=\"1.4\"/> -->\n< <(a=c)> // (f=iso-8859-1)\n  (B8=subject)(B9=sender)>\n" \
           b"<(80=Shipment schedule)(81=asha.rao@example.org)>\n{1:^80 {(k^BF:c)(s=9)} [1(^B8^80)(^B9^81)]}\n"
    put(tb + "Inbox.msf", mork, "Thunderbird Mork summary (.msf)")
    put(tb + "Inbox.sbd/Archive", mbox("tb").split(b"\n\nFrom ")[0] + b"\n", "Thunderbird subfolder mbox")
    put(tb + "Inbox.sbd/Archive.msf", mork, "Thunderbird Mork summary (.msf)")
    # Eudora: <mailbox>.mbx + binary .toc
    put("mail/eudora/In.mbx", mbox("eudora"), "Eudora MBX")
    toc = bytearray(104)
    toc[0:8] = b"7.1\x00\x00\x00\x00\x00"
    toc[8:40] = b"In".ljust(32, b"\x00")
    for i, m in enumerate(msgs):
        rec = bytearray(218)
        struct.pack_into("<II", rec, 0, i * 300, 300)
        rec[64:64 + 32] = m["From"].encode()[:32].ljust(32, b"\0")
        rec[96:96 + 64] = m["Subject"].encode()[:64].ljust(64, b"\0")
        toc += rec
    put("mail/eudora/In.toc", bytes(toc), "Eudora TOC (index)", note="synthetic layout approximating Eudora 7 .toc")
    # Maildir (tmp/ is normally empty and cannot be stored in git)
    for i, m in enumerate(msgs):
        sub = "cur" if i else "new"
        flag = "!2,S" if sub == "cur" else ""   # ":" is illegal on Windows; "!" is the common substitute
        put(f"mail/Maildir/{sub}/{T0 + i}.M{i}P100.host{flag}", m.as_bytes(), "Maildir message (no extension)")
    put("mail/Maildir/.Sent/cur/1700009999.M9P100.host!2,S", msgs[1].as_bytes(), "Maildir++ subfolder message")


def archives_mail():
    # Zimbra REST export (?fmt=tgz): folder tree of <id>-<subject>.eml + .meta JSON
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for i, (fold, s) in enumerate([("Inbox", "Shipment schedule"), ("Sent", "Re: Shipment schedule")]):
            m = basic_msg(10 + i, s, f"Zimbra export message {i}: container MSKU 1234565.")
            for name, data in ((f"{fold}/{257 + i}-{s.replace(':', '')}.eml", m.as_bytes()),
                               (f"{fold}/{257 + i}-{s.replace(':', '')}.eml.meta",
                                json.dumps({"id": 257 + i, "folder": fold, "flags": "s", "tags": ""}).encode())):
                ti = tarfile.TarInfo(name)
                ti.size, ti.mtime = len(data), T0
                t.addfile(ti, io.BytesIO(data))
    put("mail/zimbra_export.tgz", b.getvalue(), "Zimbra mailbox export (tgz)")
    # Outlook for Mac OLM: zip of XML messages
    z = io.BytesIO()
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<emails><email>
<OPFMessageCopySubject xml:space="preserve">OLM: Shipment schedule</OPFMessageCopySubject>
<OPFMessageCopySentTime>2023-11-14T22:13:20</OPFMessageCopySentTime>
<OPFMessageCopyFromAddresses><emailAddress OPFContactEmailAddressAddress="asha.rao@example.org" OPFContactEmailAddressName="Asha Rao"/></OPFMessageCopyFromAddresses>
<OPFMessageCopyToAddresses><emailAddress OPFContactEmailAddressAddress="vikram@example.net" OPFContactEmailAddressName="Vikram Singh"/></OPFMessageCopyToAddresses>
<OPFMessageCopyMessageID>&lt;olm1@example.org&gt;</OPFMessageCopyMessageID>
<OPFMessageCopyBody xml:space="preserve">The container MSKU 1234565 leaves Mundra on Friday.</OPFMessageCopyBody>
<OPFMessageCopyAttachmentList><messageAttachment OPFAttachmentName="invoice.txt" OPFAttachmentURL="Accounts/asha.rao@example.org/com.microsoft.__Attachments/invoice.txt"/></OPFMessageCopyAttachmentList>
</email></emails>
"""
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Categories.xml", '<?xml version="1.0"?><categories/>')
        zf.writestr("Accounts/asha.rao@example.org/com.microsoft.__Messages/Inbox/message_00000.xml", xml)
        zf.writestr("Accounts/asha.rao@example.org/com.microsoft.__Attachments/invoice.txt", "Invoice 117 GBP 14,820")
    put("mail/outlook_mac.olm", z.getvalue(), "OLM (Outlook for Mac)", note="synthetic approximation of the OLM layout")
    # Outlook 'Save as MHT' of an email
    put("mail/saved_email.mht", b"""MIME-Version: 1.0
Content-Type: multipart/related; boundary="----=_NextPart_01"; type="text/html"
Subject: Shipment schedule
From: Asha Rao <asha.rao@example.org>
To: vikram@example.net
Date: Tue, 14 Nov 2023 22:13:20 +0000

------=_NextPart_01
Content-Type: text/html; charset="us-ascii"
Content-Transfer-Encoding: 7bit

<html><body><table><tr><td><b>From:</b></td><td>Asha Rao</td></tr><tr><td><b>Subject:</b></td><td>Shipment schedule</td></tr></table>
<p>The container leaves Mundra on Friday.</p></body></html>
------=_NextPart_01--
""".replace(b"\n", b"\r\n"), "MHT (email saved as web archive)")
    # winmail.dat delivered inside an EML (application/ms-tnef)
    tnef = os.path.join(FILES, "mail", "winmail-sample1.dat")
    if os.path.exists(tnef):
        m = MIMEMultipart()
        m["From"], m["To"], m["Subject"], m["Date"] = "Asha Rao <asha.rao@example.org>", "vikram@example.net", \
            "TNEF inside", date(4)
        m["Message-ID"] = "<tnef1@example.org>"
        m.attach(MIMEText("See attached (rich text from Outlook).", "plain"))
        with open(tnef, "rb") as f:
            a = MIMEApplication(f.read(), "ms-tnef", name="winmail.dat")
        a.add_header("Content-Disposition", "attachment", filename="winmail.dat")
        m.attach(a)
        put("mail/eml_with_winmail_dat.eml", m.as_bytes(), "EML with TNEF (winmail.dat) attachment", "derived",
            derived_from="files/mail/winmail-sample1.dat")
    # Outlook template (.oft is an MSG compound file saved as template)
    msg = os.path.join(FILES, "mail", "example_received_unicode.msg")
    if os.path.exists(msg):
        with open(msg, "rb") as f:
            put("mail/template.oft", f.read(), "OFT (Outlook template; MSG bytes)", "derived",
                note="byte copy of an MSG saved with .oft extension", derived_from="files/mail/example_received_unicode.msg")
    # OST: Unicode PST with wMagicClient 'SO' (offline store); header CRC recomputed
    pst = os.path.join(FILES, "mail", "testPST_variousBodyTypes.pst")
    if os.path.exists(pst):
        with open(pst, "rb") as f:
            d = bytearray(f.read())
        d[8:10] = b"SO"
        struct.pack_into("<I", d, 4, pst_crc(bytes(d[8:8 + 471])))
        put("mail/offline_store.ost", bytes(d), "OST (offline store)", "derived",
            note="Unicode PST with client magic patched to 'SO' and header CRC recomputed",
            derived_from="files/mail/testPST_variousBodyTypes.pst")


def pst_crc(b: bytes) -> int:
    tbl = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        tbl.append(c)
    c = 0
    for x in b:
        c = tbl[(c ^ x) & 0xFF] ^ (c >> 8)
    return c


def main():
    if os.path.isdir(SYN):
        shutil.rmtree(SYN)
    docs()
    smime()
    pgp()
    calendars()
    mboxes()
    archives_mail()
    for e in made:
        with open(os.path.join(HERE, e["path"]), "rb") as f:
            data = f.read()
        e["sha256"], e["size"] = hashlib.sha256(data).hexdigest(), len(data)
    with open(os.path.join(HERE, "sources_synthetic.json"), "w", encoding="utf-8") as f:
        json.dump(made, f, indent=1, ensure_ascii=False)
    print(f"wrote {len(made)} synthetic/derived files")
    if "--no-manifest" not in sys.argv:
        sys.path.insert(0, HERE)
        import build_manifest
        build_manifest.main()


if __name__ == "__main__":
    main()
