"""Telegram for Android: cache4.db (org.telegram.messenger, files/ or files/account<N>/).

Tables (schema reference: ALEAPP telegramAndroid.py, MIT, which cites the Telegram-Android client source):
  messages_v2 (or messages on older clients)  mid, uid (dialog id), date (Unix s), out, read_state, data (BLOB)
  users          uid, name ("first last;;;username", lower-cased search name), status, data (TL User)
  chats          uid, name (lower-cased title), data (TL Chat)
  dialogs        did, date, unread_count, last_mid ...
  user_contacts_v7 / user_phones_v7  synced phone-book entries (key, uid, fname, sname) / (key, phone, deleted)
  enc_chats      secret chats (uid, user, name)
Dialog ids: positive = user, negative = basic group (-chat_id) or channel (-channel_id; the client's own id space);
a secret chat id has bit 62 set (DialogObject.isEncryptedDialog).

``data`` is a TL-serialised TLRPC.Message. Decoded here, best effort and documented as such:
  * constructor -> regular / service message (service constructors listed from the client source);
  * flags (+ flags2 on layer >= 179 constructors), message id, from_id (Peer: user / chat / channel, 64-bit ids, or
    the pre-133 32-bit peer constructors) when flag bit 8 is set; forwarded (bit 2), reply (bit 3), media (bit 9);
  * text: the TL string that immediately follows the record's own ``date`` (which the table also stores) - accepted
    only when it is a well-formed TL string (length, zero padding) that decodes as strict UTF-8. This is the same
    anchor ALEAPP uses as its fallback; it covers every message layout without walking forward / reply headers.
    Media captions held inside media objects (very old layers) are not read;
  * media type: the MessageMedia constructor that follows the text when bit 9 is set, named from a small table of
    common constructors (photo, document, geo, venue, contact, poll, web page, live location, dice); a geo point's
    coordinates are read (-> media.gps). Unknown constructors are reported as their hex id;
  * the local media path the client appends as a trailing TL string (accepted only if it accounts for the record
    exactly to its last byte).
Records that cannot be decoded keep the table's own columns (time, dialog, direction) and say so.
"""
from __future__ import annotations

import struct
from typing import Optional

from .. import sqlite_decoder
from ._common import ME, PLATFORM, add_comm, cols, mk, msg, pick, result, rows, text, to_int, unix, utc_keys

APP = "Telegram"
SLUG = "telegram"
PEER = {0x59511722: "user", 0x36C6019A: "chat", 0xA2A5371E: "channel"}
PEER32 = {0x9DB1BC6D: "user", 0xBAD0E5BB: "chat", 0xBDDDE532: "channel"}
MSG_FLAGS2 = {0x7600B9D3, 0x95EF6F2B, 0x3AE56482, 0x9CB490E9, 0xB92F76CF, 0x9815CEC8, 0xEABCDD4D, 0x96FDBBE9,
              0x94345242, 0xBDE09C2E, 0x2357BF25, 0xA4E97F37}
MSG_NO_FLAGS2 = {0xA66C7EFC, 0x1E4C8A69, 0x76BEC211, 0x38116EE0, 0x85D6CBE2, 0xBCE383D2, 0x58AE39C9, 0xF52E6B7F,
                 0x452C0E65, 0x44F9B43D, 0x90DDDC11, 0xC09BE45F}
MSG_BARE_FROM = {0xF52E6B7F, 0x452C0E65, 0x44F9B43D, 0x90DDDC11, 0xC09BE45F}
MSG_SERVICE = {0x8C75C832, 0x7A800E0A, 0xD3D28540, 0x2B085862, 0x286FA604, 0x9E19A1F6, 0xC06B9607, 0x1D86F70E,
               0x9F8D60BB}
MSG_EMPTY = {0x90A6CA84, 0x83E5DE54}
MSG_SECRET = {0x555555FA, 0x555555F9, 0x555555F8}
MEDIA = {0x3DED6320: "none", 0x695150D7: "photo", 0xB5223B0F: "photo", 0x4CF4D72D: "document",
         0x9CB070D7: "document", 0xDD570BD5: "document", 0x52D8CCD9: "document", 0x56E0D474: "location",
         0x2EC0533F: "venue", 0x70322949: "contact", 0xCBF24940: "contact", 0x4BD6E798: "poll",
         0xA32DD600: "web page", 0xDDF10C3B: "web page", 0xB940C666: "live location", 0x7C3C2609: "live location",
         0x3F7EE58B: "dice", 0xFDB19008: "game", 0xF6A548D3: "invoice", 0x68CB6283: "story",
         0x9F84F49E: "unsupported"}
GEO = {0xB2A2F663: True, 0x0296F104: False, 0x2049D70C: False}


def _match(tables: set, conn, ctx) -> bool:
    t = "messages_v2" if "messages_v2" in tables else ("messages" if "messages" in tables else None)
    if not t or "users" not in tables or "dialogs" not in tables:
        return False
    return {"mid", "uid", "date", "data", "out"} <= cols(conn, t) and {"uid", "name"} <= cols(conn, "users")


