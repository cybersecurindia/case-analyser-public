"""Android telephony providers: SMS / MMS (mmssms.db), contacts (contacts2.db) and the call log (calllog.db).

mmssms.db (com.android.providers.telephony; AOSP Telephony.Sms / Telephony.Mms public contract):
  sms     _id, thread_id, address, date (ms UTC), date_sent, type (1 inbox, 2 sent, 3 draft, 4 outbox, 5 failed,
          6 queued), read, seen, status, body, service_center, sub_id, locked, error_code (+ ``deleted`` on some
          OEM builds)
  pdu     MMS headers: _id, thread_id, date (SECONDS UTC), msg_box (1 inbox, 2 sent, 3 draft, 4 outbox), sub
          (subject), m_type, m_id, read
  part    MMS parts: mid -> pdu._id, ct (content type), text, name / cl (file name), _data (path of the stored part)
  addr    MMS parties: msg_id -> pdu._id, address, type (137 from, 151 to, 130 cc, 129 bcc)
  Bank / UPI alerts among the incoming SMS are decoded into ``finance.transaction`` (see _finance.py).
contacts2.db (ContactsContract): raw_contacts (+ deleted flag, account), data rows typed by mimetypes (name,
  phone_v2, email_v2, organization, postal-address_v2, nickname, note, website, im, contact_event, and app
  profile rows such as WhatsApp / Telegram / Signal that show which messengers a number uses), accounts.
  One ``contact`` per aggregated contact (contact_id). Older Android keeps the call log in contacts2.db ``calls``.
calllog.db (CallLog.Calls): number, date (ms), duration (s), type (1 incoming, 2 outgoing, 3 missed, 4 voicemail,
  5 rejected, 6 blocked, 7 answered externally), features (bit 0 video), name, geocoded_location, countryiso,
  subscription / phone account, via_number, block_reason, call_screening_app_name.
"""
from __future__ import annotations

from .. import sqlite_decoder
from . import _finance
from ._common import (ME, PLATFORM, add_comm, clean_path, cols, iso, mk, ms, msg, party, pick, result, rows, text,
                      to_int, unix, utc_keys)

SMS_OUT = {2: "sent", 3: "draft", 4: "outbox", 5: "failed", 6: "queued"}
MMS_BOX = {1: "inbox", 2: "sent", 3: "draft", 4: "outbox"}
CALL_TYPES = {1: "incoming", 2: "outgoing", 3: "missed", 4: "voicemail", 5: "rejected", 6: "blocked",
              7: "answered externally"}
MIME = "vnd.android.cursor.item/"


# ============================================================================ SMS / MMS
def _match_sms(tables: set, conn, ctx) -> bool:
    if "sms" in tables and {"address", "body", "date"} <= cols(conn, "sms"):
        return True
    return {"pdu", "part", "addr"} <= tables and "msg_box" in cols(conn, "pdu")


