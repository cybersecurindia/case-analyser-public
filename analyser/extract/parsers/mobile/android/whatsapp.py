"""WhatsApp / WhatsApp Business for Android: msgstore.db (modern and legacy schema) and wa.db (contacts).

Both apps (com.whatsapp, com.whatsapp.w4b) share the schema; the package in the evidence path (when known) only
chooses the label "WhatsApp Business".

msgstore.db, modern schema (2021+; matched by tables message + chat + jid and message.chat_row_id):
  message            _id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp (ms UTC), received_timestamp,
                     message_type, text_data (body or media caption), starred, status
  chat / jid         chat.jid_row_id -> jid.raw_string; chat.subject = group name; jid_map links @lid jids to
                     phone-number jids (used when present)
  message_media      file_path (path inside the WhatsApp media folder), file_size, mime_type, media_name,
                     media_duration, file_hash (base64 of the SHA-256), message_url
  message_location   latitude, longitude, place_name, place_address (also emitted as media.gps)
  message_quoted     the replied-to message (text_data, from_me, sender, key_id)
  message_revoked    revoked ("deleted for everyone") messages: revoke_timestamp, admin_jid_row_id
  message_forwarded  forward_score;  message_thumbnail: a thumbnail BLOB exists;  message_vcard: shared contacts
  message_system     action_type of system notices (group created / joined / left ...)
  message_add_on_reaction  reactions (emoji, sender, time)
  call_log (+ call_log_participant_v2)  WhatsApp voice / video calls -> phone.call
  group_participant_user                group membership -> social.group
  pay_transaction / pay_transactions    WhatsApp Pay (UPI in India) -> finance.transaction (best effort)
msgstore.db, legacy schema (before ~2021; matched by messages.key_remote_jid): messages (+ messages_quotes,
  chat_list, group_participants).
wa.db: wa_contacts (jid, number, display_name, given/family name, wa_name, status) -> contact.

Labels of message_type / action_type / call_result values are community knowledge (ALEAPP and the projects it
cites), not WhatsApp documentation; the stored value is always kept next to the label (``*_raw``).
"""
from __future__ import annotations

import base64

from .. import sqlite_decoder
from ._common import (ME, add_comm, clean_path, cols, iso, mk, ms, msg, path_has, pick, result, rows, text,
                      to_int, utc_keys, wa_jid)

SLUG = "whatsapp"

# message.message_type / legacy messages.media_wa_type (community labels; value always kept as *_raw)
MSG_TYPES = {0: "text", 1: "image", 2: "audio", 3: "video", 4: "contact card", 5: "location", 7: "system",
             8: "call", 9: "document", 10: "missed call", 11: "media placeholder", 13: "gif",
             15: "deleted (revoked)", 16: "live location", 20: "sticker", 42: "view-once image",
             43: "view-once video", 64: "system", 66: "poll", 90: "call"}
MEDIA_TYPES = {1, 2, 3, 9, 13, 20, 42, 43}
ACTION_LABELS = {4: "participant added", 5: "participant left", 11: "group created", 12: "participant added",
                 14: "participant removed", 15: "admin assigned", 20: "joined via invite link",
                 67: "end-to-end encryption notice", 129: "sender not in contacts"}


def _app(ctx) -> str:
    return "WhatsApp Business" if path_has(ctx, "com.whatsapp.w4b") else "WhatsApp"


def _modern(tables: set, conn) -> bool:
    return {"message", "chat", "jid"} <= tables and {"chat_row_id", "from_me", "timestamp"} <= cols(conn, "message")


def _legacy(tables: set, conn) -> bool:
    return "messages" in tables and {"key_remote_jid", "key_from_me", "timestamp"} <= cols(conn, "messages")


def _match(tables: set, conn, ctx) -> bool:
    return _modern(tables, conn) or _legacy(tables, conn)


@sqlite_decoder("whatsapp", "android", _match)
def parse_msgstore(conn, tables, limit, ctx):
    app = _app(ctx)
    if _modern(tables, conn):
        return _parse_modern(conn, tables, limit, app)
    return _parse_legacy(conn, tables, limit, app)