def tl_string(b: bytes, p: int) -> Optional[tuple[str, int]]:
    """(text, next offset) of a well-formed TL string at p (strict UTF-8, zero padding), else None."""
    if p >= len(b):
        return None
    n = b[p]
    if n < 254:
        start, used = p + 1, 1
    elif n == 254 and p + 4 <= len(b):
        n = int.from_bytes(b[p + 1:p + 4], "little")
        start, used = p + 4, 4
    else:
        return None
    end = start + n
    pad = (4 - (used + n) % 4) % 4
    if end + pad > len(b) or any(b[end:end + pad]):
        return None
    try:
        s = b[start:end].decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 32 and c not in "\n\r\t" for c in s):
        return None
    return s, end + pad


def _peer(b: bytes, p: int) -> Optional[tuple[str, int, int]]:
    if p + 8 > len(b):
        return None
    c = struct.unpack_from("<I", b, p)[0]
    if c in PEER and p + 12 <= len(b):
        return PEER[c], struct.unpack_from("<q", b, p + 4)[0], p + 12
    if c in PEER32:
        return PEER32[c], struct.unpack_from("<i", b, p + 4)[0], p + 8
    return None


def trailing_path(b: bytes) -> Optional[str]:
    end = len(b)
    while end > 0 and b[end - 1] == 0:
        end -= 1
    for n in range(1, 254):
        m = end - n - 1
        if m < 0:
            break
        if b[m] != n:
            continue
        used = n + 1
        if m + used + (4 - used % 4) % 4 != len(b):
            continue
        try:
            s = b[m + 1:end].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if s.startswith("/"):
            return s
    return None


def decode_message(b: bytes, date: Optional[int]) -> dict:
    """Best-effort decode of a TL Message record (see module docstring)."""
    out: dict = {}
    if not isinstance(b, (bytes, bytearray)) or len(b) < 8:
        return {"undecoded": "no record"}
    b = bytes(b)
    c = struct.unpack_from("<I", b, 0)[0]
    out["constructor"] = f"0x{c:08x}"
    if c in MSG_EMPTY:
        return {**out, "empty": True}
    if c in MSG_SERVICE:
        out["service"] = True
    flags = struct.unpack_from("<I", b, 4)[0]
    p = 8
    if c in MSG_FLAGS2:
        p += 4
    p += 4                                      # message id
    if c in MSG_SECRET:
        p += 4                                  # ttl
    if c in MSG_FLAGS2 | MSG_NO_FLAGS2 | MSG_SERVICE and flags & (1 << 8):
        if c in MSG_BARE_FROM and p + 4 <= len(b):
            out["from"] = ("user", struct.unpack_from("<i", b, p)[0])
            p += 4
        else:
            pr = _peer(b, p)
            if pr:
                out["from"] = (pr[0], pr[1])
                p = pr[2]
    if c in MSG_FLAGS2 | MSG_NO_FLAGS2:
        out["forwarded"] = bool(flags & (1 << 2)) or None
        out["reply"] = bool(flags & (1 << 3)) or None
        has_media = bool(flags & (1 << 9))
    else:
        has_media = False
    known = c in MSG_FLAGS2 | MSG_NO_FLAGS2 | MSG_SERVICE | MSG_SECRET
    if not known:
        out["undecoded"] = f"constructor 0x{c:08x} not in the known message set"
    if date and not out.get("service"):
        key = struct.pack("<i", int(date))
        i = b.find(key, 4)
        while i != -1:
            if i % 4 == 0:
                s = tl_string(b, i + 4)
                if s:
                    out["text"], q = s
                    if has_media and q + 4 <= len(b):
                        mc = struct.unpack_from("<I", b, q)[0]
                        out["media_type"] = MEDIA.get(mc, f"0x{mc:08x}")
                        if MEDIA.get(mc) in ("location", "venue", "live location") and q + 8 <= len(b):
                            gc = struct.unpack_from("<I", b, q + 4)[0]
                            if gc in GEO:
                                g = q + 8 + (4 if GEO[gc] else 0)
                                if g + 16 <= len(b):
                                    lon, lat = struct.unpack_from("<dd", b, g)
                                    if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
                                        out["lat"], out["lon"] = lat, lon
                    break
            i = b.find(key, i + 1)
        if "text" not in out and known:
            out["undecoded"] = "text not recovered (date anchor not followed by a TL string)"
    path = trailing_path(b)
    if path:
        out["media_path"] = path
    return out


def _user_names(conn) -> dict:
    names = {}
    for uid, name in rows(conn, "SELECT uid, name FROM users"):
        n = text(name) or ""
        disp, _, uname = n.partition(";;;")
        names[uid] = {"name": " ".join(w.capitalize() for w in disp.split()) or None, "username": uname.strip() or None,
                      "search_name": n or None}
    return names


