"""Apple Messages database (macOS ~/Library/Messages/chat.db, iOS backup sms.db / HomeDomain-Library/SMS/sms.db).

Tables: message, handle, chat, chat_message_join, chat_handle_join, attachment, message_attachment_join.
Times are Apple Cocoa epoch (2001-01-01 UTC): seconds on older systems, nanoseconds since macOS 10.13 / iOS 11.
Message text comes from ``message.text``; when that is empty (macOS Ventura+ / iOS 16+ often keep the text only
in ``attributedBody``) the string is read from the NSAttributedString typedstream. Attachments keep their recorded
path (``~/Library/Messages/Attachments/xx/yy/GUID/name``) so the Socials feature can link them to exported files.
Tapbacks (associated_message_type 2000-3007) are kept as reactions, not as messages.
"""
from __future__ import annotations

import sqlite3

from ..chats import normalise_party
from ._common import art, comm_fanout, msg_art

APPLE_EPOCH = 978307200
PLATFORM = "iMessage"
ME = "(device owner)"


def is_chat_db(tables: set) -> bool:
    return {"message", "handle", "chat", "chat_message_join"} <= tables


def apple_ts(v):
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    if v > 1e14:
        v /= 1e9
    return v + APPLE_EPOCH


def attributed_text(b) -> str | None:
    """Plain text of an NSAttributedString typedstream (message.attributedBody)."""
    if not isinstance(b, (bytes, bytearray)):
        return None
    i = b.find(b"NSString")
    if i < 0:
        return None
    j = b.find(b"\x01+", i)
    if j < 0:
        return None
    p = j + 2
    if p >= len(b):
        return None
    n = b[p]
    p += 1
    if n == 0x81:
        n = int.from_bytes(b[p:p + 2], "little")
        p += 2
    elif n == 0x82:
        n = int.from_bytes(b[p:p + 4], "little")
        p += 4
    return bytes(b[p:p + n]).decode("utf-8", "replace") or None


def _cols(conn, t):
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}
    except sqlite3.Error:
        return set()


def _party(h: str | None) -> str:
    v = normalise_party(h or "")
    return v.lower() if "@" in v else v


def parse(conn: sqlite3.Connection, tables: set, limit: int):
    """(artifacts, comms, meta) or None."""
    if not is_chat_db(tables):
        return None
    mc = _cols(conn, "message")
    handles = {r[0]: _party(r[1]) for r in conn.execute("SELECT ROWID, id FROM handle")}
    chats = {}
    for row in conn.execute("SELECT ROWID, chat_identifier, display_name, " +
                            ("style" if "style" in _cols(conn, "chat") else "0") + " FROM chat"):
        cid, ident, disp, style = row
        chats[cid] = {"name": disp or _party(ident) or f"chat {cid}", "ident": ident, "group": style == 43,
                      "members": []}
    if "chat_handle_join" in tables:
        for cid, hid in conn.execute("SELECT chat_id, handle_id FROM chat_handle_join"):
            if cid in chats and hid in handles:
                chats[cid]["members"].append(handles[hid])
    msg_chat = {mid: cid for cid, mid in conn.execute("SELECT chat_id, message_id FROM chat_message_join")}
    atts: dict = {}
    if {"attachment", "message_attachment_join"} <= tables:
        ac = _cols(conn, "attachment")
        sel = ", ".join(c if c in ac else "NULL" for c in ("filename", "mime_type", "transfer_name", "total_bytes"))
        for mid, fn, mime, tn, size in conn.execute(
                f"SELECT j.message_id, {sel} FROM message_attachment_join j JOIN attachment a ON a.ROWID = j.attachment_id"):
            atts.setdefault(mid, []).append({"path": fn, "mime": mime, "name": tn, "size": size})
    opt = {c: (f"m.{c}" if c in mc else "NULL") for c in ("attributedBody", "service", "date_read", "date_delivered",
                                                            "associated_message_type", "associated_message_guid",
                                                            "guid", "destination_caller_id", "is_read", "item_type",
                                                            "cache_has_attachments")}
    q = (f"SELECT m.ROWID, m.text, m.date, m.is_from_me, m.handle_id, {opt['attributedBody']}, {opt['service']}, "
         f"{opt['date_read']}, {opt['date_delivered']}, {opt['associated_message_type']}, "
         f"{opt['associated_message_guid']}, {opt['guid']}, {opt['destination_caller_id']}, {opt['item_type']} "
         f"FROM message m ORDER BY m.date, m.ROWID")
    arts, comms = [], []
    reactions = 0
    owner_ids: list = []
    for (rid, text, date, from_me, hid, ab, service, dread, ddel, amt, amg, guid, dest, itype) in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = apple_ts(date)
        if dest and dest not in owner_ids and len(owner_ids) < 20:
            owner_ids.append(dest)
        ch = chats.get(msg_chat.get(rid)) or {}
        other = handles.get(hid) or (ch.get("members") or [None])[0] or ""
        chat = ch.get("name") or other or "(unknown)"
        members = ch.get("members") or ([other] if other else [])
        body = text if text else attributed_text(ab) or ""
        body = body.replace("\ufffc", "").strip()
        sender = ME if from_me else (other or "(unknown)")
        extra = {"direction": "out" if from_me else "in", "service": service, "guid": guid,
                 "chat_type": "group" if ch.get("group") or len(members) > 2 else "direct",
                 "attachments": [a["path"] or a["name"] for a in atts.get(rid, []) if a["path"] or a["name"]],
                 "attachment_details": atts.get(rid), "read_ts": apple_ts(dread), "delivered_ts": apple_ts(ddel),
                 "account": dest, "from_attributed_body": True if not text and body else None,
                 "ts_raw": date, "time_basis": "utc"}
        if amt and 2000 <= int(amt) < 4000:
            extra["reaction_type"] = int(amt)
            extra["reaction_to"] = amg
            reactions += 1
        if itype and int(itype) != 0:
            extra["item_type"] = int(itype)
        idx = len(arts)
        arts.append(msg_art(PLATFORM if (service or "iMessage") == "iMessage" else (service or "SMS"),
                            chat, sender, body, ts, f"table=message;rowid={rid}", **extra))
        arts[-1]["data"]["platform"] = PLATFORM
        arts[-1]["locator"] = f"socials:imessage:table=message;rowid={rid}"
        recips = [ME] if not from_me else members
        if from_me:
            comm_fanout(comms, "sms" if service == "SMS" else "chat", ME, recips, ts, idx, chat)
        else:
            others = [ME] + [m for m in members if m != sender]
            comm_fanout(comms, "sms" if service == "SMS" else "chat", sender, others, ts, idx, chat)
    if owner_ids:                      # appended last: comms indexes of the messages stay valid
        arts.append(art("social.account", None, "Apple Messages account(s) of the device owner",
                        {"emails": [x for x in owner_ids if "@" in x],
                         "phones": [_party(x) for x in owner_ids if "@" not in x],
                         "source": "message.destination_caller_id"}, "database;account", PLATFORM))
    return arts, comms, {"app": "iMessage/SMS (Apple Messages)", "messages": len(arts), "chats": len(chats),
                         "attachments": sum(len(v) for v in atts.values()), "reactions": reactions,
                         "social_platform": PLATFORM}