@sqlite_decoder("android_sms", PLATFORM, _match_sms)
def parse_mmssms(conn, tables, limit, ctx):
    app = "SMS (Android)"
    arts, comms = [], []
    n_sms = n_mms = 0
    if "sms" in tables:
        sc = cols(conn, "sms")
        q = (f"SELECT _id, address, body, date, {pick(sc, '', 'type')}, {pick(sc, '', 'thread_id')}, "
             f"{pick(sc, '', 'date_sent')}, {pick(sc, '', 'read')}, {pick(sc, '', 'status')}, "
             f"{pick(sc, '', 'service_center')}, {pick(sc, '', 'sub_id')}, {pick(sc, '', 'deleted')}, "
             f"{pick(sc, '', 'subject')}, {pick(sc, '', 'locked')}, {pick(sc, '', 'error_code')} FROM sms "
             f"ORDER BY date, _id")
        for rid, addr, body, date, typ, thread, sent, read, status, smsc, sub, deleted, subj, locked, err in rows(conn, q):
            if len(arts) >= limit:
                break
            ts = ms(date)
            other = party(addr) or (text(addr) or "(unknown)")
            t = to_int(typ)
            outgoing = t in SMS_OUT
            s, r = (ME, other) if outgoing else (other, ME)
            extra = {"box": SMS_OUT.get(t, "inbox" if t == 1 else None), "type_raw": typ, "thread_id": thread,
                     "date_sent": iso(ms(sent)), "read": bool(read) if read is not None else None,
                     "status_raw": status, "service_center": text(smsc), "subscription_id": sub,
                     "subject": text(subj), "locked": bool(locked) or None, "error_code": err or None,
                     "address_raw": text(addr), "chat_type": "personal_chat"}
            if to_int(deleted):
                extra.update(deleted=True, note="row flagged deleted by the provider (OEM 'deleted' column)")
            idx = len(arts)
            arts.append(msg(app, "sms", f"mmssms:sms:{rid}", other, s, body, ts, date, "out" if outgoing else "in",
                            **extra))
            if t != 3:      # drafts were never sent
                add_comm(comms, "sms", s, r, ts, idx)
            n_sms += 1
    if {"pdu", "part", "addr"} <= tables and len(arts) < limit:
        n_mms = _mms(conn, arts, comms, limit)
    fin, skipped = _finance.from_messages(arts, limit, mk, app, "sms")
    arts.extend(fin)
    return result(arts, comms, app, sms=n_sms, mms=n_mms, finance_transactions=len(fin),
                  finance_alerts_from_numeric_senders=skipped or None)


def _mms(conn, arts, comms, limit) -> int:
    app = "MMS (Android)"
    pc, prc, ac = cols(conn, "pdu"), cols(conn, "part"), cols(conn, "addr")
    parts: dict = {}
    if "mid" in prc:
        q = (f"SELECT mid, {pick(prc, '', 'ct')}, {pick(prc, '', 'text')}, {pick(prc, '', 'name', 'cl')}, "
             f"{pick(prc, '', '_data')}, {pick(prc, '', 'seq')} FROM part ORDER BY mid, seq, _id")
        for mid, ct, txt, name, data, seq in rows(conn, q):
            parts.setdefault(mid, []).append((text(ct) or "", text(txt), text(name), clean_path(data)))
    addrs: dict = {}
    if "msg_id" in ac:
        for mid, a, typ in rows(conn, f"SELECT msg_id, address, {pick(ac, '', 'type')} FROM addr ORDER BY _id"):
            addrs.setdefault(mid, []).append((text(a) or "", to_int(typ)))
    q = (f"SELECT _id, {pick(pc, '', 'date')}, msg_box, {pick(pc, '', 'thread_id')}, {pick(pc, '', 'sub')}, "
         f"{pick(pc, '', 'm_type')}, {pick(pc, '', 'read')}, {pick(pc, '', 'm_id')}, {pick(pc, '', 'date_sent')} "
         f"FROM pdu ORDER BY date, _id")
    n = 0
    for rid, date, box, thread, subj, mtype, read, m_id, sent in rows(conn, q):
        if len(arts) >= limit:
            break
        ts = unix(date)
        b = to_int(box)
        outgoing = b in (2, 3, 4)
        al = addrs.get(rid, [])
        frm = [party(a) for a, t in al if t == 137 and a and a != "insert-address-token"]
        to = [party(a) for a, t in al if t in (151, 130, 129) and a and a != "insert-address-token"]
        others = to if outgoing else frm
        chat = ", ".join(sorted(set(others or to or frm))) or f"thread {thread}"
        texts = [t for ct, t, _, _ in parts.get(rid, []) if ct.startswith("text/plain") and t]
        files = [(n_ or d or ct) for ct, _, n_, d in parts.get(rid, [])
                 if not ct.startswith("text/plain") and ct != "application/smil"]
        paths = [d for ct, _, _, d in parts.get(rid, []) if d and not ct.startswith("text/plain")]
        sender = ME if outgoing else (frm[0] if frm else "(unknown)")
        body = "\n".join(texts)
        extra = {"box": MMS_BOX.get(b), "box_raw": box, "thread_id": thread, "subject": text(subj),
                 "m_type_raw": mtype, "message_id": text(m_id), "read": bool(read) if read is not None else None,
                 "date_sent": iso(unix(sent)), "attachment": files or None, "part_paths": paths or None,
                 "recipients": to or None, "chat_type": "group" if len(set(others)) > 1 else "personal_chat",
                 "kind": "mms"}
        idx = len(arts)
        arts.append(msg(app, "sms", f"mmssms:pdu:{rid}", chat, sender, body, ts, date, "out" if outgoing else "in",
                        **extra))
        if b != 3:
            if outgoing:
                for o in to[:10]:
                    add_comm(comms, "sms", ME, o, ts, idx)
            elif frm:
                add_comm(comms, "sms", frm[0], ME, ts, idx)
        n += 1
    return n


