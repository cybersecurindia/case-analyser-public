"""Phone extractions: Cellebrite UFDR / Reader reports (parsed by analyser/extract/parsers/ufdr, expanded by
analyser/ingest/logical/ufdr.py).

Ingest finalise (DERIVED, audited ``phone.finalise``; original items/artifacts never changed), per report.xml item:
  * file table: every ``taggedFiles/file`` is matched to the item the ingest extracted (original device path inside
    the expanded .ufdr, else the report-relative "Local Path", else the recorded SHA-256 / MD5) and its recorded
    MD5 / SHA-256 compared with the hashes the ingest computed -> ``phone_files.hash_check`` =
    match | mismatch | not_stored | missing;
  * attachments of messages / e-mails (``data.attachment_refs``: jump-target file ids, extracted paths, file names)
    are linked to those items -> ``phone_links``;
  * ``phone_devices``: one row per extraction report with the counts above (acquisition details live in the
    ``phone.device`` artifact: make, model, IMEI, IMSI, ICCID, numbers, OS, extraction type/dates, tool version,
    examiner, case information).

  GET /api/cases/{c}/phone/devices                         devices with profile, counts, file/hash summary, timeline
  GET /api/cases/{c}/phone/{rid}/records?type=&q=&deleted=&page=&page_size=   decoded records of one report
  GET /api/cases/{c}/phone/{rid}/calls?page=&page_size=    call log + per-contact counts (DERIVED grouping)
  GET /api/cases/{c}/phone/{rid}/conversations             chats of this device (keys for /conversations/{key})
  GET /api/cases/{c}/phone/{rid}/files?check=&page=&page_size=  file table with the stored-hash check
  GET /api/cases/{c}/phone/artifacts/{aid}/attachments     items linked to a message / e-mail

``rid`` = the report.xml item id. Records the extraction tool marked deleted carry ``deleted: true`` and the
note "recovered by the extraction tool".
"""
from __future__ import annotations

import collections
import json
import os
import posixpath
import time

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import state_of
from analyser.api.util import chunks, iso, qmarks

router = APIRouter()

MAX_PAGE = 1000
RECORD_TYPES = {
    "messages": ["chat.message"], "calls": ["phone.call"], "contacts": ["contact"], "apps": ["phone.app"],
    "accounts": ["phone.account"], "wifi": ["phone.wifi"], "locations": ["media.gps"],
    "web": ["web.visit", "web.bookmark", "web.search", "phone.cookie"], "emails": ["phone.email"],
    "calendar": ["calendar.event"], "notes": ["note"], "events": ["phone.event"], "other": ["phone.record"],
}
TYPE_LABEL = {
    "chat.message": "Messages", "phone.call": "Calls", "contact": "Contacts", "phone.app": "Installed apps",
    "phone.account": "User accounts", "phone.wifi": "Wi-Fi networks", "media.gps": "Locations",
    "web.visit": "Web history", "web.bookmark": "Bookmarks", "web.search": "Searches", "phone.cookie": "Cookies",
    "phone.email": "E-mails", "calendar.event": "Calendar", "note": "Notes", "phone.event": "Device events",
    "phone.record": "Other records", "phone.device": "Device",
}
UFDR_LOC = "a.locator LIKE 'ufdr:%'"


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


# ============================================================================ finalise
class _Stream:
    """File-like reader over CAS chunks (iterparse needs only read())."""

    def __init__(self, it):
        self.it = iter(it)
        self.buf = b""

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            return self.buf + b"".join(self.it)
        while len(self.buf) < n:
            try:
                self.buf += next(self.it)
            except StopIteration:
                break
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _open_item(case, con, iid: int):
    r = con.execute("SELECT i.sha256, i.stored, i.vpath, e.source_root, i.evidence_id FROM items i "
                    "JOIN evidence e ON e.id = i.evidence_id WHERE i.id = ?", (iid,)).fetchone()
    if r is None:
        return None
    sha, stored, vpath, root, ev = r
    if stored and sha and case.cas.has(sha):
        return _Stream(case.cas.iter_chunks(sha))
    rel = vpath.split(":/", 1)[1] if ":/" in vpath else ""
    if "!/" in rel or not root:
        return None
    from analyser.ingest.file_evidence import source_base
    root = source_base(con, ev, root)     # single-file evidence: paths are relative to the file's folder
    p = os.path.join(root, *rel.split("/")) if rel else root
    try:
        return open(p, "rb")
    except OSError:
        return None


