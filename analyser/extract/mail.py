"""E-mail extraction: RFC 822 .eml / Apple .emlx / MHT-saved mail (mailformats.mime), Outlook .msg / .oft
(own MS-OXMSG parser, mailformats.msg), TNEF, S/MIME (.p7m) and OpenPGP objects, Eudora .toc.

Also helpers used by container expansion: compose_eml() (synthesise an RFC 822
message from parts, used for PST/OST and OLM items) and olm_messages()
(Outlook for Mac .olm message XML -> header/body/attachment dicts).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from typing import Optional

from .textutil import iso, tidy, to_epoch

logging.getLogger("olefile").setLevel(logging.ERROR)


def dec_header(v) -> str:
    from .mailformats.mime import dec_header as _d
    return _d(v)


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


def strip_emlx(data: bytes) -> bytes:
    """Apple Mail .emlx: '<byte count>\\n' + RFC 822 message + XML plist. Returns the message."""
    from .mailformats.mime import strip_emlx as _s
    return _s(data)[0]


_KEEP_HEADERS = ("X-Mailer", "User-Agent", "X-Originating-IP", "X-Originating-Email", "Return-Path", "Reply-To",
                 "Sender", "Organization", "Importance", "Priority", "X-Priority", "Sensitivity",
                 "Disposition-Notification-To", "Return-Receipt-To", "Thread-Index", "Thread-Topic",
                 "X-MS-Exchange-Organization-AuthAs", "Authentication-Results", "Received-SPF", "DKIM-Signature",
                 "X-Gmail-Labels", "X-GM-THRID", "X-Outlook-Folder", "X-Outlook-Message-Class",
                 "X-Analyser-Source", "X-Analyser-Note", "X-Analyser-Header-Source", "X-Analyser-Derived-Headers",
                 "X-Outlook-Delivery-Time", "List-Id", "Auto-Submitted", "X-Spam-Status", "X-Apparently-To")
RAW_HEADERS_MAX = 64 * 1024


def _raw_headers_text(head: bytes) -> str:
    h = head[:RAW_HEADERS_MAX]
    try:
        t = h.decode("utf-8")
    except UnicodeDecodeError:
        t = h.decode("latin-1")
    return t + ("\n[... headers truncated]" if len(head) > RAW_HEADERS_MAX else "")


def _date_of(v) -> Optional[float]:
    if not v:
        return None
    try:
        return to_epoch(parsedate_to_datetime(str(v)))
    except Exception:
        m = re.search(r"(\d{1,2} \w{3} \d{4} \d{1,2}:\d{2}(?::\d{2})?(?: [+-]\d{4})?)", str(v))
        if m:
            try:
                return to_epoch(parsedate_to_datetime(m.group(1)))
            except Exception:
                return None
    return None


def parse_eml_bytes(data: bytes, want_email: bool = True) -> dict:
    from .mailformats.mime import walk
    pm = walk(data)
    msg = pm.headers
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
    to = _addrs([dec_header(x) if "=?" in str(x) else x for x in (msg.get_all("To") or [])])
    cc = _addrs([dec_header(x) if "=?" in str(x) else x for x in (msg.get_all("Cc") or [])])
    bcc = _addrs([dec_header(x) if "=?" in str(x) else x for x in (msg.get_all("Bcc") or [])])
    sent_at = _date_of(msg.get("Date"))
    mid = (_ids(str(msg.get("Message-ID") or msg.get("Message-Id") or "")) or [None])[0]
    irt = (_ids(str(msg.get("In-Reply-To") or "")) or [None])[0]
    refs = " ".join(_ids(str(msg.get("References") or ""))) or None

    att_names = [a.name for a in pm.attachments if a.origin != "calendar" or True]
    att_names += [n for n, _ in pm.messages]
    body, title = "", None
    if pm.plain and pm.plain.strip():
        body = tidy(pm.plain)
    elif pm.html:
        body, title = html_to_text(pm.html)
    extra = {}
    for h in _KEEP_HEADERS:
        v = msg.get(h)
        if v:
            extra[h] = dec_header(v)[:500]
    recv = msg.get_all("Received") or []
    if recv:
        extra["Received"] = [" ".join(str(r).split())[:300] for r in recv[:50]]
    res: dict = {}
    _build(res, mid, irt, refs, subject, from_name, from_addr, to, cc, bcc, sent_at, body, att_names, extra)
    meta = res["meta"]
    if title:
        meta["title"] = title
    meta["raw_headers"] = _raw_headers_text(pm.header_bytes)
    hs = str(msg.get("X-Analyser-Header-Source") or "").strip()
    meta["header_source"] = hs or "transport (original message headers)"
    der = str(msg.get("X-Analyser-Derived-Headers") or "").strip()
    if der:
        meta["derived_headers"] = [x.strip() for x in der.split(",") if x.strip()]
    if pm.security:
        meta["security"] = pm.security
    if pm.events:
        meta["calendar_events"] = [dict(e.get("data") or {}, title=e.get("title")) for e in pm.events][:100]
        res["artifacts"] = pm.events
    if pm.defects:
        meta["mime_defects"] = sorted(set(pm.defects))[:50]
    if pm.charsets:
        meta["charsets"] = pm.charsets[:20]
    if pm.formats:
        meta["mail_formats"] = sorted(set(pm.formats))
    if pm.notes:
        meta["mail_notes"] = pm.notes[:50]
    if getattr(pm, "emlx", None):
        meta["emlx"] = pm.emlx
    if pm.body_source:
        meta["body_source"] = pm.body_source
    labels = msg.get("X-Gmail-Labels")
    if labels:
        meta["labels"] = [x.strip().strip('"') for x in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)',
                                                                  dec_header(labels)) if x.strip()]
        meta["label_source"] = "Google Takeout (X-Gmail-Labels)"
    if msg.get("X-GM-THRID"):
        meta["gmail_thread_id"] = str(msg.get("X-GM-THRID")).strip()
    ctype = str(msg.get("Content-Type") or "").lower()
    if "multipart/report" in ctype:
        meta["report"] = ("read receipt / disposition notification (MDN)" if "disposition-notification" in ctype
                          else "delivery status notification (DSN)" if "delivery-status" in ctype else "report")
    if msg.get("Disposition-Notification-To") or msg.get("Return-Receipt-To"):
        meta["read_receipt_requested"] = True
    # support level
    enc = [s for s in pm.security if s.get("type") == "encrypted"]
    if enc:
        meta["support_level"] = "partial"
        meta["support_note"] = ("message body is encrypted (" + ", ".join(sorted({s.get("scheme", "") for s in enc}))
                                + "): headers, recipients and key identifiers extracted; content not decrypted")
        res["status"] = ("encrypted", meta["support_note"])
        res["text"] += "\n\n[Encrypted content - not decrypted]"
    elif any(d.startswith(("MIME nesting", "invalid base64")) for d in pm.defects):
        meta["support_level"] = "partial"
        meta["support_note"] = "; ".join(sorted(set(pm.defects)))[:300]
    else:
        meta["support_level"] = "full"
    res["parsed"] = pm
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


def parse_msg_bytes(data: bytes, name: str = "") -> dict:
    """Outlook .msg / .oft (own MS-OXMSG parser, see mailformats/msg.py)."""
    from .mailformats.msg import item_bytes, parse_msg, summary
    m = parse_msg(data)
    kind, out = item_bytes(m)
    info = summary(m)
    if kind == "eml":
        res = parse_eml_bytes(out, want_email=True)
        res["meta"].update(info)
        res["meta"]["message_class"] = m.msg_class
    else:
        res = _pim_item(kind, out, info)
    if name.lower().endswith(".oft") or (m.p.int(0x0E07) or 0) & 8 and name.lower().endswith(".oft"):
        res["meta"]["template"] = True
    res["meta"]["source_format"] = "Outlook template (.oft)" if name.lower().endswith(".oft") else "Outlook .msg"
    res["meta"]["parser"] = "case-analyser MS-OXMSG (olefile)"
    res["eml"] = out if kind == "eml" else None
    return res


def _pim_item(kind: str, out: bytes, info: dict) -> dict:
    """Non-mail Outlook items (contact / appointment / task / note): text + artifacts, no email row."""
    from . import pim
    text = out.decode("utf-8", "replace")
    res: dict = {"meta": dict(info), "email": None, "comms": [], "persons": []}
    if kind == "vcf":
        arts, _s = pim.parse_vcf(text, 1000)
        res["artifacts"] = arts
        res["text"] = text
    elif kind == "ics":
        arts, summ = pim.parse_ics(text, 1000)
        res["artifacts"] = arts
        res["text"] = summ + "\n\n" + text
        ts = [a.get("ts") for a in arts if a.get("ts")]
        if ts:
            res["doc_time"] = min(ts)
    else:
        res["text"] = text
    res["meta"]["support_level"] = "full"
    return res


# ----------------------------------------------------------------- analysis entry point

MAIL_KINDS = {"eml", "msg", "mht", "tnef", "p7m", "pgp", "toc", "msf"}


def _maildir_flags(name: str) -> Optional[dict]:
    m = re.search(r"[:!;]2,([A-Za-z]*)$", name or "")
    if not m:
        return None
    letters = m.group(1)
    names = {"P": "passed (resent/forwarded)", "R": "replied", "S": "seen", "T": "trashed", "D": "draft",
             "F": "flagged"}
    return {"flags": [names.get(c, c) for c in letters if c.isupper()],
            "keywords": [c for c in letters if c.islower()], "raw": letters}


def analyse_mail(kind: str, data: bytes, name: str = "") -> dict:
    """Analysis of one mail-family object (called from analyse.py). Returns a dict with keys
    text / meta / email / comms / persons / artifacts / doc_time and optional status=(status, detail).
    Never raises for malformed input that can be partially read; unsupported -> strings + note."""
    k = kind or "eml"
    try:
        if k == "msg":
            return parse_msg_bytes(data, name)
        if k == "tnef":
            return _analyse_tnef(data)
        if k == "p7m":
            return _analyse_p7m(data, name)
        if k == "pgp":
            return _analyse_pgp(data)
        if k == "toc":
            from .mailformats.stores import eudora_toc
            return eudora_toc(data)
        if k == "msf":
            from .mailformats.stores import msf_analysis
            return msf_analysis(data)
        res = parse_eml_bytes(data, want_email=(k == "eml"))
        if k == "eml":
            fl = _maildir_flags(os.path.basename(name or ""))
            if fl:
                res["meta"]["maildir"] = fl
            if (name or "").lower().endswith(".partial.emlx"):
                res["meta"]["support_level"] = "partial"
                res["meta"]["support_note"] = ("Apple Mail .partial.emlx: attachment bodies are stored separately "
                                               "(Attachments/ folder next to the message)")
        return res
    except Exception as e:  # noqa: BLE001
        from .textutil import strings
        return {"text": strings(data[:32 * 1024 * 1024]), "meta": {
            "support_level": "partial", "extraction": "strings", "support_note": f"{k} parser failed ({type(e).__name__}: {str(e)[:200]}); "
                                                       f"text from strings fallback"},
            "status": ("corrupt", f"{k}: {type(e).__name__}: {str(e)[:200]}")}


def _analyse_tnef(data: bytes) -> dict:
    from .mailformats.msg import attachments_for_mime, summary
    from .mailformats.tnef import parse_tnef
    m = parse_tnef(data)
    plain, html = m.item.bodies()
    body = plain or (html_to_text(html)[0] if html else "")
    atts, notes = attachments_for_mime(m)
    meta = summary(m)
    meta.update({"source_format": "TNEF (winmail.dat)", "attachments": [a[0] for a in atts],
                 "support_level": "full"})
    if notes:
        meta["mail_notes"] = notes
    text = f"Subject: {m.subject}\nMessage class: {m.msg_class}\n"
    if atts:
        text += "Attachments: " + ", ".join(a[0] for a in atts) + "\n"
    return {"text": text + "\n" + tidy(body), "meta": meta}


def _analyse_p7m(data: bytes, name: str) -> dict:
    from .mailformats import smime
    info = smime.parse_cms(data)
    meta = {"security": [smime.summary(info)], "source_format": "PKCS#7 / CMS (" + info.get("type", "?") + ")"}
    content = info.get("content")
    lines = [f"PKCS#7 {info.get('type')}"]
    for s in info.get("signers", []):
        lines.append(f"Signer: {s.get('subject', '?')} serial {s.get('serial', '?')} - {s.get('verification', '')}")
    for r in info.get("recipients", []):
        lines.append(f"Recipient: {r.get('issuer', r.get('subject_key_id', '?'))} serial {r.get('serial', '?')}")
    res: dict = {"meta": meta}
    if info.get("type") == "encrypted":
        meta["support_level"] = "partial"
        meta["support_note"] = "encrypted CMS envelope: recipients recorded; content not decrypted"
        res["status"] = ("encrypted", meta["support_note"])
    else:
        meta["support_level"] = "full"
        if content is not None:
            meta["content_size"] = len(content)
            meta["support_note"] = "signed content is extracted as a child item"
    res["text"] = "\n".join(lines)
    return res


def _analyse_pgp(data: bytes) -> dict:
    from .mailformats import pgp
    text = data.decode("utf-8", "replace")
    blocks = pgp.find_inline(text)
    if not blocks:
        info = pgp.parse_packets(data)
        blocks = [{"scheme": "OpenPGP (binary)", "type": "encrypted" if info.get("encrypted") else "signed",
                   "key_ids": info.get("key_ids"), "recipient_key_ids": info.get("recipient_key_ids"),
                   "text": info["content"].decode("utf-8", "replace") if info.get("content") is not None else None}]
    meta = {"security": [{k: v for k, v in b.items() if k not in ("span", "text")} for b in blocks],
            "source_format": "OpenPGP"}
    out = [b["text"] for b in blocks if b.get("text")]
    res = {"meta": meta, "text": "\n\n".join(out) or ("" if any(b.get("type") == "encrypted" for b in blocks)
                                                       else text[:100000])}
    if any(b.get("type") == "encrypted" for b in blocks) and not out:
        meta["support_level"] = "partial"
        meta["support_note"] = "OpenPGP encrypted: recipient key ids recorded; content not decrypted"
        res["status"] = ("encrypted", meta["support_note"])
    else:
        meta["support_level"] = "full"
    return res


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
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        # hardening: invalid XML characters / undeclared entities / truncated exports
        fixed = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", xml)
        fixed = re.sub(rb"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", b"&amp;", fixed)
        try:
            root = ET.fromstring(fixed)
        except ET.ParseError:
            try:
                from lxml import etree as LET
                root = ET.fromstring(LET.tostring(LET.fromstring(fixed, LET.XMLParser(recover=True))))
            except Exception:
                raise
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
