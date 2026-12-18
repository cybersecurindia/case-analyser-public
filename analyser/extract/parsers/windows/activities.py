"""Windows Timeline: ActivitiesCache.db (Users\\<u>\\AppData\\Local\\ConnectedDevicesPlatform\\<id>\\).

Tables ``Activity`` (synchronised / local activities) and ``ActivityOperation`` (queued uploads; can hold activities
already removed from ``Activity``). Each row becomes a ``win.activity`` artifact:
  ActivityType 5 = app/file/URI opened (in focus), 6 = app in use (with active duration), 10 = clipboard (copy),
  16 = copy/paste operation, 11/12/15 = system/notification housekeeping (kept, labelled).
Times are Unix seconds (UTC): StartTime (ts), EndTime, LastModifiedTime, ExpirationTime, LastModifiedOnClient.
Clipboard text (ClipboardPayload, base64) is decoded when present (Windows stores it only with cloud clipboard).
"""
from __future__ import annotations

import base64
import json
import re
import uuid
from typing import Optional

from ..os_common import cols, ok_ts, sqlite_conn, tables, with_generic
from ._common import Capped, art, iso

SRC = "timeline"
ACT_TYPES = {2: "notification", 3: "Microsoft 365 / backup", 5: "opened (in focus)", 6: "in use",
             10: "clipboard copy", 11: "system", 12: "system", 15: "system", 16: "copy/paste"}


def is_activities(tset: set) -> bool:
    return "Activity" in tset and ("ActivityOperation" in tset or "Activity_PackageId" in tset)


def _json(v):
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    try:
        return json.loads(v)
    except (ValueError, TypeError):
        return None


def _app(appid) -> tuple[Optional[str], Optional[str]]:
    """AppId JSON list -> (best application id, platform)."""
    j = _json(appid)
    if not isinstance(j, list):
        return (str(appid) if appid else None), None
    best = None
    for pref in ("windows_win32", "x_exe_path", "windows_universal", "packageId"):
        for e in j:
            if isinstance(e, dict) and e.get("platform") == pref and e.get("application"):
                best = (e["application"], pref)
                break
        if best:
            break
    if not best:
        for e in j:
            if isinstance(e, dict) and e.get("application"):
                return e["application"], e.get("platform")
    return best or (None, None)


def _guid(v) -> Optional[str]:
    if isinstance(v, bytes) and len(v) == 16:
        return str(uuid.UUID(bytes=v)).upper()
    return str(v) if v else None


def _clip(v) -> Optional[str]:
    j = _json(v)
    if not isinstance(j, list):
        return None
    out = []
    for e in j:
        if isinstance(e, dict) and e.get("formatName") == "Text" and e.get("content"):
            try:
                out.append(base64.b64decode(e["content"]).decode("utf-8", "replace"))
            except (ValueError, TypeError):
                continue
    return "\n".join(out) or None


def parse_conn(conn, limit: int) -> dict:
    ts_ = tables(conn)
    arts = Capped(limit)
    lines = []
    counts = {}
    for table in ("Activity", "ActivityOperation"):
        if table not in ts_:
            continue
        have = cols(conn, table)
        want = [c for c in ("Id", "AppId", "ActivityType", "StartTime", "EndTime", "LastModifiedTime",
                            "ExpirationTime", "Payload", "ClipboardPayload", "PlatformDeviceId", "AppActivityId",
                            "Tag", "Group", "ActivityStatus", "LastModifiedOnClient", "OperationType", "ETag",
                            "IsLocalOnly", "CreatedInCloud", "PackageIdHash")
                if c in have]
        if not {"AppId", "StartTime"} <= set(want):
            continue
        sel = ", ".join(f'"{c}"' for c in want)
        n = 0
        for row in conn.execute(f'SELECT {sel} FROM "{table}" ORDER BY StartTime'):
            r = dict(zip(want, row))
            app, plat = _app(r.get("AppId"))
            pl = _json(r.get("Payload")) or {}
            if not isinstance(pl, dict):
                pl = {}
            at = r.get("ActivityType")
            start = ok_ts(r.get("StartTime"))
            end = ok_ts(r.get("EndTime"))
            clip = _clip(r.get("ClipboardPayload"))
            disp = pl.get("displayText") or pl.get("appDisplayName")
            content = pl.get("contentUri") or pl.get("description")
            short = re.split(r"[\\/]", app or "")[-1] or app or "?"
            what = ACT_TYPES.get(at, f"type {at}")
            title = f"Timeline: {short} {what}" + (f" — {disp}" if disp and disp != short else "") + \
                (f" ({content})" if content and content != disp else "")
            if clip:
                title += f": {' '.join(clip.split())[:120]}"
            d = {"table": table, "activity_id": _guid(r.get("Id")), "application": app, "platform": plat,
                 "activity_type": at, "activity_type_name": what, "display_text": disp,
                 "app_display_name": pl.get("appDisplayName"), "content_uri": pl.get("contentUri"),
                 "description": pl.get("description"),
                 "active_duration_s": pl.get("activeDurationSeconds"), "start": iso(start), "end": iso(end),
                 "last_modified": iso(ok_ts(r.get("LastModifiedTime"))),
                 "last_modified_on_client": iso(ok_ts(r.get("LastModifiedOnClient"))),
                 "expiration": iso(ok_ts(r.get("ExpirationTime"))),
                 "platform_device_id": r.get("PlatformDeviceId"), "app_activity_id": r.get("AppActivityId"),
                 "status": r.get("ActivityStatus"), "operation_type": r.get("OperationType"),
                 "is_local_only": r.get("IsLocalOnly"), "clipboard_text": clip[:8000] if clip else None,
                 "ts_basis": "StartTime (UTC)"}
            arts.add(art("win.activity", start, title, d, f"timeline:{table}:{d['activity_id']}", SRC))
            lines.append(f"{iso(start) or '-'}  {title}")
            n += 1
        counts[table] = n
    meta = {"windows_artifact": "timeline", "timeline_rows": counts,
            "support_note": "Windows Timeline (ActivitiesCache.db): Activity and ActivityOperation rows stored as "
                            "win.activity artifacts; times UTC (StartTime)."}
    if arts.dropped:
        meta["artifacts_dropped"] = arts.dropped
    return {"artifacts": arts.items, "text": "Windows Timeline (ActivitiesCache.db)\n" + "\n".join(lines),
            "meta": meta}


