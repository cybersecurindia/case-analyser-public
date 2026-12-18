"""macOS SQLite artifacts (structure-checked, names are only a pre-filter):

  * QuarantineEventsV2 (~/Library/Preferences/com.apple.LaunchServices.QuarantineEventsV2, table LSQuarantineEvent):
    every file downloaded / received by a quarantine-aware app -> ``web.download`` (URL, origin / referrer, agent
    app, sender for mail / messages attachments). LSQuarantineTimeStamp = Mac absolute time (UTC).
  * TCC.db (/Library/Application Support/com.apple.TCC/TCC.db system-wide, ~/Library/.../TCC.db per user; table
    access): privacy permissions (camera, microphone, screen recording, full disk access, accessibility ...)
    granted / denied per app -> ``privacy.permission``; last_modified = Unix seconds (UTC).
  * Notification Center db (…/com.apple.notificationcenter/db2/db; tables app + record): delivered notifications
    with title / subtitle / body from the bplist ``data`` blob -> ``app.notification``; delivered_date = Mac absolute
    time (UTC).
The generic SQLite extraction (tables, row text, WAL / journal recovery) also runs on these databases.
"""
from __future__ import annotations

import plistlib
from typing import Optional

from ..os_common import cols, iso, mac_abs, ok_ts, sqlite_conn, tables, with_generic
from . import art

QTYPES = {0: "web download", 1: "other download", 2: "email attachment", 3: "message attachment",
          4: "calendar attachment", 5: "other attachment"}
TCC_AUTH = {0: "denied", 1: "unknown", 2: "allowed", 3: "limited", 4: "add only"}
TCC_REASON = {1: "error", 2: "user consent", 3: "user set", 4: "system set", 5: "service policy", 6: "MDM policy",
              7: "override policy", 8: "missing usage string", 9: "prompt timeout", 10: "preflight unknown",
              11: "entitled", 12: "app type policy"}


def kind_of_tables(tset: set, conn) -> Optional[str]:
    if "LSQuarantineEvent" in tset:
        return "quarantine"
    if "access" in tset and {"service", "client"} <= cols(conn, "access"):
        return "tcc"
    if {"app", "record"} <= tset and {"delivered_date", "data"} <= cols(conn, "record"):
        return "notifications"
    return None


def quarantine(conn, name: str, limit: int) -> list:
    have = cols(conn, "LSQuarantineEvent")
    want = [c for c in ("LSQuarantineEventIdentifier", "LSQuarantineTimeStamp", "LSQuarantineAgentBundleIdentifier",
                        "LSQuarantineAgentName", "LSQuarantineDataURLString", "LSQuarantineSenderName",
                        "LSQuarantineSenderAddress", "LSQuarantineTypeNumber", "LSQuarantineOriginTitle",
                        "LSQuarantineOriginURLString") if c in have]
    arts = []
    for row in conn.execute(f"SELECT {', '.join(want)} FROM LSQuarantineEvent ORDER BY LSQuarantineTimeStamp"):
        if len(arts) >= limit:
            break
        r = dict(zip(want, row))
        ts = mac_abs(r.get("LSQuarantineTimeStamp"))
        url = r.get("LSQuarantineDataURLString")
        agent = r.get("LSQuarantineAgentName") or r.get("LSQuarantineAgentBundleIdentifier")
        qt = r.get("LSQuarantineTypeNumber")
        d = {"url": url, "origin_url": r.get("LSQuarantineOriginURLString"),
             "origin_title": r.get("LSQuarantineOriginTitle"), "agent": agent,
             "agent_bundle_id": r.get("LSQuarantineAgentBundleIdentifier"),
             "sender": r.get("LSQuarantineSenderName"), "sender_address": r.get("LSQuarantineSenderAddress"),
             "quarantine_type": QTYPES.get(qt, qt), "event_id": r.get("LSQuarantineEventIdentifier"),
             "browser": agent, "ts_basis": "LSQuarantineTimeStamp (Mac absolute time, UTC)"}
        arts.append(art("web.download", ts, f"Quarantined download via {agent or '?'}: {url or '?'}", d,
                        f"quarantine:{name}:{r.get('LSQuarantineEventIdentifier')}", "quarantine"))
    return arts


