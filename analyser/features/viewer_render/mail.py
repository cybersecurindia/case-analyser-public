"""Email rendering (EML / RFC 822 members of mail stores / MSG): headers, sanitised HTML body (cid: images resolved
from the message's own parts, remote content blocked), plain-text body, attachment list."""
from __future__ import annotations

import base64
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
    """RFC 822 / .emlx / S/MIME (.p7m) / TNEF: headers + sanitised body + attachments + security banner."""
    from analyser.extract.mailformats.mime import walk
    from analyser.extract.mailformats.tnef import is_tnef
    if is_tnef(data):
        from analyser.extract.mailformats.msg import msg_to_eml
        from analyser.extract.mailformats.tnef import parse_tnef
        data = msg_to_eml(parse_tnef(data))
    pm = walk(data)
    msg = pm.headers
    from analyser.extract.mailformats.mime import dec_header
    headers = []
    for k in HEADER_ORDER:
        for v in msg.get_all(k, []) or []:
            headers.append([k, dec_header(v)])
    cids: dict[str, str] = {}
    atts: list[dict] = []
    for a in pm.attachments:
        ctype = a.mime or "application/octet-stream"
        if a.cid and ctype in BROWSER_IMAGES and len(a.data) <= MAX_IMAGE:
            cids[a.cid] = f"data:{ctype};base64,{base64.b64encode(a.data).decode()}"
        atts.append({"name": a.name, "mime": ctype, "size": len(a.data), "cid": a.cid, "inline": bool(a.inline),
                     **({"origin": a.origin} if a.origin != "mime" else {})})
    for name, d in pm.messages:
        atts.append({"name": name, "mime": "message/rfc822", "size": len(d), "cid": None, "inline": False})
    p = _finish(headers, pm.html, pm.plain, cids, atts, dec_header(msg.get("Subject", "")))
    banners = []
    for s in pm.security:
        if s.get("type") == "encrypted":
            who = ", ".join(r.get("issuer", r.get("key_id", "")) or str(r) for r in
                            (s.get("recipients") or s.get("recipient_key_ids") or [])[:5])
            banners.append(f"{s.get('scheme', 'Encrypted')}: encrypted message (not decrypted)"
                           + (f"; recipients: {who}" if who else ""))
        elif s.get("type") == "signed":
            v = s.get("signature_valid")
            signer = ", ".join(x.get("subject", "") for x in s.get("signers", []) if x.get("subject")) or \
                ", ".join(s.get("key_ids") or [])
            banners.append(f"{s.get('scheme', 'Signed')}: signed by {signer or 'unknown'} - "
                           + ("signature VALID" if v is True else "signature INVALID" if v is False
                              else "signature not verified"))
    if pm.notes:
        banners.extend(n for n in pm.notes if "TNEF" in n or "emlx" in n.lower())
    if banners:
        p["security"] = pm.security
        p["banner"] = " | ".join(banners)
    if pm.events:
        p["calendar_events"] = [dict(e.get("data") or {}, title=e.get("title")) for e in pm.events]
    return p


def render_msg(data: bytes) -> dict:
    """Outlook .msg / .oft via the own MS-OXMSG parser (EML equivalent rendered like any e-mail)."""
    from analyser.extract.mailformats.msg import item_bytes, parse_msg, summary
    m = parse_msg(data)
    kind, out = item_bytes(m)
    if kind == "eml":
        p = render_eml(out)
    else:
        text = out.decode("utf-8", "replace")
        p = _finish([["Subject", m.subject]], None, text, {}, [
            {"name": a.name, "mime": a.mime, "size": len(a.data or b""), "cid": a.cid, "inline": False}
            for a in m.attachments], m.subject)
    p["outlook"] = {k: v for k, v in summary(m).items() if k in ("message_class", "item_type", "event", "flags",
                                                                  "body_source")}
    return p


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