# ============================================================================ modern schema
class _Jids:
    def __init__(self, conn, tables):
        self.raw = {r[0]: r[1] for r in rows(conn, "SELECT _id, raw_string FROM jid")}
        self.map = {}
        if "jid_map" in tables and {"lid_row_id", "jid_row_id"} <= cols(conn, "jid_map"):
            self.map = {a: b for a, b in rows(conn, "SELECT lid_row_id, jid_row_id FROM jid_map")}

    def get(self, rid) -> tuple[str, str | None]:
        """(party key, @lid jid or None) for a jid row id; a LID jid is mapped to its phone-number jid if known."""
        if rid is None:
            return "", None
        raw = self.raw.get(rid)
        if raw and raw.endswith("@lid") and rid in self.map:
            phone = self.raw.get(self.map[rid])
            if phone:
                return wa_jid(phone), raw
        return wa_jid(raw), (raw if raw and raw.endswith("@lid") else None)


def _chat_names(conn, jids: _Jids) -> dict:
    """chat._id -> (chat key, jid raw, subject, is_group, created ts raw, party key of the chat jid)."""
    ccols = cols(conn, "chat")
    sub = pick(ccols, "c", "subject")
    created = pick(ccols, "c", "created_timestamp")
    raw = {}
    for cid, jrow, subj, cts in rows(conn, f"SELECT c._id, c.jid_row_id, {sub}, {created} FROM chat c"):
        key, _lid = jids.get(jrow)
        jraw = jids.raw.get(jrow) or ""
        raw[cid] = (key, jraw, text(subj), jraw.endswith("@g.us"), cts)
    seen: dict = {}
    for v in raw.values():
        if v[2]:
            seen[v[2]] = seen.get(v[2], 0) + 1
    out = {}
    for cid, (key, jraw, subj, grp, cts) in raw.items():
        name = subj if subj and seen.get(subj) == 1 else (f"{subj} ({key})" if subj else key)
        out[cid] = (name or f"chat {cid}", jraw, subj, grp, cts, key)
    return out


def _side_joins(conn, tables: set) -> tuple[list[str], list[str], list[str]]:
    """(select expressions, join clauses, field names) of the per-message side tables that exist."""
    sel, joins, names = [], [], []

    def add(table: str, alias: str, wanted: list[tuple[str, str]]):
        tc = cols(conn, table) if table in tables else set()
        if "message_row_id" not in tc:
            return
        joins.append(f'LEFT JOIN "{table}" {alias} ON {alias}.message_row_id = m._id')
        for col, name in wanted:
            sel.append(pick(tc, alias, col))
            names.append(name)

    add("message_media", "mm", [("file_path", "media_path"), ("file_size", "media_size"), ("mime_type", "media_mime"),
                                ("media_name", "media_name"), ("media_duration", "media_duration"),
                                ("file_hash", "media_hash"), ("message_url", "media_url"), ("width", "media_width"),
                                ("height", "media_height"), ("page_count", "media_pages")])
    add("message_location", "ml", [("latitude", "lat"), ("longitude", "lon"), ("place_name", "place_name"),
                                   ("place_address", "place_address"),
                                   ("live_location_share_duration", "live_share_s"),
                                   ("live_location_final_latitude", "live_final_lat"),
                                   ("live_location_final_longitude", "live_final_lon"),
                                   ("live_location_final_timestamp", "live_final_ts")])
    add("message_quoted", "mq", [("text_data", "q_text"), ("from_me", "q_from_me"),
                                 ("sender_jid_row_id", "q_sender"), ("key_id", "q_key_id"),
                                 ("message_type", "q_type"), ("timestamp", "q_ts")])
    add("message_revoked", "mr", [("revoke_timestamp", "revoke_ts"), ("admin_jid_row_id", "revoke_admin"),
                                  ("revoked_key_id", "revoked_key_id"), ("message_row_id", "revoked_row")])
    add("message_forwarded", "mf", [("forward_score", "forward_score"), ("message_row_id", "fwd_row")])
    add("message_thumbnail", "mt", [("message_row_id", "thumb_row")])
    add("message_system", "ms", [("action_type", "action_type")])
    add("message_ephemeral", "me", [("duration", "ephemeral_s")])
    if "message_vcard" in tables and {"message_row_id", "vcard"} <= cols(conn, "message_vcard"):
        joins.append("LEFT JOIN (SELECT message_row_id, group_concat(vcard, char(10)) AS v FROM message_vcard "
                     "GROUP BY message_row_id) mv ON mv.message_row_id = m._id")
        sel.append("mv.v")
        names.append("vcard")
    return sel, joins, names