# ============================================================================ call log
def _call_art(app: str, slug: str, tail: str, number, date, dur, typ, features, name, extra: dict) -> dict:
    ts = ms(date)
    t = to_int(typ)
    direction = {1: "in", 2: "out", 3: "missed", 4: "in", 5: "in", 6: "in", 7: "in"}.get(t)
    num = party(number) or text(number)
    d = {"direction": direction, "call_type": CALL_TYPES.get(t), "type_raw": typ, "number": num,
         "number_raw": text(number), "name": text(name), "duration_s": dur,
         "video": bool((to_int(features) or 0) & 1) if features is not None else None, "features_raw": features,
         **extra, **utc_keys(date, ts)}
    arrow = {"out": "Outgoing call to", "in": "Incoming call from", "missed": "Missed call from"}.get(direction or "",
                                                                                                    "Call with")
    label = text(name) or num or "(unknown number)"
    if text(name) and num:
        label = f"{text(name)} ({num})"
    dtxt = f" ({int(dur) // 60}:{int(dur) % 60:02d})" if to_int(dur) else ""
    if CALL_TYPES.get(t) in ("rejected", "blocked", "voicemail"):
        dtxt += f" [{CALL_TYPES[t]}]"
    return mk("phone.call", ts, f"{arrow} {label}{dtxt}", d, app, tail, slug)


def _calls(conn, arts, comms, limit, app="Phone", slug="calllog", db="calllog") -> int:
    cc = cols(conn, "calls")
    extra_cols = ["countryiso", "geocoded_location", "numberlabel", "subscription_id", "phone_account_address",
                  "via_number", "block_reason", "call_screening_app_name", "is_read", "new", "normalized_number",
                  "presentation", "transcription", "voicemail_uri", "last_modified", "post_dial_digits",
                  "subscription_component_name", "data_usage"]
    sel = ", ".join(pick(cc, "", c) for c in extra_cols)
    q = (f"SELECT _id, number, date, {pick(cc, '', 'duration')}, {pick(cc, '', 'type')}, {pick(cc, '', 'features')}, "
         f"{pick(cc, '', 'name')}, {sel} FROM calls ORDER BY date, _id")
    n = 0
    for r in rows(conn, q):
        if len(arts) >= limit:
            break
        rid, number, date, dur, typ, feat, name = r[:7]
        e = dict(zip(extra_cols, r[7:]))
        comp = text(e.pop("subscription_component_name"))
        extra = {k: (text(v) if isinstance(v, (str, bytes)) else v) for k, v in e.items()}
        extra["last_modified"] = iso(ms(e.get("last_modified")))
        extra["presentation_raw"] = extra.pop("presentation")
        if comp:
            extra["phone_account_component"] = comp
            pkg = comp.split("/")[0]
            if pkg and "telephony" not in pkg and "telecom" not in pkg:
                extra["calling_app_package"] = pkg
        a = _call_art(app, slug, f"{db}:calls:{rid}", number, date, dur, typ, feat, name, extra)
        idx = len(arts)
        arts.append(a)
        num = a["data"].get("number")
        if num:
            out = a["data"].get("direction") == "out"
            add_comm(comms, "call", ME if out else num, num if out else ME, a["ts"], idx)
        n += 1
    return n


# CallLog.Calls columns that only the Android provider writes (a generic "calls" table has none / few of them)
_ANDROID_CALL_COLS = {"countryiso", "presentation", "subscription_id", "subscription_component_name",
                      "phone_account_address", "numbertype", "numberlabel", "is_read", "new", "normalized_number",
                      "formatted_number", "features", "via_number", "last_modified", "data_usage", "voicemail_uri"}


