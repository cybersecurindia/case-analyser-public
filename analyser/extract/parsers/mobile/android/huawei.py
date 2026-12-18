"""Huawei / Honor HiSuite and KoBackup "clone" databases (``contact.db``, ``calllog.db``, ``sms.db``, ``calendar.db``,
``Memo.db`` ...) - the per-app databases inside a Huawei backup (analyser/ingest/logical/huawei_backup.py places them
under ``huawei_backup/db/``).

Huawei's backup engine copies an Android content provider into a SQLite file whose tables are named after the
provider tables with a ``_tb`` suffix and keep the provider's columns:

  contact.db   raw_contacts_tb (_id, deleted, account_*, times_contacted, last_time_contacted, starred ...),
               data_tb (raw_contact_id, mimetype as TEXT 'vnd.android.cursor.item/phone_v2' ..., data1..data15)
  calllog.db   calls_tb (number, date ms, duration s, type 1 in / 2 out / 3 missed / 5 rejected / 6 blocked, name,
               countryiso, geocoded_location, subscription_id ...)
  sms.db       sms_tb (address, date ms, type 1 inbox / 2 sent, body, read, thread_id ... - often no _id), and for MMS
               pdu_tb (date in SECONDS, msg_box), part_tb (mid, ct, text, name, cl), addr_tb (msg_id, address,
               type 137 from / 151 to)
  calendar.db  Events_tb (title, dtstart / dtend ms, eventLocation, description, allDay, rrule, deleted ...)
  Memo.db      ``*note_items_tb`` (content, created, modified, favorite) + ``*note_items_new_tb`` (html_content,
               delete_flag), or ``notes_tb`` on some versions

Matched by STRUCTURE (the ``_tb`` tables and their columns), never by path alone. Contacts, call log and SMS / MMS are
decoded by the AOSP telephony decoders (android/telephony.py) through TEMP views that give the ``_tb`` tables the
provider's names - so a Huawei backup yields exactly the same artifact types and communication records as a phone
file system. Calendar events and notes are decoded here. Every artifact carries ``source_format: 'Huawei HiSuite /
KoBackup backup'`` and ``source_table``.

Table / column names follow public open-source exporters (hisuite-backup-decrypt, MIT; MobileRevelator templates)
and the published OpenHarmony / Huawei clone constants; they are not verified against every EMUI / HarmonyOS version
(docs/validation/huawei-backup.md).
"""
from __future__ import annotations

import re

from .. import sqlite_decoder
from ._common import PLATFORM, cols, iso, mk, result, rows, text, to_int, unix, utc_keys

SOURCE = "Huawei HiSuite / KoBackup backup"


def _find(tables: set, name: str):
    low = name.lower()
    return next((t for t in tables if t.lower() == low), None)


def _note_tables(tables: set):
    items = next((t for t in sorted(tables) if t.lower().endswith("note_items_tb")), None)
    new = next((t for t in sorted(tables) if t.lower().endswith("note_items_new_tb")), None)
    return items or _find(tables, "notes_tb"), new


def _match(tables: set, conn, ctx) -> bool:
    rc, dt = _find(tables, "raw_contacts_tb"), _find(tables, "data_tb")
    if rc and dt and {"raw_contact_id"} <= cols(conn, dt) and ("mimetype" in cols(conn, dt)
                                                                or "mimetype_id" in cols(conn, dt)):
        return True
    c = _find(tables, "calls_tb")
    if c and {"number", "date", "type"} <= cols(conn, c):
        return True
    s = _find(tables, "sms_tb")
    if s and {"address", "body", "date"} <= cols(conn, s):
        return True
    p, pt, a = _find(tables, "pdu_tb"), _find(tables, "part_tb"), _find(tables, "addr_tb")
    if p and pt and a and "msg_box" in cols(conn, p):
        return True
    e = _find(tables, "events_tb")
    if e and {"dtstart", "title"} <= cols(conn, e):
        return True
    n, _new = _note_tables(tables)
    return bool(n and "content" in cols(conn, n))


def _view(conn, made: list, view: str, table: str, extra: str = "") -> bool:
    have = cols(conn, table)
    if not have:
        return False
    idcol = "" if "_id" in have else "rowid AS _id, "
    try:
        conn.execute(f'CREATE TEMP VIEW "{view}" AS SELECT {idcol}{extra}* FROM main."{table}"')
    except Exception:  # noqa: BLE001 - e.g. a temp object of that name already exists
        return False
    made.append(view)
    return True