def _reactions(conn, tables, jids: _Jids) -> dict:
    out: dict = {}
    if not {"message_add_on_reaction", "message_add_on"} <= tables:
        return out
    ac = cols(conn, "message_add_on")
    if "parent_message_row_id" not in ac:
        return out
    q = (f"SELECT a.parent_message_row_id, r.reaction, {pick(ac, 'a', 'from_me')}, {pick(ac, 'a', 'sender_jid_row_id')}, "
         f"{pick(ac, 'a', 'timestamp')} FROM message_add_on_reaction r JOIN message_add_on a "
         f"ON a._id = r.message_add_on_row_id ORDER BY a._id")
    for pid, reaction, from_me, sj, tsv in rows(conn, q):
        if not reaction:
            continue
        who = ME if from_me else (jids.get(sj)[0] or "(unknown)")
        out.setdefault(pid, []).append({"reaction": reaction, "by": who, "time": iso(ms(tsv))})
    return out


def _b64(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(v)).decode("ascii")
    return text(v)


def _parse_modern(conn, tables, limit, app):
    jids = _Jids(conn, tables)
    chats = _chat_names(conn, jids)
    mcols = cols(conn, "message")
    base = ["m._id", "m.chat_row_id", "m.from_me", pick(mcols, "m", "text_data"), "m.timestamp",
            pick(mcols, "m", "sender_jid_row_id"), pick(mcols, "m", "message_type"), pick(mcols, "m", "key_id"),
            pick(mcols, "m", "received_timestamp"), pick(mcols, "m", "starred"), pick(mcols, "m", "status"),
            pick(mcols, "m", "receipt_server_timestamp")]
    sel, joins, names = _side_joins(conn, tables)
    q = f"SELECT {', '.join(base + sel)} FROM message m {' '.join(joins)} ORDER BY m.timestamp, m._id"
    reactions = _reactions(conn, tables, jids)
    arts, comms = [], []
    n_msgs = n_media = n_revoked = n_loc = 0
    for r in rows(conn, q):
        if len(arts) >= limit:
            break
        rid, chat_row, from_me, body, tsv, sjrow, mtype, key_id, rts, starred, status, srv_ts = r[:12]
        side = dict(zip(names, r[12:]))
        chat = chats.get(chat_row)
        if chat is None:
            continue            # orphan row (chat deleted) - nothing to attribute it to
        chat_name, chat_jid, subj, is_group, _, chat_key = chat
        if chat_jid == "status@broadcast":
            kind = "status"
        elif chat_jid.endswith("@newsletter"):
            kind = "channel"
        elif chat_jid.endswith("@broadcast"):
            kind = "broadcast_list"
        else:
            kind = None
        ts = ms(tsv)
        mt = to_int(mtype)
        other, lid = jids.get(sjrow) if sjrow else ("", None)
        if not other and not is_group:
            other = chat_key or chat_jid
        system = mt == 7 or side.get("action_type") is not None
        if system:
            sender = "(system)"
        else:
            sender = ME if from_me else (other or (wa_jid(chat_jid) if not is_group else "(unknown)"))
        extra = {"chat_type": "group" if is_group else (kind or "personal_chat"), "chat_jid": chat_jid,
                 "message_type": MSG_TYPES.get(mt), "message_type_raw": mtype, "key_id": key_id,
                 "sender_jid": None if from_me or system else (other or None), "sender_lid": lid,
                 "received": iso(ms(rts)), "server_receipt": iso(ms(srv_ts)), "starred": bool(starred) or None,
                 "status_raw": status, "group": subj if is_group else None}
        if side.get("media_path") or side.get("media_name") or side.get("media_mime"):
            path = clean_path(side.get("media_path"))
            extra.update(attachment=path or text(side.get("media_name")), media_path=path,
                         media_name=text(side.get("media_name")), media_mime=text(side.get("media_mime")),
                         media_size=side.get("media_size"), media_duration_s=side.get("media_duration"),
                         media_sha256_b64=_b64(side.get("media_hash")), media_url=text(side.get("media_url")),
                         media_width=side.get("media_width"), media_height=side.get("media_height"),
                         media_type=MSG_TYPES.get(mt) if mt in MEDIA_TYPES else None)
            n_media += 1
        elif mt in MEDIA_TYPES:
            extra["media_type"] = MSG_TYPES.get(mt)
        if side.get("thumb_row") is not None:
            extra["thumbnail_stored"] = True
        if side.get("revoked_row") is not None or mt == 15:
            extra.update(revoked=True, revoke_time=iso(ms(side.get("revoke_ts"))),
                         revoked_by_admin=jids.get(side.get("revoke_admin"))[0] or None
                         if side.get("revoke_admin") else None,
                         note="message deleted for everyone (revoked); the original text is not stored")
            n_revoked += 1
        if side.get("fwd_row") is not None:
            extra.update(forwarded=True, forward_score=side.get("forward_score"))
        if side.get("q_key_id") is not None or side.get("q_text") is not None:
            qs = ME if side.get("q_from_me") else (jids.get(side.get("q_sender"))[0] or other or None)
            extra["reply_to"] = {"text": side.get("q_text"), "sender": qs, "key_id": side.get("q_key_id"),
                                 "message_type_raw": side.get("q_type"), "time": iso(ms(side.get("q_ts")))}
        if side.get("action_type") is not None:
            at = to_int(side["action_type"])
            extra.update(action_type_raw=at, action=ACTION_LABELS.get(at))
            if not body:
                body = f"[system: {ACTION_LABELS.get(at) or 'action type ' + str(at)}]"
        if side.get("ephemeral_s"):
            extra["disappearing_s"] = side["ephemeral_s"]
        if side.get("vcard"):
            extra["vcard"] = side["vcard"][:4000]
        if rid in reactions:
            extra["reactions"] = reactions[rid]
        lat, lon = side.get("lat"), side.get("lon")
        if lat not in (None, 0, 0.0) or lon not in (None, 0, 0.0):
            extra.update(lat=lat, lon=lon, place_name=text(side.get("place_name")),
                         place_address=text(side.get("place_address")), live_share_s=side.get("live_share_s"))
        idx = len(arts)
        arts.append(msg(app, SLUG, f"msgstore:message:{rid}", chat_name, sender, body, ts, tsv,
                        None if system else ("out" if from_me else "in"), **extra))
        n_msgs += 1
        if not system:
            if from_me:
                add_comm(comms, "chat", ME, f"group:{chat_name}" if is_group else (chat_key or chat_jid), ts, idx)
            else:
                add_comm(comms, "chat", sender, f"group:{chat_name}" if is_group else ME, ts, idx)
        if lat not in (None, 0, 0.0) and lon not in (None, 0, 0.0) and len(arts) < limit:
            try:
                la, lo = float(lat), float(lon)
            except (TypeError, ValueError):
                la = lo = None
            if la is not None and -90 <= la <= 90 and -180 <= lo <= 180:
                arts.append(mk("media.gps", ts, f"Location shared in WhatsApp chat {chat_name}",
                               {"lat": la, "lon": lo, "sender": sender, "chat": chat_name,
                                "place_name": text(side.get("place_name")), "message_ref": f"message:{rid}",
                                **utc_keys(tsv, ts)}, app, f"msgstore:location:{rid}", SLUG))
                n_loc += 1
    n_calls = _calls(conn, tables, jids, chats, arts, comms, limit, app)
    n_groups = _groups_modern(conn, tables, jids, chats, arts, limit, app)
    n_pay = _payments(conn, tables, jids, arts, limit, app)
    return result(arts, comms, app, schema="msgstore (modern)", messages=n_msgs, media=n_media,
                  revoked=n_revoked, locations=n_loc, calls=n_calls, groups=n_groups, payments=n_pay)


