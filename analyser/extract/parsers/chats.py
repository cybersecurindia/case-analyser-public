"""Chat parsers: WhatsApp exported .txt, Telegram Desktop JSON, phone message DBs."""
from __future__ import annotations

import datetime as _dt
import os
import re
import sqlite3
from typing import Optional

from ...core import timezones as tzs
from ..entities import norm_phone
from ..sniff import WA_LINE
from ..textutil import to_epoch
from . import art, comm_fanout

_ATTACH = [re.compile(r"<attached:\s*([^>]+)>"), re.compile(r"^(.+?\.\w{2,5}) \(file attached\)"),
           re.compile(r"^\u200e?(\S+\.\w{2,5})\s*\((?:file attached|Datei angehängt|fichier joint)\)")]
_SYSTEM_HINTS = ("end-to-end encrypted", "created group", "added", "left", "changed the subject",
                 "changed this group", "security code", "removed", "joined using")


def normalise_party(s: str) -> str:
    s = " ".join((s or "").replace("\u200e", "").replace("\u202a", "").replace("\u202c", "").split())
    if re.fullmatch(r"[+\d][\d \-().\u00a0]{7,}", s):
        p = norm_phone(s)
        if p:
            return p
    return s


def chat_name_from_file(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name.replace("\\", "/")))[0]
    m = re.match(r"(?i)whatsapp chat (?:with|-|mit|avec|con)\s*(.+)$", stem)
    if m:
        return m.group(1).strip()
    return stem


def _date_order(dates: list[str]) -> str:
    dayfirst = monthfirst = False
    for d in dates:
        parts = re.split(r"[./-]", d)
        if len(parts) != 3 or len(parts[0]) == 4:
            continue
        a, b = int(parts[0]), int(parts[1])
        if a > 12:
            dayfirst = True
        if b > 12:
            monthfirst = True
    if monthfirst and not dayfirst:
        return "mdy"
    return "dmy"


def _mk_ts(d: str, t: str, ampm: Optional[str], order: str) -> Optional[float]:
    """Wall-clock reading as if UTC (time_basis 'local_unknown' until a zone is applied)."""
    local = _mk_local(d, t, ampm, order)
    return to_epoch(local) if local is not None else None


def _mk_local(d: str, t: str, ampm: Optional[str], order: str) -> Optional[_dt.datetime]:
    try:
        parts = [int(x) for x in re.split(r"[./-]", d)]
        if len(str(re.split(r"[./-]", d)[0])) == 4:
            y, mo, day = parts
        elif order == "mdy":
            mo, day, y = parts
        else:
            day, mo, y = parts
        if y < 100:
            y += 2000
        tp = [int(x) for x in re.split(r"[:.]", t)]
        hh, mi = tp[0], tp[1]
        ss = tp[2] if len(tp) > 2 else 0
        if ampm:
            ap = ampm.lower().replace(".", "").replace(" ", "")
            if ap == "pm" and hh < 12:
                hh += 12
            elif ap == "am" and hh == 12:
                hh = 0
        return _dt.datetime(y, mo, day, hh, mi, ss)
    except (ValueError, IndexError):
        return None


def parse_whatsapp(text: str, name: str, limit: int = 200_000):
    """Return (artifacts, comms, meta)."""
    chat = chat_name_from_file(name)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    raw = []  # [line_no, date, time, ampm, rest]
    for i, ln in enumerate(lines, 1):
        m = WA_LINE.match(ln)
        if m:
            raw.append([i, m.group(1), m.group(2), m.group(3), m.group(4)])
        elif raw:
            raw[-1][4] += "\n" + ln
    order = _date_order([r[1] for r in raw[:5000]])
    msgs = []
    senders: dict[str, int] = {}
    for line_no, d, t, ap, rest in raw:
        sender = None
        body = rest
        mm = re.match(r"^([^:\n]{1,80}?):\s(.*)$", rest, re.S)
        if mm and not any(h in mm.group(1).lower() for h in ("http", "end-to-end")):
            sender = normalise_party(mm.group(1))
            body = mm.group(2)
        body = body.replace("\u200e", "").strip()
        local = _mk_local(d, t, ap, order)
        ts = to_epoch(local) if local is not None else None
        raw_ts = f"{d}, {t}" + (f" {ap}" if ap else "")
        msgs.append((line_no, ts, sender, body, tzs.stamp(raw_ts, local if ts is not None else None,
                                                        tzs.LOCAL_UNKNOWN)))
        if sender:
            senders[sender] = senders.get(sender, 0) + 1
    participants = list(senders)
    if len(participants) < 2 and chat and normalise_party(chat) not in participants:
        participants.append(normalise_party(chat))
    arts, comms = [], []
    for line_no, ts, sender, body, tstamp in msgs:
        if len(arts) >= limit:
            break
        data = {"chat": chat, "sender": sender or "(system)", "text": body, "ts": ts, "app": "WhatsApp"}
        data.update(tstamp)   # raw source time + basis (device local time; zone applied per evidence later)
        for rx in _ATTACH:
            am = rx.search(body)
            if am:
                data["attachment"] = am.group(1).strip()
                break
        if "<Media omitted>" in body:
            data["attachment"] = "(media omitted)"
        idx = len(arts)
        arts.append(art("chat.message", ts, f"{sender or 'system'}: {body[:120]}", data, f"line={line_no}"))
        if sender:
            comm_fanout(comms, "chat", sender, participants, ts, idx, chat)
    meta = {"app": "WhatsApp", "chat": chat, "messages": len(msgs), "participants": participants,
            "date_order": order, "timezone": "device local time (stored as UTC)",
            "time_basis": tzs.LOCAL_UNKNOWN, "doc_time_from": "first_message"}
    return arts, comms, meta


