"""E-mail extraction: RFC822 .eml / Apple .emlx (stdlib), Outlook .msg (extract_msg).

Also helpers used by container expansion: compose_eml() (synthesise an RFC 822
message from parts, used for PST/OST and OLM items) and olm_messages()
(Outlook for Mac .olm message XML -> header/body/attachment dicts).
"""
from __future__ import annotations

import email
import hashlib
import json
import logging
import re
from email.header import decode_header, make_header
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from typing import Optional

from .textutil import decode_bytes, iso, tidy, to_epoch

logging.getLogger("extract_msg").setLevel(logging.ERROR)
logging.getLogger("olefile").setLevel(logging.ERROR)


def dec_header(v) -> str:
    if v is None:
        return ""
    try:
        return str(make_header(decode_header(str(v)))).strip()
    except Exception:
        return str(v).strip()


def _addrs(values) -> list[tuple[str, str]]:
    out = []
    try:
        for name, addr in getaddresses([v for v in values if v]):
            addr = (addr or "").strip().strip("<>").lower()
            if addr:
                out.append((dec_header(name), addr))
    except Exception:
        pass
    return out


def _ids(v: str) -> list[str]:
    return re.findall(r"<[^<>\s]+>", v or "")


def html_to_text(html: str) -> tuple[str, Optional[str]]:
    try:
        from bs4 import BeautifulSoup
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")
        for t in soup(["script", "style", "noscript", "template"]):
            t.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else None
        return tidy(soup.get_text("\n")), title
    except Exception:
        return tidy(re.sub(r"<[^>]+>", " ", html)), None


def msg_hash(message_id: Optional[str], from_addr: str, to: list, subject: str, sent_at, body: str) -> str:
    if message_id:
        basis = "mid:" + message_id.strip().strip("<>").lower()
    else:
        norm = lambda s: " ".join((s or "").lower().split())  # noqa: E731
        basis = "|".join(["hdr", norm(from_addr), ",".join(sorted(to)), norm(subject),
                          str(int(sent_at)) if sent_at else "", norm(body[:2000])])
    return hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()


def header_block(from_name, from_addr, to, cc, bcc, sent_at, subject) -> str:
    def fmt(lst):
        return ", ".join(f"{n} <{a}>" if n else a for n, a in lst)
    lines = [f"From: {from_name + ' <' + from_addr + '>' if from_name else from_addr}"]
    if to:
        lines.append(f"To: {fmt(to)}")
    if cc:
        lines.append(f"Cc: {fmt(cc)}")
    if bcc:
        lines.append(f"Bcc: {fmt(bcc)}")
    if sent_at:
        lines.append(f"Date: {iso(sent_at)}")
    lines.append(f"Subject: {subject}")
    return "\n".join(lines)


def _payload_text(part) -> str:
    try:
        raw = part.get_payload(decode=True)
    except Exception:
        raw = None
    if raw is None:
        p = part.get_payload()
        return p if isinstance(p, str) else ""
    cs = part.get_content_charset()
    if cs:
        try:
            return raw.decode(cs, "replace")
        except LookupError:
            pass
    return decode_bytes(raw)[0]


def _build(res: dict, message_id, in_reply_to, refs, subject, from_name, from_addr, to, cc, bcc, sent_at,
           body, att_names, extra_headers: dict) -> dict:
    email_row = {
        "message_id": message_id or None,
        "in_reply_to": in_reply_to or None,
        "refs": refs or None,
        "subject": subject or None,
        "from_addr": from_addr or None,
        "from_name": from_name or None,
        "to_addrs": json.dumps([a for _, a in to]),
        "cc_addrs": json.dumps([a for _, a in cc]),
        "bcc_addrs": json.dumps([a for _, a in bcc]),
        "sent_at": sent_at,
        "attachment_count": len(att_names),
        "msg_hash": msg_hash(message_id, from_addr, [a for _, a in to + cc], subject, sent_at, body),
    }
    text = header_block(from_name, from_addr, to, cc, bcc, sent_at, subject)
    if att_names:
        text += "\nAttachments: " + ", ".join(att_names)
    text += "\n\n" + body
    meta = {"subject": subject, "from": from_addr, "to": [a for _, a in to], "cc": [a for _, a in cc],
            "attachments": att_names[:200], "headers": extra_headers}
    if sent_at:
        meta["sent"] = iso(sent_at)
    comms = []
    if from_addr:
        for _, a in to + cc + bcc:
            if a != from_addr:
                comms.append({"channel": "email", "sender": from_addr, "recipient": a, "ts": sent_at,
                              "artifact_index": None})
    persons = []
    for n, a in [(from_name, from_addr)] + to + cc:
        if n and "@" not in n and len(n) < 80:
            persons.append(("person", " ".join(n.split()), n))
    res.update(text=text, meta=meta, email=email_row, comms=comms, doc_time=sent_at, persons=persons)
    return res


