"""WhatsApp for iOS (shared app-group container group.net.whatsapp.WhatsApp.shared / ...WhatsAppSMB.shared).

ChatStorage.sqlite
  ZWACHATSESSION   Z_PK, ZCONTACTJID, ZPARTNERNAME (contact / group subject), ZSESSIONTYPE (0 one-to-one, 1 group,
                   2 broadcast, 3 status), ZLASTMESSAGEDATE, ZARCHIVED
  ZWAMESSAGE       Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE / ZSENTDATE (Cocoa s), ZFROMJID, ZTOJID, ZTEXT,
                   ZMESSAGETYPE, ZGROUPMEMBER, ZMEDIAITEM, ZSTARRED, ZMESSAGESTATUS, ZSTANZAID, ZGROUPEVENTTYPE
  ZWAGROUPMEMBER   Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZFIRSTNAME, ZISADMIN, ZISACTIVE
  ZWAMEDIAITEM     ZMESSAGE, ZMEDIALOCALPATH (relative to <container>/Message/), ZMEDIAURL, ZTITLE, ZFILESIZE,
                   ZLATITUDE / ZLONGITUDE (location messages), ZVCARDNAME, ZVCARDSTRING, ZMOVIEDURATION
  ZWAPROFILEPUSHNAME  ZJID -> ZPUSHNAME
ContactsV2.sqlite  ZWAADDRESSBOOKCONTACT: ZFULLNAME, ZGIVENNAME, ZPHONENUMBER, ZPHONENUMBERLABEL, ZWHATSAPPID,
                   ZABOUTTEXT, ZABOUTTIMESTAMP, ZIDENTIFIER, ZLID
CallHistory.sqlite ZWACDCALLEVENT (ZDATE, ZDURATION, ZOUTCOME, ZCALLIDSTRING, ZGROUPCALLCREATORUSERJIDSTRING,
                   Z1CALLEVENTS) + ZWACDCALLEVENTPARTICIPANT (Z1PARTICIPANTS, ZJIDSTRING) + ZWAAGGREGATECALLEVENT
                   (ZINCOMING, ZVIDEO, ZMISSED)

Schema reference: iLEAPP whatsApp.py (MIT). Message type labels below are the community reading of ZMESSAGETYPE
(iLEAPP, published blog posts); the raw value is always kept in ``message_type_raw``.
"""
from __future__ import annotations

from .. import sqlite_decoder
from ... import comm_fanout
from ._common import ME, cocoa, cols, mk, pick, result, text, utc_keys, wa_jid

APP = "WhatsApp"
MSG_TYPES = {0: "text", 1: "image", 2: "video", 3: "audio", 4: "contact", 5: "location", 6: "group event",
             7: "link", 8: "document", 10: "system / call", 11: "gif", 14: "deleted", 15: "sticker", 46: "poll"}
SESSION_TYPES = {0: "direct", 1: "group", 2: "broadcast", 3: "status"}


def _is_chatstorage(tables: set, conn, ctx) -> bool:
    return {"ZWAMESSAGE", "ZWACHATSESSION"} <= tables


def _is_contactsv2(tables: set, conn, ctx) -> bool:
    return "ZWAADDRESSBOOKCONTACT" in tables and "ZWAMESSAGE" not in tables


def _is_wa_calls(tables: set, conn, ctx) -> bool:
    return {"ZWACDCALLEVENT", "ZWACDCALLEVENTPARTICIPANT"} <= tables


def _app_of(ctx) -> str:
    p = ((ctx.path or "") + " " + (ctx.name or "")).lower()
    return "WhatsApp Business" if "whatsappsmb" in p else APP


