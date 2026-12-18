"""iOS call log: CallHistory.storedata (Core Data, iOS 8+) and the legacy call_history.db (iOS <= 7).

/private/var/mobile/Library/CallHistoryDB/CallHistory.storedata
  ZCALLRECORD  Z_PK, ZDATE (Cocoa s), ZDURATION (s), ZORIGINATED (1 = outgoing), ZANSWERED, ZCALLTYPE
               (1 phone, 8 FaceTime video, 16 FaceTime audio, 0 third-party app via CallKit), ZSERVICE_PROVIDER
               (com.apple.Telephony, com.apple.FaceTime, net.whatsapp.WhatsApp, ...), ZADDRESS (TEXT or BLOB),
               ZNAME, ZISO_COUNTRY_CODE, ZLOCATION, ZDISCONNECTED_CAUSE, ZREAD, ZUNIQUE_ID, ZJUNKCONFIDENCE,
               ZCALL_CATEGORY (1 audio, 2 video, iOS 14+), ZFACE_TIME_DATA
  ZHANDLE + Z_<n>REMOTEPARTICIPANTHANDLES  remote participants of group / FaceTime calls (iOS 13+)
call_history.db (legacy) table ``call``: address, date (Unix s), duration, flags (bit 0 = outgoing, 4 = phone,
16 = FaceTime), read.

Schema reference: iLEAPP callHistory.py / callHistoryGroupCall.py (MIT, Alexis Brignoni et al.).
Direction: ZORIGINATED = 1 -> out; incoming and ZANSWERED = 0 -> missed (iLEAPP also shows these as "No" answered;
ZDISCONNECTED_CAUSE is kept raw because its meaning differs per provider).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import ME, cocoa, cols, mk, party, pick, result, text, unix, utc_keys

CALL_TYPES = {0: "Third-party app", 1: "Phone call", 8: "FaceTime video", 16: "FaceTime audio"}
PROVIDERS = {"com.apple.telephony": "Phone", "com.apple.facetime": "FaceTime", "net.whatsapp.whatsapp": "WhatsApp",
             "net.whatsapp.whatsappsmb": "WhatsApp Business", "ph.telegra.telegraph": "Telegram",
             "org.whispersystems.signal": "Signal", "com.skype.skype": "Skype", "com.viber": "Viber",
             "com.facebook.messenger": "Messenger", "com.burbn.instagram": "Instagram", "jp.naver.line": "LINE",
             "com.microsoft.skype.teams": "Teams", "us.zoom.videomeetings": "Zoom", "com.google.duo": "Google Meet",
             "com.tencent.xin": "WeChat", "com.imo.imoim": "imo", "com.snapchat.snapchat": "Snapchat"}


def _provider_app(sp, calltype) -> str:
    s = (text(sp) or "").strip()
    if s:
        return PROVIDERS.get(s.lower(), s)
    if calltype in (8, 16):
        return "FaceTime"
    return "Phone"


def _match(tables: set, conn, ctx) -> bool:
    if "ZCALLRECORD" in tables:
        return {"ZDATE", "ZADDRESS"} <= cols(conn, "ZCALLRECORD")
    if "call" in tables and "ZCALLRECORD" not in tables:
        return {"address", "date", "duration", "flags"} <= cols(conn, "call")
    return False


def _participants(conn, tables: set) -> dict:
    """call Z_PK -> [handle values] from the many-to-many join table (its name and column numbers vary)."""
    out: dict = {}
    if "ZHANDLE" not in tables:
        return out
    hc = cols(conn, "ZHANDLE")
    if "ZVALUE" not in hc:
        return out
    for t in tables:
        if not (t.startswith("Z_") and t.endswith("REMOTEPARTICIPANTHANDLES")):
            continue
        jc = sorted(cols(conn, t))
        rec = [c for c in jc if c.endswith("REMOTEPARTICIPANTCALLS")]
        han = [c for c in jc if c.endswith("REMOTEPARTICIPANTHANDLES")]
        if not rec or not han:
            continue
        try:
            for cid, val in conn.execute(f'SELECT j."{rec[0]}", h.ZVALUE FROM "{t}" j '
                                         f'JOIN ZHANDLE h ON h.Z_PK = j."{han[0]}"'):
                v = text(val)
                if v:
                    out.setdefault(cid, []).append(v)
        except Exception:  # noqa: BLE001 - schema variant: participants are an extra
            continue
    return out


def _art(i, ts, raw, number_raw, name, direction, dur, app, extra, tail):
    other = party(number_raw) or (text(name) or "")
    label = text(name) or other or "(unknown number)"
    arrow = {"out": "Outgoing call to", "in": "Incoming call from", "missed": "Missed call from"}.get(direction,
                                                                                                    "Call with")
    dtxt = f" ({int(dur // 60)}:{int(dur % 60):02d})" if dur else ""
    data = {"direction": direction, "duration_s": dur, "number": party(number_raw) or None,
            "number_raw": text(number_raw), "name": text(name), "ts": ts, **extra, **utc_keys(raw, ts)}
    a = mk("phone.call", ts, f"{arrow} {label}{dtxt}" + (f" · {app}" if app not in ("Phone",) else ""),
           data, app, tail, slug="callhistory")
    return a, other


@sqlite_decoder("ios.callhistory", "ios", _match)
def parse(conn, tables: set, limit: int, ctx):
    arts, comms = [], []
    if "ZCALLRECORD" in tables:
        c = cols(conn, "ZCALLRECORD")
        f = {k: pick(c, "", k) for k in ("ZDURATION", "ZORIGINATED", "ZANSWERED", "ZCALLTYPE", "ZSERVICE_PROVIDER",
                                         "ZNAME", "ZISO_COUNTRY_CODE", "ZLOCATION", "ZDISCONNECTED_CAUSE", "ZREAD",
                                         "ZUNIQUE_ID", "ZJUNKCONFIDENCE", "ZCALL_CATEGORY", "ZHANDLE_TYPE")}
        parts = _participants(conn, tables)
        q = ("SELECT Z_PK, ZDATE, ZADDRESS, " + ", ".join(f[k] for k in f) + " FROM ZCALLRECORD ORDER BY ZDATE, Z_PK")
        for row in conn.execute(q):
            if len(arts) >= limit:
                break
            pk, date, addr = row[0], row[1], row[2]
            v = dict(zip(f.keys(), row[3:]))
            ts = cocoa(date)
            ctype = v["ZCALLTYPE"]
            app = _provider_app(v["ZSERVICE_PROVIDER"], ctype)
            out = v["ZORIGINATED"] == 1
            answered = v["ZANSWERED"]
            direction = "out" if out else ("missed" if answered == 0 else "in")
            try:
                dur = float(v["ZDURATION"]) if v["ZDURATION"] is not None else None
            except (TypeError, ValueError):
                dur = None
            others = parts.get(pk) or []
            video = (ctype == 8) or (v["ZCALL_CATEGORY"] == 2)
            extra = {"direction_raw": {"ZORIGINATED": v["ZORIGINATED"], "ZANSWERED": answered},
                     "answered": None if answered is None else bool(answered),
                     "call_type": CALL_TYPES.get(ctype, ctype), "call_type_raw": ctype,
                     "service_provider": text(v["ZSERVICE_PROVIDER"]), "video": video,
                     "country_code": (text(v["ZISO_COUNTRY_CODE"]) or "").upper() or None,
                     "location": text(v["ZLOCATION"]), "disconnected_cause": v["ZDISCONNECTED_CAUSE"],
                     "read": v["ZREAD"], "call_id": text(v["ZUNIQUE_ID"]),
                     "junk_confidence": v["ZJUNKCONFIDENCE"], "handle_type": v["ZHANDLE_TYPE"],
                     "participants": [party(p) or p for p in others] if len(others) > 1 else None,
                     "end_ts": (ts + dur) if ts is not None and dur else None,
                     "source_table": "ZCALLRECORD"}
            a, other = _art(pk, ts, date, addr if text(addr) else (others[0] if others else None), v["ZNAME"],
                            direction, dur, app, extra, f"table=ZCALLRECORD;pk={pk}")
            idx = len(arts)
            arts.append(a)
            recips = [party(p) or p for p in others] if len(others) > 1 else ([other] if other else [])
            for r in recips:
                s, t = (ME, r) if out else (r, ME)
                comms.append({"channel": "call", "sender": s, "recipient": t, "ts": ts, "artifact_index": idx})
        return result(arts, comms, "Call history (iOS)", calls=len(arts), store="CallHistory.storedata")
    # legacy call_history.db
    c = cols(conn, "call")
    q = (f'SELECT ROWID, address, date, duration, flags, {pick(c, "", "read")}, {pick(c, "", "country_code")} '
         "FROM call ORDER BY date")
    for rid, addr, date, dur, flags, read, cc in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = unix(date)
        flags = int(flags or 0)
        out = bool(flags & 1)
        app = "FaceTime" if flags & 16 else "Phone"
        extra = {"flags_raw": flags, "read": read, "country_code": text(cc), "source_table": "call"}
        try:
            dur = float(dur) if dur is not None else None
        except (TypeError, ValueError):
            dur = None
        a, other = _art(rid, ts, date, addr, None, "out" if out else "in", dur, app, extra, f"table=call;rowid={rid}")
        idx = len(arts)
        arts.append(a)
        if other:
            s, t = (ME, other) if out else (other, ME)
            comms.append({"channel": "call", "sender": s, "recipient": t, "ts": ts, "artifact_index": idx})
    return result(arts, comms, "Call history (iOS legacy)", calls=len(arts), store="call_history.db")