_EMLX_LEN = re.compile(rb"^\s*(\d{1,12})[ \t]*\r?\n")


def strip_emlx(data: bytes) -> bytes:
    """Apple Mail .emlx: '<byte count>\\n' + RFC 822 message + XML plist. Returns the message."""
    m = _EMLX_LEN.match(data[:32])
    if not m:
        return data
    n = int(m.group(1))
    body = data[m.end():]
    if 0 < n <= len(body) + 2:
        return body[:n]
    return body


def parse_eml_bytes(data: bytes, want_email: bool = True) -> dict:
    data = strip_emlx(data)
    msg = email.message_from_bytes(data)
    subject = dec_header(msg.get("Subject"))
    fn, fa = parseaddr(dec_header(msg.get("From")) if msg.get("From") else "")
    if not fa and msg.get("From"):
        lst = _addrs([str(msg.get("From"))])
        if lst:
            fn, fa = lst[0]
    if fa and "@" not in fa:
        # display name only (e.g. Exchange sender without SMTP address)
        fn, fa = (fn or dec_header(msg.get("From")).strip().strip('"')), ""
    from_name, from_addr = dec_header(fn), (fa or "").strip("<>").lower()
    to = _addrs(msg.get_all("To") or [])
    cc = _addrs(msg.get_all("Cc") or [])
    bcc = _addrs(msg.get_all("Bcc") or [])
    sent_at = None
    if msg.get("Date"):
        try:
            sent_at = to_epoch(parsedate_to_datetime(str(msg.get("Date"))))
        except Exception:
            sent_at = None
    mid = (_ids(str(msg.get("Message-ID") or "")) or [None])[0]
    irt = (_ids(str(msg.get("In-Reply-To") or "")) or [None])[0]
    refs = " ".join(_ids(str(msg.get("References") or ""))) or None

    plain, html, att_names = None, None, []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disp = (part.get("Content-Disposition") or "").lower()
        fname = part.get_filename()
        if fname or "attachment" in disp:
            att_names.append(dec_header(fname) or "(unnamed)")
            continue
        if ctype == "text/plain" and plain is None:
            plain = _payload_text(part)
        elif ctype == "text/html" and html is None:
            html = _payload_text(part)
        elif ctype in ("message/rfc822",):
            att_names.append("(attached message)")
    body = ""
    title = None
    if plain and plain.strip():
        body = tidy(plain)
    elif html:
        body, title = html_to_text(html)
    extra = {}
    for h in ("X-Mailer", "User-Agent", "X-Originating-IP", "Return-Path", "Reply-To", "Organization",
              "X-Outlook-Folder", "X-Outlook-Message-Class", "X-Analyser-Source", "X-Analyser-Note"):
        if msg.get(h):
            extra[h] = dec_header(msg.get(h))[:500]
    recv = msg.get_all("Received") or []
    if recv:
        extra["Received"] = [" ".join(str(r).split())[:300] for r in recv[:20]]
    res: dict = {}
    _build(res, mid, irt, refs, subject, from_name, from_addr, to, cc, bcc, sent_at, body, att_names, extra)
    if title:
        res["meta"]["title"] = title
    if not want_email:
        res["email"] = None
        res["comms"] = []
    return res


def _msg_addrs(s) -> list[tuple[str, str]]:
    if not s:
        return []
    parts = re.split(r"[;\n]", str(s))
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        lst = _addrs([p])
        if lst:
            out.extend(lst)
        else:
            out.append(("", p.lower()))
    return out