# ------------------------------------------------------------------ Telegram

def _tg_text(t) -> str:
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(x if isinstance(x, str) else str(x.get("text", "")) for x in t)
    return ""


def parse_telegram(obj, name: str, limit: int = 200_000):
    """Return (artifacts, comms, text, meta) for a Telegram Desktop JSON export."""
    chats = []
    owner = None
    if isinstance(obj, dict):
        pi = obj.get("personal_information") or {}
        if isinstance(pi, dict):
            owner = " ".join(x for x in (pi.get("first_name"), pi.get("last_name")) if x) or None
        if isinstance(obj.get("chats"), dict):
            chats.extend(obj["chats"].get("list") or [])
        if isinstance(obj.get("left_chats"), dict):
            chats.extend(obj["left_chats"].get("list") or [])
        if isinstance(obj.get("messages"), list):
            chats.append(obj)
    arts, comms, lines = [], [], []
    for ch in chats:
        if not isinstance(ch, dict):
            continue
        cname = ch.get("name") or str(ch.get("id") or "chat")
        ctype = ch.get("type")
        msgs = [m for m in ch.get("messages") or [] if isinstance(m, dict)]
        senders = []
        for m in msgs:
            f = m.get("from") or m.get("actor")
            if f and f not in senders:
                senders.append(f)
        parts = list(senders)
        if ctype == "personal_chat" and cname not in parts:
            parts.append(cname)
        if owner and ctype == "personal_chat" and owner not in parts:
            parts.append(owner)
        lines.append(f"=== Chat: {cname} ({ctype or 'chat'}) ===")
        for m in msgs:
            if len(arts) >= limit:
                break
            ts = None
            tstamp = {}
            if m.get("date_unixtime"):
                try:
                    ts = float(m["date_unixtime"])
                    tstamp = tzs.stamp(m["date_unixtime"], None, tzs.UTC)
                except (TypeError, ValueError):
                    ts = None
            if ts is None and m.get("date"):
                try:
                    dtv = _dt.datetime.fromisoformat(str(m["date"]))
                    ts = to_epoch(dtv)
                    tstamp = tzs.stamp(m["date"], None, tzs.UTC) if dtv.tzinfo else \
                        tzs.stamp(m["date"], dtv, tzs.LOCAL_UNKNOWN)   # Telegram Desktop "date" = local time
                except ValueError:
                    ts = None
            sender = m.get("from") or m.get("actor") or "(system)"
            text = _tg_text(m.get("text"))
            if m.get("type") == "service" and not text:
                text = str(m.get("action") or "service")
            data = {"chat": cname, "sender": sender, "text": text, "ts": ts, "app": "Telegram",
                    "chat_type": ctype}
            if ts is not None:
                data.update(tstamp)
            for k in ("file", "photo", "media_type", "forwarded_from", "reply_to_message_id"):
                if m.get(k):
                    data[k] = m[k]
            idx = len(arts)
            arts.append(art("chat.message", ts, f"{sender}: {text[:120]}", data,
                            f"chat={ch.get('id')};msg={m.get('id')}"))
            if m.get("type", "message") == "message" and sender != "(system)":
                comm_fanout(comms, "chat", sender, parts, ts, idx, cname)
            when = m.get("date") or ""
            lines.append(f"[{when}] {sender}: {text}")
    meta = {"app": "Telegram", "chats": len(chats), "messages": len(arts)}
    if owner:
        meta["owner"] = owner
    return arts, comms, "\n".join(lines), meta


# ------------------------------------------------------------------ phone DBs

APPLE_EPOCH = 978307200


def _apple_ts(v):
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    if v > 1e14:  # nanoseconds (iOS 11+)
        v /= 1e9
    return v + APPLE_EPOCH


def _ms_ts(v):
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return v / 1000.0 if v > 1e11 else v


