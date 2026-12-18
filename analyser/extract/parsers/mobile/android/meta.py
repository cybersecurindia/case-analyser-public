"""Meta apps on Android: Instagram direct.db, Facebook Messenger threads_db2 and msys_database (Messenger and
Instagram's newer "msys" store). Best effort, schema-checked; schema reference ALEAPP instagram.py and
FacebookMessenger.py (MIT).

Instagram direct.db   messages(thread_id, user_id, timestamp µs, message_type, text, message JSON: user_id, item_id,
                      media / link / reel_share ...), threads(thread_id, thread_info JSON: thread_title, users /
                      recipients [{pk, username, full_name}], inviter), session(user_id = the account owner)
Messenger threads_db2 messages(msg_id, thread_key, timestamp_ms, text, sender JSON {user_key "FACEBOOK:<id>", name},
                      attachments JSON, shares JSON, generic_admin_message_extensible_data = calls / admin events),
                      threads(thread_key, name), thread_users(user_key, name, username, ...)
msys_database_<id>    messages(message_id, thread_key, timestamp_ms, sender_id, text, is_admin_message),
                      contacts(id, name, username, phone ...), threads(thread_key, thread_name), participants,
                      attachments(message_id, filename, title_text, playable_url, playable_url_mime_type),
                      _user_info(facebook_user_id = the account owner)
Direction is set only when the owner's id is stored in the same database (Instagram session, msys _user_info);
otherwise it is left unknown (not guessed).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import (ME, PLATFORM, add_comm, cols, iso, jload, mk, msg, path_has, pick, result, rows, text, unix,
                      utc_keys)


# ============================================================================ Instagram direct.db
def _match_ig(tables: set, conn, ctx) -> bool:
    return {"messages", "threads"} <= tables and {"thread_id", "message", "timestamp"} <= cols(conn, "messages") and \
        "thread_info" in cols(conn, "threads")


@sqlite_decoder("instagram", PLATFORM, _match_ig)
def parse_instagram_direct(conn, tables, limit, ctx):
    app = "Instagram"
    owner = None
    if "session" in tables and "user_id" in cols(conn, "session"):
        ids = [r[0] for r in rows(conn, "SELECT DISTINCT user_id FROM session WHERE user_id IS NOT NULL")]
        owner = str(ids[0]) if len(ids) == 1 else None
    titles, users = {}, {}
    for tid, info in rows(conn, "SELECT thread_id, thread_info FROM threads"):
        j = jload(info) or {}
        mem = {}
        for key in ("recipients", "users"):
            for u in j.get(key) or []:
                if isinstance(u, dict):
                    pk = str(u.get("pk") or u.get("pk_id") or u.get("id") or "")
                    if pk:
                        mem[pk] = u.get("username") or u.get("full_name") or pk
        inv = j.get("inviter")
        if isinstance(inv, dict) and (inv.get("pk") or inv.get("id")):
            mem.setdefault(str(inv.get("pk") or inv.get("id")), inv.get("username") or "")
        users[str(tid)] = mem
        titles[str(tid)] = j.get("thread_title") or ", ".join(sorted(v for v in mem.values() if v)) or str(tid)
    mc = cols(conn, "messages")
    q = (f"SELECT rowid, thread_id, timestamp, {pick(mc, '', 'message_type')}, {pick(mc, '', 'text')}, message, "
         f"{pick(mc, '', 'user_id')} FROM messages ORDER BY timestamp")
    arts, comms = [], []
    for rid, tid, tsv, mtype, txt, raw, uid in rows(conn, q):
        if len(arts) >= limit:
            break
        j = jload(raw) or {}
        ts = unix(tsv)
        sid = str(j.get("user_id") or uid or "")
        tid = str(tid)
        mem = users.get(tid, {})
        chat = titles.get(tid) or tid
        out = (sid == owner) if owner and sid else None
        sender = ME if out else (mem.get(sid) or (f"ig:{sid}" if sid else "(unknown)"))
        media = j.get("media") if isinstance(j.get("media"), dict) else {}
        url = None
        for k in ("image_versions2", "video_versions"):
            v = media.get(k)
            cands = v.get("candidates") if isinstance(v, dict) else v
            if isinstance(cands, list) and cands and isinstance(cands[0], dict):
                url = cands[0].get("url")
                break
        link = j.get("link") if isinstance(j.get("link"), dict) else {}
        body = text(txt) or j.get("text") or (link.get("text") if isinstance(link.get("text"), str) else None) or ""
        extra = {"chat_type": "group" if len(mem) > 1 else "personal_chat", "thread_id": tid, "sender_id": sid or None,
                 "item_type": text(mtype) or j.get("item_type"), "item_id": j.get("item_id"), "media_url": url,
                 "media_type": text(mtype) if text(mtype) not in (None, "text") else None,
                 "direction_basis": "session.user_id" if owner else "owner id not stored: direction unknown"}
        if text(mtype) == "video_call_event":
            ev = j.get("video_call_event") if isinstance(j.get("video_call_event"), dict) else {}
            body = body or f"[call event: {ev.get('action') or ev.get('description') or 'video call'}]"
        idx = len(arts)
        arts.append(msg(app, "instagram", f"direct.db:messages:{rid}", chat, sender, body, ts, tsv,
                        None if out is None else ("out" if out else "in"), **extra))
        if out:
            add_comm(comms, "chat", ME, f"group:{chat}" if len(mem) > 1 else (mem and next(iter(mem.values())) or chat),
                     ts, idx)
        elif out is False:
            add_comm(comms, "chat", sender, f"group:{chat}" if len(mem) > 1 else ME, ts, idx)
    return result(arts, comms, app, owner_id=owner, threads=len(titles))


# ============================================================================ Messenger threads_db2
def _match_threads_db2(tables: set, conn, ctx) -> bool:
    return "messages" in tables and {"msg_id", "thread_key", "timestamp_ms", "sender"} <= cols(conn, "messages")


@sqlite_decoder("messenger", PLATFORM, _match_threads_db2)
def parse_threads_db2(conn, tables, limit, ctx):
    app = "Messenger"
    names = {}
    if "threads" in tables and "thread_key" in cols(conn, "threads"):
        tc = cols(conn, "threads")
        names = {k: text(n) for k, n in rows(conn, f"SELECT thread_key, {pick(tc, '', 'name')} FROM threads")}
    mc = cols(conn, "messages")
    q = (f"SELECT rowid, msg_id, thread_key, timestamp_ms, {pick(mc, '', 'text')}, sender, "
         f"{pick(mc, '', 'attachments')}, {pick(mc, '', 'shares')}, {pick(mc, '', 'msg_type')}, "
         f"{pick(mc, '', 'generic_admin_message_extensible_data')}, {pick(mc, '', 'snippet')} FROM messages "
         f"ORDER BY timestamp_ms")
    arts, comms = [], []
    n_calls = 0
    for rid, mid, tkey, tsv, txt, snd, att, shares, mtype, admin, snippet in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = unix(tsv)
        s = jload(snd) or {}
        uk = str(s.get("user_key") or "")
        sid = uk.split(":", 1)[1] if ":" in uk else uk
        sender = text(s.get("name")) or (f"fb:{sid}" if sid else "(unknown)")
        chat = names.get(tkey) or text(tkey) or "(thread)"
        files = [a.get("filename") or a.get("mime_type") for a in (jload(att) or []) if isinstance(a, dict)]
        sh = [x.get("href") or x.get("name") for x in (jload(shares) or []) if isinstance(x, dict)]
        adm = jload(admin)
        if isinstance(adm, dict) and ("call_duration" in adm or "caller_id" in adm):
            dur = adm.get("call_duration")
            arts.append(mk("phone.call", ts, f"Messenger {'video ' if adm.get('video') else ''}call in {chat}",
                           {"thread": chat, "caller_id": adm.get("caller_id"), "duration_s": dur,
                            "video": bool(adm.get("video")) if adm.get("video") is not None else None,
                            "sender": sender, "admin_raw": adm, **utc_keys(tsv, ts)}, app,
                           f"threads_db2:call:{rid}", "messenger"))
            n_calls += 1
            continue
        if text(mtype) == "-1":
            continue
        idx = len(arts)
        arts.append(msg(app, "messenger", f"threads_db2:messages:{rid}", chat, sender, text(txt) or text(snippet) or "",
                        ts, tsv, None, sender_id=sid or None, thread_key=text(tkey), message_id=text(mid),
                        attachment=[f for f in files if f] or None, shared_links=[x for x in sh if x] or None,
                        msg_type_raw=mtype, system=True if adm else None,
                        direction_basis="owner id not stored in threads_db2: direction unknown"))
        add_comm(comms, "chat", sender, f"thread:{chat}", ts, idx)
    return result(arts, comms, app, schema="threads_db2", calls=n_calls or None)


# ============================================================================ msys_database
def _match_msys(tables: set, conn, ctx) -> bool:
    return {"messages", "contacts", "threads"} <= tables and \
        {"thread_key", "timestamp_ms", "sender_id", "text"} <= cols(conn, "messages")


@sqlite_decoder("messenger_msys", PLATFORM, _match_msys)
def parse_msys(conn, tables, limit, ctx):
    app = "Instagram" if path_has(ctx, "com.instagram", "ig_msys") else "Messenger"
    owner = None
    if "_user_info" in tables and "facebook_user_id" in cols(conn, "_user_info"):
        ids = [r[0] for r in rows(conn, "SELECT facebook_user_id FROM _user_info")]
        owner = str(ids[0]) if len(ids) == 1 and ids[0] is not None else None
    cc = cols(conn, "contacts")
    people = {}
    for cid, name, uname, phone in rows(conn, f"SELECT id, {pick(cc, '', 'name')}, {pick(cc, '', 'username')}, "
                                              f"{pick(cc, '', 'phone_number', 'phone')} FROM contacts"):
        people[str(cid)] = (text(name), text(uname), text(phone))
    tcols = cols(conn, "threads")
    tnames = {str(k): text(n) for k, n in rows(conn, f"SELECT thread_key, {pick(tcols, '', 'thread_name')} FROM threads")}
    parts: dict = {}
    if "participants" in tables and {"thread_key", "contact_id"} <= cols(conn, "participants"):
        for k, c in rows(conn, "SELECT thread_key, contact_id FROM participants"):
            parts.setdefault(str(k), []).append(str(c))
    att: dict = {}
    if "attachments" in tables and "message_id" in cols(conn, "attachments"):
        ac = cols(conn, "attachments")
        for m, fn, title, url, mime in rows(conn, f"SELECT message_id, {pick(ac, '', 'filename')}, "
                                                  f"{pick(ac, '', 'title_text')}, {pick(ac, '', 'playable_url')}, "
                                                  f"{pick(ac, '', 'playable_url_mime_type')} FROM attachments"):
            att.setdefault(m, []).append({"filename": text(fn), "title": text(title), "url": text(url),
                                          "mime": text(mime)})
    mc = cols(conn, "messages")
    q = (f"SELECT rowid, {pick(mc, '', 'message_id')}, thread_key, timestamp_ms, sender_id, text, "
         f"{pick(mc, '', 'is_admin_message')} FROM messages ORDER BY timestamp_ms")
    arts, comms = [], []
    for rid, mid, tkey, tsv, sid, txt, adm in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = unix(tsv)
        sid = str(sid) if sid is not None else ""
        k = str(tkey)
        members = [m for m in parts.get(k, []) if m != owner]
        chat = tnames.get(k) or ", ".join(filter(None, (people.get(m, (None,))[0] for m in members))) or k
        out = (sid == owner) if owner and sid else None
        sender = "(system)" if adm else (ME if out else (people.get(sid, (None,))[0] or (f"fb:{sid}" if sid else "(unknown)")))
        files = att.get(mid) or []
        is_group = len(members) > 1
        idx = len(arts)
        arts.append(msg(app, "messenger", f"msys:messages:{rid}", chat, sender, text(txt) or "", ts, tsv,
                        None if adm or out is None else ("out" if out else "in"), sender_id=sid or None,
                        thread_key=k, message_id=text(mid), chat_type="group" if is_group else "personal_chat",
                        attachment=[f.get("filename") or f.get("title") or f.get("mime") for f in files] or None,
                        attachment_urls=[f.get("url") for f in files if f.get("url")] or None,
                        direction_basis="_user_info.facebook_user_id" if owner else "owner id not stored"))
        if not adm and out is not None:
            other = f"group:{chat}" if is_group else (people.get(members[0], (None,))[0] or f"fb:{members[0]}"
                                                       if members else chat)
            add_comm(comms, "chat", ME if out else sender, other if out else (f"group:{chat}" if is_group else ME),
                     ts, idx)
    for cid, (name, uname, phone) in people.items():
        if len(arts) >= limit or cid == owner:
            continue
        arts.append(mk("contact", None, f"{name or uname or cid} · {app}",
                       {"name": name, "username": uname, "phones": [phone] if phone else [], "account_id": cid},
                       app, f"msys:contacts:{cid}", "messenger"))
    return result(arts, comms, app, schema="msys", owner_id=owner)