def parse_msg_bytes(data: bytes) -> dict:
    import extract_msg
    m = extract_msg.openMsg(data, delayAttachments=True)
    try:
        subject = (getattr(m, "subject", None) or "").strip()
        sender = getattr(m, "sender", None) or ""
        lst = _addrs([sender]) if sender else []
        from_name, from_addr = lst[0] if lst else ("", "")
        if not from_addr:
            from_name = sender
        try:
            sea = m.getStringStream("__substg1.0_5D01") or m.getStringStream("__substg1.0_0C1F")
            if sea and "@" in sea and (not from_addr or "@" not in from_addr):
                from_addr = sea.strip().lower()
        except Exception:
            pass
        to = _msg_addrs(getattr(m, "to", None))
        cc = _msg_addrs(getattr(m, "cc", None))
        bcc = _msg_addrs(getattr(m, "bcc", None))
        sent_at = None
        try:
            d = m.date
            if d is not None:
                sent_at = to_epoch(d) if not isinstance(d, str) else to_epoch(parsedate_to_datetime(d))
        except Exception:
            sent_at = None
        hdr = None
        try:
            hdr = m.header
        except Exception:
            hdr = None
        mid = irt = refs = None
        if hdr is not None:
            mid = (_ids(str(hdr.get("Message-ID") or "")) or [None])[0]
            irt = (_ids(str(hdr.get("In-Reply-To") or "")) or [None])[0]
            refs = " ".join(_ids(str(hdr.get("References") or ""))) or None
        if not mid:
            try:
                mid = (_ids(getattr(m, "messageId", None) or "") or [None])[0]
            except Exception:
                mid = None
        body = ""
        try:
            body = m.body or ""
        except Exception:
            body = ""
        if not body.strip():
            try:
                hb = m.htmlBody
                if hb:
                    body = html_to_text(hb.decode("utf-8", "replace") if isinstance(hb, bytes) else hb)[0]
            except Exception:
                pass
        body = tidy(body)
        att_names = []
        try:
            for a in m.attachments:
                att_names.append(getattr(a, "longFilename", None) or getattr(a, "shortFilename", None)
                                 or getattr(a, "name", None) or "(unnamed)")
        except Exception:
            pass
        extra = {}
        try:
            extra["message_class"] = m.classType
        except Exception:
            pass
        res: dict = {}
        _build(res, mid, irt, refs, subject, from_name, from_addr, to, cc, bcc, sent_at, body, att_names, extra)
        return res
    finally:
        try:
            m.close()
        except Exception:
            pass


# ----------------------------------------------------------------- synthesis

def encode_header_value(v: str) -> str:
    from email.header import Header
    v = re.sub(r"[\r\n]+", " ", v or "").strip()
    try:
        v.encode("ascii")
        return v
    except UnicodeEncodeError:
        return Header(v, "utf-8").encode()


def format_addr(name: str, addr: str) -> str:
    from email.utils import formataddr
    name = re.sub(r"[\r\n]+", " ", name or "").strip()
    addr = re.sub(r"[\r\n\s]+", "", addr or "").strip("<>")
    if not addr:
        return encode_header_value(name)
    if not name or name.lower() == addr.lower():
        return addr
    return formataddr((name, addr), charset="utf-8")


def compose_eml(headers, plain: Optional[str], html: Optional[str], attachments=()) -> bytes:
    """Build an RFC 822 message.

    headers: list of raw header lines ("Name: value", continuation lines allowed) or (name, value) tuples.
    attachments: iterable of (filename, bytes, mime_type, content_id|None).
    """
    from email import encoders, policy
    from email.mime.base import MIMEBase
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    lines = []
    for h in headers or ():
        if isinstance(h, tuple):
            if h[1]:
                lines.append(f"{h[0]}: {encode_header_value(str(h[1]))}")
        elif h:
            lines.append(h.rstrip("\r\n"))
    parts = []
    if plain is not None:
        parts.append(MIMEText(plain.replace("\x00", ""), "plain", "utf-8"))
    if html is not None:
        parts.append(MIMEText(html.replace("\x00", ""), "html", "utf-8"))
    if not parts:
        parts.append(MIMEText("", "plain", "utf-8"))
    if len(parts) == 1:
        body = parts[0]
    else:
        # deterministic boundaries (all parts are base64, so they cannot collide): re-ingesting the
        # same mailbox yields byte-identical messages and hashes
        body = MIMEMultipart("alternative", boundary="=_CaseAnalyser_alt_8f3a")
        for x in parts:
            body.attach(x)
    atts = list(attachments or ())
    if atts:
        root = MIMEMultipart("mixed", boundary="=_CaseAnalyser_mixed_51c7")
        root.attach(body)
        for fname, data, mime, cid in atts:
            maintype, _, subtype = (mime or "application/octet-stream").lower().partition("/")
            if not subtype or not re.match(r"^[a-z0-9][\w.+-]*$", maintype + subtype) or \
                    maintype in ("multipart", "message"):
                maintype, subtype = "application", "octet-stream"
            part = MIMEBase(maintype, subtype)
            part.set_payload(bytes(data or b""))
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=("utf-8", "", fname or "attachment"))
            if cid:
                part.add_header("Content-ID", f"<{str(cid).strip('<>')}>")
            root.attach(part)
    else:
        root = body
    mime_bytes = root.as_bytes(policy=policy.compat32.clone(linesep="\r\n"))
    head = "\r\n".join(lines).encode("utf-8", "replace")
    return (head + b"\r\n" if head else b"") + mime_bytes