def _calls(conn, tables, jids: _Jids, chats: dict, arts, comms, limit, app) -> int:
    if "call_log" not in tables:
        return 0
    cc = cols(conn, "call_log")
    if not {"jid_row_id", "from_me", "timestamp"} <= cc:
        return 0
    parts: dict = {}
    if "call_log_participant_v2" in tables and {"call_log_row_id", "jid_row_id"} <= cols(conn, "call_log_participant_v2"):
        pc = cols(conn, "call_log_participant_v2")
        for crow, jrow, res in rows(conn, f"SELECT call_log_row_id, jid_row_id, {pick(pc, '', 'call_result')} "
                                          f"FROM call_log_participant_v2"):
            parts.setdefault(crow, []).append({"party": jids.get(jrow)[0], "call_result_raw": res})
    group_chat = {}
    for cid, (name, jraw, subj, grp, _, _k) in chats.items():
        group_chat[jraw] = name
    q = (f"SELECT _id, jid_row_id, from_me, timestamp, {pick(cc, '', 'duration')}, {pick(cc, '', 'video_call')}, "
         f"{pick(cc, '', 'call_result')}, {pick(cc, '', 'call_id')}, {pick(cc, '', 'group_jid_row_id')}, "
         f"{pick(cc, '', 'bytes_transferred')} FROM call_log ORDER BY timestamp")
    n = 0
    for rid, jrow, from_me, tsv, dur, video, res, call_id, gjrow, nbytes in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = ms(tsv)
        other, lid = jids.get(jrow)
        group = group_chat.get(jids.raw.get(gjrow)) if gjrow else None
        res_i = to_int(res)
        direction = "out" if from_me else "in"
        status = "answered" if res_i == 5 else None
        d = {"direction": direction, "number": other, "number_raw": jids.raw.get(jrow), "lid": lid,
             "duration_s": dur, "video": bool(video) if video is not None else None, "call_result_raw": res,
             "status": status, "call_id": call_id, "group": group, "bytes_transferred": nbytes,
             "participants": parts.get(rid), **utc_keys(tsv, ts)}
        arrow = "Outgoing WhatsApp call to" if from_me else "Incoming WhatsApp call from"
        dtxt = f" ({int(dur) // 60}:{int(dur) % 60:02d})" if to_int(dur) else ""
        idx = len(arts)
        arts.append(mk("phone.call", ts, f"{arrow} {group or other or '(unknown)'}{dtxt}" + (" · video" if video else ""),
                       d, app, f"msgstore:call_log:{rid}", SLUG))
        if other:
            add_comm(comms, "call", ME if from_me else other, other if from_me else ME, ts, idx)
        n += 1
    return n