def _phones(conn, tables) -> dict:
    out = {}
    if {"user_contacts_v7", "user_phones_v7"} <= tables:
        pc = cols(conn, "user_phones_v7")
        uc = cols(conn, "user_contacts_v7")
        if {"key", "phone"} <= pc and {"key", "uid"} <= uc:
            for uid, phone in rows(conn, "SELECT c.uid, p.phone FROM user_contacts_v7 c JOIN user_phones_v7 p "
                                         "ON p.key = c.key"):
                if uid and phone:
                    out.setdefault(uid, []).append(text(phone))
    return out


def _party(uid, users: dict) -> str:
    u = users.get(uid) or {}
    if u.get("username"):
        return "@" + u["username"]
    return u.get("name") or f"tg:{uid}"


@sqlite_decoder("telegram", PLATFORM, _match)
def parse_cache4(conn, tables, limit, ctx):
    t = "messages_v2" if "messages_v2" in tables else "messages"
    users = _user_names(conn)
    chats = {uid: text(name) for uid, name in rows(conn, "SELECT uid, name FROM chats")} if "chats" in tables else {}
    enc = {}
    if "enc_chats" in tables and {"uid", "user"} <= cols(conn, "enc_chats"):
        enc = {uid: u for uid, u in rows(conn, "SELECT uid, user FROM enc_chats")}
    mc = cols(conn, t)
    q = (f"SELECT mid, uid, date, out, data, {pick(mc, '', 'read_state')}, {pick(mc, '', 'send_state')}, "
         f"{pick(mc, '', 'ttl')}, {pick(mc, '', 'media')} FROM \"{t}\" ORDER BY date, mid")
    arts, comms = [], []
    n_undecoded = 0
    for mid, uid, date, out, data, read_state, send_state, ttl, media in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = unix(date)
        d = decode_message(data, to_int(date))
        uid_i = to_int(uid) or 0
        secret = uid_i > 0 and bool(uid_i & (1 << 62))
        if secret:
            other_uid = enc.get(uid_i >> 32)
            chat = f"secret chat with {_party(other_uid, users)}" if other_uid else f"secret chat {uid_i >> 32}"
            ctype, is_group = "secret_chat", False
        elif uid_i > 0:
            chat, ctype, is_group = _party(uid_i, users), "personal_chat", False
        else:
            title = chats.get(-uid_i)
            chat = (title.title() if title else None) or f"tg chat {-uid_i}"
            ctype, is_group = "group", True
        frm = d.get("from")
        if out:
            sender = ME
        elif frm and frm[0] == "user":
            sender = _party(frm[1], users)
        elif not is_group:
            sender = chat
        else:
            sender = chat if frm is None else f"tg {frm[0]} {frm[1]}"
        body = d.get("text")
        if d.get("service"):
            sender, body = "(system)", "[service message]"
        if d.get("undecoded"):
            n_undecoded += 1
        extra = {"chat_type": ctype, "dialog_id": uid, "message_id": mid, "read_state_raw": read_state,
                 "send_state_raw": send_state, "ttl": ttl or None, "media_flag_raw": media or None,
                 "from_id": f"{frm[0]}:{frm[1]}" if frm else None, "forwarded": d.get("forwarded"),
                 "reply": d.get("reply"), "media_type": d.get("media_type") if d.get("media_type") != "none" else None,
                 "attachment": d.get("media_path"), "tl_constructor": d.get("constructor"),
                 "decode_note": d.get("undecoded"), "lat": d.get("lat"), "lon": d.get("lon")}
        idx = len(arts)
        system = sender == "(system)"
        arts.append(msg(APP, SLUG, f"cache4:{t}:{uid}:{mid}", chat, sender, body or "", ts, date,
                        None if system else ("out" if out else "in"), **extra))
        if not system:
            if out:
                add_comm(comms, "chat", ME, f"group:{chat}" if is_group else chat, ts, idx)
            else:
                add_comm(comms, "chat", sender, f"group:{chat}" if is_group else ME, ts, idx)
        if d.get("lat") is not None and len(arts) < limit:
            arts.append(mk("media.gps", ts, f"Location shared in Telegram chat {chat}",
                           {"lat": d["lat"], "lon": d["lon"], "sender": sender, "chat": chat,
                            "message_ref": f"{t}:{uid}:{mid}", **utc_keys(date, ts)}, APP,
                           f"cache4:location:{uid}:{mid}", SLUG))
    phones = _phones(conn, tables)
    n_users = 0
    for uid, u in users.items():
        if len(arts) >= limit:
            break
        ph = [p if p.startswith("+") else "+" + p for p in phones.get(uid, []) if p]
        arts.append(mk("contact", None, f"{u.get('name') or u.get('username') or uid} · Telegram",
                       {"name": u.get("name"), "username": u.get("username"), "telegram_id": uid, "phones": ph,
                        "name_note": "name from the client's lower-cased search name (capitalised here)"},
                       APP, f"cache4:users:{uid}", SLUG))
        n_users += 1
    return result(arts, comms, APP, schema=t, users=n_users, undecoded_records=n_undecoded or None,
                  note="message text decoded best-effort from TL records (see decoder notes)")