def parse_phone_db(conn: sqlite3.Connection, tables: set, limit: int = 200_000):
    """Android mmssms.db, iOS sms.db, WhatsApp msgstore.db. Returns (artifacts, comms, meta) or None."""
    me = "(device owner)"
    arts, comms = [], []
    app = None
    try:
        if "sms" in tables and {"address", "body", "date"} <= _cols(conn, "sms"):
            app = "SMS (Android)"
            for rid, addr, body, date, typ in conn.execute("SELECT _id, address, body, date, type FROM sms"):
                if len(arts) >= limit:
                    break
                ts = _ms_ts(date)
                other = normalise_party(addr or "")
                outgoing = typ == 2
                s, r = (me, other) if outgoing else (other, me)
                idx = len(arts)
                arts.append(art("chat.message", ts, f"{s}: {(body or '')[:120]}",
                                {"chat": other, "sender": s, "text": body, "ts": ts, "app": app,
                                 "direction": "out" if outgoing else "in", **_utc(date, ts)}, f"table=sms;id={rid}"))
                comms.append({"channel": "sms", "sender": s, "recipient": r, "ts": ts, "artifact_index": idx})
        elif "message" in tables and "handle" in tables and "chat_message_join" in tables:
            app = "iMessage/SMS (iOS)"
            q = ("SELECT m.ROWID, m.text, m.date, m.is_from_me, h.id, m.service FROM message m "
                 "LEFT JOIN handle h ON h.ROWID = m.handle_id")
            for rid, body, date, from_me, hid, service in conn.execute(q):
                if len(arts) >= limit:
                    break
                ts = _apple_ts(date)
                other = normalise_party(hid or "")
                if "@" in other:
                    other = other.lower()
                s, r = (me, other) if from_me else (other, me)
                idx = len(arts)
                arts.append(art("chat.message", ts, f"{s}: {(body or '')[:120]}",
                                {"chat": other, "sender": s, "text": body, "ts": ts, "app": service or app,
                                 "direction": "out" if from_me else "in", **_utc(date, ts)}, f"table=message;rowid={rid}"))
                comms.append({"channel": "sms", "sender": s, "recipient": r, "ts": ts, "artifact_index": idx})
        elif "messages" in tables and "key_remote_jid" in _cols(conn, "messages"):
            app = "WhatsApp"
            cols = _cols(conn, "messages")
            rcol = "remote_resource" if "remote_resource" in cols else "''"
            q = (f"SELECT _id, key_remote_jid, key_from_me, data, timestamp, {rcol} FROM messages "
                 "WHERE key_remote_jid != '-1'")
            for rid, jid, from_me, body, tsv, rres in conn.execute(q):
                if len(arts) >= limit:
                    break
                ts = _ms_ts(tsv)
                chat = _jid(jid)
                other = _jid(rres) if rres else chat
                s, r = (me, chat) if from_me else (other, me if not rres else f"group:{chat}")
                idx = len(arts)
                arts.append(art("chat.message", ts, f"{s}: {(body or '')[:120]}",
                                {"chat": chat, "sender": s, "text": body, "ts": ts, "app": app, **_utc(tsv, ts)},
                                f"table=messages;id={rid}"))
                comms.append({"channel": "chat", "sender": s, "recipient": r, "ts": ts, "artifact_index": idx})
        elif "message" in tables and "jid" in tables and "chat" in tables and \
                {"chat_row_id", "from_me", "timestamp"} <= _cols(conn, "message"):
            app = "WhatsApp"
            mcols = _cols(conn, "message")
            tcol = "m.text_data" if "text_data" in mcols else "''"
            scol = "m.sender_jid_row_id" if "sender_jid_row_id" in mcols else "0"
            q = (f"SELECT m._id, cj.raw_string, m.from_me, {tcol}, m.timestamp, sj.raw_string, c.subject "
                 f"FROM message m JOIN chat c ON c._id = m.chat_row_id "
                 f"LEFT JOIN jid cj ON cj._id = c.jid_row_id LEFT JOIN jid sj ON sj._id = {scol}")
            for rid, cjid, from_me, body, tsv, sjid, subj in conn.execute(q):
                if len(arts) >= limit:
                    break
                ts = _ms_ts(tsv)
                chat = subj or _jid(cjid)
                other = _jid(sjid) if sjid else _jid(cjid)
                s = me if from_me else other
                r = (f"group:{chat}" if subj else _jid(cjid)) if from_me else (me if not subj else f"group:{chat}")
                idx = len(arts)
                arts.append(art("chat.message", ts, f"{s}: {(body or '')[:120]}",
                                {"chat": chat, "sender": s, "text": body, "ts": ts, "app": app, **_utc(tsv, ts)},
                                f"table=message;id={rid}"))
                comms.append({"channel": "chat", "sender": s, "recipient": r, "ts": ts, "artifact_index": idx})
    except sqlite3.Error:
        pass
    if not app:
        return None
    return arts, comms, {"app": app, "messages": len(arts)}


def _utc(raw, ts) -> dict:
    """Epoch-based phone database times are UTC by definition (raw value kept)."""
    return tzs.stamp(raw, None, tzs.UTC) if ts is not None else {}


def _jid(j) -> str:
    j = str(j or "")
    user = j.split("@", 1)[0]
    if j.endswith("@s.whatsapp.net") and user.isdigit():
        return "+" + user
    return j


def _cols(conn, table):
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()