def _drop(conn, made: list):
    for v in made:
        try:
            conn.execute(f'DROP VIEW IF EXISTS temp."{v}"')
        except Exception:  # noqa: BLE001
            pass
    made.clear()


def _tag(r, table: str, db: str):
    arts, comms, meta = r
    for a in arts:
        d = a.setdefault("data", {})
        d["source_format"] = SOURCE
        d["source_table"] = table
        d["source_db"] = db
    return arts, comms, meta


def _merge(out: list, r):
    """Append a decoder result to (arts, comms, meta) keeping comm artifact indexes valid."""
    if not r:
        return
    arts, comms, meta = out
    base = len(arts)
    arts.extend(r[0])
    for c in r[1] or []:
        c = dict(c)
        if c.get("artifact_index") is not None:
            c["artifact_index"] += base
        comms.append(c)
    for k, v in (r[2] or {}).items():
        if isinstance(v, int) and not isinstance(v, bool) and k not in ("records", "messages"):
            meta[k] = meta.get(k, 0) + v


@sqlite_decoder("huawei_backup", PLATFORM, _match)
def parse_huawei(conn, tables, limit, ctx):
    from . import telephony as T
    out = [[], [], {}]
    made: list = []
    try:
        rc, dt = _find(tables, "raw_contacts_tb"), _find(tables, "data_tb")
        if rc and dt:
            dc = cols(conn, dt)
            ok = _view(conn, made, "raw_contacts", rc)
            mt = _find(tables, "mimetypes_tb")
            if "mimetype_id" in dc and mt:
                ok = ok and _view(conn, made, "data", dt) and _view(conn, made, "mimetypes", mt)
            elif "mimetype" in dc:
                ok = ok and _view(conn, made, "data", dt, "mimetype AS mimetype_id, ")
                if ok:
                    conn.execute(f'CREATE TEMP VIEW "mimetypes" AS SELECT DISTINCT mimetype AS _id, mimetype '
                                 f'FROM main."{dt}" WHERE mimetype IS NOT NULL')
                    made.append("mimetypes")
            acc = _find(tables, "accounts_tb")
            t = {"raw_contacts", "data", "mimetypes"}
            if acc and _view(conn, made, "accounts", acc):
                t.add("accounts")
            if ok:
                _merge(out, _tag(T.parse_contacts2(conn, t, limit, ctx) or ([], [], {}), "raw_contacts_tb/data_tb",
                                 "contact.db"))
            _drop(conn, made)
        c = _find(tables, "calls_tb")
        if c and len(out[0]) < limit and _view(conn, made, "calls", c):
            _merge(out, _tag(T.parse_calllog(conn, {"calls"}, limit - len(out[0]), ctx) or ([], [], {}),
                             c, "calllog.db"))
            _drop(conn, made)
        names = {}
        for v, tb in (("sms", "sms_tb"), ("pdu", "pdu_tb"), ("part", "part_tb"), ("addr", "addr_tb")):
            real = _find(tables, tb)
            if real and _view(conn, made, v, real):
                names[v] = real
        if names and len(out[0]) < limit:
            _merge(out, _tag(T.parse_mmssms(conn, set(names), limit - len(out[0]), ctx) or ([], [], {}),
                             "/".join(names.values()), "sms.db"))
        _drop(conn, made)
    finally:
        _drop(conn, made)
    e = _find(tables, "events_tb")
    if e and len(out[0]) < limit:
        _merge(out, _calendar(conn, e, tables, limit - len(out[0])))
    n, new = _note_tables(tables)
    if n and len(out[0]) < limit:
        _merge(out, _notes(conn, n, new, limit - len(out[0])))
    arts, comms, meta = out
    return result(arts, comms, "Huawei backup", source_format=SOURCE, **meta)