def _reports(con) -> list[tuple]:
    return con.execute(
        "SELECT a.item_id, a.id, i.evidence_id, i.parent_id, i.vpath, a.title FROM artifacts a JOIN items i "
        "ON i.id = a.item_id WHERE a.type = 'phone.device' AND a.locator LIKE 'ufdr:%' AND a.item_id NOT IN "
        "(SELECT report_item_id FROM phone_devices) ORDER BY a.item_id").fetchall()


def _container(con, parent_id, report_vpath: str) -> tuple[int | None, str]:
    """(.ufdr item id or None, vpath prefix under which the extracted files live)."""
    if parent_id is not None and "!/" in report_vpath:
        r = con.execute("SELECT id, vpath, mime FROM items WHERE id = ?", (parent_id,)).fetchone()
        if r and report_vpath.startswith(r[1] + "!/") and (r[2] == "application/x-cellebrite-ufdr"
                                                          or r[1].lower().endswith(".ufdr")):
            return r[0], r[1] + "!/"
    return None, posixpath.dirname(report_vpath.rstrip("/")) + "/"


def link_report(case, rid: int, dev_aid: int, ev_id: int, parent_id, vpath: str, title: str) -> dict:
    from analyser.extract.parsers.ufdr import device_member, iter_report
    from analyser.extract.parsers.ufdr.models import parse_time
    from analyser.ingest.options import clean_member_path
    con = case.db
    cont_id, base = _container(con, parent_id, vpath)
    fh = _open_item(case, con, rid)
    counts = collections.Counter()
    by_fid: dict[str, int] = {}
    by_local: dict[str, int] = {}

    def find(vp: str):
        r = con.execute("SELECT id, md5, sha256 FROM items WHERE vpath = ?", (vp,)).fetchone()
        return r

    def find_hash(col: str, h: str):
        return con.execute(f"SELECT id, md5, sha256 FROM items WHERE {col} = ? AND evidence_id = ? AND is_dir = 0 "
                           "ORDER BY id LIMIT 1", (h, ev_id)).fetchone()

    if fh is not None:
        rows = []
        with fh:
            for ev in iter_report(fh, models=False, stop_after_files=True):
                if ev[0] != "file":
                    continue
                fi = ev[1]
                counts["files_total"] += 1
                lp = fi.get("local_path")
                dev = device_member(fi)
                hit, basis = None, None
                if cont_id is not None and dev:
                    hit, basis = find(base + clean_member_path(dev)), "device_path"
                if hit is None and lp:
                    hit, basis = find(base + clean_member_path(lp)), "local_path"
                if hit is None and fi.get("sha256"):
                    hit, basis = find_hash("sha256", fi["sha256"]), "sha256"
                if hit is None and fi.get("md5"):
                    hit, basis = find_hash("md5", fi["md5"]), "md5"
                if hit is None:
                    check, basis = "missing", None
                else:
                    counts["files_found"] += 1
                    rec = {k: fi.get(k) for k in ("md5", "sha256") if fi.get(k)}
                    if not rec:
                        check = "not_stored"
                    elif all((hit[1] if k == "md5" else hit[2] or "").lower() == v.lower() for k, v in rec.items()):
                        check = "match"
                    else:
                        check = "mismatch"
                    if fi.get("id"):
                        by_fid[fi["id"]] = hit[0]
                    if lp:
                        by_local[lp.lower()] = hit[0]
                counts[f"hash_{check}"] += 1
                t = fi.get("times") or {}
                tv = {k: parse_time(t.get(n))[0] for k, n in (("ctime", "CreationTime"), ("mtime", "ModifyTime"),
                                                                ("atime", "AccessTime"))}
                try:
                    size = int(fi.get("size")) if fi.get("size") not in (None, "") else None
                except ValueError:
                    size = None
                rows.append((rid, fi.get("id"), hit[0] if hit else None, fi.get("path"), lp, fi.get("fs"), size,
                             fi.get("deleted"), tv["ctime"], tv["mtime"], tv["atime"], fi.get("md5"),
                             fi.get("sha256"), check, basis))
                if len(rows) >= 2000:
                    _ins_files(con, rows)
                    rows = []
        _ins_files(con, rows)
    else:
        counts["report_unreadable"] = 1
    # ---- attachments
    links = []
    for aid, data in con.execute("SELECT id, data FROM artifacts WHERE item_id = ? AND type IN "
                                 "('chat.message', 'phone.email') AND data LIKE '%attachment_refs%'", (rid,)):
        d = _d(data)
        for ref in d.get("attachment_refs") or []:
            got = None
            for fid in ref.get("file_ids") or []:
                if fid in by_fid:
                    got = (by_fid[fid], "file_id")
                    break
            if got is None and ref.get("local_path"):
                lp = ref["local_path"].replace("\\", "/").lstrip("/").lower()
                if lp in by_local:
                    got = (by_local[lp], "local_path")
                else:
                    r = find(base + clean_member_path(ref["local_path"]))
                    if r:
                        got = (r[0], "local_path")
            if got is None and ref.get("filename") and cont_id is not None:
                r = con.execute("SELECT id FROM items WHERE vpath LIKE ? ESCAPE '\\' AND name = ? AND is_dir = 0 "
                                "ORDER BY id LIMIT 1", (_like(base) + "%", ref["filename"])).fetchone()
                if r:
                    got = (r[0], "name")
            if got:
                links.append((aid, got[0], ref.get("filename"), got[1]))
                counts["attachments_linked"] += 1
            else:
                counts["attachments_unlinked"] += 1
    if links:
        con.executemany("INSERT OR IGNORE INTO phone_links(artifact_id, item_id, name, basis) VALUES (?,?,?,?)",
                        links)
    con.execute("INSERT OR REPLACE INTO phone_devices(report_item_id, evidence_id, container_item_id, "
                "device_artifact_id, label, files_total, files_found, hash_match, hash_mismatch, hash_not_stored, "
                "attachments_linked, attachments_unlinked, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, ev_id, cont_id, dev_aid, title, counts["files_total"], counts["files_found"],
                 counts["hash_match"], counts["hash_mismatch"], counts["hash_not_stored"],
                 counts["attachments_linked"], counts["attachments_unlinked"], time.time()))
    return {"report_item_id": rid, **dict(counts)}