def _groups_modern(conn, tables, jids: _Jids, chats: dict, arts, limit, app) -> int:
    members: dict = {}
    if "group_participant_user" in tables and {"group_jid_row_id", "user_jid_row_id"} <= cols(conn, "group_participant_user"):
        gc = cols(conn, "group_participant_user")
        for g, u, rank, pending in rows(conn, f"SELECT group_jid_row_id, user_jid_row_id, {pick(gc, '', 'rank')}, "
                                              f"{pick(gc, '', 'pending')} FROM group_participant_user"):
            p, _ = jids.get(u)
            members.setdefault(jids.raw.get(g), []).append(
                {"party": p or "(device owner?)", "rank_raw": rank, "admin": (to_int(rank) or 0) > 0 or None,
                 "pending": bool(pending) or None})
    elif "group_participants" in tables and {"gjid", "jid"} <= cols(conn, "group_participants"):
        _legacy_members(conn, members)
    n = 0
    for cid, (name, jraw, subj, grp, cts, _k) in chats.items():
        if not grp or len(arts) >= limit:
            continue
        mem = members.get(jraw) or []
        ts = ms(cts)
        arts.append(mk("social.group", ts, f"WhatsApp group: {subj or jraw} ({len(mem)} participants)",
                       {"group": subj or jraw, "chat": name, "jid": jraw, "created": iso(ts),
                        "participants": mem, "participant_count": len(mem), **utc_keys(cts, ts)},
                       app, f"msgstore:chat:{cid}", SLUG))
        n += 1
    return n