# ============================================================================ calendar
def _calendar(conn, table: str, tables: set, limit: int):
    ec = cols(conn, table)
    want = ["_id", "title", "dtstart", "dtend", "duration", "allDay", "eventLocation", "description", "rrule",
            "deleted", "eventTimezone", "organizer", "calendar_id", "hasAlarm", "lastDate"]
    present = [w for w in want if w in ec]
    sel = ", ".join(f'"{w}"' for w in present)
    idsel = "" if "_id" in ec else "rowid AS _id, "
    rem: dict = {}
    rt = _find(tables, "reminds_tb") or _find(tables, "reminders_tb")
    if rt and {"event_id", "minutes"} <= cols(conn, rt):
        for eid, mins in rows(conn, f'SELECT event_id, minutes FROM "{rt}"'):
            if to_int(mins) is not None and to_int(mins) >= 0:
                rem.setdefault(eid, set()).add(to_int(mins))
    arts = []
    n_del = 0
    for r in rows(conn, f'SELECT {idsel}{sel} FROM "{table}" ORDER BY dtstart'):
        if len(arts) >= limit:
            break
        d = dict(zip((["_id"] if idsel else []) + present, r))
        ts = unix(d.get("dtstart"))
        end = unix(d.get("dtend"))
        deleted = to_int(d.get("deleted")) == 1
        n_del += deleted
        data = {"summary": text(d.get("title")), "start": ts, "end": end, "start_iso": iso(ts), "end_iso": iso(end),
                "all_day": bool(to_int(d.get("allDay"))) or None, "location": text(d.get("eventLocation")),
                "description": text(d.get("description")), "rrule": text(d.get("rrule")),
                "duration": text(d.get("duration")), "timezone": text(d.get("eventTimezone")),
                "organizer": text(d.get("organizer")), "calendar_id": d.get("calendar_id"),
                "reminders_min": sorted(rem.get(d["_id"], ())) or None, "event_id": d["_id"],
                "source_format": SOURCE, "source_table": table, "source_db": "calendar.db",
                **utc_keys(d.get("dtstart"), ts)}
        if deleted:
            data.update(deleted=True, note="Events_tb.deleted = 1 (deleted on the phone, still in the backup)")
        title = text(d.get("title")) or "(no title)"
        arts.append(mk("calendar.event", ts, ("[Deleted] " if deleted else "") + title, data, "Calendar (Huawei)",
                       f"calendar:{table}:{d['_id']}", slug="huawei_calendar"))
    return arts, [], {"calendar_events": len(arts), "calendar_deleted": n_del}


# ============================================================================ notes (Huawei Notepad)
_TAG = re.compile(r"<[^>]+>")


def _note_text(html_content, content) -> str:
    h = text(html_content)
    if h and "<" in h:
        t = _TAG.sub("\n", h)
        t = re.sub(r"\n\s*\n+", "\n", t).strip()
        if t:
            import html as _h
            return _h.unescape(t)
    return re.sub(r"^(Text|Bullet)\|", "", text(content) or "").strip()


def _notes(conn, table: str, new: str | None, limit: int):
    nc = cols(conn, table)
    want = [w for w in ("_id", "content", "created", "modified", "favorite", "has_attachment", "title")
            if w in nc]
    q = f'SELECT {", ".join(f"t.{chr(34)}{w}{chr(34)}" for w in want)}'
    newc = cols(conn, new) if new else set()
    extra = [w for w in ("html_content", "delete_flag", "has_todo") if w in newc]
    if new and "_id" in nc and "_id" in newc and extra:
        q += ", " + ", ".join(f'n."{w}"' for w in extra) + f' FROM "{table}" t LEFT JOIN "{new}" n ON n._id = t._id'
    else:
        extra = []
        q += f' FROM "{table}" t'
    arts = []
    n_del = 0
    for r in rows(conn, q):
        if len(arts) >= limit:
            break
        d = dict(zip(want + extra, r))
        body = _note_text(d.get("html_content"), d.get("content"))
        created, modified = unix(d.get("created")), unix(d.get("modified"))
        ts = modified or created
        deleted = str(d.get("delete_flag") or "0") not in ("0", "")
        n_del += deleted
        nid = d.get("_id")
        title = text(d.get("title")) or (body.splitlines() or [""])[0][:80] or "(empty note)"
        data = {"title": title, "text": body, "created": iso(created), "modified": iso(modified),
                "favorite": str(d.get("favorite")) == "1" or None, "has_todo": str(d.get("has_todo")) == "1" or None,
                "has_attachment": str(d.get("has_attachment")) == "1" or None, "note_id": nid,
                "source_format": SOURCE, "source_table": table, "source_db": "Memo.db",
                **utc_keys(d.get("modified") or d.get("created"), ts)}
        if deleted:
            data.update(deleted=True, note="delete_flag set (deleted on the phone, still in the backup)")
        arts.append(mk("note", ts, ("[Deleted] " if deleted else "") + title, data, "Notepad (Huawei)",
                       f"notes:{table}:{nid if nid is not None else len(arts)}", slug="huawei_notes"))
    return arts, [], {"notes": len(arts), "notes_deleted": n_del}