def _match_calllog(tables: set, conn, ctx) -> bool:
    if "calls" not in tables or "raw_contacts" in tables:
        return False
    c = cols(conn, "calls")
    return {"number", "date", "duration", "type"} <= c and len(c & _ANDROID_CALL_COLS) >= 2


@sqlite_decoder("android_calllog", PLATFORM, _match_calllog)
def parse_calllog(conn, tables, limit, ctx):
    arts, comms = [], []
    n = _calls(conn, arts, comms, limit)
    return result(arts, comms, "Phone", calls=n)


# ============================================================================ contacts2.db
def _match_contacts(tables: set, conn, ctx) -> bool:
    return {"raw_contacts", "data", "mimetypes"} <= tables and "raw_contact_id" in cols(conn, "data")


_APP_MIME = {"com.whatsapp": "WhatsApp", "com.whatsapp.w4b": "WhatsApp Business", "org.telegram": "Telegram",
             "org.thoughtcrime.securesms": "Signal", "com.viber": "Viber", "com.google.android.apps.tachyon": "Duo/Meet",
             "com.facebook": "Messenger", "jp.naver.line": "LINE", "com.imo": "imo", "com.truecaller": "Truecaller",
             "com.skype": "Skype", "com.snapchat": "Snapchat"}


def _app_of_mime(mt: str):
    m = mt[len(MIME):] if mt.startswith(MIME) else mt
    m = m.replace("vnd.", "", 1)
    for k, v in _APP_MIME.items():
        if m.startswith(k):
            return v
    return None