def tcc(conn, name: str, limit: int) -> list:
    have = cols(conn, "access")
    want = [c for c in ("service", "client", "client_type", "auth_value", "allowed", "auth_reason", "auth_version",
                        "last_modified", "indirect_object_identifier", "prompt_count", "flags") if c in have]
    arts = []
    for row in conn.execute(f"SELECT {', '.join(want)} FROM access"):
        if len(arts) >= limit:
            break
        r = dict(zip(want, row))
        if "auth_value" in r:
            state = TCC_AUTH.get(r["auth_value"], r["auth_value"])
        else:
            state = "allowed" if r.get("allowed") else "denied"
        svc = str(r.get("service") or "").replace("kTCCService", "")
        ts = ok_ts(r.get("last_modified"))
        d = {"service": r.get("service"), "service_name": svc, "client": r.get("client"),
             "client_type": {0: "bundle id", 1: "absolute path"}.get(r.get("client_type"), r.get("client_type")),
             "state": state, "auth_reason": TCC_REASON.get(r.get("auth_reason"), r.get("auth_reason")),
             "indirect_object": r.get("indirect_object_identifier"), "last_modified": iso(ts),
             "database": name,
             "ts_basis": "last_modified (Unix seconds, UTC)" if ts else None}
        arts.append(art("privacy.permission", ts, f"Privacy permission {svc}: {r.get('client')} {state}", d,
                        f"tcc:{name}:{svc}:{r.get('client')}", "tcc"))
    return arts


def _nc_payload(blob) -> dict:
    if not isinstance(blob, (bytes, bytearray)):
        return {}
    try:
        p = plistlib.loads(bytes(blob))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(p, dict):
        return {}
    req = p.get("req") if isinstance(p.get("req"), dict) else {}
    return {"title": req.get("titl"), "subtitle": req.get("subt"), "body": req.get("body"),
            "app": p.get("app"), "category": req.get("cate"), "thread": req.get("thre"),
            "date": mac_abs(p.get("date")) if isinstance(p.get("date"), (int, float)) else None}


def notifications(conn, name: str, limit: int) -> list:
    apps = {}
    if {"app_id", "identifier"} <= cols(conn, "app"):
        apps = dict(conn.execute("SELECT app_id, identifier FROM app"))
    rc = cols(conn, "record")
    sel = ", ".join(c if c in rc else "NULL" for c in ("rec_id", "app_id", "uuid", "data", "delivered_date",
                                                        "request_date", "presented"))
    arts = []
    for rec_id, app_id, uid, data, delivered, requested, presented in conn.execute(
            f"SELECT {sel} FROM record ORDER BY delivered_date"):
        if len(arts) >= limit:
            break
        pl = _nc_payload(data)
        ts = mac_abs(delivered) or pl.get("date")
        app = apps.get(app_id) or pl.get("app")
        txt = " — ".join(x for x in (pl.get("title"), pl.get("subtitle"), pl.get("body")) if x)
        d = {"app": app, "title": pl.get("title"), "subtitle": pl.get("subtitle"), "body": pl.get("body"),
             "category": pl.get("category"), "thread": pl.get("thread"), "presented": presented,
             "requested": iso(mac_abs(requested)), "record_id": rec_id,
             "uuid": uid.hex() if isinstance(uid, bytes) else uid,
             "ts_basis": "delivered_date (Mac absolute time, UTC)"}
        arts.append(art("app.notification", ts, f"Notification from {app or '?'}: {txt[:200] or '(no text)'}", d,
                        f"notification:{name}:{rec_id}", "notification_center"))
    return arts


def parse(opener, name: str, size: int, limit: int, opts) -> Optional[dict]:
    with sqlite_conn(opener, opts) as conn:
        kind = kind_of_tables(tables(conn), conn)
        if not kind:
            return None
        arts = {"quarantine": quarantine, "tcc": tcc, "notifications": notifications}[kind](conn, name, limit)
    lines = [f"{a['data'].get('source')} {iso(a['ts']) or '-'}  {a['title']}" for a in arts]
    r = {"artifacts": arts, "text": f"macOS {kind} database\n" + "\n".join(lines),
         "meta": {"os_artifact": f"macos_{kind}", "records": len(arts)}}
    return with_generic(opener, size, opts, name, r)