# ----------------------------------------------------------------- Outlook for Mac (.olm)

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _olm_addrs(el) -> list[tuple[str, str]]:
    out = []
    if el is None:
        return out
    for a in el.iter():
        addr = name = None
        for k, v in a.attrib.items():
            lk = _local(k).lower()
            if lk.endswith("emailaddressaddress") or lk == "address":
                addr = v
            elif lk.endswith("emailaddressname") or lk == "name":
                name = v
        if addr or name:
            out.append((name or "", addr or ""))
    return out


def olm_messages(xml: bytes) -> list[dict]:
    """Parse an OLM message XML file (<emails><email>...</email></emails>)."""
    import xml.etree.ElementTree as ET
    from email.utils import format_datetime
    root = ET.fromstring(xml)
    emails = [e for e in root.iter() if _local(e.tag).lower() == "email"] or [root]
    out = []
    for em in emails:
        f = {}
        for ch in em:
            f[_local(ch.tag)] = ch

        def txt(*names):
            for n in names:
                el = f.get(n)
                if el is not None and (el.text or "").strip():
                    return el.text
            return ""
        subject = txt("OPFMessageCopySubject", "OPFMessageCopyThreadTopic").strip()
        if not subject and not any(k.startswith("OPFMessageCopy") for k in f):
            continue
        frm = _olm_addrs(f.get("OPFMessageCopySenderAddress")) or _olm_addrs(f.get("OPFMessageCopyFromAddresses"))
        to = _olm_addrs(f.get("OPFMessageCopyToAddresses"))
        cc = _olm_addrs(f.get("OPFMessageCopyCCAddresses"))
        bcc = _olm_addrs(f.get("OPFMessageCopyBCCAddresses"))
        when = txt("OPFMessageCopySentTime", "OPFMessageCopyReceivedTime").strip()
        ts = None
        date_hdr = None
        if when:
            try:
                import datetime as dt
                d = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
                if d.tzinfo is None:
                    d = d.replace(tzinfo=dt.timezone.utc)
                ts = d.timestamp()
                date_hdr = format_datetime(d)
            except Exception:
                date_hdr = None
        headers = [("From", ", ".join(format_addr(n, a) for n, a in frm[:1])),
                   ("To", ", ".join(format_addr(n, a) for n, a in to)),
                   ("Cc", ", ".join(format_addr(n, a) for n, a in cc)),
                   ("Bcc", ", ".join(format_addr(n, a) for n, a in bcc)),
                   ("Date", date_hdr), ("Subject", subject),
                   ("Message-ID", txt("OPFMessageCopyMessageID").strip()),
                   ("In-Reply-To", txt("OPFMessageCopyInReplyTo").strip()),
                   ("References", txt("OPFMessageCopyReferences").strip()),
                   ("X-Analyser-Source", "OLM message")]
        body = txt("OPFMessageCopyBody")
        html = txt("OPFMessageCopyHTMLBody") or None
        plain = None
        if body:
            if html is None and re.search(r"<(html|body|div|p|br|table)\b", body[:4000], re.I):
                html = body
            else:
                plain = body
        atts = []
        al = f.get("OPFMessageCopyAttachmentList")
        if al is not None:
            for a in al.iter():
                at = {_local(k): v for k, v in a.attrib.items()}
                url = at.get("OPFAttachmentURL")
                if url:
                    atts.append({"name": at.get("OPFAttachmentName") or url.rsplit("/", 1)[-1], "url": url,
                                 "type": at.get("OPFAttachmentContentType"), "cid": at.get("OPFAttachmentContentID")})
        out.append({"headers": headers, "subject": subject, "plain": plain, "html": html, "time": ts,
                    "attachments": atts})
    return out