@sqlite_decoder("ios.whatsapp", "ios", _is_chatstorage)
def parse_chats(conn, tables: set, limit: int, ctx):
    app = _app_of(ctx)
    sc = cols(conn, "ZWACHATSESSION")
    sessions = {}
    q = (f"SELECT Z_PK, {pick(sc, '', 'ZCONTACTJID')}, {pick(sc, '', 'ZPARTNERNAME')}, "
         f"{pick(sc, '', 'ZSESSIONTYPE')}, {pick(sc, '', 'ZARCHIVED')} FROM ZWACHATSESSION")
    for pk, jid, pname, stype, archived in conn.execute(q):
        jid = text(jid) or ""
        group = stype == 1 or jid.endswith("@g.us")
        sessions[pk] = {"jid": jid, "name": text(pname) or wa_jid(jid) or f"chat {pk}", "group": group,
                        "type": SESSION_TYPES.get(stype, stype), "archived": archived, "members": []}
    members = {}
    if "ZWAGROUPMEMBER" in tables:
        gc = cols(conn, "ZWAGROUPMEMBER")
        q = (f"SELECT Z_PK, {pick(gc, '', 'ZCHATSESSION')}, {pick(gc, '', 'ZMEMBERJID')}, "
             f"{pick(gc, '', 'ZCONTACTNAME', 'ZFIRSTNAME')}, {pick(gc, '', 'ZISADMIN')} FROM ZWAGROUPMEMBER")
        for pk, sess, mjid, mname, admin in conn.execute(q):
            members[pk] = {"jid": text(mjid), "party": wa_jid(mjid), "name": text(mname), "admin": admin}
            if sess in sessions and wa_jid(mjid):
                sessions[sess]["members"].append(wa_jid(mjid))
    push = {}
    if "ZWAPROFILEPUSHNAME" in tables and {"ZJID", "ZPUSHNAME"} <= cols(conn, "ZWAPROFILEPUSHNAME"):
        push = {text(j): text(n) for j, n in conn.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME")}
    media = {}
    if "ZWAMEDIAITEM" in tables:
        ic = cols(conn, "ZWAMEDIAITEM")
        names = ("ZMESSAGE", "ZMEDIALOCALPATH", "ZMEDIAURL", "ZTITLE", "ZFILESIZE", "ZLATITUDE", "ZLONGITUDE",
                 "ZVCARDNAME", "ZVCARDSTRING", "ZMOVIEDURATION", "ZXMPPTHUMBPATH")
        for row in conn.execute("SELECT Z_PK, " + ", ".join(pick(ic, "", n) for n in names) + " FROM ZWAMEDIAITEM"):
            media[row[0]] = dict(zip(names, row[1:]))
        by_msg = {v["ZMESSAGE"]: v for v in media.values() if v.get("ZMESSAGE") is not None}
    else:
        by_msg = {}
    mc = cols(conn, "ZWAMESSAGE")
    names = ("ZCHATSESSION", "ZISFROMME", "ZMESSAGEDATE", "ZSENTDATE", "ZFROMJID", "ZTOJID", "ZTEXT", "ZMESSAGETYPE",
             "ZGROUPMEMBER", "ZMEDIAITEM", "ZSTARRED", "ZMESSAGESTATUS", "ZSTANZAID", "ZGROUPEVENTTYPE", "ZPUSHNAME")
    q = ("SELECT Z_PK, " + ", ".join(pick(mc, "", n) for n in names) +
         f" FROM ZWAMESSAGE ORDER BY {pick(mc, '', 'ZMESSAGEDATE')}, Z_PK")
    arts, comms, gps = [], [], []
    for row in conn.execute(q):
        if len(arts) >= limit:
            break
        pk = row[0]
        v = dict(zip(names, row[1:]))
        ts = cocoa(v["ZMESSAGEDATE"])
        s = sessions.get(v["ZCHATSESSION"]) or {"jid": "", "name": "(unknown chat)", "group": False, "members": []}
        from_me = bool(v["ZISFROMME"])
        mtype = v["ZMESSAGETYPE"]
        gm = members.get(v["ZGROUPMEMBER"]) if v["ZGROUPMEMBER"] is not None else None
        if from_me:
            sender = ME
        elif s["group"]:
            sender = (gm or {}).get("party") or wa_jid(v["ZFROMJID"]) or "(unknown)"
            if sender == wa_jid(s["jid"]):
                sender = (gm or {}).get("party") or "(unknown group member)"
        else:
            sender = wa_jid(v["ZFROMJID"]) or wa_jid(s["jid"]) or "(unknown)"
        mi = media.get(v["ZMEDIAITEM"]) if v["ZMEDIAITEM"] is not None else None
        mi = mi or by_msg.get(pk)
        body = text(v["ZTEXT"]) or ""
        data = {"chat": s["name"], "chat_jid": s["jid"], "chat_type": "group" if s["group"] else s.get("type"),
                "sender": sender, "sender_name": (gm or {}).get("name") or push.get(text(v["ZFROMJID"]) or ""),
                "text": body, "ts": ts, "direction": "out" if from_me else "in",
                "message_type": MSG_TYPES.get(mtype, f"type {mtype}"), "message_type_raw": mtype,
                "from_jid": text(v["ZFROMJID"]), "to_jid": text(v["ZTOJID"]), "stanza_id": text(v["ZSTANZAID"]),
                "starred": True if v["ZSTARRED"] else None, "status_raw": v["ZMESSAGESTATUS"],
                "group_event_type": v["ZGROUPEVENTTYPE"], "sent_ts": cocoa(v["ZSENTDATE"]),
                "deleted_by_sender": True if mtype == 14 else None, "push_name": text(v["ZPUSHNAME"]),
                **utc_keys(v["ZMESSAGEDATE"], ts)}
        lat = lon = None
        if mi:
            path = text(mi.get("ZMEDIALOCALPATH"))
            if path:
                data["attachment"] = path
                data["attachments"] = [path]
                data["attachment_container_path"] = "Message/" + path.lstrip("/")
            data.update({"media_url": text(mi.get("ZMEDIAURL")), "media_title": text(mi.get("ZTITLE")),
                         "media_size": mi.get("ZFILESIZE"), "media_thumb": text(mi.get("ZXMPPTHUMBPATH")),
                         "vcard_name": text(mi.get("ZVCARDNAME")), "vcard": text(mi.get("ZVCARDSTRING")),
                         "media_duration": mi.get("ZMOVIEDURATION")})
            try:
                la, lo = float(mi.get("ZLATITUDE")), float(mi.get("ZLONGITUDE"))
                if (la or lo) and -90 <= la <= 90 and -180 <= lo <= 180:
                    lat, lon = la, lo
                    data["lat"], data["lon"] = la, lo
            except (TypeError, ValueError):
                pass
        if not body:
            label = data.get("media_title") or data.get("attachment") or data.get("vcard_name")
            body = f"[{data['message_type']}]" + (f" {label}" if label else "")
            if lat is not None:
                body += f" {lat:.5f}, {lon:.5f}"
        idx = len(arts)
        arts.append(mk("chat.message", ts, f"{sender}: {body[:120]}", data, app, f"table=ZWAMESSAGE;pk={pk}",
                       slug="whatsapp"))
        if lat is not None:
            gps.append(mk("media.gps", ts, f"WhatsApp location in {s['name']} from {sender}",
                          {"lat": lat, "lon": lon, "chat": s["name"], "sender": sender, "message_pk": pk,
                           "source_label": "WhatsApp location message", **utc_keys(v["ZMESSAGEDATE"], ts)},
                          app, f"table=ZWAMEDIAITEM;message={pk}", slug="whatsapp"))
        if mtype in (6, 10):              # group events / system notices: no communication edge
            continue
        partner = wa_jid(s["jid"])
        if s["group"]:
            others = [ME] + [m for m in s["members"] if m != sender]
            comm_fanout(comms, "chat", sender, others, ts, idx, s["name"])
        elif partner:
            a, b = (ME, partner) if from_me else (sender, ME)
            comms.append({"channel": "chat", "sender": a, "recipient": b, "ts": ts, "artifact_index": idx})
    n_msgs = len(arts)
    arts.extend(gps)                       # appended last: comms indexes stay valid
    return result(arts, comms, f"{app} (iOS)", messages=n_msgs, chats=len(sessions), locations=len(gps))


@sqlite_decoder("ios.whatsapp.contacts", "ios", _is_contactsv2)
def parse_contacts(conn, tables: set, limit: int, ctx):
    app = _app_of(ctx)
    c = cols(conn, "ZWAADDRESSBOOKCONTACT")
    names = ("ZFULLNAME", "ZGIVENNAME", "ZPHONENUMBER", "ZPHONENUMBERLABEL", "ZWHATSAPPID", "ZABOUTTEXT",
             "ZABOUTTIMESTAMP", "ZIDENTIFIER", "ZLID", "ZBUSINESSNAME")
    arts = []
    for row in conn.execute("SELECT Z_PK, " + ", ".join(pick(c, "", n) for n in names) +
                            " FROM ZWAADDRESSBOOKCONTACT ORDER BY Z_PK"):
        if len(arts) >= limit:
            break
        pk = row[0]
        v = dict(zip(names, row[1:]))
        phone = text(v["ZPHONENUMBER"])
        waid = text(v["ZWHATSAPPID"])
        about_ts = cocoa(v["ZABOUTTIMESTAMP"])
        name = text(v["ZFULLNAME"]) or text(v["ZGIVENNAME"]) or text(v["ZBUSINESSNAME"])
        lab = text(v["ZPHONENUMBERLABEL"])
        data = {"name": name, "phones": [phone] if phone else [], "whatsapp_id": waid,
                "whatsapp_party": wa_jid(waid) if waid else None, "phone_label": lab.replace("_$!<", "").replace(
                    ">!$_", "") if lab else None, "about": text(v["ZABOUTTEXT"]), "about_ts": about_ts,
                "identifier": text(v["ZIDENTIFIER"]), "lid": text(v["ZLID"]),
                "business_name": text(v["ZBUSINESSNAME"])}
        arts.append(mk("contact", None, (name or phone or waid or "(no name)") + f" · {app}", data, app,
                       f"table=ZWAADDRESSBOOKCONTACT;pk={pk}", slug="whatsapp"))
    return result(arts, [], f"{app} contacts (iOS ContactsV2)", contacts=len(arts))


@sqlite_decoder("ios.whatsapp.calls", "ios", _is_wa_calls)
def parse_calls(conn, tables: set, limit: int, ctx):
    app = _app_of(ctx)
    ec = cols(conn, "ZWACDCALLEVENT")
    pc = cols(conn, "ZWACDCALLEVENTPARTICIPANT")
    link_e = pick(ec, "e", "Z1CALLEVENTS")
    parts: dict = {}
    if "Z1PARTICIPANTS" in pc and "ZJIDSTRING" in pc:
        for k, j in conn.execute("SELECT Z1PARTICIPANTS, ZJIDSTRING FROM ZWACDCALLEVENTPARTICIPANT"):
            if j:
                parts.setdefault(k, []).append(text(j))
    agg = "ZWAAGGREGATECALLEVENT" in tables and "Z1CALLEVENTS" in ec
    ac = cols(conn, "ZWAAGGREGATECALLEVENT") if agg else set()
    q = (f"SELECT e.Z_PK, {pick(ec, 'e', 'ZDATE')}, {pick(ec, 'e', 'ZDURATION')}, {pick(ec, 'e', 'ZOUTCOME')}, "
         f"{pick(ec, 'e', 'ZCALLIDSTRING')}, {pick(ec, 'e', 'ZGROUPCALLCREATORUSERJIDSTRING')}, "
         f"{pick(ec, 'e', 'ZGROUPJIDSTRING')}, {pick(ec, 'e', 'ZBYTESSENT')}, {pick(ec, 'e', 'ZBYTESRECEIVED')}, "
         f"{link_e}, {pick(ac, 'a', 'ZINCOMING')}, {pick(ac, 'a', 'ZVIDEO')}, {pick(ac, 'a', 'ZMISSED')} "
         "FROM ZWACDCALLEVENT e " + ("LEFT JOIN ZWAAGGREGATECALLEVENT a ON a.Z_PK = e.Z1CALLEVENTS " if agg else "") +
         f"ORDER BY {pick(ec, 'e', 'ZDATE')}, e.Z_PK")
    arts, comms = [], []
    for pk, date, dur, outcome, cid, creator, gjid, sent, recv, link, incoming, video, missed in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(date)
        ps = [p for p in parts.get(link if link is not None else pk, []) if p]
        creator = text(creator)
        if incoming is not None:
            out = not incoming
        elif creator and ps:
            out = creator not in ps
        else:
            out = None
        is_missed = bool(missed) or outcome == 1
        direction = "out" if out else ("missed" if is_missed and out is False else ("in" if out is False else None))
        others = [wa_jid(p) for p in ps]
        label = ", ".join(others) or "(unknown)"
        try:
            dur = float(dur) if dur is not None else None
        except (TypeError, ValueError):
            dur = None
        arrow = {"out": "Outgoing", "in": "Incoming", "missed": "Missed"}.get(direction or "", "")
        data = {"direction": direction, "duration_s": dur, "number": others[0] if len(others) == 1 else None,
                "participants": others, "outcome_raw": outcome, "call_id": text(cid),
                "group_jid": text(gjid), "creator_jid": creator, "video": None if video is None else bool(video),
                "bytes_sent": sent, "bytes_received": recv, "ts": ts, **utc_keys(date, ts)}
        idx = len(arts)
        arts.append(mk("phone.call", ts, f"{arrow} WhatsApp {'video ' if video else ''}call · {label}".replace(
            "  ", " ").strip(), data, app, f"table=ZWACDCALLEVENT;pk={pk}", slug="whatsapp"))
        for o in others:
            if out is None:
                continue
            a, b = (ME, o) if out else (o, ME)
            comms.append({"channel": "call", "sender": a, "recipient": b, "ts": ts, "artifact_index": idx})
    return result(arts, comms, f"{app} calls (iOS CallHistory.sqlite)", calls=len(arts))
