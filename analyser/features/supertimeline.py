"""Super timeline (X-Ways / AXIOM / plaso style): every timestamped event of the case in one chronological list.

  GET  /api/cases/{c}/supertimeline/summary     state, totals, event types with source + time-basis notes, evidence
                                                (time zone setting, local-time records, implausible dates), custodians
  GET  /api/cases/{c}/supertimeline/events      ?types=&evidence=&custodian=&date_from=&date_to=&around=&minutes=
                                                &folders=0|1&deleted=0|1&cursor=&dir=asc|desc|before|desc_before&page_size=
                                                -> {total, total_capped, items, next_cursor, prev_cursor, window}
  GET  /api/cases/{c}/supertimeline/density     same filters + bucket=auto|year|month|day|hour|minute
                                                -> {bucket, buckets: [{t, count, by_group}], gaps, spikes}
  POST /api/cases/{c}/supertimeline/rebuild     ?wait=1 -> rebuild the event table (job 'supertimeline')
  POST /api/cases/{c}/supertimeline/export      {format: csv|xlsx, filters, timezone?} -> {job_id}

Events (table st_events, built at ingest finalise, incremental by item / record id; full rebuild when records were
removed, the per-evidence time zones changed or the event version changed):
  fs.si      file-system times of disk-image files: $STANDARD_INFORMATION (NTFS) / inode times; one row per distinct
             time, MACB letters say which of Modified / Accessed / Changed (metadata) / Born (created) it is
  fs.fn      NTFS $FILE_NAME times (MACB)
  fs.file    times of logical files / archive members as recorded by the source (copy / archive entry)
  doc.time   document metadata date (EXIF taken, document created ...)
  email.sent e-mail Date header
  <type>     every artifact with a time (web history, chats, calls, EVTX, USN, $LogFile, LNK, Prefetch, locations,
             app usage ...), plus secondary times recorded in some records (USB first install / last removal, LNK
             target times, download finished) with sub = the field.
Times are the UTC epochs stored in the case; the time basis of device-local records (analyser/core/timezones.py) is
kept per event and shown. Derived data only: rebuilding never changes item data.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import sqlite3
import statistics
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks, time_param

router = APIRouter()

EVENT_VERSION = "1"
MAX_PAGE = 500
COUNT_CAP = 1_000_000
REPORT_MAX_ROWS = 5000
BATCH = 5000
FAT_EPOCH = 315532800.0          # 1980-01-01: earliest FAT time; earlier = implausible for most sources

FS_TYPES = {
    "fs.si": ("File system times ($SI / inode)",
              "Times kept by the file system for a file of a disk image: NTFS $STANDARD_INFORMATION or the inode "
              "(ext4, APFS, HFS+). Stored as UTC on NTFS / ext4 / APFS; FAT and exFAT store local time (see the "
              "image notes). $SI times can be changed by user-level tools (time-stomping)."),
    "fs.fn": ("File system times ($FN, NTFS)",
              "NTFS $FILE_NAME times: set by the operating system on create / rename / move; harder to alter with "
              "user-level tools. A $FN time later than the $SI time of the same file can indicate time-stomping "
              "(investigative aid)."),
    "fs.file": ("File times (logical copy / archive entry)",
                "Times of a logical file or an archive member as recorded by the source: for copied folders these are "
                "the times of the copy as read at ingest and may reflect copying, not the original activity."),
    "doc.time": ("Document metadata date",
                 "Date written into the document by the creating software or device (EXIF DateTimeOriginal, "
                 "document created ...): reflects that device's clock; local time unless the basis says otherwise."),
    "email.sent": ("E-mail sent (Date header)",
                   "Date header of the e-mail as written by the sender's mail program (sender's clock, explicit "
                   "offset)."),
}
MACB = {"M": "modified", "A": "accessed", "C": "metadata changed", "B": "created (born)"}
GROUPS = (("fs", ("fs.",)), ("documents", ("doc.",)), ("email", ("email.", "phone.email")),
          ("web", ("web.", "chrome.", "activity.", "youtube.", "social.")),
          ("chat", ("chat.", "phone.call", "app.notification")),
          ("windows", ("win.", "fs.logfile", "fs.i30")),
          ("mobile", ("app.", "phone.", "device.")),
          ("location", ("location.", "media.gps", "maps.", "travel.")))
SECONDARY = {
    "win.usb": (("first_install", "first install"), ("last_arrival", "last arrival"), ("last_removal", "last removal")),
    "win.lnk": (("target_created", "target created (recorded in shortcut)"),
                ("target_modified", "target modified (recorded in shortcut)")),
    "win.jumplist": (("target_created", "target created (recorded in shortcut)"),
                     ("target_modified", "target modified (recorded in shortcut)")),
    "web.download": (("end_time", "download finished"),),
    "win.amcache": (("created", "file created (Amcache)"), ("modified", "file modified (Amcache)")),
}
LABEL = ("Derived listing of times recorded in the evidence. Each row states its source and time basis; device-local "
         "times are converted with the zone shown, and clocks of devices may have been wrong. Density spikes and gaps "
         "are statistical indicators (investigative aids), not findings.")


class _Bad(Exception):
    pass


def group_of(etype: str) -> str:
    for g, prefixes in GROUPS:
        if any(etype == p or etype.startswith(p) for p in prefixes):
            return g
    return "other"


def type_label(etype: str) -> str:
    if etype in FS_TYPES:
        return FS_TYPES[etype][0]
    from analyser.core.categories import ARTIFACT_TYPES
    cat = ARTIFACT_TYPES.get(etype)
    return f"{etype}" + (f" ({cat})" if cat else "")


def type_note(etype: str) -> str:
    if etype in FS_TYPES:
        return FS_TYPES[etype][1]
    return ("Time recorded in the parsed record (its own time field; see the record's 'ts_basis' where shown). "
            "Device-local times carry their time basis.")


def sub_label(etype: str, sub: str | None) -> str | None:
    if not sub:
        return None
    if etype.startswith("fs."):
        return ", ".join(MACB[c] for c in sub if c in MACB)
    return sub


# ============================================================================ build
def _has_tables(con) -> bool:
    try:
        con.execute("SELECT 1 FROM st_events LIMIT 1")
        return True
    except sqlite3.Error:
        return False


def _state(con) -> dict:
    try:
        return {r[0]: r[1] for r in con.execute("SELECT key, value FROM st_state")}
    except sqlite3.Error:
        return {}


def _tz_stamp(con) -> str:
    try:
        r = con.execute("SELECT group_concat(evidence_id || ':' || tz_name || ':' || set_at, ';') FROM "
                        "(SELECT * FROM evidence_tz ORDER BY evidence_id)").fetchone()
        return r[0] or ""
    except sqlite3.Error:
        return ""


def status(con) -> dict:
    if not _has_tables(con):
        return {"built": False, "stale": True, "reason": "event table missing (open the case once in Case Processor)"}
    st = _state(con)
    built = st.get("version") == EVENT_VERSION
    item_max, art_max = int(st.get("item_max") or 0), int(st.get("art_max") or 0)
    reason = None
    full = False
    if not built:
        reason, full = ("not built yet" if not st else "built by an older version"), True
    elif st.get("tz_stamp", "") != _tz_stamp(con):
        reason, full = "evidence time zones changed since the timeline was built", True
    else:
        n_i = con.execute("SELECT COUNT(*) FROM items WHERE id <= ?", (item_max,)).fetchone()[0]
        n_a = con.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (art_max,)).fetchone()[0]
        if n_i != int(st.get("item_n") or 0) or n_a != int(st.get("art_n") or 0):
            reason, full = "items or records were removed or re-processed since the timeline was built", True
        else:
            mi = con.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
            ma = con.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
            if mi > item_max or ma > art_max:
                reason = "new items / records since the timeline was built"
    return {"built": built, "stale": reason is not None, "reason": reason, "needs_full": full,
            "built_at": iso(float(st["built_at"])) if st.get("built_at") else None,
            "total": int(st.get("total") or 0), "version": st.get("version")}


def _ok(t) -> bool:
    return isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) and t != 0


def _macb_rows(times: dict) -> list[tuple[float, str]]:
    """{'M': t, 'A': t, 'C': t, 'B': t} -> [(ts, 'M.CB')] one per distinct time."""
    by: dict[float, set] = {}
    for k, t in times.items():
        if _ok(t):
            by.setdefault(float(t), set()).add(k)
    return [(t, "".join(c if c in ks else "." for c in "MACB")) for t, ks in sorted(by.items())]


def _items_events(con, min_id: int, progress=None) -> int:
    sql = ("SELECT i.id, i.evidence_id, i.custodian_id, i.is_dir, i.ctime, i.mtime, i.atime, i.doc_time, "
           "CASE WHEN i.doc_time IS NOT NULL AND i.meta LIKE '%time_basis%' AND json_valid(i.meta) "
           "THEN json_extract(i.meta, '$.time_basis') END, f.item_id IS NOT NULL, f.deleted, f.changed, f.fn_created, "
           "f.fn_modified, f.fn_accessed, f.fn_changed, em.sent_at, f.stream "
           "FROM items i LEFT JOIN fs_meta f ON f.item_id = i.id LEFT JOIN emails em ON em.item_id = i.id "
           "WHERE i.id > ? ORDER BY i.id")
    rows, n = [], 0
    rd = con.cursor()
    for (iid, ev, cust, is_dir, ct, mt, at, dt, dbasis, has_fs, deleted, chg, fnc, fnm, fna, fnch, sent,
         stream) in rd.execute(sql, (min_id,)):
        flags = (1 if deleted else 0) | (2 if is_dir else 0)
        if has_fs:
            if stream:          # alternate data streams share the times of their file: not repeated
                pass
            else:
                for t, letters in _macb_rows({"M": mt, "A": at, "C": chg, "B": ct}):
                    rows.append((t, "fs.si", letters, iid, None, ev, cust, None, flags))
                for t, letters in _macb_rows({"M": fnm, "A": fna, "C": fnch, "B": fnc}):
                    rows.append((t, "fs.fn", letters, iid, None, ev, cust, None, flags))
        elif not is_dir:
            for t, letters in _macb_rows({"M": mt, "A": at, "B": ct}):
                rows.append((t, "fs.file", letters, iid, None, ev, cust, None, flags))
        if _ok(sent):
            rows.append((float(sent), "email.sent", None, iid, None, ev, cust, None, flags))
        elif _ok(dt) and not is_dir:
            rows.append((float(dt), "doc.time", None, iid, None, ev, cust, dbasis, flags))
        n += 1
        if len(rows) >= BATCH:
            _flush(con, rows)
            if progress:
                progress(f"{n:,} items")
    _flush(con, rows)
    return n


def _flush(con, rows: list):
    if rows:
        con.executemany("INSERT INTO st_events(ts, etype, sub, item_id, artifact_id, evidence_id, custodian_id, basis, "
                        "flags) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        rows.clear()


def _artifact_events(con, min_id: int, progress=None) -> int:
    cur = con.execute(
        "INSERT INTO st_events(ts, etype, sub, item_id, artifact_id, evidence_id, custodian_id, basis, flags) "
        "SELECT a.ts, a.type, NULL, a.item_id, a.id, i.evidence_id, i.custodian_id, "
        "CASE WHEN a.data LIKE '%time_basis%' AND json_valid(a.data) THEN json_extract(a.data, '$.time_basis') END, 0 "
        "FROM artifacts a JOIN items i ON i.id = a.item_id WHERE a.id > ? AND a.ts IS NOT NULL AND a.ts <> 0",
        (min_id,))
    n = cur.rowcount or 0
    from .report_render.common import to_epoch
    rows = []
    types = sorted(SECONDARY)
    for aid, iid, atype, ts, data, ev, cust in con.execute(
            f"SELECT a.id, a.item_id, a.type, a.ts, a.data, i.evidence_id, i.custodian_id FROM artifacts a JOIN items i "
            f"ON i.id = a.item_id WHERE a.id > ? AND a.type IN ({qmarks(len(types))}) ORDER BY a.id",
            (min_id, *types)).fetchall():
        d = jloads(data, {}) or {}
        seen = {round(ts, 3)} if _ok(ts) else set()
        for fld, lbl in SECONDARY[atype]:
            t = to_epoch(d.get(fld))
            if _ok(t) and round(t, 3) not in seen:
                seen.add(round(t, 3))
                rows.append((t, atype, lbl, iid, aid, ev, cust, None, 0))
        if len(rows) >= BATCH:
            _flush(con, rows)
    n += len(rows)
    _flush(con, rows)
    if progress:
        progress(f"{n:,} record times")
    return n


def build(case, full: bool = False, progress=None) -> dict:
    """Create / update st_events. Returns counts; the caller commits."""
    con = case.db
    if not _has_tables(con):
        return {"skipped": "tables missing"}
    t0 = time.monotonic()
    st = status(con)
    state = _state(con)
    item_max, art_max = int(state.get("item_max") or 0), int(state.get("art_max") or 0)
    if full or st.get("needs_full"):
        con.execute("DELETE FROM st_events")
        item_max = art_max = 0
        full = True
    mi = con.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
    ma = con.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    n_items = _items_events(con, item_max, progress)
    n_arts = _artifact_events(con, art_max, progress)
    summary = _summarise(con)
    now = time.time()
    state_rows = [
        ("version", EVENT_VERSION), ("item_max", str(mi)), ("art_max", str(ma)),
        ("item_n", str(con.execute("SELECT COUNT(*) FROM items WHERE id <= ?", (mi,)).fetchone()[0])),
        ("art_n", str(con.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (ma,)).fetchone()[0])),
        ("tz_stamp", _tz_stamp(con)), ("built_at", str(now)), ("total", str(summary["total"])),
        ("summary", json.dumps(summary, sort_keys=True))]
    con.executemany("INSERT OR REPLACE INTO st_state(key, value) VALUES (?,?)", state_rows)
    return {"full": bool(full), "items_scanned": n_items, "record_events": n_arts, "total": summary["total"],
            "seconds": round(time.monotonic() - t0, 2), "event_version": EVENT_VERSION}


def _summarise(con) -> dict:
    by_type = [[t, n] for t, n in con.execute("SELECT etype, COUNT(*) FROM st_events GROUP BY etype ORDER BY etype")]
    by_ev = [[e, n] for e, n in con.execute("SELECT evidence_id, COUNT(*) FROM st_events GROUP BY evidence_id "
                                            "ORDER BY evidence_id")]
    basis = [[e, b, n] for e, b, n in con.execute(
        "SELECT evidence_id, basis, COUNT(*) FROM st_events WHERE basis IS NOT NULL GROUP BY evidence_id, basis "
        "ORDER BY evidence_id, basis")]
    lo, hi = con.execute("SELECT MIN(ts), MAX(ts) FROM st_events").fetchone()
    return {"total": sum(n for _, n in by_type), "by_type": by_type, "by_evidence": by_ev, "basis": basis,
            "min": lo, "max": hi}


def on_ingest_finalise(case, actor):
    if not _has_tables(case.db):
        return None
    st = status(case.db)
    if st["built"] and not st["stale"]:
        return None
    res = build(case)
    case.audit("supertimeline.build", actor, None, {**res, "trigger": "ingest"})
    return res


# ============================================================================ filters / queries
def _csv(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def _ints(v) -> list[int]:
    out = []
    for x in _csv(v):
        try:
            out.append(int(x))
        except ValueError:
            raise _Bad(f"Not a number: {x}")
    return out


def normalise_filters(p: dict | None) -> dict:
    p = dict(p or {})
    f: dict = {}
    types = _csv(p.get("types"))
    if types:
        f["types"] = sorted(set(types))
    for k in ("evidence", "custodian"):
        v = _ints(p.get(k))
        if v:
            f[k] = sorted(set(v))
    for k in ("date_from", "date_to"):
        if p.get(k) not in (None, ""):
            try:
                t = time_param(p[k], k, k == "date_to")
            except HTTPException as e:
                raise _Bad(e.detail)
            f[k] = t
    if p.get("around") not in (None, ""):
        try:
            mins = float(p.get("minutes") or 10)
        except (TypeError, ValueError):
            raise _Bad("minutes must be a number")
        if not (0 < mins <= 7 * 24 * 60):
            raise _Bad("minutes must be between 0 and 10080 (7 days)")
        f["around"] = str(p["around"])
        f["minutes"] = mins
    for k in ("folders", "deleted"):
        v = p.get(k)
        if v not in (None, "", False, "0", 0, "false"):
            f[k] = True
    return f


def _around_ts(con, around: str) -> float:
    s = str(around).strip()
    if s.startswith("event:") or s.isdigit():
        eid = int(s.split(":", 1)[-1])
        r = con.execute("SELECT ts FROM st_events WHERE id = ?", (eid,)).fetchone()
        if r is None:
            raise _Bad(f"Event not found: {eid}")
        return float(r[0])
    t = time_param(s, "around")
    if t is None:
        raise _Bad("around must be an event id or a date-time")
    return float(t)


def where(con, f: dict) -> tuple[str, list, dict | None]:
    w, p = [], []
    window = None
    lo, hi = f.get("date_from"), f.get("date_to")
    if f.get("around"):
        c = _around_ts(con, f["around"])
        m = f["minutes"] * 60
        lo, hi = c - m, c + m
        window = {"center": iso(c), "from": iso(lo), "to": iso(hi), "minutes": f["minutes"],
                  "event_id": int(f["around"].split(":", 1)[-1]) if str(f["around"]).replace("event:", "").isdigit()
                  else None}
    if lo is not None:
        w.append("e.ts >= ?")
        p.append(lo)
    if hi is not None:
        w.append("e.ts <= ?")
        p.append(hi)
    if f.get("types"):
        w.append(f"e.etype IN ({qmarks(len(f['types']))})")
        p += f["types"]
    if f.get("evidence"):
        w.append(f"e.evidence_id IN ({qmarks(len(f['evidence']))})")
        p += f["evidence"]
    if f.get("custodian"):
        w.append(f"e.custodian_id IN ({qmarks(len(f['custodian']))})")
        p += f["custodian"]
    if not f.get("folders"):
        w.append("(e.flags & 2) = 0")
    if f.get("deleted"):
        w.append("(e.flags & 1) = 1")
    return (" AND ".join(w) or "1"), p, window


def _lookups(con) -> tuple[dict, dict]:
    evl = {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    return evl, cust


def _decorate(con, rows: list[tuple], evl: dict, cust: dict) -> list[dict]:
    iids = sorted({r[4] for r in rows if r[4]})
    aids = sorted({r[5] for r in rows if r[5]})
    items, arts = {}, {}
    for part in chunks(iids):
        for iid, name, vpath, sha, subj, fsp in con.execute(
                f"SELECT i.id, i.name, i.vpath, i.sha256, em.subject, f.fs_path FROM items i LEFT JOIN emails em ON "
                f"em.item_id = i.id LEFT JOIN fs_meta f ON f.item_id = i.id WHERE i.id IN ({qmarks(len(part))})", part):
            items[iid] = (name, vpath, sha, subj, fsp)
    for part in chunks(aids):
        for aid, title, tsb, tz in con.execute(
                f"SELECT id, title, CASE WHEN json_valid(data) THEN json_extract(data, '$.ts_basis') END, "
                f"CASE WHEN json_valid(data) THEN json_extract(data, '$.time_zone') END FROM artifacts "
                f"WHERE id IN ({qmarks(len(part))})", part):
            arts[aid] = (title, tsb, tz)
    from analyser.core import timezones as tzs
    out = []
    for eid, ts, etype, sub, iid, aid, ev, cu, basis, flags in rows:
        it = items.get(iid) or (None, None, None, None, None)
        ar = arts.get(aid) or (None, None, None)
        title = ar[0] if aid else ((it[3] or it[0]) if etype in ("email.sent",) else it[0])
        path = it[4] or (it[1] and _vdisplay(it[1]))
        out.append({"id": eid, "ts": iso(ts), "etype": etype, "type_label": type_label(etype), "group": group_of(etype),
                    "sub": sub, "sub_label": sub_label(etype, sub), "item_id": iid, "artifact_id": aid,
                    "evidence_id": ev, "evidence": evl.get(ev), "custodian": cust.get(cu), "title": title,
                    "path": path, "sha256": it[2], "basis": basis or None,
                    "basis_label": tzs.short_label(basis, ar[2]) if basis and basis != "utc" else None,
                    "ts_basis": ar[1], "deleted": bool(flags & 1), "folder": bool(flags & 2)})
    return out


def _vdisplay(vp: str | None) -> str | None:
    import re
    return re.sub(r"^ev\d+:", "", vp).replace("!/", " \u25b8 ") if vp else None


_COLS = "e.id, e.ts, e.etype, e.sub, e.item_id, e.artifact_id, e.evidence_id, e.custodian_id, e.basis, e.flags"


def events(con, f: dict, cursor: str | None = None, direction: str = "asc", page_size: int = 100,
           with_total: bool = True) -> dict:
    w, p, window = where(con, f)
    page_size = max(1, min(int(page_size or 100), MAX_PAGE))
    c_ts = c_id = None
    if cursor:
        try:
            a, b = cursor.split(":", 1)
            c_ts, c_id = float(a), int(b)
        except ValueError:
            raise _Bad("Invalid cursor")
    # asc / desc: forward in that order; before / desc_before: the page preceding the cursor in asc / desc order
    back = direction in ("before", "desc_before")
    desc = direction in ("desc", "desc_before")
    older = direction in ("desc", "before")        # rows earlier than the cursor
    w2, p2 = w, list(p)
    if c_ts is not None:
        if older:
            w2 += " AND (e.ts < ? OR (e.ts = ? AND e.id < ?))"
        else:
            w2 += " AND (e.ts > ? OR (e.ts = ? AND e.id > ?))"
        p2 += [c_ts, c_ts, c_id]
    order = "DESC" if older else "ASC"
    rows = con.execute(f"SELECT {_COLS} FROM st_events e WHERE {w2} ORDER BY e.ts {order}, e.id {order} LIMIT ?",
                       (*p2, page_size + 1)).fetchall()
    more = len(rows) > page_size
    rows = rows[:page_size]
    if back:
        rows.reverse()
    total = capped = None
    if with_total:
        total = con.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM st_events e WHERE {w} LIMIT {COUNT_CAP + 1})",
                            p).fetchone()[0]
        capped = total > COUNT_CAP
        total = min(total, COUNT_CAP)
    evl, cust = _lookups(con)
    items = _decorate(con, rows, evl, cust)
    first, last = (rows[0], rows[-1]) if rows else (None, None)
    nxt = prv = None
    if rows:
        if back:
            nxt = f"{last[1]!r}:{last[0]}"
            prv = f"{first[1]!r}:{first[0]}" if more else None
        else:
            nxt = f"{last[1]!r}:{last[0]}" if more else None
            prv = f"{first[1]!r}:{first[0]}" if c_ts is not None else None
    return {"total": total, "total_capped": capped, "items": items, "next_cursor": nxt, "prev_cursor": prv,
            "window": window, "direction": "desc" if desc else "asc"}


# ---------------------------------------------------------------- density, gaps, spikes
BUCKETS = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d", "hour": "%Y-%m-%dT%H", "minute": "%Y-%m-%dT%H:%M"}
_STEP = {"day": 86400, "hour": 3600, "minute": 60}


def _bucket_start(key: str, bucket: str) -> datetime:
    fmt = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d", "hour": "%Y-%m-%dT%H", "minute": "%Y-%m-%dT%H:%M"}[bucket]
    return datetime.strptime(key, fmt).replace(tzinfo=timezone.utc)


def _next(d: datetime, bucket: str) -> datetime:
    if bucket == "year":
        return d.replace(year=d.year + 1)
    if bucket == "month":
        return d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1)
    return datetime.fromtimestamp(d.timestamp() + _STEP[bucket], timezone.utc)


def density(con, f: dict, bucket: str = "auto", gap_min: int | None = None) -> dict:
    if bucket not in ("auto", *BUCKETS):
        raise _Bad(f"Invalid bucket: {bucket}")
    w, p, window = where(con, f)
    if bucket == "auto":
        lo, hi = con.execute(f"SELECT MIN(e.ts), MAX(e.ts) FROM st_events e WHERE {w}", p).fetchone()
        span = (hi - lo) if lo is not None else 0
        bucket = ("year" if span > 15 * 365 * 86400 else "month" if span > 2 * 365 * 86400 else
                  "day" if span > 4 * 86400 else "hour" if span > 6 * 3600 else "minute")
    # dates outside 1970..2100 cannot be bucketed meaningfully; counted separately
    rows = con.execute(f"SELECT strftime('{BUCKETS[bucket]}', e.ts, 'unixepoch') b, e.etype, COUNT(*) FROM st_events e "
                       f"WHERE {w} AND e.ts >= 0 AND e.ts < 4102444800 GROUP BY b, e.etype ORDER BY b", p).fetchall()
    out_of_range = con.execute(f"SELECT COUNT(*) FROM st_events e WHERE {w} AND (e.ts < 0 OR e.ts >= 4102444800)",
                               p).fetchone()[0]
    agg: dict[str, dict] = {}
    for b, et, n in rows:
        if b is None:
            continue
        d = agg.setdefault(b, {"count": 0, "by_group": {}})
        d["count"] += n
        g = group_of(et)
        d["by_group"][g] = d["by_group"].get(g, 0) + n
    keys = sorted(agg)
    buckets = []
    sparse = False
    if keys:
        cur, end = _bucket_start(keys[0], bucket), _bucket_start(keys[-1], bucket)
        fmt = BUCKETS[bucket]
        guard = 0
        while cur <= end and guard < 5000:
            k = cur.strftime(fmt)
            d = agg.get(k, {"count": 0, "by_group": {}})
            buckets.append({"t": cur.strftime("%Y-%m-%dT%H:%M:%SZ"), "count": d["count"], "by_group": d["by_group"]})
            cur = _next(cur, bucket)
            guard += 1
        if guard >= 5000:
            sparse = True
            buckets = [{"t": _bucket_start(k, bucket).strftime("%Y-%m-%dT%H:%M:%SZ"), **agg[k]} for k in keys]
    gaps, spikes = ([], []) if sparse else analyse(buckets, bucket, gap_min)
    return {"bucket": bucket, "buckets": buckets, "gaps": gaps, "spikes": spikes, "out_of_range": out_of_range,
            "sparse": sparse, "window": window,
            "method": {"gap": f"runs of at least {gap_min or _gap_default(len(buckets))} empty {bucket} buckets between "
                              "the first and the last event",
                       "spike": "bucket count above median + 6 \u00d7 1.4826 \u00d7 MAD of the non-empty buckets, at "
                                "least 3 \u00d7 the median and at least 10 events",
                       "note": "statistical indicators (investigative aids), not findings"}}


def _gap_default(n: int) -> int:
    return max(3, n // 50)


def analyse(buckets: list[dict], bucket: str, gap_min: int | None = None) -> tuple[list, list]:
    gmin = gap_min or _gap_default(len(buckets))
    gaps, run = [], None
    for i, b in enumerate(buckets):
        if b["count"] == 0:
            run = i if run is None else run
        else:
            if run is not None and i - run >= gmin:
                gaps.append({"from": buckets[run]["t"], "to": buckets[i]["t"], "buckets": i - run})
            run = None
    gaps.sort(key=lambda g: (-g["buckets"], g["from"]))
    counts = [b["count"] for b in buckets if b["count"] > 0]
    spikes = []
    if len(counts) >= 5:
        med = statistics.median(counts)
        mad = statistics.median(abs(c - med) for c in counts) or 0.0
        thr = med + 6 * 1.4826 * mad
        for b in buckets:
            c = b["count"]
            if c >= 10 and c > thr and c >= 3 * med:
                spikes.append({"t": b["t"], "count": c, "median": med,
                               "score": round((c - med) / (1.4826 * mad), 1) if mad else None})
        spikes.sort(key=lambda s: (-s["count"], s["t"]))
    return gaps[:25], spikes[:25]


# ---------------------------------------------------------------- summary / notes
def summary(con) -> dict:
    st = status(con)
    s = jloads(_state(con).get("summary"), {}) or {}
    evl, cust = _lookups(con)
    by_type = [{"key": t, "label": type_label(t), "group": group_of(t), "count": n, "note": type_note(t)}
               for t, n in s.get("by_type", [])]
    by_type.sort(key=lambda x: (x["group"], -x["count"], x["key"]))
    ev_counts = {e: n for e, n in s.get("by_evidence", [])}
    basis: dict[int, dict] = {}
    for e, b, n in s.get("basis", []):
        basis.setdefault(e, {})[b] = n
    tzset = {}
    try:
        for e, tzn, src in con.execute("SELECT evidence_id, tz_name, source FROM evidence_tz"):
            tzset[e] = {"tz_name": tzn, "source": src}
    except sqlite3.Error:
        pass
    from analyser.core import timezones as tzs
    evs = []
    for eid, label, added in con.execute("SELECT id, label, added_at FROM evidence ORDER BY id"):
        notes = []
        bz = basis.get(eid, {})
        if bz.get("local_unknown"):
            notes.append(f"{bz['local_unknown']:,} event(s) are device-local times with an unknown zone, shown as if "
                         "UTC: set the evidence time zone (View \u203a Timestamps \u203a Time zones) to convert them.")
        for b in ("local_assumed", "local_detected"):
            if bz.get(b):
                notes.append(f"{bz[b]:,} event(s): {tzs.describe(b, (tzset.get(eid) or {}).get('tz_name'))}.")
        imp = None
        if _has_tables(con) and st.get("built"):
            early = con.execute("SELECT COUNT(*) FROM st_events WHERE evidence_id = ? AND ts < ?",
                                (eid, FAT_EPOCH)).fetchone()[0]
            late = con.execute("SELECT COUNT(*) FROM st_events WHERE evidence_id = ? AND ts > ?",
                               (eid, float(added or time.time()) + 86400)).fetchone()[0]
            imp = {"before_1980": early, "after_added": late}
            if early:
                notes.append(f"{early:,} event(s) dated before 1980-01-01: unset / default clock values or parsing "
                             "artefacts; check before relying on them.")
            if late:
                notes.append(f"{late:,} event(s) dated more than a day after the evidence was added to the case "
                             f"({iso(added)}): device clock ahead, scheduled / future dates (calendar, expiry) or a "
                             "wrong time zone.")
        notes.append("Clock skew of the device (difference between its clock and real time at acquisition) is not "
                     "measured by this tool; record it in the case diary if it was noted at seizure.")
        evs.append({"id": eid, "label": label, "count": ev_counts.get(eid, 0), "timezone": tzset.get(eid),
                    "basis": bz, "implausible": imp, "notes": notes})
    custs = [{"id": i, "name": n} for i, n in sorted(cust.items())]
    return {"state": st, "total": s.get("total", 0), "span": {"from": iso(s.get("min")), "to": iso(s.get("max"))},
            "types": by_type, "evidence": evs, "custodians": custs, "label": LABEL,
            "groups": [g for g, _ in GROUPS] + ["other"], "event_version": EVENT_VERSION,
            "macb": MACB}


# ============================================================================ exports
CSV_COLS = ("Time (UTC)", "Time ({zone})", "Event type", "MACB / field", "Description", "Path", "Item ID",
            "Record ID", "Evidence", "Custodian", "Time basis", "Record time basis", "Deleted", "SHA-256", "Source note")


def iter_all(con, f: dict, limit: int | None = None):
    """Every event matching f in time order (keyset paging; constant memory)."""
    cursor, n = None, 0
    notes = {}
    while True:
        page = events(con, f, cursor, "asc", MAX_PAGE, with_total=False)
        for r in page["items"]:
            if r["etype"] not in notes:
                notes[r["etype"]] = type_note(r["etype"])
            yield r
            n += 1
            if limit and n >= limit:
                return
        cursor = page["next_cursor"]
        if not cursor:
            return


def _zone(con, name: str | None):
    from .report_render.common import resolve_tz
    if not name:
        r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
        name = r[0] if r and r[0] else "UTC"
    tz, label = resolve_tz(name)
    if tz is None:
        raise _Bad(f"Unknown time zone: {name}")
    return tz, label


def _local(t: str | None, tz) -> str:
    if not t:
        return ""
    from .report_render.common import to_epoch
    e = to_epoch(t)
    return datetime.fromtimestamp(e, tz).strftime("%Y-%m-%d %H:%M:%S") if e is not None else ""


def write_csv(case, f: dict, path: str, zone: str | None = None, progress=None) -> dict:
    con = case.db
    tz, label = _zone(con, zone)
    n = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c.format(zone=label) for c in CSV_COLS])
        for r in iter_all(con, f):
            vals = [(r["ts"] or "").replace("T", " ").replace("Z", ""), _local(r["ts"], tz), r["etype"],
                    r["sub"] or "", r["title"] or "", r["path"] or "", r["item_id"] or "", r["artifact_id"] or "",
                    r["evidence"] or "", r["custodian"] or "", r["basis_label"] or ("UTC" if not r["basis"] else
                                                                                   r["basis"]),
                    r["ts_basis"] or "", "yes" if r["deleted"] else "", r["sha256"] or "", type_note(r["etype"])]
            w.writerow([_csv_safe(v) for v in vals])
            n += 1
            if progress and n % 5000 == 0:
                progress(n)
    return {"rows": n, "zone": label}


def _csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s[1:2].isdigit() else s


def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def export_csv(case, f: dict, actor: str | None, job_id: int | None = None, zone: str | None = None,
               progress=None) -> dict:
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"supertimeline-{stamp}{f'-{job_id}' if job_id else ''}.csv"
    path = os.path.join(out_dir, name)
    tmp = path + ".tmp"
    try:
        res = write_csv(case, f, tmp, zone, progress)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    sha = _sha_file(path)
    res.update(file=name, sha256=sha, bytes=os.path.getsize(path), format="csv", filters=f,
               event_version=EVENT_VERSION)
    case.audit("export.supertimeline", actor=actor, target=name, detail=res)
    case.db.commit()
    return res


def xlsx_build(book, con, params: dict, info: dict):
    """Builder for analyser/features/xlsx_export.py kind 'supertimeline' (params = the event filters)."""
    from .xlsx_export import ExportError, col
    try:
        f = normalise_filters(params)
        where(con, f)
    except _Bad as e:
        raise ExportError(str(e))
    info["filters"] = f
    info["order"] = "Time ascending, then event id"
    info["event_version"] = EVENT_VERSION
    info["note"] = LABEL
    sh = book.sheet("Super timeline", [
        col("ts", "Time", "date"), col("etype", "Event type", "text", 22), col("sub", "MACB / field", "short", 14),
        col("title", "Description", "long", 60), col("path", "Path", "path"), col("item_id", "Item ID", "int"),
        col("artifact_id", "Record ID", "int"), col("evidence", "Evidence", "text", 20),
        col("custodian", "Custodian", "text", 18), col("basis", "Time basis", "text", 24),
        col("ts_basis", "Record time basis", "text", 30), col("deleted", "Deleted", "short", 8),
        col("sha256", "SHA-256", "hash")])
    seen = set()
    for r in iter_all(con, f, limit=1_048_000):
        seen.add(r["etype"])
        sh.append([r["ts"], r["etype"], r["sub"], r["title"], r["path"], r["item_id"], r["artifact_id"], r["evidence"],
                   r["custodian"], r["basis_label"] or ("UTC" if not r["basis"] else r["basis"]), r["ts_basis"],
                   "Yes" if r["deleted"] else None, r["sha256"]])
    ns = book.sheet("Event types", [col("k", "Event type", "text", 24), col("l", "Label", "text", 36),
                                    col("n", "Source and time basis", "long", 100)])
    for t in sorted(seen):
        ns.append([t, type_label(t), type_note(t)])


# ============================================================================ report
def report_section(b, letter: str | None = None) -> list[dict]:
    """Annex "Super timeline" (include option ``supertimeline``: true or a filter object)."""
    con = b.con
    opt = b.inc.get("supertimeline")
    params = opt if isinstance(opt, dict) else {}
    try:
        f = normalise_filters(params)
    except _Bad as e:
        return [{"t": "note", "tone": "warn", "text": f"Super timeline filters not valid: {e}"}]
    try:
        cap = max(1, min(int(params.get("max_rows") or 2000), REPORT_MAX_ROWS))
    except (TypeError, ValueError):
        cap = 2000
    st = status(con)
    blocks: list[dict] = [{"t": "p", "text": (
        f"Every timestamped event of the case matching the filters below, in time order (times in {b.tz_label}). "
        + LABEL + f" Event table version {EVENT_VERSION}.")}]
    if not st.get("built"):
        blocks.append({"t": "note", "tone": "warn", "text": "The super timeline has not been built for this case."})
        return blocks
    if st.get("stale"):
        blocks.append({"t": "note", "tone": "warn", "text": f"The super timeline is not up to date: {st['reason']}."})
    fdesc = []
    for k, v in f.items():
        if k in ("date_from", "date_to"):
            v = b.human(v)
        fdesc.append({"k": k.replace("_", " ").capitalize(), "v": ", ".join(map(str, v)) if isinstance(v, list)
                      else str(v)})
    blocks.append({"t": "kv", "rows": fdesc or [{"k": "Filters", "v": "none (all events except folders)"}]})
    rows, types, n = [], {}, 0
    for r in iter_all(con, f, limit=cap + 1):
        n += 1
        if n > cap:
            break
        types[r["etype"]] = types.get(r["etype"], 0) + 1
        if r["item_id"]:
            b.ref(r["item_id"], f"Annex {letter}" if letter else "Annex")
        basis = r["basis_label"] or ""
        rows.append([b.human(r["ts"]), r["etype"] + (f" [{r['sub']}]" if r["sub"] else ""),
                     (r["title"] or "") + (" (deleted)" if r["deleted"] else ""), r["path"] or "",
                     str(r["item_id"] or ""), basis])
    if n > cap:
        blocks.append({"t": "note", "tone": "info", "text": f"Only the first {cap:,} events are listed; export the "
                                                             "super timeline to Excel / CSV for the full list."})
    blocks.append({"t": "table", "columns": [{"label": "When", "w": 16}, {"label": "Type", "w": 14},
                                             {"label": "Description", "w": 30}, {"label": "Path", "w": 24, "mono": True},
                                             {"label": "Item", "w": 6, "align": "right"},
                                             {"label": "Time basis", "w": 10}],
                   "rows": rows, "empty": "No events match the filters."})
    blocks.append({"t": "subhead", "text": "Event types: source and time basis"})
    blocks.append({"t": "table", "columns": [{"label": "Type", "w": 18}, {"label": "Events", "w": 8, "align": "right"},
                                             {"label": "Source and time basis", "w": 74}],
                   "rows": [[t, f"{c:,}", type_note(t)] for t, c in sorted(types.items())],
                   "empty": "\u2014"})
    for e in summary(con)["evidence"]:
        for note in e["notes"][:-1]:
            blocks.append({"t": "note", "tone": "info", "text": f"{e['label']}: {note}"})
    return blocks


# ============================================================================ routes
def _filters(request: Request) -> dict:
    q = dict(request.query_params)
    try:
        return normalise_filters(q)
    except _Bad as e:
        raise HTTPException(400, str(e))


@router.get("/cases/{c}/supertimeline/summary")
def get_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return summary(case.db)


@router.get("/cases/{c}/supertimeline/events")
def get_events(c: str, request: Request, cursor: str | None = None, dir: str = "asc", page_size: int = 100):
    f = _filters(request)
    if dir not in ("asc", "desc", "before", "desc_before"):
        raise HTTPException(400, "dir must be asc, desc, before or desc_before")
    with state_of(request).ro(c) as case:
        if not _has_tables(case.db):
            return {"total": 0, "items": [], "next_cursor": None, "prev_cursor": None, "window": None,
                    "state": status(case.db)}
        try:
            res = events(case.db, f, cursor, dir, page_size)
        except _Bad as e:
            raise HTTPException(400, str(e))
        res["filters"] = f
        return res


@router.get("/cases/{c}/supertimeline/density")
def get_density(c: str, request: Request, bucket: str = "auto", gap_min: int | None = None):
    f = _filters(request)
    with state_of(request).ro(c) as case:
        if not _has_tables(case.db):
            return {"bucket": bucket, "buckets": [], "gaps": [], "spikes": []}
        try:
            return density(case.db, f, bucket, gap_min)
        except _Bad as e:
            raise HTTPException(400, str(e))


def run_job(case_path: str, job_id: int, actor: str | None, full: bool = True):
    from analyser.api import jobs as case_jobs
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "supertimeline")
        res = build(case, full=full, progress=lambda m: case.job_update(job_id, message=m))
        case.audit("supertimeline.build", actor, None, {**res, "trigger": "examiner"})
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(),
                        message=f"{res.get('total', 0):,} events")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


@router.post("/cases/{c}/supertimeline/rebuild")
def rebuild(c: str, request: Request, wait: bool = False, full: bool = True):
    st = state_of(request)
    actor = actor_of(request)
    if wait:
        with st.rw(c) as case:
            res = build(case, full=full)
            case.audit("supertimeline.build", actor, None, {**res, "trigger": "examiner"})
        return {"result": res}
    with st.rw(c) as case:
        job_id = case.job_create("supertimeline", {"actor": actor, "full": full})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, actor, full)
    return {"job_id": job_id}


def run_export(case_path: str, job_id: int, f: dict, zone: str | None, actor: str | None):
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="write", started_at=time.time(), pid=os.getpid(),
                        message="Exporting the super timeline to CSV")
        res = export_csv(case, f, actor, job_id, zone,
                         progress=lambda n: case.job_update(job_id, done=n, message=f"{n:,} rows written"))
        case.job_update(job_id, status="done", phase="done", done=res["rows"], total=res["rows"], result=res,
                        finished_at=time.time(), message=f"{res['file']} \u00b7 {res['rows']:,} rows")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                            finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()


@router.post("/cases/{c}/supertimeline/export")
def export(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    fmt = str(body.get("format") or "csv").lower()
    try:
        f = normalise_filters(body.get("filters") or {})
    except _Bad as e:
        raise HTTPException(400, str(e))
    st = state_of(request)
    actor = actor_of(request)
    if fmt == "xlsx":
        from . import xlsx_export as X
        try:
            spec = X.normalise({"kind": "supertimeline", "params": body.get("filters") or {},
                                "timezone": body.get("timezone"), "title": "Super timeline"})
        except X.ExportError as e:
            raise HTTPException(400, str(e))
        with st.rw(c) as case:
            job_id = case.job_create("xlsx", {"kind": spec["kind"], "title": spec.get("title")})
            path = case.path
        st.start_job_thread(path, job_id, X.run_job, path, job_id, spec, actor)
        return {"job_id": job_id, "format": "xlsx"}
    if fmt != "csv":
        raise HTTPException(400, "format must be csv or xlsx")
    with st.ro(c) as case:
        try:
            _zone(case.db, body.get("timezone"))
        except _Bad as e:
            raise HTTPException(400, str(e))
    with st.rw(c) as case:
        job_id = case.job_create("supertimeline_export", {"filters": f, "actor": actor})
        path = case.path
    st.start_job_thread(path, job_id, run_export, path, job_id, f, body.get("timezone"), actor)
    return {"job_id": job_id, "format": "csv"}


_ = io