def parse(opener, name: str, size: int, limit: int, opts) -> Optional[dict]:
    with sqlite_conn(opener, opts) as conn:
        if not is_activities(tables(conn)):
            return None
        r = parse_conn(conn, limit)
    return with_generic(opener, size, opts, name, r)


# ------------------------------------------------------------------ Windows notifications (wpndatabase.db)
def is_wpn(tset: set) -> bool:
    return "Notification" in tset and "NotificationHandler" in tset


def parse_wpn(opener, name: str, size: int, limit: int, opts) -> Optional[dict]:
    """Users\\<u>\\AppData\\Local\\Microsoft\\Windows\\Notifications\\wpndatabase.db: toast / tile notifications.
    ArrivalTime / ExpiryTime are FILETIME (UTC); the toast XML payload's <text> elements are the visible text."""
    import html as _html
    from ._common import filetime
    with sqlite_conn(opener, opts) as conn:
        if not is_wpn(tables(conn)):
            return None
        hc = cols(conn, "NotificationHandler")
        handlers = {}
        if {"RecordId", "PrimaryId"} <= hc:
            handlers = dict(conn.execute("SELECT RecordId, PrimaryId FROM NotificationHandler"))
        nc = cols(conn, "Notification")
        want = [c for c in ("Id", "HandlerId", "Type", "Payload", "ArrivalTime", "ExpiryTime", "Tag", "Group")
                if c in nc]
        arts = Capped(limit)
        lines = []
        for row in conn.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in want)} FROM Notification'):
            r = dict(zip(want, row))
            p = r.get("Payload")
            xml = p.decode("utf-8", "replace") if isinstance(p, bytes) else (p or "")
            texts = [_html.unescape(t).strip() for t in re.findall(r"<text[^>]*>(.*?)</text>", xml, re.S)]
            texts = [t for t in texts if t]
            ts = filetime(r.get("ArrivalTime")) if isinstance(r.get("ArrivalTime"), int) else None
            app = handlers.get(r.get("HandlerId"))
            title = f"Notification ({r.get('Type') or 'toast'}) from {app or '?'}: {' — '.join(texts)[:200] or '(no text)'}"
            arts.add(art("app.notification", ts, title,
                         {"app": app, "texts": texts, "type": r.get("Type"), "tag": r.get("Tag"),
                          "group": r.get("Group"), "notification_id": r.get("Id"),
                          "expiry": iso(filetime(r["ExpiryTime"])) if isinstance(r.get("ExpiryTime"), int) else None,
                          "payload": xml[:8000], "platform": "windows", "ts_basis": "ArrivalTime (FILETIME, UTC)"},
                         f"wpn:{name}:{r.get('Id')}", "notifications"))
            lines.append(f"{iso(ts) or '-'}  {title}")
    r = {"artifacts": arts.items, "text": "Windows notifications (wpndatabase.db)\n" + "\n".join(lines),
         "meta": {"windows_artifact": "wpndatabase", "notifications": len(arts.items)}}
    return with_generic(opener, size, opts, name, r)
