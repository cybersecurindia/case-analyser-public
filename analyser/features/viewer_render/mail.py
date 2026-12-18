"""Email rendering (EML / RFC 822 members of mail stores / MSG): headers, sanitised HTML body (cid: images resolved
from the message's own parts, remote content blocked), plain-text body, attachment list."""
from __future__ import annotations

import base64
import email
import email.policy
import html
import re

from .doc import BROWSER_IMAGES, MAX_IMAGE
from .sanitize import sanitise_html

HEADER_ORDER = ("From", "Sender", "Reply-To", "To", "Cc", "Bcc", "Date", "Subject", "Message-ID", "In-Reply-To")


def _text_to_html(t: str) -> str:
    t = html.escape(t or "")
    t = re.sub(r"(https?://[^\s<>&\"]+)", r'<a href="\1">\1</a>', t)
    return f'<pre class="ca-plain">{t}</pre>'


def _decode_part(part) -> str:
    try:
        return part.get_content()
    except Exception:  # noqa: BLE001
        payload = part.get_payload(decode=True) or b""
        cs = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(cs, "replace")
        except LookupError:
            return payload.decode("latin-1", "replace")


def render_eml(data: bytes) -> dict:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    headers = []
    for k in HEADER_ORDER:
        for v in msg.get_all(k, []) or []:
            headers.append([k, str(v)])
    html_body = text_body = None
    cids: dict[str, str] = {}
    atts: list[dict] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disp = (part.get_content_disposition() or "").lower()
        fname = part.get_filename()
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        if cid and ctype in BROWSER_IMAGES:
            payload = part.get_payload(decode=True) or b""
            if len(payload) <= MAX_IMAGE:
                cids[cid] = f"data:{ctype};base64,{base64.b64encode(payload).decode()}"
        if disp == "attachment" or (fname and disp != "inline") or (fname and not cid):
            atts.append({"name": fname or "(unnamed)", "mime": ctype,
                         "size": len(part.get_payload(decode=True) or b""), "cid": cid or None,
                         "inline": bool(cid)})
            continue
        if cid and ctype.startswith("image/"):
            atts.append({"name": fname or f"cid:{cid}", "mime": ctype, "size": len(part.get_payload(decode=True) or b""),
                         "cid": cid, "inline": True})
            continue
        if ctype == "text/html" and html_body is None:
            html_body = _decode_part(part)
        elif ctype == "text/plain" and text_body is None:
            text_body = _decode_part(part)
        elif cid:
            atts.append({"name": fname or cid, "mime": ctype, "size": len(part.get_payload(decode=True) or b""),
                         "cid": cid, "inline": True})
    return _finish(headers, html_body, text_body, cids, atts, str(msg.get("Subject", "") or ""))


def render_msg(data: bytes) -> dict:
    import extract_msg
    m = extract_msg.openMsg(data) if hasattr(extract_msg, "openMsg") else extract_msg.Message(data)
    try:
        headers = []
        for k, v in (("From", m.sender), ("To", m.to), ("Cc", m.cc), ("Bcc", getattr(m, "bcc", None)),
                     ("Date", m.date), ("Subject", m.subject), ("Message-ID", getattr(m, "messageId", None))):
            if v:
                headers.append([k, str(v)])
        hb = None
        try:
            hb = m.htmlBody
        except Exception:  # noqa: BLE001
            hb = None
        if isinstance(hb, bytes):
            m_cs = re.search(rb'charset=["\']?([A-Za-z0-9_\-]+)', hb[:4096])
            cs = m_cs.group(1).decode() if m_cs else "utf-8"
            try:
                hb = hb.decode(cs, "replace")
            except LookupError:
                hb = hb.decode("utf-8", "replace")
        tb = m.body
        cids, atts = {}, []
        for a in getattr(m, "attachments", []) or []:
            name = getattr(a, "longFilename", None) or getattr(a, "shortFilename", None) or getattr(a, "name", None) \
                or "(unnamed)"
            blob = getattr(a, "data", None)
            cid = (getattr(a, "cid", None) or getattr(a, "contentId", None) or "").strip("<>")
            mime = getattr(a, "mimetype", None) or ""
            size = len(blob) if isinstance(blob, (bytes, bytearray)) else 0
            if cid and isinstance(blob, (bytes, bytearray)) and size <= MAX_IMAGE:
                ct = mime if mime in BROWSER_IMAGES else {
                    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}.get(
                    name.rsplit(".", 1)[-1].lower(), "")
                if ct:
                    cids[cid] = f"data:{ct};base64,{base64.b64encode(bytes(blob)).decode()}"
            atts.append({"name": name, "mime": mime, "size": size, "cid": cid or None, "inline": bool(cid)})
        return _finish(headers, hb, tb, cids, atts, m.subject or "")
    finally:
        try:
            m.close()
        except Exception:  # noqa: BLE001
            pass


def _finish(headers, html_body, text_body, cids, atts, subject) -> dict:
    used: set[str] = set()

    def resolve(cid: str):
        v = cids.get(cid)
        if v:
            used.add(cid)
        return v

    if html_body:
        san = sanitise_html(html_body, resolve_cid=resolve)
        body, body_type = san["html"], "html"
    else:
        san = sanitise_html(_text_to_html(text_body or ""))
        body, body_type = san["html"], "text"
    for a in atts:
        if a.get("cid") and a["cid"] in used:
            a["shown_inline"] = True
    return {"format": "email", "subject": subject, "headers": headers, "html": body, "body_type": body_type,
            "has_text_alternative": bool(text_body and html_body), "text": (text_body or "")[:2_000_000],
            "attachments": atts, "blocked": san["blocked"], "blocked_count": san["blocked_count"],
            "removed": san["removed"], "links": san["links"]}
