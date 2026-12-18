"""Key evidence - the examiner's star on single items and records (docs/validation/key-evidence.md).

A star marks ONE item (file / e-mail / document) or ONE artifact (a chat message, call, location, web visit ...)
as key evidence. Stars are kept in the examiner's order of importance (rank 1 = most important), carry a note,
and keep a snapshot of the target at the time it was starred (virtual path, MD5 / SHA-1 / SHA-256, size, times,
evidence source, custodian; for records the type, title, time, locator and parsed fields plus the source item's
hashes). Listing compares every star with the case as it is now: does the target still exist, and does its SHA-256
still match the snapshot.

  POST /api/cases/{c}/key-evidence          {targets: [{kind, id}], note?, include_family?}   -> {added, already}
  POST /api/cases/{c}/key-evidence/remove   {targets: [{kind, id}]} | {ids: [...]}            -> {removed}
  POST /api/cases/{c}/key-evidence/search   {search: <SearchRequest as /search>, include_family?} -> {added, already}
  GET  /api/cases/{c}/key-evidence/status?items=1,2&artifacts=7  -> {items: {"1": true}, artifacts: {"7": false}}
  GET  /api/cases/{c}/key-evidence?kind=&q=&type=&evidence_id=&custodian=&date_from=&date_to=&page=&page_size=
       &sort=rank|at|doc_time    -> {total, all, items: [entry + current: {exists, sha256_matches}], facets}
  GET  /api/cases/{c}/key-evidence/{id}                     -> entry
  PUT  /api/cases/{c}/key-evidence/{id}     {note?, rank?}  -> entry      (rank: move to that 1-based position)
  POST /api/cases/{c}/key-evidence/reorder  {ids: [...]}    -> {count}    (the given ids first, in that order)
  POST /api/cases/{c}/key-evidence/export   {format: zip|pdf|docx|xlsx|html, ids?, include_natives?, timezone?}
       -> {file, sha256, bytes, format, entries, url}   (file under <case>/exports/; audited key_evidence.export)

Every change is audited in the case audit chain (key_evidence.add / .remove / .update / .reorder / .export) with
the target, its hashes and the source of the change (explicit targets or a search). Mutations are refused for
read-only (portable) cases by analyser/edition.py; GETs and /export are allowed there (export only writes a file
under exports/, like /export). The reader edition may star when READER_CAN_ANNOTATE is on, like item tags.

Exports
  zip   key-evidence package: one folder per star "001_<name>" (rank order) holding the native of a starred item,
        or for a record a rendered record (record.txt + record.json) - the source item's native is included once
        under _sources/; manifest.csv + manifest.json (SHA-256 and MD5 of every file, original virtual path,
        evidence, custodian, note, rank, starred by / at, snapshot vs. current), README.txt and the HTML report.
  pdf / docx / html  "Key evidence" document built with the court report renderers (analyser/features/report_render)
        - one entry per star with identifiers, hashes, times in the chosen zone, note, thumbnail of pictures, the
        message text with sender / recipient / time for chat records - and the certificate placeholder text
        (Tools > Court workflow > Legal wording; the software ships no statutory wording).
  xlsx  via analyser/features/xlsx_export.py (kind ``key_evidence``).
The main court report can include the stars as an annex (include option ``key_evidence``).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import time
import zipfile
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, jloads, qmarks, time_param
from analyser.core.case import TOOL_NAME, TOOL_VERSION

router = APIRouter()

KINDS = ("item", "artifact")
FORMATS = ("zip", "pdf", "docx", "xlsx", "html")
NOTE_MAX = 20_000
MAX_TARGETS = 100_000            # one request (explicit ids or a search)
AUDIT_IDS = 1000
MAX_DATA_FIELDS = 60             # parsed record fields kept in a snapshot
MAX_FIELD_CHARS = 4000
PAGE_MAX = 1000
CERT_KEY = "key_evidence_certificate"
NOTE_AID = ("Key evidence marks are the examiner's selection and ordering of items and records; they are annotations, "
            "not evidence in themselves. Every entry identifies its source by virtual path and hash.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def has_table(con) -> bool:
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='key_evidence'").fetchone() \
            is not None
    except sqlite3.Error:
        return False


def count(con) -> int:
    return con.execute("SELECT COUNT(*) FROM key_evidence").fetchone()[0] if has_table(con) else 0


# ============================================================================ snapshots
def _cap(v):
    if isinstance(v, str) and len(v) > MAX_FIELD_CHARS:
        return v[:MAX_FIELD_CHARS] + "\u2026"
    return v


def _item_rows(con, ids) -> dict[int, sqlite3.Row]:
    out = {}
    for part in chunks(sorted({int(i) for i in ids})):
        for r in con.execute(f"SELECT * FROM items WHERE id IN ({qmarks(len(part))})", part):
            out[r["id"]] = r
    return out


def _art_rows(con, ids) -> dict[int, sqlite3.Row]:
    out = {}
    for part in chunks(sorted({int(i) for i in ids})):
        for r in con.execute(f"SELECT id, item_id, type, category, ts, title, data, locator FROM artifacts "
                             f"WHERE id IN ({qmarks(len(part))})", part):
            out[r["id"]] = r
    return out


class _Ctx:
    """Lookups shared by many snapshots (evidence labels, custodian names, e-mail sent times)."""

    def __init__(self, con):
        self.con = con
        self.ev = {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}
        self.cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}

    def sent_at(self, iid):
        try:
            r = self.con.execute("SELECT sent_at FROM emails WHERE item_id=?", (iid,)).fetchone()
        except sqlite3.Error:
            return None
        return r[0] if r else None


def _item_part(ctx: _Ctx, it) -> dict:
    sent = ctx.sent_at(it["id"])
    return {"item_id": it["id"], "vpath": it["vpath"], "name": it["name"], "size": it["size"], "md5": it["md5"],
            "sha1": it["sha1"], "sha256": it["sha256"], "mime": it["mime"], "category": it["category"],
            "doc_time": iso(it["doc_time"]), "mtime": iso(it["mtime"]), "ctime": iso(it["ctime"]),
            "atime": iso(it["atime"]), "sent_at": iso(sent), "evidence_id": it["evidence_id"],
            "evidence": ctx.ev.get(it["evidence_id"]), "custodian": ctx.cust.get(it["custodian_id"]),
            "family_id": it["family_id"]}


def snapshot_of(ctx: _Ctx, kind: str, row, item) -> dict:
    """What the target was when it was starred. For a record the item fields describe its SOURCE item."""
    snap = _item_part(ctx, item) if item is not None else {"item_id": None}
    if kind == "artifact":
        d = jloads(row["data"], {}) or {}
        d = d if isinstance(d, dict) else {"value": d}
        fields = {k: _cap(v) for k, v in list(d.items())[:MAX_DATA_FIELDS]}
        snap.update(artifact_id=row["id"], artifact_type=row["type"], artifact_category=row["category"],
                    artifact_title=row["title"], artifact_ts=iso(row["ts"]), locator=row["locator"], data=fields)
        if len(d) > MAX_DATA_FIELDS:
            snap["data_truncated"] = True
        snap["source_sha256"] = snap.get("sha256")
    snap["tool_version"] = TOOL_VERSION
    return snap


def _ttype(kind, snap) -> str | None:
    return snap.get("artifact_type") if kind == "artifact" else snap.get("category")


def _doc_ts(kind, row, item) -> float | None:
    if kind == "artifact":
        return row["ts"]
    if item is None:
        return None
    return item["doc_time"] if item["doc_time"] is not None else item["mtime"]


# ============================================================================ targets
def _norm_targets(targets) -> list[tuple[str, int]]:
    if targets is None:
        return []
    if not isinstance(targets, list):
        _bad("targets must be a list of {kind, id}")
    out: list[tuple[str, int]] = []
    for t in targets:
        if not isinstance(t, dict):
            _bad("each target must be an object {kind, id}")
        k = t.get("kind")
        if k not in KINDS:
            _bad(f"target kind must be 'item' or 'artifact', got {json.dumps(k)}")
        v = t.get("id")
        if isinstance(v, bool):
            _bad("target id must be an integer")
        try:
            out.append((k, int(v)))
        except (TypeError, ValueError):
            _bad(f"target id must be an integer, got {json.dumps(v)}")
    if len(out) > MAX_TARGETS:
        _bad(f"At most {MAX_TARGETS:,} targets per request")
    return list(dict.fromkeys(out))


def _family(con, ids: list[int]) -> list[int]:
    out = set(ids)
    for part in chunks(sorted(set(ids))):
        fams = [r[0] for r in con.execute(f"SELECT DISTINCT family_id FROM items WHERE id IN ({qmarks(len(part))}) "
                                          f"AND family_id IS NOT NULL", part)]
        for fp in chunks(fams):
            out.update(r[0] for r in con.execute(f"SELECT id FROM items WHERE family_id IN ({qmarks(len(fp))})", fp))
    return sorted(out)


def _existing_keys(con, kind: str, ids) -> set[int]:
    have: set[int] = set()
    for part in chunks(sorted(set(ids))):
        have.update(r[0] for r in con.execute(f"SELECT target_id FROM key_evidence WHERE kind=? AND target_id IN "
                                              f"({qmarks(len(part))})", (kind, *part)))
    return have


def add(case, targets: list[tuple[str, int]], actor, note=None, include_family: bool = False,
        source: dict | None = None) -> dict:
    """Star targets (missing ones -> 404 when given explicitly). New stars go to the end of the ranking in the
    given order. Audited key_evidence.add. Returns {added, already, ids}."""
    con = case.db
    note = _note(note)
    items = [i for k, i in targets if k == "item"]
    arts = [i for k, i in targets if k == "artifact"]
    irows = _item_rows(con, items)
    arows = _art_rows(con, arts)
    miss = [f"item {i}" for i in items if i not in irows] + [f"artifact {a}" for a in arts if a not in arows]
    if miss:
        _bad(f"Not found: {', '.join(miss[:20])}{' ...' if len(miss) > 20 else ''}", 404)
    order: list[tuple[str, int]] = list(targets)
    fam_added = 0
    if include_family and items:
        fam = _family(con, items)
        extra = [i for i in fam if i not in set(items)]
        fam_added = len(extra)
        irows.update(_item_rows(con, extra))
        order += [("item", i) for i in extra]
    have = {"item": _existing_keys(con, "item", [i for k, i in order if k == "item"]),
            "artifact": _existing_keys(con, "artifact", [i for k, i in order if k == "artifact"])}
    new = [(k, i) for k, i in order if i not in have[k]]
    already = len(order) - len(new)
    ctx = _Ctx(con)
    src_items = _item_rows(con, [arows[i]["item_id"] for k, i in new if k == "artifact"])
    now = time.time()
    rank = con.execute("SELECT COALESCE(MAX(rank), 0) FROM key_evidence").fetchone()[0]
    ids, audit_targets = [], []
    for k, i in new:
        if k == "item":
            row = item = irows[i]
        else:
            row = arows[i]
            item = src_items.get(row["item_id"])
        snap = snapshot_of(ctx, k, row, item)
        rank += 1
        cur = con.execute(
            "INSERT INTO key_evidence(kind, target_id, item_id, note, rank, by_user, at, snapshot, ttype, evidence_id, "
            "custodian, doc_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (k, i, snap.get("item_id"), note, rank, actor, now, json.dumps(snap, ensure_ascii=False, sort_keys=True),
             _ttype(k, snap), snap.get("evidence_id"), snap.get("custodian"), _doc_ts(k, row, item)))
        ids.append(cur.lastrowid)
        if len(audit_targets) < AUDIT_IDS:
            audit_targets.append({"kind": k, "id": i, "rank": rank, "vpath": snap.get("vpath"),
                                  "sha256": snap.get("sha256"), **({"locator": snap.get("locator")} if k == "artifact"
                                                                   else {})})
    if new:
        detail = {"count": len(new), "already": already, "targets": audit_targets,
                  "source": source or {"kind": "targets", "targets": len(targets)}}
        if len(new) > AUDIT_IDS:
            detail["targets_truncated"] = True
        if include_family:
            detail["include_family"] = True
            detail["family_added"] = fam_added
        if note:
            detail["note"] = note[:500]
        case.audit("key_evidence.add", actor=actor, target=_target_label(new), detail=detail)
    return {"added": len(new), "already": already, "ids": ids}


def _target_label(tl: list[tuple[str, int]]) -> str:
    if len(tl) == 1:
        return f"{tl[0][0]}:{tl[0][1]}"
    return f"{len(tl)} targets"


def _note(note) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str):
        _bad("note must be text")
    note = note.replace("\r\n", "\n").strip()
    if len(note) > NOTE_MAX:
        _bad(f"note is too long (max {NOTE_MAX:,} characters)")
    return note or None


def _renumber(con):
    ids = [r[0] for r in con.execute("SELECT id FROM key_evidence ORDER BY rank, id")]
    con.executemany("UPDATE key_evidence SET rank=? WHERE id=? AND rank<>?",
                    [(n + 1, i, n + 1) for n, i in enumerate(ids)])


def remove(case, keys: list[tuple[str, int]] | None, actor, ids: list[int] | None = None) -> dict:
    con = case.db
    rows = []
    for k, i in keys or []:
        r = con.execute("SELECT id, kind, target_id, rank, note, by_user, at, snapshot FROM key_evidence "
                        "WHERE kind=? AND target_id=?", (k, i)).fetchone()
        if r:
            rows.append(r)
    for part in chunks(sorted(set(ids or []))):
        rows += con.execute(f"SELECT id, kind, target_id, rank, note, by_user, at, snapshot FROM key_evidence "
                            f"WHERE id IN ({qmarks(len(part))})", part).fetchall()
    seen, uniq = set(), []
    for r in rows:
        if r[0] not in seen:
            seen.add(r[0])
            uniq.append(r)
    if not uniq:
        return {"removed": 0}
    for part in chunks([r[0] for r in uniq]):
        con.execute(f"DELETE FROM key_evidence WHERE id IN ({qmarks(len(part))})", part)
    _renumber(con)
    removed = []
    for r in uniq[:AUDIT_IDS]:
        snap = jloads(r[7], {}) or {}
        removed.append({"id": r[0], "kind": r[1], "target_id": r[2], "rank": r[3], "vpath": snap.get("vpath"),
                        "sha256": snap.get("sha256"), "starred_by": r[5], "starred_at": iso(r[6]),
                        "note": (r[4] or "")[:500] or None})
    detail = {"count": len(uniq), "removed": removed}
    if len(uniq) > AUDIT_IDS:
        detail["removed_truncated"] = True
    case.audit("key_evidence.remove", actor=actor,
               target=_target_label([(r[1], r[2]) for r in uniq]), detail=detail)
    return {"removed": len(uniq)}


def move(con, kid: int, pos: int) -> tuple[int, int]:
    ids = [r[0] for r in con.execute("SELECT id FROM key_evidence ORDER BY rank, id")]
    old = ids.index(kid) + 1
    ids.remove(kid)
    pos = max(1, min(int(pos), len(ids) + 1))
    ids.insert(pos - 1, kid)
    con.executemany("UPDATE key_evidence SET rank=? WHERE id=? AND rank<>?",
                    [(n + 1, i, n + 1) for n, i in enumerate(ids)])
    return old, pos


def update(case, kid: int, body: dict, actor) -> dict:
    con = case.db
    r = con.execute("SELECT id, kind, target_id, note, rank FROM key_evidence WHERE id=?", (kid,)).fetchone()
    if r is None:
        _bad(f"Key evidence entry not found: {kid}", 404)
    detail: dict = {"id": kid, "kind": r[1], "target_id": r[2]}
    changed = False
    if "note" in body:
        note = _note(body.get("note"))
        if note != r[3]:
            con.execute("UPDATE key_evidence SET note=? WHERE id=?", (note, kid))
            detail["note_before"] = (r[3] or "")[:2000] or None
            detail["note"] = (note or "")[:2000] or None
            detail["note_sha256"] = hashlib.sha256((note or "").encode("utf-8")).hexdigest()
            changed = True
    if body.get("rank") is not None:
        v = body.get("rank")
        if isinstance(v, bool):
            _bad("rank must be an integer")
        try:
            v = int(v)
        except (TypeError, ValueError):
            _bad("rank must be an integer")
        old, new = move(con, kid, v)
        if old != new:
            detail["rank_before"], detail["rank"] = old, new
            changed = True
    if changed:
        con.execute("UPDATE key_evidence SET updated_at=?, updated_by=? WHERE id=?", (time.time(), actor, kid))
        case.audit("key_evidence.update", actor=actor, target=f"{r[1]}:{r[2]}", detail=detail)
    return entry(con, kid)


def reorder(case, ids: list[int], actor) -> dict:
    con = case.db
    have = [r[0] for r in con.execute("SELECT id FROM key_evidence ORDER BY rank, id")]
    hs = set(have)
    bad = [i for i in ids if i not in hs]
    if bad:
        _bad(f"Key evidence entry not found: {', '.join(map(str, bad[:20]))}", 404)
    ids = list(dict.fromkeys(ids))
    order = ids + [i for i in have if i not in set(ids)]
    if order == have:
        return {"count": 0}
    con.executemany("UPDATE key_evidence SET rank=? WHERE id=?", [(n + 1, i) for n, i in enumerate(order)])
    case.audit("key_evidence.reorder", actor=actor, target=f"{len(order)} entries",
               detail={"before": have[:AUDIT_IDS], "after": order[:AUDIT_IDS]})
    return {"count": len(order)}


# ============================================================================ reading
COLS = "id, kind, target_id, item_id, note, rank, by_user, at, snapshot, ttype, evidence_id, custodian, doc_ts"


def _public(r, cur: dict | None = None) -> dict:
    d = {"id": r[0], "kind": r[1], "target_id": r[2], "item_id": r[3], "note": r[4], "rank": r[5], "by_user": r[6],
         "at": iso(r[7]), "snapshot": jloads(r[8], {}) or {}, "type": r[9], "evidence_id": r[10],
         "custodian": r[11], "doc_time": iso(r[12])}
    if cur is not None:
        d["current"] = cur
    return d


def current_state(con, rows) -> dict[int, dict]:
    """{entry id: {exists, sha256_matches, sha256?, note?}} comparing each snapshot with the case as it is now.
    A record exists when its id still names the same record (same source item, type and locator); its hash check
    is on the source item."""
    out: dict[int, dict] = {}
    snaps = {r[0]: (r[1], r[2], jloads(r[8], {}) or {}) for r in rows}
    irows = _item_rows(con, [r[2] for r in rows if r[1] == "item"] + [s.get("item_id") for _, _, s in snaps.values()
                                                                        if s.get("item_id") is not None])
    arows = _art_rows(con, [r[2] for r in rows if r[1] == "artifact"])
    for kid, (kind, tid, snap) in snaps.items():
        if kind == "item":
            it = irows.get(tid)
            exists = it is not None and it["vpath"] == snap.get("vpath")
        else:
            a = arows.get(tid)
            exists = (a is not None and a["item_id"] == snap.get("item_id") and a["type"] == snap.get("artifact_type")
                      and (a["locator"] or None) == (snap.get("locator") or None))
            it = irows.get(snap.get("item_id")) if exists else None
        st: dict = {"exists": bool(exists)}
        if not exists:
            st["sha256_matches"] = None
            st["note"] = ("the record is no longer in the case (re-processing removed or renumbered it)"
                          if kind == "artifact" else "the item is no longer in the case")
        elif it is None:
            st["sha256_matches"] = None
        else:
            was, now = snap.get("sha256"), it["sha256"]
            st["sha256"] = now
            st["sha256_matches"] = None if not was or not now else was.lower() == now.lower()
            if st["sha256_matches"] is False:
                st["note"] = "SHA-256 differs from the value recorded when it was starred"
        out[kid] = st
    return out


def entry(con, kid: int) -> dict:
    r = con.execute(f"SELECT {COLS} FROM key_evidence WHERE id=?", (kid,)).fetchone()
    if r is None:
        _bad(f"Key evidence entry not found: {kid}", 404)
    return _public(r, current_state(con, [r])[r[0]])


def _where(kind=None, q=None, type=None, evidence_id=None, custodian=None, date_from=None, date_to=None,
           ids=None) -> tuple[str, list]:
    w, p = [], []
    if kind:
        if kind not in KINDS:
            _bad("kind must be 'item' or 'artifact'")
        w.append("kind=?")
        p.append(kind)
    if type:
        ts = [t.strip() for t in str(type).split(",") if t.strip()]
        w.append(f"ttype IN ({qmarks(len(ts))})")
        p += ts
    if evidence_id not in (None, ""):
        ev = int_list([x for x in str(evidence_id).split(",") if x.strip()])
        w.append(f"evidence_id IN ({qmarks(len(ev))})")
        p += ev
    if custodian:
        if custodian == "(none)":
            w.append("custodian IS NULL")
        else:
            w.append("custodian=?")
            p.append(custodian)
    df = time_param(date_from, "date_from")
    dt = time_param(date_to, "date_to", True)
    if df is not None:
        w.append("doc_ts >= ?")
        p.append(df)
    if dt is not None:
        w.append("doc_ts <= ?")
        p.append(dt)
    if q and str(q).strip():
        for word in str(q).split():
            like = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            w.append("(snapshot LIKE ? ESCAPE '\\' OR COALESCE(note,'') LIKE ? ESCAPE '\\' OR "
                     "COALESCE(by_user,'') LIKE ? ESCAPE '\\')")
            p += [like, like, like]
    if ids is not None:
        w.append(f"id IN ({qmarks(len(ids))})" if ids else "0")
        p += list(ids)
    return (" WHERE " + " AND ".join(w)) if w else "", p


SORTS = {"rank": "rank, id", "at": "at DESC, id DESC", "doc_time": "doc_ts IS NULL, doc_ts, rank, id"}


def facets(con) -> dict:
    return {
        "kind": {r[0]: r[1] for r in con.execute("SELECT kind, COUNT(*) FROM key_evidence GROUP BY kind")},
        "type": [{"value": r[0], "kind": r[1], "count": r[2]} for r in con.execute(
            "SELECT ttype, kind, COUNT(*) FROM key_evidence WHERE ttype IS NOT NULL GROUP BY ttype, kind "
            "ORDER BY kind, ttype")],
        "evidence": [{"id": r[0], "label": r[1], "count": r[2]} for r in con.execute(
            "SELECT k.evidence_id, e.label, COUNT(*) FROM key_evidence k LEFT JOIN evidence e ON e.id = k.evidence_id "
            "WHERE k.evidence_id IS NOT NULL GROUP BY k.evidence_id ORDER BY k.evidence_id")],
        "custodian": [{"value": r[0] or "(none)", "count": r[1]} for r in con.execute(
            "SELECT custodian, COUNT(*) FROM key_evidence GROUP BY custodian ORDER BY custodian IS NULL, custodian")],
    }


def list_entries(con, *, sort: str = "rank", page: int = 1, page_size: int = 200, **flt) -> dict:
    if not has_table(con):
        return {"total": 0, "all": 0, "items": [], "facets": {"kind": {}, "type": [], "evidence": [], "custodian": []}}
    if sort not in SORTS:
        _bad("sort must be rank, at or doc_time")
    page = max(1, int(page or 1))
    page_size = max(1, min(PAGE_MAX, int(page_size or 200)))
    w, p = _where(**flt)
    total = con.execute(f"SELECT COUNT(*) FROM key_evidence{w}", p).fetchone()[0]
    rows = con.execute(f"SELECT {COLS} FROM key_evidence{w} ORDER BY {SORTS[sort]} LIMIT ? OFFSET ?",
                       (*p, page_size, (page - 1) * page_size)).fetchall()
    cur = current_state(con, rows)
    return {"total": total, "all": count(con), "page": page, "page_size": page_size,
            "items": [_public(r, cur[r[0]]) for r in rows], "facets": facets(con)}


def status(con, items: list[int], arts: list[int]) -> dict:
    out = {"items": {str(i): False for i in items}, "artifacts": {str(a): False for a in arts}}
    if not has_table(con):
        return out
    for i in _existing_keys(con, "item", items):
        out["items"][str(i)] = True
    for a in _existing_keys(con, "artifact", arts):
        out["artifacts"][str(a)] = True
    return out


def export_rows(con, ids: list[int] | None = None, flt: dict | None = None) -> list[dict]:
    """Entries (rank order) for an export: the given ids, else the filter, else every star."""
    if not has_table(con):
        return []
    if ids:
        w, p = _where(ids=ids)
    else:
        w, p = _where(**(flt or {}))
    rows = con.execute(f"SELECT {COLS} FROM key_evidence{w} ORDER BY rank, id", p).fetchall()
    cur = current_state(con, rows)
    return [_public(r, cur[r[0]]) for r in rows]


# ============================================================================ routes
def _int_csv(s: str | None, name: str) -> list[int]:
    try:
        v = [int(x) for x in (s or "").split(",") if x.strip()]
    except ValueError:
        _bad(f"{name} must be a comma-separated list of ids")
    if len(v) > 5000:
        _bad("At most 5000 ids per request")
    return v


@router.get("/cases/{c}/key-evidence/status")
def get_status(c: str, request: Request, items: str | None = None, artifacts: str | None = None):
    a, b = _int_csv(items, "items"), _int_csv(artifacts, "artifacts")
    with state_of(request).ro(c) as case:
        return status(case.db, a, b)


@router.get("/cases/{c}/key-evidence")
def get_list(c: str, request: Request, kind: str | None = None, q: str | None = None, type: str | None = None,
             evidence_id: str | None = None, custodian: str | None = None, date_from: str | None = None,
             date_to: str | None = None, page: int = 1, page_size: int = 200, sort: str = "rank"):
    with state_of(request).ro(c) as case:
        return list_entries(case.db, sort=sort, page=page, page_size=page_size, kind=kind, q=q, type=type,
                            evidence_id=evidence_id, custodian=custodian, date_from=date_from, date_to=date_to)


@router.get("/cases/{c}/key-evidence/{kid}")
def get_entry(c: str, kid: int, request: Request):
    with state_of(request).ro(c) as case:
        if not has_table(case.db):
            _bad(f"Key evidence entry not found: {kid}", 404)
        return entry(case.db, kid)


@router.post("/cases/{c}/key-evidence")
def post_add(c: str, request: Request, body: dict = Body(...)):
    targets = _norm_targets((body or {}).get("targets"))
    if not targets:
        _bad("targets is required: [{kind: 'item'|'artifact', id}]")
    with state_of(request).rw(c) as case:
        r = add(case, targets, actor_of(request), body.get("note"), bool(body.get("include_family")))
    return {"added": r["added"], "already": r["already"]}


@router.post("/cases/{c}/key-evidence/remove")
def post_remove(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    targets = _norm_targets(body.get("targets"))
    ids = int_list(body.get("ids"))
    if not targets and not ids:
        _bad("targets (or ids) is required")
    with state_of(request).rw(c) as case:
        return remove(case, targets, actor_of(request), ids)


@router.post("/cases/{c}/key-evidence/search")
def post_search(c: str, request: Request, body: dict = Body(...)):
    from analyser.api.search import QueryError, matching_ids
    body = body or {}
    search = body.get("search")
    if not isinstance(search, dict):
        _bad("search (a search request as for /search) is required")
    fam = bool(body.get("include_family"))
    with state_of(request).rw(c) as case:
        try:
            ids = matching_ids(case.db, search, limit=MAX_TARGETS + 1)
        except QueryError as e:
            _bad(str(e))
        if len(ids) > MAX_TARGETS:
            _bad(f"The search matches more than {MAX_TARGETS:,} items - narrow it down before starring every result")
        src = {"kind": "search", "matched": len(ids), "search": {
            k: search.get(k) for k in ("q", "filters", "fuzzy", "exclude_alts", "include_dirs")
            if search.get(k) not in (None, "", {}, [])}}
        r = add(case, [("item", i) for i in ids], actor_of(request), body.get("note"), fam, src)
    return {"added": r["added"], "already": r["already"], "matched": len(ids)}


@router.put("/cases/{c}/key-evidence/{kid}")
def put_entry(c: str, kid: int, request: Request, body: dict = Body(...)):
    if not isinstance(body, dict):
        _bad("Body must be an object")
    with state_of(request).rw(c) as case:
        return update(case, kid, body, actor_of(request))


@router.post("/cases/{c}/key-evidence/reorder")
def post_reorder(c: str, request: Request, body: dict = Body(...)):
    ids = int_list((body or {}).get("ids"))
    if not ids:
        _bad("ids is required (entry ids in the new order)")
    with state_of(request).rw(c) as case:
        return reorder(case, ids, actor_of(request))


@router.post("/cases/{c}/key-evidence/export")
def post_export(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    actor = actor_of(request)
    body = body or {}
    gen = time.time()
    with st.ro(c) as case:
        res, data = build_export(case, body, actor, gen)
        path = case.path
    out_dir = os.path.join(path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.fromtimestamp(gen, timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"key-evidence-{stamp}.{res['format']}"
    n = 2
    while os.path.exists(os.path.join(out_dir, name)):
        name = f"key-evidence-{stamp}-{n}.{res['format']}"
        n += 1
    f = os.path.join(out_dir, name)
    with open(f + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(f + ".tmp", f)
    sha = hashlib.sha256(data).hexdigest()
    st.audit(path, "key_evidence.export", actor, name, {
        "format": res["format"], "file": name, "sha256": sha, "bytes": len(data), "entries": res["entries"],
        "entry_ids": res["entry_ids"][:AUDIT_IDS], "include_natives": res.get("include_natives"),
        "timezone": res["timezone"], "files": res.get("files"), "tool_version": TOOL_VERSION})
    return {"file": name, "sha256": sha, "bytes": len(data), "format": res["format"], "entries": res["entries"],
            "url": f"/api/cases/{c}/exports/{name}"}


# ============================================================================ export
def _export_filters(body: dict) -> dict:
    f = body.get("filters") or {}
    if not isinstance(f, dict):
        _bad("filters must be an object")
    return {k: f.get(k) for k in ("kind", "q", "type", "evidence_id", "custodian", "date_from", "date_to")
            if f.get(k) not in (None, "")}


def build_export(case, body: dict, actor, generated_at: float) -> tuple[dict, bytes]:
    """(info, file bytes) for POST /export. Pure function of (case state, body, actor, generated_at)."""
    fmt = str(body.get("format") or "pdf").lower()
    if fmt not in FORMATS:
        _bad(f"format must be one of {', '.join(FORMATS)}")
    con = case.db
    ids = int_list(body.get("ids")) if body.get("ids") is not None else None
    rows = export_rows(con, ids, _export_filters(body))
    if ids:
        found = {r["id"] for r in rows}
        miss = [i for i in ids if i not in found]
        if miss:
            _bad(f"Key evidence entry not found: {', '.join(map(str, miss[:20]))}", 404)
    if not rows:
        _bad("There is no key evidence to export - star items or records first")
    from .report_render.common import resolve_tz
    tzname = body.get("timezone") or _case_tz(con)
    tz, label = resolve_tz(tzname)
    if tz is None:
        _bad(f"Unknown time zone: {tzname}")
    info = {"format": fmt, "entries": len(rows), "entry_ids": [r["id"] for r in rows], "timezone": label}
    if fmt == "zip":
        inc = body.get("include_natives")
        inc = True if inc is None else bool(inc)
        info["include_natives"] = inc
        data, files = build_package(case, rows, generated_at, actor, label, inc)
        info["files"] = files
    elif fmt == "xlsx":
        data = build_xlsx(case, rows, generated_at, actor, label)
    else:
        from .report_render import render
        data = render(report_model(case, rows, generated_at, actor, label), fmt)
    return info, data


def _case_tz(con) -> str:
    r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
    return (r[0] if r and r[0] else None) or "UTC"


def _label(e: dict) -> str:
    s = e["snapshot"]
    if e["kind"] == "artifact":
        t = " ".join(str(s.get("artifact_title") or "").split())
        return t[:120] or f"{s.get('artifact_type') or 'record'} #{e['target_id']}"
    return s.get("name") or f"item #{e['target_id']}"


def ref(e: dict) -> str:
    return f"KE-{int(e['rank']):03d}"


# ------------------------------------------------------------------ package
class _Hasher:
    def __init__(self, dst):
        self.dst, self.sha, self.md5, self.n = dst, hashlib.sha256(), hashlib.md5(), 0

    def write(self, b: bytes):
        self.dst.write(b)
        self.sha.update(b)
        self.md5.update(b)
        self.n += len(b)


def _zi(name: str, dt: tuple, compress: bool = True) -> zipfile.ZipInfo:
    zi = zipfile.ZipInfo(name, date_time=dt)
    zi.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    zi.external_attr = 0o644 << 16
    zi.create_system = 0
    return zi


INCOMPRESSIBLE = {"jpg", "jpeg", "png", "gif", "webp", "heic", "mp4", "mov", "avi", "mkv", "mp3", "m4a", "aac", "ogg",
                  "opus", "zip", "7z", "rar", "gz", "bz2", "xz", "docx", "xlsx", "pptx", "pdf"}


def record_text(e: dict, tz, label: str) -> str:
    """Plain-text rendering of a starred record (record.txt in the package)."""
    from .report_render import common as C
    s = e["snapshot"]
    d = s.get("data") or {}
    lines = [f"{ref(e)}  Key evidence record", "",
             f"Record type      : {s.get('artifact_type')}", f"Record id        : {e['target_id']}",
             f"Record time      : {C.fmt_in_zone(s.get('artifact_ts'), tz, label)}",
             f"Locator          : {s.get('locator') or C.DASH}", f"Title            : {s.get('artifact_title') or C.DASH}",
             f"Source item      : {s.get('item_id')}  {s.get('vpath') or ''}",
             f"Source SHA-256   : {s.get('sha256') or C.DASH}", f"Source MD5       : {s.get('md5') or C.DASH}",
             f"Evidence         : {s.get('evidence') or C.DASH}", f"Custodian        : {s.get('custodian') or C.DASH}",
             f"Starred by / at  : {e.get('by_user') or C.DASH} / {C.fmt_utc(e.get('at'))}", ""]
    if e.get("note"):
        lines += ["Examiner's note:", e["note"], ""]
    lines.append("Parsed fields (as recorded when starred):")
    for k in sorted(d):
        v = d[k]
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
        lines.append(f"  {k}: {v}")
    if s.get("data_truncated"):
        lines.append(f"  ... (only the first {MAX_DATA_FIELDS} fields are kept in the snapshot)")
    return "\n".join(lines) + "\n"


def build_package(case, rows: list[dict], gen: float, actor, label: str, include_natives: bool = True
                  ) -> tuple[bytes, int]:
    """ZIP package (bytes, number of files). Deterministic: fixed entry order and time stamps."""
    from analyser.api import content as CT
    from .report_render import common as C
    con = case.db
    tz, label = C.resolve_tz(label)
    dt = datetime.fromtimestamp(gen, timezone.utc).timetuple()[:6]
    dt = dt if dt[0] >= 1980 else (1980, 1, 1, 0, 0, 0)
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    files: dict[str, dict] = {}
    man_rows: list[dict] = []
    sources_done: dict[int, str] = {}
    buf = io.BytesIO()
    items_now = _item_rows(con, [e["item_id"] for e in rows if e["item_id"] is not None])

    def put_bytes(zf, name, data: bytes, **meta):
        compress = name.rsplit(".", 1)[-1].lower() not in INCOMPRESSIBLE
        zf.writestr(_zi(name, dt, compress), data)
        files[name] = {"sha256": hashlib.sha256(data).hexdigest(), "md5": hashlib.md5(data).hexdigest(),
                       "size": len(data), **meta}

    def put_native(zf, name, it, **meta) -> dict | None:
        src = CT.locate(case, it) if not it["is_dir"] else None
        if src is None:
            return None
        compress = (it["ext"] or "").lower() not in INCOMPRESSIBLE
        with zf.open(_zi(name, dt, compress), "w", force_zip64=True) as dst:
            h = _Hasher(dst)
            for b in CT.iter_range(case.path, src, 0, src[2]):
                h.write(b)
        files[name] = {"sha256": h.sha.hexdigest(), "md5": h.md5.hexdigest(), "size": h.n, **meta}
        return files[name]

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for e in rows:
            s = e["snapshot"]
            folder = f"{int(e['rank']):03d}_{_slug(e)}"
            base = {"rank": e["rank"], "key_evidence_id": e["id"]}
            status = _status_text(e)
            it = items_now.get(e["item_id"]) if e["current"].get("exists") else None
            entry_files = []
            if e["kind"] == "item":
                name = f"{folder}/{CT.safe_filename(s.get('name') or 'item')}"
                got = put_native(zf, name, it, role="native", **base) if (it is not None and include_natives) else None
                if got is not None:
                    entry_files.append((name, "native", got))
                    if s.get("sha256") and got["sha256"] != str(s["sha256"]).lower():
                        status += "; packaged native SHA-256 differs from the snapshot"
                else:
                    why = ("natives were not included in this package" if not include_natives else
                           "the native content is not available (not stored in the case and the source is not "
                           "reachable, or the item no longer exists)")
                    nm = f"{folder}/NATIVE_NOT_INCLUDED.txt"
                    put_bytes(zf, nm, (why + "\n").encode("utf-8"), role="notice", **base)
                    entry_files.append((nm, "notice", files[nm]))
            else:
                for nm, data in ((f"{folder}/record.txt", record_text(e, tz, label).encode("utf-8")),
                                 (f"{folder}/record.json", json.dumps(
                                     {"key_evidence": {k: e[k] for k in ("id", "rank", "kind", "target_id", "item_id",
                                                                         "note", "by_user", "at")},
                                      "snapshot": s}, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"))):
                    put_bytes(zf, nm, data, role="record", **base)
                    entry_files.append((nm, "record", files[nm]))
                iid = e["item_id"]
                if include_natives and it is not None and iid is not None:
                    if iid not in sources_done:
                        nm = f"_sources/item-{iid}_{CT.safe_filename(it['name'] or 'item')}"
                        got = put_native(zf, nm, it, role="source_native", item_id=iid)
                        sources_done[iid] = nm if got is not None else ""
                    if sources_done.get(iid):
                        entry_files.append((sources_done[iid], "source_native", files[sources_done[iid]]))
            for nm, role, meta in entry_files:
                man_rows.append({
                    "rank": e["rank"], "ref": ref(e), "key_evidence_id": e["id"], "kind": e["kind"],
                    "target_id": e["target_id"], "item_id": e["item_id"], "file": nm, "role": role,
                    "sha256": meta["sha256"], "md5": meta["md5"], "size": meta["size"],
                    "original_vpath": s.get("vpath"), "name": s.get("name"),
                    "recorded_sha256": s.get("sha256"), "recorded_md5": s.get("md5"),
                    "evidence": s.get("evidence"), "custodian": s.get("custodian"),
                    "record_type": s.get("artifact_type"), "record_locator": s.get("locator"),
                    "record_time_utc": s.get("artifact_ts"), "document_time_utc": s.get("doc_time"),
                    "note": e.get("note"), "starred_by": e.get("by_user"), "starred_at_utc": e.get("at"),
                    "status": status})
        # report + manifests
        from .report_render import render
        put_bytes(zf, "key-evidence-report.html", render(report_model(case, rows, gen, actor, label), "html"),
                  role="report")
        cols = ["rank", "ref", "key_evidence_id", "kind", "target_id", "item_id", "file", "role", "sha256", "md5",
                "size", "original_vpath", "name", "recorded_sha256", "recorded_md5", "evidence", "custodian",
                "record_type", "record_locator", "record_time_utc", "document_time_utc", "note", "starred_by",
                "starred_at_utc", "status"]
        sio = io.StringIO()
        w = csv.writer(sio, lineterminator="\r\n")
        w.writerow(cols)
        for m in man_rows:
            w.writerow(["" if m[k] is None else m[k] for k in cols])
        csv_bytes = ("\ufeff" + sio.getvalue()).encode("utf-8")
        readme = _readme(ci, gen, actor, label, len(rows), include_natives).encode("utf-8")
        put_bytes(zf, "README.txt", readme, role="readme")
        put_bytes(zf, "manifest.csv", csv_bytes, role="manifest")
        try:
            from analyser.core.audit_chain import anchor
            chain = anchor(con)
        except Exception:  # noqa: BLE001
            chain = None
        manifest = {
            "package": "key-evidence", "tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": ci.get("name"),
            "case_number": ci.get("case_number"), "generated_at_utc": iso(gen), "generated_by": actor,
            "time_zone": label, "include_natives": include_natives, "entries": [
                {"rank": e["rank"], "ref": ref(e), "id": e["id"], "kind": e["kind"], "target_id": e["target_id"],
                 "item_id": e["item_id"], "note": e.get("note"), "starred_by": e.get("by_user"),
                 "starred_at_utc": e.get("at"), "snapshot": e["snapshot"], "current": e["current"]} for e in rows],
            "files": {k: files[k] for k in sorted(files)}, "manifest_csv_sha256": files["manifest.csv"]["sha256"],
            "audit_chain": chain,
            "integrity": "The SHA-256 of this ZIP file is recorded in the case audit log (action key_evidence.export)."}
        zf.writestr(_zi("manifest.json", dt), json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
    return buf.getvalue(), len(files) + 1


def _slug(e: dict) -> str:
    """Folder-name part of an entry: its name (items: without the extension) as [A-Za-z0-9._-], at most 50 chars."""
    import re
    t = _label(e)
    if e["kind"] == "item" and "." in t:
        t = t.rsplit(".", 1)[0]
    t = re.sub(r"[^A-Za-z0-9._-]+", "_", t).strip("._-")
    return (t[:50].rstrip("._-") or ("record" if e["kind"] == "artifact" else "item"))


def _status_text(e: dict) -> str:
    cur = e.get("current") or {}
    if not cur.get("exists"):
        return "target no longer in the case - snapshot only"
    if cur.get("sha256_matches") is False:
        return "SHA-256 now differs from the snapshot"
    if cur.get("sha256_matches") is None:
        return "present; no hash to compare"
    return "present; SHA-256 matches the snapshot"


def _readme(ci: dict, gen: float, actor, label: str, n: int, natives: bool) -> str:
    return "\n".join([
        "KEY EVIDENCE PACKAGE",
        "",
        f"Case:          {ci.get('name') or ''}" + (f" ({ci['case_number']})" if ci.get("case_number") else ""),
        f"Generated:     {iso(gen)} UTC by {actor or '(not recorded)'} with {TOOL_NAME} {TOOL_VERSION}",
        f"Entries:       {n}",
        f"Time zone:     {label} (report); manifest times are UTC",
        "",
        "Layout",
        "  NNN_<name>/              one folder per key evidence entry, NNN = the examiner's rank (001 = first)",
        "                           - a starred item: its native file" + ("" if natives else " (not included)"),
        "                           - a starred record (chat message, call, ...): record.txt and record.json",
        "  _sources/                the source item of starred records (each included once)",
        "  manifest.csv / .json     every file with SHA-256 and MD5, original virtual path, evidence, custodian,",
        "                           note, rank, who starred it and when, and whether the case still matches",
        "  key-evidence-report.html the key evidence document",
        "",
        "Integrity",
        "  Each native file's SHA-256 can be compared with the case (column recorded_sha256). The SHA-256 of this",
        "  ZIP file itself is recorded in the case audit log (action key_evidence.export); a file cannot contain",
        "  its own hash.",
        "",
        NOTE_AID,
        ""])


# ------------------------------------------------------------------ report blocks (standalone + annex)
def _art_lines(b, e: dict) -> list[dict]:
    s = e["snapshot"]
    d = s.get("data") or {}
    from .report_render import common as C
    rows = []
    for k in sorted(d):
        v = d[k]
        if k in ("text", "body", "message"):
            continue
        rows.append({"k": k, "v": (v if isinstance(v, str) else C.compact_json(v))[:600] or C.DASH})
    return rows[:40]


def entry_blocks(b, e: dict, *, annex: bool = False) -> list[dict]:
    """Report blocks of ONE star. ``b`` is a report_render.model._Builder (time zone, thumbnails, file index)."""
    from .report_render import common as C
    s = e["snapshot"]
    out: list[dict] = []
    epoch = C.to_epoch
    st = _status_text(e)
    if e["kind"] == "item":
        rows = [("Item", f"#{e['target_id']}"), ("Name", s.get("name")), ("Virtual path", s.get("vpath")),
                ("Evidence", s.get("evidence")), ("Custodian", s.get("custodian")), ("Category", s.get("category")),
                ("Size", C.size_text(s.get("size")) if s.get("size") is not None else None),
                ("MD5", s.get("md5")), ("SHA-1", s.get("sha1")), ("SHA-256", s.get("sha256")),
                ("Document date", b.human(epoch(s.get("doc_time"))) if s.get("doc_time") else None),
                ("E-mail sent", b.human(epoch(s.get("sent_at"))) if s.get("sent_at") else None),
                ("Modified", b.human(epoch(s.get("mtime"))) if s.get("mtime") else None),
                ("Created", b.human(epoch(s.get("ctime"))) if s.get("ctime") else None),
                ("Accessed", b.human(epoch(s.get("atime"))) if s.get("atime") else None)]
    else:
        rows = [("Record", f"#{e['target_id']} \u2014 {s.get('artifact_type') or ''}"),
                ("Title", s.get("artifact_title")),
                ("Record time", b.human_rec(epoch(s.get("artifact_ts")), s.get("data"))
                 if s.get("artifact_ts") else None),
                ("Locator", s.get("locator")), ("Source item", f"#{s.get('item_id')} {s.get('vpath') or ''}"),
                ("Evidence", s.get("evidence")), ("Custodian", s.get("custodian")),
                ("Source MD5", s.get("md5")), ("Source SHA-256", s.get("sha256"))]
    rows += [("Starred by", f"{e.get('by_user') or C.DASH}, {b.human(epoch(e.get('at')))}"),
             ("Verification", st)]
    mono = {"Virtual path", "MD5", "SHA-1", "SHA-256", "Locator", "Source MD5", "Source SHA-256", "Source item"}
    out.append({"t": "kv", "rows": [{"k": k, "v": C.s(v), "mono": k in mono} for k, v in rows if v not in (None, "")]})
    if e.get("note"):
        out.append({"t": "comment", "text": e["note"]})
    if e["kind"] == "item" and e["current"].get("exists"):
        it = b.item(e["target_id"])
        if it is not None:
            img = b.image_block(it, short=annex)
            if img:
                out.append(img)
    if e["kind"] == "artifact":
        d = s.get("data") or {}
        txt = d.get("text") if isinstance(d.get("text"), str) else d.get("body") if isinstance(d.get("body"), str) \
            else None
        if s.get("artifact_type") == "chat.message" or txt is not None:
            sender = d.get("sender") or d.get("from") or d.get("author")
            rcpt = d.get("recipient") or d.get("to")
            title = " \u2014 ".join(str(x) for x in (d.get("app"), d.get("chat")) if x) or "Message"
            hdr = C.s(sender) + (f" \u2192 {C.s(rcpt)}" if rcpt and rcpt != sender else "")
            out.append({"t": "chat", "title": title, "lines": [
                {"ts": b.human_rec(epoch(s.get("artifact_ts")), d) if s.get("artifact_ts") else C.DASH,
                 "sender": hdr, "text": txt if txt is not None else C.s(s.get("artifact_title"))}],
                "hash_lines": [{"k": "Source", "v": f"item {s.get('item_id')} \u2014 {C.s(s.get('vpath'))}",
                                "mono": True},
                               {"k": "Record", "v": f"{e['target_id']} ({C.s(s.get('locator'))})", "mono": True}]})
        extra = _art_lines(b, e)
        if extra:
            out.append({"t": "subhead", "text": "Parsed fields (as recorded when starred)"})
            out.append({"t": "kv", "rows": [dict(r, mono=False) for r in extra]})
    if s.get("item_id") is not None:
        b.ref(s.get("item_id"), "Key evidence")
    return out


def _overview(b, rows: list[dict]) -> dict:
    from .report_render import common as C
    return {"t": "table", "columns": [
        {"label": "Ref", "w": 8}, {"label": "Description", "w": 34}, {"label": "Type", "w": 14},
        {"label": "Date", "w": 18}, {"label": "SHA-256", "w": 18, "mono": True, "hash": True},
        {"label": "Status", "w": 8}],
        "rows": [[ref(e), _label(e), C.s(e.get("type")),
                  b.human(C.to_epoch(e["snapshot"].get("artifact_ts") or e["snapshot"].get("doc_time")
                                     or e["snapshot"].get("mtime"))),
                  C.s(e["snapshot"].get("sha256")),
                  "OK" if e["current"].get("sha256_matches") else
                  ("Missing" if not e["current"].get("exists") else
                   ("Changed" if e["current"].get("sha256_matches") is False else "\u2014"))] for e in rows],
        "empty": "No key evidence."}


def report_section(b, letter: str | None = None) -> list[dict]:
    """Annex "Key evidence" of the main court report (include option ``key_evidence``)."""
    con = b.con
    rows = export_rows(con)
    blocks: list[dict] = [{"t": "p", "text": (
        "Items and records the examiner marked as key evidence, in the examiner's order of importance. " + NOTE_AID)}]
    if not rows:
        blocks.append({"t": "note", "tone": "info", "text": "No items or records are marked as key evidence."})
        return blocks
    blocks.append(_overview(b, rows))
    for e in rows:
        blocks.append({"t": "subhead", "text": f"{ref(e)} \u2014 {_label(e)}"})
        blocks += entry_blocks(b, e, annex=True)
    return blocks


def _cert_text() -> tuple[str, bool]:
    try:
        from .signing_texts import get_text
        return get_text(CERT_KEY)
    except Exception:  # noqa: BLE001 - texts module unavailable / key unknown
        return ("[PLACEHOLDER \u2014 Certificate: the wording required by law or by your agency is not part of this "
                "software.]", True)


def report_model(case, rows: list[dict], generated_at: float, actor=None, tz_label: str = "UTC") -> dict:
    """Standalone "Key evidence" document model (rendered by report_render.render as html / pdf / docx)."""
    from .report_render import common as C
    from .report_render.model import DEFAULT_MARKING, _Builder, normalise_settings
    settings = normalise_settings({"timezone": tz_label, "title": "Key evidence"})
    b = _Builder(case, settings, 0, generated_at, actor)
    gen = float(generated_at)
    info = b.info
    digest = hashlib.sha256(json.dumps([[e["id"], e["rank"], e["note"], e["snapshot"].get("sha256")] for e in rows],
                                       sort_keys=True).encode()).hexdigest()
    code = "KE-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    examiner = info.get("examiner") or actor or None
    meta = {"report_id": 0, "report_code": code, "title": "Key evidence", "case_name": info.get("name") or "Case",
            "case_number": info.get("case_number") or None, "agency": info.get("agency") or None,
            "offence": info.get("offence") or None, "examiner": examiner, "generated_at": gen,
            "generated_utc": C.fmt_utc(gen), "generated_local": None if b.tz_label == "UTC" else
            C.fmt_in_zone(gen, b.tz, b.tz_label), "generated_human": b.human(gen), "timezone_label": b.tz_label,
            "tool": TOOL_NAME, "tool_version": TOOL_VERSION, "tool_line": f"{TOOL_NAME} {TOOL_VERSION}",
            "marking": DEFAULT_MARKING, "settings_sha256": digest, "layout": "detailed", "lang": "en"}
    fields = [{"k": k, "v": str(v)} for k, v in (
        ("Case number", meta["case_number"]), ("Examiner", examiner), ("Date of document", meta["generated_human"]),
        ("Reference", code), ("Entries", str(len(rows))), ("Times shown in", b.tz_label)) if v]
    cover = {"kicker": "Key evidence", "title": "Key evidence", "subtitle": meta["case_name"], "fields": fields,
             "statement": (f"Produced with {meta['tool_line']} from the case database on {meta['generated_utc']}. "
                           "The SHA-256 of this file is recorded in the case audit trail (action "
                           "\u201ckey_evidence.export\u201d).")}
    s1 = [{"t": "p", "text": NOTE_AID}, {"t": "p", "text": (
        "Each entry shows the target as it was recorded when it was starred (path, hashes, times) and whether the "
        f"case still matches. Times are shown in {b.tz_label}; the time basis of device-local records is stated.")},
        _overview(b, rows)]
    s2: list[dict] = []
    for e in rows:
        s2.append({"t": "heading", "level": 2, "anchor": f"ke-{int(e['rank']):03d}", "text": f"{ref(e)} \u2014 {_label(e)}"})
        s2 += entry_blocks(b, e)
    text, ph = _cert_text()
    s3 = [{"t": "note", "tone": "warn" if ph else "info", "text": (
        "Certificate text: " + ("not yet entered - a placeholder is printed. Enter your agency's wording under Tools "
                                "\u203a Court workflow \u203a Legal wording." if ph else "as entered under Tools "
                                "\u203a Court workflow \u203a Legal wording."))}]
    s3 += [{"t": "p", "text": para.strip()} for para in text.split("\n\n") if para.strip()]
    s3.append({"t": "kv", "rows": [{"k": k, "v": "\u2003" * 20} for k in (
        "Name", "Designation", "Place", "Date", "Signature")]})
    s3.append({"t": "p", "style": "small", "text": (
        "Entries covered: " + ", ".join(f"{ref(e)} (SHA-256 {C.s(e['snapshot'].get('sha256'))})" for e in rows))})
    s4 = b.file_index()
    sections = [
        {"anchor": "sec-ke-summary", "number": "1", "title": "Key evidence", "heading": "1. Key evidence",
         "level": 1, "appendix": False, "front": False, "blocks": s1},
        {"anchor": "sec-ke-entries", "number": "2", "title": "Entries", "heading": "2. Entries", "level": 1,
         "appendix": False, "front": False, "blocks": s2},
        {"anchor": "sec-ke-certificate", "number": "3", "title": "Certificate", "heading": "3. Certificate",
         "level": 1, "appendix": False, "front": False, "blocks": s3},
        {"anchor": "sec-file-index", "number": "A", "title": "File index", "heading": "Annex A \u2014 File index",
         "level": 1, "appendix": True, "front": False, "blocks": s4}]
    toc = [{"level": 1, "anchor": x["anchor"], "text": x["heading"]} for x in sections]
    return {"version": 2, "layout": "detailed", "meta": meta, "cover": cover, "toc": True, "toc_entries": toc,
            "sections": sections}


# ------------------------------------------------------------------ Excel
def xlsx_build(book, con, params: dict, info: dict, rows: list[dict] | None = None):
    """Sheet "Key evidence" for analyser/features/xlsx_export.py (kind ``key_evidence``; params: ids?, filters?)."""
    from .xlsx_export import col
    if rows is None:
        ids = int_list(params.get("ids")) if params.get("ids") else None
        rows = export_rows(con, ids, _export_filters(params))
    sh = book.sheet("Key evidence", [
        col("rank", "Rank", "int"), col("ref", "Ref", "short"), col("kind", "Kind", "short"),
        col("target", "Item / record ID", "int"), col("name", "Name / title", "text"), col("type", "Type", "text"),
        col("vpath", "Path (virtual)", "path"), col("evidence", "Evidence", "text"),
        col("custodian", "Custodian", "text"), col("time", "Document / record time", "date"),
        col("size", "Size (bytes)", "int"), col("md5", "MD5", "hash"), col("sha256", "SHA-256", "hash"),
        col("locator", "Record locator", "text"), col("text", "Message text", "long"), col("note", "Note", "long"),
        col("by", "Starred by", "text"), col("at", "Starred at", "date"), col("status", "Verification", "text")])
    for e in rows:
        s = e["snapshot"]
        d = s.get("data") or {}
        txt = d.get("text") if isinstance(d.get("text"), str) else None
        sh.append([e["rank"], ref(e), e["kind"], e["target_id"], _label(e), e.get("type"), s.get("vpath"),
                   s.get("evidence"), s.get("custodian"), s.get("artifact_ts") or s.get("doc_time") or s.get("mtime"),
                   s.get("size"), s.get("md5"), s.get("sha256"), s.get("locator"), txt, e.get("note"),
                   e.get("by_user"), e.get("at"), _status_text(e)])
    info["entries"] = len(rows)
    info["order"] = "Examiner's rank (1 = first)"


def build_xlsx(case, rows: list[dict], gen: float, actor, label: str) -> bytes:
    import tempfile

    from . import xlsx_export as X
    spec = {"kind": "key_evidence", "params": {"ids": [e["id"] for e in rows]}, "columns": None, "timezone": label,
            "title": "Key evidence"}
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        tmp = fh.name
    try:
        X.write_xlsx(case, spec, tmp, actor, generated_at=gen)
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        os.remove(tmp)