def _like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _ins_files(con, rows):
    if rows:
        con.executemany("INSERT INTO phone_files(report_item_id, file_id, item_id, device_path, local_path, fs, size, "
                        "deleted, ctime, mtime, atime, md5, sha256, hash_check, basis) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def on_ingest_finalise(case, actor):
    con = case.db
    try:
        reps = _reports(con)
    except Exception:  # noqa: BLE001 - schema not present (very old case)
        return None
    if not reps:
        return None
    out = []
    for rid, dev_aid, ev_id, parent_id, vpath, title in reps:
        r = link_report(case, rid, dev_aid, ev_id, parent_id, vpath, title)
        case.audit("phone.finalise", actor, f"item:{rid}", {**r, "derived": True,
                                                             "note": "UFDR file table matched to extracted items, "
                                                                     "stored hashes compared, attachments linked"})
        out.append(r)
    return {"reports": len(out), "files": sum(x.get("files_total", 0) for x in out),
            "hash_mismatch": sum(x.get("hash_mismatch", 0) for x in out)}


# ============================================================================ API
def _device_row(con, r) -> dict:
    (rid, ev_id, cont_id, dev_aid, label, ft, ff, hm, hmm, hns, al, au) = r
    a = con.execute("SELECT data, ts FROM artifacts WHERE id = ?", (dev_aid,)).fetchone()
    info = _d(a[0]) if a else {}
    ev = con.execute("SELECT label FROM evidence WHERE id = ?", (ev_id,)).fetchone()
    rep = con.execute("SELECT name, vpath FROM items WHERE id = ?", (rid,)).fetchone()
    cont = con.execute("SELECT name FROM items WHERE id = ?", (cont_id,)).fetchone() if cont_id else None
    counts = {t: n for t, n in con.execute("SELECT type, COUNT(*) FROM artifacts WHERE item_id = ? GROUP BY type",
                                           (rid,))}
    deleted = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id = ? AND json_extract(data, '$.deleted') = 1",
                          (rid,)).fetchone()[0]
    days = [{"day": d, "count": n} for d, n in con.execute(
        "SELECT date(ts, 'unixepoch') AS d, COUNT(*) FROM artifacts WHERE item_id = ? AND ts IS NOT NULL AND "
        "type <> 'phone.device' GROUP BY d ORDER BY d", (rid,))]
    return {"report_item_id": rid, "evidence_id": ev_id, "evidence_label": ev[0] if ev else None,
            "container_item_id": cont_id, "container_name": cont[0] if cont else None,
            "report_name": rep[0] if rep else None, "report_vpath": rep[1] if rep else None,
            "device_artifact_id": dev_aid, "label": label, "device": info,
            "extraction_start": iso(info.get("extraction_start")), "extraction_end": iso(info.get("extraction_end")),
            "counts": counts, "deleted_records": deleted,
            "files": {"total": ft, "found": ff, "hash_match": hm, "hash_mismatch": hmm, "hash_not_stored": hns,
                      "missing": max(0, (ft or 0) - (ff or 0))},
            "attachments": {"linked": al, "unlinked": au}, "timeline": days}