def _legacy_members(conn, members: dict) -> None:
    gc = cols(conn, "group_participants")
    for g, j, admin, pending in rows(conn, f"SELECT gjid, jid, {pick(gc, '', 'admin')}, {pick(gc, '', 'pending')} "
                                           f"FROM group_participants"):
        members.setdefault(g, []).append({"party": wa_jid(j) if j else ME, "admin_raw": admin,
                                          "admin": (to_int(admin) or 0) > 0 or None, "pending": bool(pending) or None})


def _payments(conn, tables, jids: _Jids, arts, limit, app) -> int:
    """WhatsApp Pay (UPI). pay_transaction (modern) / pay_transactions (legacy): amount_1000 = amount x 1000."""
    t = "pay_transaction" if "pay_transaction" in tables else ("pay_transactions" if "pay_transactions" in tables else None)
    if not t:
        return 0
    pc = cols(conn, t)
    if "amount_1000" not in pc or "timestamp" not in pc:
        return 0
    q = (f"SELECT rowid, timestamp, amount_1000, {pick(pc, '', 'currency_code', 'currency')}, {pick(pc, '', 'status')}, "
         f"{pick(pc, '', 'type')}, {pick(pc, '', 'sender_jid_row_id', 'sender')}, "
         f"{pick(pc, '', 'receiver_jid_row_id', 'receiver')}, {pick(pc, '', 'id')}, {pick(pc, '', 'key_id')}, "
         f"{pick(pc, '', 'error_code')} FROM \"{t}\" ORDER BY timestamp")
    n = 0
    for rid, tsv, amt, cur, status, typ, snd, rcv, tid, key_id, err in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = ms(tsv)
        try:
            amount = round(int(amt) / 1000.0, 2)
        except (TypeError, ValueError):
            amount = None
        s = jids.get(snd)[0] if isinstance(snd, int) else wa_jid(snd)
        r = jids.get(rcv)[0] if isinstance(rcv, int) else wa_jid(rcv)
        arts.append(mk("finance.transaction", ts,
                       f"WhatsApp Pay {cur or ''} {amount if amount is not None else amt} {s or '?'} -> {r or '?'}",
                       {"amount": amount, "amount_raw": amt, "currency": text(cur) or None, "status_raw": status,
                        "type_raw": typ, "payer": s, "payee": r, "transaction_id": text(tid), "message_key_id": key_id,
                        "error_code": err, "source": "WhatsApp Pay table " + t, **utc_keys(tsv, ts)},
                       app, f"msgstore:{t}:{rid}", SLUG))
        n += 1
    return n