@sqlite_decoder("android_contacts", PLATFORM, _match_contacts)
def parse_contacts2(conn, tables, limit, ctx):
    app = "Contacts (Android)"
    rc = cols(conn, "raw_contacts")
    accounts = {}
    if "accounts" in tables:
        acn = cols(conn, "accounts")
        for aid, an, at in rows(conn, f"SELECT _id, {pick(acn, '', 'account_name')}, {pick(acn, '', 'account_type')} "
                                      f"FROM accounts"):
            accounts[aid] = (text(an), text(at))
    q = (f"SELECT _id, {pick(rc, '', 'contact_id')}, {pick(rc, '', 'deleted')}, {pick(rc, '', 'display_name')}, "
         f"{pick(rc, '', 'account_id')}, {pick(rc, '', 'account_name')}, {pick(rc, '', 'account_type')}, "
         f"{pick(rc, '', 'times_contacted')}, {pick(rc, '', 'last_time_contacted')}, {pick(rc, '', 'starred')}, "
         f"{pick(rc, '', 'custom_ringtone')}, {pick(rc, '', 'send_to_voicemail')} FROM raw_contacts ORDER BY _id")
    raw: dict = {}
    for rid, cid, deleted, dname, aid, an, at, times, last, starred, ring, vm in rows(conn, q):
        acct = accounts.get(aid) or (text(an), text(at))
        raw[rid] = {"contact_id": cid if cid is not None else f"raw{rid}", "deleted": to_int(deleted) == 1,
                    "display_name": text(dname), "account": acct, "times_contacted": times,
                    "last_contacted": ms(last), "starred": bool(starred) or None, "send_to_voicemail": bool(vm) or None}
    mimes = {mid: text(m) or "" for mid, m in rows(conn, "SELECT _id, mimetype FROM mimetypes")}
    dc = cols(conn, "data")
    dsel = ", ".join(pick(dc, "", f"data{i}") for i in range(1, 6))
    data: dict = {}
    for r in rows(conn, f"SELECT raw_contact_id, mimetype_id, {dsel} FROM data ORDER BY _id"):
        data.setdefault(r[0], []).append((mimes.get(r[1], ""), r[2:]))
    # aggregate per contact_id
    agg: dict = {}
    for rid, rcd in raw.items():
        c = agg.setdefault(rcd["contact_id"], {"raw_ids": [], "names": [], "phones": [], "emails": [], "orgs": [],
                                                "addresses": [], "nicknames": [], "notes": [], "websites": [],
                                                "ims": [], "events": [], "apps": [], "accounts": [], "deleted": [],
                                                "times": None, "last": None, "starred": None, "vm": None})
        c["raw_ids"].append(rid)
        c["deleted"].append(rcd["deleted"])
        if rcd["display_name"]:
            c["names"].append(rcd["display_name"])
        an, at = rcd["account"]
        if an or at:
            acc = f"{an or ''} ({at})" if at else an
            if acc not in c["accounts"]:
                c["accounts"].append(acc)
        if rcd["times_contacted"]:
            c["times"] = (c["times"] or 0) + (to_int(rcd["times_contacted"]) or 0)
        if rcd["last_contacted"]:
            c["last"] = max(c["last"] or 0, rcd["last_contacted"])
        c["starred"] = c["starred"] or rcd["starred"]
        c["vm"] = c["vm"] or rcd["send_to_voicemail"]
        for mt, (d1, d2, d3, d4, d5) in data.get(rid, []):
            d1s = text(d1)
            if mt == MIME + "name":
                if d1s:
                    c["names"].insert(0, d1s)
            elif mt == MIME + "phone_v2":
                if d1s:
                    p = party(d1s) or d1s
                    if p not in c["phones"]:
                        c["phones"].append(p)
            elif mt == MIME + "email_v2":
                if d1s and d1s.lower() not in c["emails"]:
                    c["emails"].append(d1s.lower())
            elif mt == MIME + "organization":
                o = " - ".join(x for x in (d1s, text(d4)) if x)
                if o:
                    c["orgs"].append(o)
            elif mt == MIME + "postal-address_v2":
                if d1s:
                    c["addresses"].append(d1s)
            elif mt == MIME + "nickname":
                if d1s:
                    c["nicknames"].append(d1s)
            elif mt == MIME + "note":
                if d1s:
                    c["notes"].append(d1s)
            elif mt == MIME + "website":
                if d1s:
                    c["websites"].append(d1s)
            elif mt == MIME + "im":
                if d1s:
                    c["ims"].append(d1s)
            elif mt == MIME + "contact_event":
                if d1s:
                    c["events"].append({"date": d1s, "type_raw": d2})
            else:
                a = _app_of_mime(mt)
                if a:
                    entry = {"app": a, "value": d1s, "label": text(d3) or text(d2)}
                    if entry not in c["apps"]:
                        c["apps"].append(entry)
    arts = []
    n_deleted = 0
    for cid, c in agg.items():
        if len(arts) >= limit:
            break
        name = next(iter(c["names"]), None)
        deleted = bool(c["deleted"]) and all(c["deleted"])
        n_deleted += deleted
        d = {"name": name, "phones": c["phones"], "emails": c["emails"], "org": "; ".join(dict.fromkeys(c["orgs"])),
             "addresses": c["addresses"], "nicknames": c["nicknames"], "notes": "\n".join(c["notes"]) or None,
             "websites": c["websites"], "ims": c["ims"], "events": c["events"], "linked_apps": c["apps"],
             "accounts": c["accounts"], "times_contacted": c["times"], "last_contacted": iso(c["last"]),
             "starred": c["starred"], "send_to_voicemail": c["vm"], "contact_id": cid, "raw_contact_ids": c["raw_ids"]}
        if deleted:
            d.update(deleted=True, note="raw_contacts.deleted = 1 (marked for deletion, not yet purged by sync)")
        title = name or (c["phones"] or c["emails"] or ["(no name)"])[0]
        if deleted:
            title = "[Deleted] " + title
        arts.append(mk("contact", c["last"], title, d, app, f"contacts2:contact:{cid}", "contacts"))
    comms: list = []
    n_calls = 0
    if "calls" in tables and {"number", "date"} <= cols(conn, "calls"):
        n_calls = _calls(conn, arts, comms, limit, db="contacts2")
    return result(arts, comms, app, contacts=len(arts) - n_calls, deleted_contacts=n_deleted or None,
                  calls=n_calls or None)