@router.get("/cases/{c}/phone/devices")
def devices(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            rows = con.execute("SELECT report_item_id, evidence_id, container_item_id, device_artifact_id, label, "
                               "files_total, files_found, hash_match, hash_mismatch, hash_not_stored, "
                               "attachments_linked, attachments_unlinked FROM phone_devices "
                               "ORDER BY report_item_id").fetchall()
        except Exception:  # noqa: BLE001
            rows = []
        out = [_device_row(con, r) for r in rows]
    return {"items": out, "type_labels": TYPE_LABEL, "derived_note":
            "File matches, hash checks, attachment links and per-contact call counts are derived by the analyser; "
            "records marked deleted were recovered by the extraction tool, not by the analyser."}


def _check_report(con, rid: int):
    if con.execute("SELECT 1 FROM phone_devices WHERE report_item_id = ?", (rid,)).fetchone() is None:
        raise HTTPException(404, f"No phone extraction report with item id {rid}")


def _page(page, page_size):
    return max(1, page or 1), min(MAX_PAGE, max(1, page_size or 200))


def _art(r) -> dict:
    d = _d(r[5])
    return {"artifact_id": r[0], "item_id": r[1], "type": r[2], "ts": iso(r[3]), "title": r[4], "data": d,
            "locator": r[6], "deleted": bool(d.get("deleted"))}


@router.get("/cases/{c}/phone/{rid}/records")
def records(c: str, rid: int, request: Request, type: str | None = None, tab: str | None = None,
            q: str | None = None, deleted: bool | None = None, page: int = 1, page_size: int = 200):
    page, page_size = _page(page, page_size)
    types = [t for t in (type or "").split(",") if t] or RECORD_TYPES.get(tab or "", [])
    w, p = ["a.item_id = ?", "a.type <> 'phone.device'"], [rid]
    if types:
        w.append(f"a.type IN ({qmarks(len(types))})")
        p += types
    if q:
        like = "%" + _like(q) + "%"
        w.append("(a.title LIKE ? ESCAPE '\\' OR a.data LIKE ? ESCAPE '\\')")
        p += [like, like]
    if deleted is not None:
        w.append("COALESCE(json_extract(a.data, '$.deleted'), 0) = ?")
        p.append(1 if deleted else 0)
    where = " AND ".join(w)
    with state_of(request).ro(c) as case:
        con = case.db
        _check_report(con, rid)
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {where}", p).fetchone()[0]
        rows = con.execute(f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator FROM artifacts a "
                           f"WHERE {where} ORDER BY a.ts IS NULL, a.ts DESC, a.id LIMIT ? OFFSET ?",
                           p + [page_size, (page - 1) * page_size]).fetchall()
        items = [_art(r) for r in rows]
        _attach_links(con, items)
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def _attach_links(con, items: list[dict]):
    ids = [x["artifact_id"] for x in items if x["type"] in ("chat.message", "phone.email")]
    links: dict[int, list] = collections.defaultdict(list)
    for part in chunks(ids):
        for aid, iid, name, basis, iname in con.execute(
                f"SELECT l.artifact_id, l.item_id, l.name, l.basis, i.name FROM phone_links l JOIN items i "
                f"ON i.id = l.item_id WHERE l.artifact_id IN ({qmarks(len(part))})", part):
            links[aid].append({"item_id": iid, "name": iname or name, "basis": basis})
    for x in items:
        if links.get(x["artifact_id"]):
            x["linked_items"] = links[x["artifact_id"]]


@router.get("/cases/{c}/phone/{rid}/calls")
def calls(c: str, rid: int, request: Request, page: int = 1, page_size: int = 200):
    page, page_size = _page(page, page_size)
    with state_of(request).ro(c) as case:
        con = case.db
        _check_report(con, rid)
        per: dict[str, dict] = {}
        total = 0
        for (data,) in con.execute("SELECT data FROM artifacts WHERE item_id = ? AND type = 'phone.call'", (rid,)):
            d = _d(data)
            total += 1
            key = d.get("number") or d.get("name") or "(unknown)"
            e = per.setdefault(key, {"number": d.get("number"), "name": d.get("name"), "in": 0, "out": 0,
                                     "missed": 0, "other": 0, "total": 0, "duration_s": 0.0, "apps": set()})
            e["name"] = e["name"] or d.get("name")
            e[d.get("direction") if d.get("direction") in ("in", "out", "missed") else "other"] += 1
            e["total"] += 1
            e["duration_s"] += float(d.get("duration_s") or 0)
            if d.get("app"):
                e["apps"].add(d["app"])
        contacts = sorted(({**v, "apps": sorted(v["apps"])} for v in per.values()),
                          key=lambda v: (-v["total"], str(v["number"] or v["name"])))
        rows = con.execute("SELECT id, item_id, type, ts, title, data, locator FROM artifacts WHERE item_id = ? AND "
                           "type = 'phone.call' ORDER BY ts IS NULL, ts DESC, id LIMIT ? OFFSET ?",
                           (rid, page_size, (page - 1) * page_size)).fetchall()
    return {"total": total, "page": page, "page_size": page_size, "items": [_art(r) for r in rows],
            "per_contact": contacts, "derived": True}


@router.get("/cases/{c}/phone/{rid}/conversations")
def conversations(c: str, rid: int, request: Request):
    from analyser.features.conversations import make_key
    with state_of(request).ro(c) as case:
        con = case.db
        _check_report(con, rid)
        rows = con.execute(
            "SELECT CAST(json_extract(data, '$.chat') AS TEXT) AS ch, MAX(json_extract(data, '$.app')), COUNT(*), "
            "MIN(ts), MAX(ts), SUM(COALESCE(json_extract(data, '$.deleted'), 0)), "
            "MAX(json_extract(data, '$.chat_type')) FROM artifacts WHERE item_id = ? AND type = 'chat.message' "
            "GROUP BY ch ORDER BY MAX(ts) DESC", (rid,)).fetchall()
    return {"items": [{"key": make_key(rid, ch or ""), "chat": ch, "app": app, "message_count": n,
                       "first_ts": iso(a), "last_ts": iso(b), "deleted": int(dl or 0), "chat_type": ct}
                      for ch, app, n, a, b, dl, ct in rows]}


@router.get("/cases/{c}/phone/{rid}/files")
def files(c: str, rid: int, request: Request, check: str | None = None, q: str | None = None, page: int = 1,
          page_size: int = 200):
    page, page_size = _page(page, page_size)
    w, p = ["f.report_item_id = ?"], [rid]
    if check:
        w.append("f.hash_check = ?")
        p.append(check)
    if q:
        w.append("f.device_path LIKE ? ESCAPE '\\'")
        p.append("%" + _like(q) + "%")
    where = " AND ".join(w)
    with state_of(request).ro(c) as case:
        con = case.db
        _check_report(con, rid)
        total = con.execute(f"SELECT COUNT(*) FROM phone_files f WHERE {where}", p).fetchone()[0]
        facets = {k: n for k, n in con.execute("SELECT hash_check, COUNT(*) FROM phone_files WHERE report_item_id = ? "
                                               "GROUP BY hash_check", (rid,))}
        rows = con.execute(f"SELECT f.file_id, f.item_id, f.device_path, f.local_path, f.size, f.deleted, f.ctime, "
                           f"f.mtime, f.atime, f.md5, f.sha256, f.hash_check, f.basis, i.md5, i.sha256, i.name "
                           f"FROM phone_files f LEFT JOIN items i ON i.id = f.item_id WHERE {where} "
                           f"ORDER BY f.hash_check = 'mismatch' DESC, f.device_path LIMIT ? OFFSET ?",
                           p + [page_size, (page - 1) * page_size]).fetchall()
    items = [{"file_id": r[0], "item_id": r[1], "device_path": r[2], "local_path": r[3], "size": r[4],
              "deleted": r[5], "created": iso(r[6]), "modified": iso(r[7]), "accessed": iso(r[8]),
              "recorded_md5": r[9], "recorded_sha256": r[10], "hash_check": r[11], "basis": r[12],
              "computed_md5": r[13], "computed_sha256": r[14], "item_name": r[15]} for r in rows]
    return {"total": total, "facets": facets, "page": page, "page_size": page_size, "items": items}


@router.get("/cases/{c}/phone/artifacts/{aid}/attachments")
def attachments(c: str, aid: int, request: Request):
    with state_of(request).ro(c) as case:
        rows = case.db.execute("SELECT l.item_id, l.name, l.basis, i.name, i.vpath, i.sha256, i.category "
                               "FROM phone_links l JOIN items i ON i.id = l.item_id WHERE l.artifact_id = ?",
                               (aid,)).fetchall()
    return {"derived": True, "items": [{"item_id": r[0], "name": r[3] or r[1], "basis": r[2], "vpath": r[4],
                                        "sha256": r[5], "category": r[6]} for r in rows]}