# ============================================================================ legacy schema
def _parse_legacy(conn, tables, limit, app):
    mc = cols(conn, "messages")
    subjects, created = {}, {}
    if "chat_list" in tables and "key_remote_jid" in cols(conn, "chat_list"):
        cl = cols(conn, "chat_list")
        for j, s, c in rows(conn, f"SELECT key_remote_jid, {pick(cl, '', 'subject')}, {pick(cl, '', 'creation')} "
                                  f"FROM chat_list"):
            if s:
                subjects[j] = text(s)
            created[j] = c
    quotes = "messages_quotes" in tables and "_id" in cols(conn, "messages_quotes")
    qc = cols(conn, "messages_quotes") if quotes else set()
    sel = ["m._id", "m.key_remote_jid", "m.key_from_me", pick(mc, "m", "data"), "m.timestamp",
           pick(mc, "m", "remote_resource"), pick(mc, "m", "media_wa_type"), pick(mc, "m", "key_id"),
           pick(mc, "m", "received_timestamp"), pick(mc, "m", "starred"), pick(mc, "m", "status"),
           pick(mc, "m", "media_name"), pick(mc, "m", "media_caption"), pick(mc, "m", "media_mime_type"),
           pick(mc, "m", "media_size"), pick(mc, "m", "media_url"), pick(mc, "m", "media_duration"),
           pick(mc, "m", "latitude"), pick(mc, "m", "longitude"), pick(mc, "m", "forwarded"),
           pick(mc, "m", "media_hash")]
    join = ""
    if quotes and "quoted_row_id" in mc:
        sel += [pick(qc, "q", "data"), pick(qc, "q", "key_from_me"), pick(qc, "q", "remote_resource"),
                pick(qc, "q", "key_remote_jid"), pick(qc, "q", "key_id")]
        join = "LEFT JOIN messages_quotes q ON q._id = m.quoted_row_id AND m.quoted_row_id > 0"
    else:
        sel += ["NULL"] * 5
    q = (f"SELECT {', '.join(sel)} FROM messages m {join} WHERE m.key_remote_jid != '-1' "
         f"ORDER BY m.timestamp, m._id")
    seen_names: dict = {}
    for s in subjects.values():
        seen_names[s] = seen_names.get(s, 0) + 1

    def chat_of(jid):
        s = subjects.get(jid)
        if s:
            return s if seen_names.get(s) == 1 else f"{s} ({wa_jid(jid)})"
        return wa_jid(jid)

    arts, comms = [], []
    n_msgs = n_media = n_revoked = n_loc = 0
    for r in rows(conn, q):
        if len(arts) >= limit:
            break
        (rid, jid, from_me, body, tsv, rres, mtype, key_id, rts, starred, status, mname, mcap, mmime, msize, murl,
         mdur, lat, lon, fwd, mhash, qdata, qfrom, qres, qjid, qkey) = r
        jid = text(jid) or ""
        is_group = jid.endswith("@g.us")
        chat = chat_of(jid)
        ts = ms(tsv)
        mt = to_int(mtype)
        system = to_int(status) == 6     # legacy control / system message (community knowledge)
        other = wa_jid(rres) if rres else wa_jid(jid)
        sender = "(system)" if system else (ME if from_me else other)
        extra = {"chat_type": "group" if is_group else ("status" if jid == "status@broadcast" else "personal_chat"),
                 "chat_jid": jid, "message_type": MSG_TYPES.get(mt), "message_type_raw": mtype, "key_id": key_id,
                 "sender_jid": None if from_me or system else other, "received": iso(ms(rts)),
                 "starred": bool(starred) or None, "status_raw": status, "group": subjects.get(jid)}
        if mname or mmime or (mt in MEDIA_TYPES):
            extra.update(attachment=text(mname), media_name=text(mname), media_mime=text(mmime), media_size=msize,
                         media_url=text(murl), media_duration_s=mdur, media_sha256_b64=_b64(mhash),
                         media_type=MSG_TYPES.get(mt) if mt in MEDIA_TYPES else None)
            n_media += 1
            if not body and mcap:
                body = mcap
        if mt == 15:
            extra.update(revoked=True, note="message deleted for everyone (revoked); the original text is not stored")
            n_revoked += 1
        if fwd:
            extra["forwarded"] = True
        if qdata is not None or qkey is not None:
            qs = ME if qfrom else (wa_jid(qres) if qres else wa_jid(qjid))
            extra["reply_to"] = {"text": qdata, "sender": qs, "key_id": qkey}
        try:
            la, lo = float(lat or 0), float(lon or 0)
        except (TypeError, ValueError):
            la = lo = 0.0
        has_loc = (la or lo) and -90 <= la <= 90 and -180 <= lo <= 180
        if has_loc:
            extra.update(lat=la, lon=lo)
        idx = len(arts)
        arts.append(msg(app, SLUG, f"msgstore:messages:{rid}", chat, sender, body, ts, tsv,
                        None if system else ("out" if from_me else "in"), **extra))
        n_msgs += 1
        if not system:
            if from_me:
                add_comm(comms, "chat", ME, f"group:{chat}" if is_group else wa_jid(jid), ts, idx)
            else:
                add_comm(comms, "chat", sender, f"group:{chat}" if is_group else ME, ts, idx)
        if has_loc and len(arts) < limit:
            arts.append(mk("media.gps", ts, f"Location shared in WhatsApp chat {chat}",
                           {"lat": la, "lon": lo, "sender": sender, "chat": chat, "message_ref": f"messages:{rid}",
                            **utc_keys(tsv, ts)}, app, f"msgstore:location:{rid}", SLUG))
            n_loc += 1
    members: dict = {}
    if "group_participants" in tables and {"gjid", "jid"} <= cols(conn, "group_participants"):
        _legacy_members(conn, members)
    n_groups = 0
    for gjid in sorted(set(members) | {j for j in subjects if j.endswith("@g.us")}):
        if len(arts) >= limit:
            break
        mem = members.get(gjid) or []
        cts = created.get(gjid)
        ts = ms(cts)
        arts.append(mk("social.group", ts, f"WhatsApp group: {subjects.get(gjid) or gjid} ({len(mem)} participants)",
                       {"group": subjects.get(gjid) or gjid, "chat": chat_of(gjid), "jid": gjid, "participants": mem,
                        "participant_count": len(mem), **utc_keys(cts, ts)}, app, f"msgstore:group:{gjid}", SLUG))
        n_groups += 1
    return result(arts, comms, app, schema="msgstore (legacy)", messages=n_msgs, media=n_media, revoked=n_revoked,
                  locations=n_loc, groups=n_groups)


