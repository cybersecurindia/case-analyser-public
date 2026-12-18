"""iOS pattern-of-life databases: KnowledgeC.db (CoreDuet) and interactionC.db (CoreDuet people / interactions).

KnowledgeC.db (/private/var/mobile/Library/CoreDuet/Knowledge/knowledgeC.db, and per-user
/private/var/mobile/Library/Knowledge/knowledgeC.db)
  ZOBJECT              Z_PK, ZSTREAMNAME, ZSTARTDATE / ZENDDATE / ZCREATIONDATE (Cocoa s), ZSECONDSFROMGMT,
                       ZVALUESTRING (bundle id / URL / event), ZVALUEINTEGER, ZVALUEDOUBLE, ZUUID, ZSOURCE,
                       ZSTRUCTUREDMETADATA
  ZSOURCE              ZDEVICEID (peer device for synced events, empty = this device), ZBUNDLEID
  ZSTRUCTUREDMETADATA  one column per metadata key, named Z_DK<KIND>METADATAKEY__<FIELD>; read generically
Streams normalised (everything else is kept as a generic ``phone.event`` with the stream name and raw values):
  /app/inFocus, /app/usage, /app/activity, /app/webUsage, /app/intents, /media/nowPlaying -> ``app.usage``
  /notification/usage                                                    -> ``app.notification``
  /device/isLocked, /display/isBacklit, /device/isPluggedIn, /device/batteryPercentage, /settings/doNotDisturb,
  /device/isCharging, /device/airplaneMode                               -> ``device.state``
  /safari/history                                                        -> ``web.visit``
interactionC.db (/private/var/mobile/Library/CoreDuet/People/interactionC.db)
  ZINTERACTIONS  ZSTARTDATE / ZENDDATE / ZCREATIONDATE, ZBUNDLEID, ZTARGETBUNDLEID, ZDIRECTION (raw), ZMECHANISM,
                 ZSENDER -> ZCONTACTS, ZRECIPIENTCOUNT, ZACCOUNT, ZDOMAINIDENTIFIER, ZGROUPNAME, ZCONTENTURL
  ZCONTACTS      ZDISPLAYNAME, ZIDENTIFIER (phone / e-mail / handle), ZPERSONID
-> ``phone.event`` (event ``contact_interaction``). No comms edges are emitted: the same communications are
normally present in the source app's own database; interactionC is kept as corroboration (it often survives
deletion of the messages themselves).

Schema reference: iLEAPP knowledgeC.py / knowledgeCAppStreams.py / interactionCcontacts.py (MIT).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import cocoa, cols, mk, party, pick, result, text, utc_keys

USAGE_STREAMS = {"/app/inFocus": "in_focus", "/app/usage": "usage", "/app/activity": "activity",
                 "/app/webUsage": "web_usage", "/app/intents": "intent", "/media/nowPlaying": "now_playing",
                 "/app/install": "install", "/app/locationActivity": "location_activity"}
STATE_STREAMS = {"/device/isLocked": "locked", "/display/isBacklit": "backlight", "/device/isPluggedIn": "plugged_in",
                 "/device/batteryPercentage": "battery_percent", "/settings/doNotDisturb": "do_not_disturb",
                 "/device/isCharging": "charging", "/device/airplaneMode": "airplane_mode",
                 "/device/lowPowerMode": "low_power_mode", "/watch/nearby": "watch_nearby",
                 "/bluetooth/isConnected": "bluetooth_connected", "/carplay/isConnected": "carplay_connected"}
BOOL_STATES = {"locked", "backlight", "plugged_in", "do_not_disturb", "charging", "airplane_mode", "low_power_mode",
               "watch_nearby", "bluetooth_connected", "carplay_connected"}
STATE_WORDS = {"locked": ("unlocked", "locked"), "backlight": ("screen off", "screen on"),
               "plugged_in": ("unplugged", "plugged in")}
_SKIP_MD = {"Z_PK", "Z_ENT", "Z_OPT"}


def _md_key(col: str) -> str:
    return (col.split("__", 1)[1] if "__" in col else col[1:] if col.startswith("Z") else col).lower()


def _md_val(v):
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    return v


def _is_knowledgec(tables: set, conn, ctx) -> bool:
    return {"ZOBJECT", "ZSOURCE", "ZSTRUCTUREDMETADATA"} <= tables and "ZSTREAMNAME" in cols(conn, "ZOBJECT")


@sqlite_decoder("ios.knowledgec", "ios", _is_knowledgec)
def parse_knowledgec(conn, tables: set, limit: int, ctx):
    oc, sc = cols(conn, "ZOBJECT"), cols(conn, "ZSOURCE")
    mcols = sorted(c for c in cols(conn, "ZSTRUCTUREDMETADATA") if c not in _SKIP_MD)
    msel = "".join(f', m."{c}"' for c in mcols)
    q = (f"SELECT o.Z_PK, o.ZSTREAMNAME, {pick(oc, 'o', 'ZSTARTDATE')}, {pick(oc, 'o', 'ZENDDATE')}, "
         f"{pick(oc, 'o', 'ZCREATIONDATE')}, {pick(oc, 'o', 'ZSECONDSFROMGMT')}, {pick(oc, 'o', 'ZVALUESTRING')}, "
         f"{pick(oc, 'o', 'ZVALUEINTEGER')}, {pick(oc, 'o', 'ZVALUEDOUBLE')}, {pick(oc, 'o', 'ZUUID')}, "
         f"{pick(sc, 's', 'ZDEVICEID')}, {pick(sc, 's', 'ZBUNDLEID')}{msel} FROM ZOBJECT o "
         f"LEFT JOIN ZSOURCE s ON s.Z_PK = {pick(oc, 'o', 'ZSOURCE')} "
         f"LEFT JOIN ZSTRUCTUREDMETADATA m ON m.Z_PK = {pick(oc, 'o', 'ZSTRUCTUREDMETADATA')} "
         f"WHERE o.ZSTREAMNAME IS NOT NULL ORDER BY {pick(oc, 'o', 'ZSTARTDATE')}, o.Z_PK")
    arts = []
    streams: dict = {}
    generic_cap, generic, generic_skipped = max(1000, limit // 4), 0, 0
    for row in conn.execute(q):
        if len(arts) >= limit:
            break
        pk, stream, start, end, created, gmt, vstr, vint, vdbl, uuid, dev, sbundle = row[:12]
        md = {_md_key(c): _md_val(v) for c, v in zip(mcols, row[12:]) if v not in (None, "")}
        stream = text(stream) or ""
        streams[stream] = streams.get(stream, 0) + 1
        ts, te = cocoa(start), cocoa(end)
        dur = round(te - ts, 3) if ts is not None and te is not None and te >= ts else None
        base = {"stream": stream, "start_ts": ts, "end_ts": te, "duration_s": dur, "created_ts": cocoa(created),
                "utc_offset_s": gmt, "value_string": text(vstr), "value_integer": vint, "value_double": vdbl,
                "uuid": text(uuid) if not isinstance(uuid, bytes) else uuid.hex(), "source_device_id": text(dev),
                "synced_from_other_device": True if text(dev) else None, "source_bundle_id": text(sbundle),
                "metadata": md or None, "source_table": "ZOBJECT", **utc_keys(start, ts)}
        tail = f"table=ZOBJECT;pk={pk}"
        if stream in USAGE_STREAMS:
            kind = USAGE_STREAMS[stream]
            bundle = text(vstr) if kind in ("in_focus", "usage", "web_usage", "install") else (
                md.get("bundleid") or text(sbundle) or text(vstr))
            base.update({"usage_kind": kind, "bundle_id": bundle,
                         "launch_reason": md.get("launchreason"),
                         "url": md.get("webpageurl") or md.get("itemrelatedcontenturl"),
                         "domain": md.get("webdomain"), "title": md.get("title"),
                         "activity_type": md.get("activitytype"), "content": md.get("contentdescription")})
            extra = base.get("domain") or base.get("title") or ""
            ttl = f"{kind.replace('_', ' ').capitalize()}: {bundle or '(unknown app)'}" + (f" · {extra}" if extra else "")
            if dur:
                ttl += f" ({int(dur // 60)}:{int(dur % 60):02d})"
            arts.append(mk("app.usage", ts, ttl, base, "KnowledgeC", tail, slug="knowledgec"))
        elif stream == "/notification/usage":
            bundle = md.get("bundleid") or text(sbundle)
            base.update({"bundle_id": bundle, "event": text(vstr), "notification_id": md.get("identifier")})
            arts.append(mk("app.notification", ts, f"Notification {text(vstr) or ''}: {bundle or '(unknown app)'}",
                           base, "KnowledgeC", tail, slug="knowledgec"))
        elif stream in STATE_STREAMS:
            st = STATE_STREAMS[stream]
            val = bool(vint) if st in BOOL_STATES and vint is not None else (vint if vint is not None else vdbl)
            base.update({"state": st, "value": val})
            word = STATE_WORDS.get(st, (f"{st} off", f"{st} on"))[1 if val else 0] if isinstance(val, bool) \
                else f"{st.replace('_', ' ')} = {val}"
            arts.append(mk("device.state", ts, f"Device: {word}" + (f" for {int(dur)} s" if dur else ""), base,
                           "KnowledgeC", tail, slug="knowledgec"))
        elif stream == "/safari/history":
            url = text(vstr) or md.get("url")
            base.update({"url": url, "title": md.get("title"), "browser": "Safari"})
            arts.append(mk("web.visit", ts, md.get("title") or url or "(no url)", base, "KnowledgeC", tail,
                           slug="knowledgec"))
        else:
            generic += 1
            if generic > generic_cap:      # unmapped streams must not crowd out the normalised ones
                generic_skipped += 1
                continue
            ttl = f"{stream}: " + str(text(vstr) or (vint if vint is not None else "") or md.get("bundleid") or "")
            arts.append(mk("phone.event", ts, ttl, {"event_kind": "knowledgec", **base}, "KnowledgeC", tail,
                           slug="knowledgec"))
    return result(arts, [], "KnowledgeC (iOS pattern of life)", streams=streams,
                  unmapped_stream_rows_skipped=generic_skipped or None)


def _is_interactionc(tables: set, conn, ctx) -> bool:
    return {"ZINTERACTIONS", "ZCONTACTS"} <= tables


@sqlite_decoder("ios.interactionc", "ios", _is_interactionc)
def parse_interactionc(conn, tables: set, limit: int, ctx):
    ic, cc = cols(conn, "ZINTERACTIONS"), cols(conn, "ZCONTACTS")
    names = ("ZSTARTDATE", "ZENDDATE", "ZCREATIONDATE", "ZBUNDLEID", "ZTARGETBUNDLEID", "ZDIRECTION", "ZMECHANISM",
             "ZISRESPONSE", "ZRECIPIENTCOUNT", "ZACCOUNT", "ZDOMAINIDENTIFIER", "ZGROUPNAME", "ZCONTENTURL",
             "ZDERIVEDINTENTIDENTIFIER", "ZUUID")
    sender_join = "ZSENDER" in ic
    q = ("SELECT i.Z_PK, " + ", ".join(pick(ic, "i", n) for n in names) +
         (f", {pick(cc, 'c', 'ZDISPLAYNAME')}, {pick(cc, 'c', 'ZIDENTIFIER')}, {pick(cc, 'c', 'ZPERSONID')} "
          "FROM ZINTERACTIONS i LEFT JOIN ZCONTACTS c ON c.Z_PK = i.ZSENDER" if sender_join else
          ", NULL, NULL, NULL FROM ZINTERACTIONS i") + " ORDER BY i.ZSTARTDATE, i.Z_PK")
    arts = []
    for row in conn.execute(q):
        if len(arts) >= limit:
            break
        pk = row[0]
        v = dict(zip(names, row[1:16]))
        dname, ident, pid = row[16:19]
        ts, te = cocoa(v["ZSTARTDATE"]), cocoa(v["ZENDDATE"])
        who = text(dname) or text(ident) or "(no sender contact)"
        data = {"event_kind": "contact_interaction", "bundle_id": text(v["ZBUNDLEID"]),
                "target_bundle_id": text(v["ZTARGETBUNDLEID"]), "direction_raw": v["ZDIRECTION"],
                "mechanism_raw": v["ZMECHANISM"], "is_response": v["ZISRESPONSE"],
                "recipient_count": v["ZRECIPIENTCOUNT"], "account": text(v["ZACCOUNT"]),
                "domain_identifier": text(v["ZDOMAINIDENTIFIER"]), "group_name": text(v["ZGROUPNAME"]),
                "content_url": text(v["ZCONTENTURL"]), "intent": text(v["ZDERIVEDINTENTIDENTIFIER"]),
                "sender_name": text(dname), "sender_identifier": text(ident),
                "sender_party": party(ident) or None, "sender_person_id": text(pid),
                "start_ts": ts, "end_ts": te, "created_ts": cocoa(v["ZCREATIONDATE"]),
                "source_table": "ZINTERACTIONS", **utc_keys(v["ZSTARTDATE"], ts)}
        arts.append(mk("phone.event", ts, f"Interaction via {text(v['ZBUNDLEID']) or '(unknown app)'}: {who}"
                       + (f" · group {text(v['ZGROUPNAME'])}" if text(v["ZGROUPNAME"]) else ""), data,
                       "interactionC", f"table=ZINTERACTIONS;pk={pk}", slug="interactionc"))
    return result(arts, [], "interactionC (iOS contact interactions)", interactions=len(arts))