# ============================================================================ wa.db contacts
def _match_wadb(tables: set, conn, ctx) -> bool:
    return "wa_contacts" in tables and "jid" in cols(conn, "wa_contacts")


@sqlite_decoder("whatsapp_contacts", "android", _match_wadb)
def parse_wadb(conn, tables, limit, ctx):
    app = _app(ctx)
    wc = cols(conn, "wa_contacts")
    want = ["is_whatsapp_user", "status", "status_timestamp", "number", "raw_contact_id", "display_name",
            "given_name", "family_name", "wa_name", "nickname", "company", "title", "is_spam_reported"]
    sel = ", ".join(pick(wc, "", c) for c in want)
    vnames = {}
    if "wa_vnames" in tables and {"jid", "verified_name"} <= cols(conn, "wa_vnames"):
        vnames = {j: v for j, v in rows(conn, "SELECT jid, verified_name FROM wa_vnames")}
    arts = []
    skipped = 0
    for r in rows(conn, f"SELECT _id, jid, {sel} FROM wa_contacts ORDER BY _id"):
        if len(arts) >= limit:
            break
        rid, jid = r[0], text(r[1]) or ""
        d = dict(zip(want, r[2:]))
        if jid == "status@broadcast" or jid.endswith("@newsletter"):
            skipped += 1
            continue
        given = " ".join(x for x in (text(d["given_name"]), text(d["family_name"])) if x)
        name = given or text(d["display_name"]) or None
        p = wa_jid(jid)
        phones = [p] if p.startswith("+") else []
        num = text(d["number"])
        if num and num not in phones:
            phones.append(num)
        sts = ms(d["status_timestamp"])
        data = {"name": name, "wa_name": text(d["wa_name"]), "business_name": text(vnames.get(jid)),
                "phones": phones, "jid": jid, "whatsapp_user": bool(d["is_whatsapp_user"]) if d["is_whatsapp_user"]
                is not None else None, "status_text": text(d["status"]), "status_time": iso(sts),
                "nickname": text(d["nickname"]), "org": text(d["company"]), "job_title": text(d["title"]),
                "raw_contact_id": d["raw_contact_id"], "spam_reported": bool(d["is_spam_reported"]) or None,
                "kind": "group" if jid.endswith("@g.us") else None}
        title = name or text(d["wa_name"]) or p or jid
        arts.append(mk("contact", None, f"{title} · {app}", data, app, f"wa.db:wa_contacts:{rid}", SLUG))
    return result(arts, [], app, schema="wa.db", contacts=len(arts), skipped_channel_rows=skipped or None)
