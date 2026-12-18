"""Artifact-level tags (docs/validation/artifact-tags.md).

A chat database is ONE item holding thousands of message artifacts, so tagging the item is too coarse. These
routes tag single parsed records - a WhatsApp/SMS/Telegram message, a call, a location, a web visit (rows of the
``artifacts`` table) - with the case's ordinary tags (same ``tags`` table, names and colours as item tags).
Item tags are untouched: the Analyse tag facet keeps counting items only.

  GET  /api/cases/{c}/artifact-tags
       -> {total_tagged, tags: [{id, name, color, items, artifacts, by_type: {type: n}, exclusive_group?}]}
  GET  /api/cases/{c}/artifact-tags/of?ids=1,2,3
       -> {tags: {"<artifact_id>": [{id, name, color, note, by_user, at}]}}
  GET  /api/cases/{c}/artifact-tags/count?<query params>        -> {matched}  (preview of a bulk change)
  POST /api/cases/{c}/artifact-tags/tag    {tag_id, artifact_ids?, query?, note?}
       -> {batch_id, matched, tagged, excl_removed}
  POST /api/cases/{c}/artifact-tags/untag  {tag_id, artifact_ids?, query?}   -> {batch_id, matched, untagged}
  GET  /api/cases/{c}/artifact-tags/batches                     -> {items: [batch]}   (newest first)
  POST /api/cases/{c}/artifact-tags/batches/{id}/undo           -> {batch_id, restored, removed}
  GET  /api/cases/{c}/artifact-tags/removed                     -> {items: [...]}  tags whose artifact was deleted

Query (``query`` object or the GET parameters of /count): any of
  type (str | list), category, item_id, conversation (key "<item_id>:<chat>" as in conversations.py),
  date_from, date_to, q (search query language: over the message text/sender inside a conversation, else the
  artifact full-text index), locator (prefix), tag ("any" | tag ids - only artifacts already carrying one of them).
An empty query is refused (it would select every record of the case).

Exclusive tag groups (tag_groups / tag_group_members; rule shared with item tags via
analyser.features.bulk_tagging.exclusive_others): adding a tag of an exclusive group removes the group's other tags from the same artifacts, recorded in the batch and the audit entry.

Every change is audited (artifact_tag.add / artifact_tag.remove / artifact_tag.undo) and recorded row by row in
artifact_tag_batches / artifact_tag_batch_rows so it can be undone exactly. Mutations are POST requests and so are
refused for read-only (portable) cases by analyser/edition.py (default-deny), exactly like item tagging; the reader
edition may tag when READER_CAN_ANNOTATE is on, like item tags.

A tagged artifact deleted by re-processing is not lost silently: the schema trigger archives the tag with a
snapshot of the record in artifact_tags_removed and ``on_ingest_finalise`` audits it (artifact_tag.orphaned).
Re-analysis (analyser/ingest/reprocess.py) keeps tagged artifacts (marked superseded) like bookmarked ones.
"""
from __future__ import annotations

import json
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.search import QueryError, fts_expression
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, qmarks, str_list, time_param

router = APIRouter()
MAX_MATCH = 500_000
AUDIT_IDS = 1000
QUERY_KEYS = ("type", "category", "item_id", "conversation", "date_from", "date_to", "q", "locator", "tag")


# ------------------------------------------------------------------------------------------------ helpers
def has_table(con, name: str = "artifact_tags") -> bool:
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except sqlite3.Error:
        return False


def any_tagged(con) -> bool:
    return has_table(con) and con.execute("SELECT 1 FROM artifact_tags LIMIT 1").fetchone() is not None


def tags_of(con, ids) -> dict[int, list[dict]]:
    """{artifact_id: [{id, name, color, note, by_user, at}]} for the given artifact ids (absent = untagged)."""
    out: dict[int, list[dict]] = {}
    ids = sorted({int(i) for i in ids if i is not None})
    if not ids or not any_tagged(con):
        return out
    for part in chunks(ids):
        for aid, tid, name, color, note, by, at in con.execute(
                f"SELECT at.artifact_id, t.id, t.name, t.color, at.note, at.by_user, at.at FROM artifact_tags at "
                f"JOIN tags t ON t.id = at.tag_id WHERE at.artifact_id IN ({qmarks(len(part))}) "
                f"ORDER BY at.artifact_id, t.name COLLATE NOCASE", part):
            out.setdefault(aid, []).append({"id": tid, "name": name, "color": color, "note": note, "by_user": by,
                                            "at": iso(at)})
    return out


def tag_names(con) -> dict[int, str]:
    """{artifact_id: "Tag A, Tag B"} for every tagged artifact (exports)."""
    if not any_tagged(con):
        return {}
    out: dict[int, list] = {}
    for aid, name in con.execute("SELECT at.artifact_id, t.name FROM artifact_tags at JOIN tags t ON t.id = at.tag_id "
                                 "ORDER BY at.artifact_id, t.name COLLATE NOCASE"):
        out.setdefault(aid, []).append(name)
    return {k: ", ".join(v) for k, v in out.items()}


def tag_filter(tag, alias: str = "a") -> tuple[str, list]:
    """SQL condition (on ``<alias>.id``) for a tag filter: "any" | "none" | tag ids (comma list / list).
    ('', []) when no filter."""
    vals = tag if isinstance(tag, (list, tuple)) else [x.strip() for x in str(tag or "").split(",")]
    vals = [str(v).strip().lower() for v in vals if str(v).strip()]
    if not vals:
        return "", []
    if "any" in vals:
        return f"{alias}.id IN (SELECT artifact_id FROM artifact_tags)", []
    if "none" in vals:
        return f"{alias}.id NOT IN (SELECT artifact_id FROM artifact_tags)", []
    ids = int_list(vals)
    return f"{alias}.id IN (SELECT artifact_id FROM artifact_tags WHERE tag_id IN ({qmarks(len(ids))}))", ids


def tagged_subquery(tag) -> tuple[str, list]:
    """'SELECT DISTINCT artifact_id FROM artifact_tags [WHERE tag_id IN (...)]' for a positive tag filter ("any" or
    tag ids; empty = any). Use as the driving table (CROSS JOIN artifacts) so big cases are not scanned."""
    vals = tag if isinstance(tag, (list, tuple)) else [x.strip() for x in str(tag or "").split(",")]
    vals = [str(v).strip().lower() for v in vals if str(v).strip()]
    if not vals or "any" in vals:
        return "SELECT DISTINCT artifact_id FROM artifact_tags", []
    ids = int_list(vals)
    return f"SELECT DISTINCT artifact_id FROM artifact_tags WHERE tag_id IN ({qmarks(len(ids))})", ids


def _tag(con, tid) -> dict:
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        raise HTTPException(400, "tag_id is required")
    r = con.execute("SELECT id, name, color FROM tags WHERE id=?", (tid,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Tag not found: {tid}")
    return {"id": r[0], "name": r[1], "color": r[2]}


def exclusive_siblings(con, tid: int) -> list[int]:
    """Other tags of tid's exclusive tag group (tag_groups / tag_group_members of analyser/features/bulk_tagging.py),
    [] when the tag has no exclusive group or the tables do not exist."""
    if not has_table(con, "tag_group_members") or not has_table(con, "tag_groups"):
        return []
    try:   # the item-tag rule (bulk_tagging.exclusive_others) so items and artifacts follow the same groups
        from analyser.features.bulk_tagging import exclusive_others
        return sorted(int(t[0]) for t in exclusive_others(con, tid))
    except ImportError:
        pass
    if not has_table(con, "tag_group_members") or not has_table(con, "tag_groups"):
        return []
    return [r[0] for r in con.execute(
        "SELECT m2.tag_id FROM tag_group_members m JOIN tag_groups g ON g.id = m.group_id AND g.exclusive = 1 "
        "JOIN tag_group_members m2 ON m2.group_id = m.group_id WHERE m.tag_id = ? AND m2.tag_id <> ? "
        "ORDER BY m2.tag_id", (tid, tid))]


def _group_of(con, tid: int) -> dict | None:
    if not has_table(con, "tag_group_members") or not has_table(con, "tag_groups"):
        return None
    r = con.execute("SELECT g.id, g.name, g.exclusive FROM tag_group_members m JOIN tag_groups g ON g.id = m.group_id "
                    "WHERE m.tag_id = ?", (tid,)).fetchone()
    return {"id": r[0], "name": r[1], "exclusive": bool(r[2])} if r else None


def _norm_query(query) -> dict:
    if query is None:
        return {}
    if not isinstance(query, dict):
        raise HTTPException(400, "query must be an object")
    return {k: query[k] for k in QUERY_KEYS if query.get(k) not in (None, "", [])}


def resolve_query(con, query: dict, limit: int = MAX_MATCH) -> list[int]:
    """Artifact ids matching a query (see module docstring), sorted. Raises HTTPException(400) for bad input."""
    query = _norm_query(query)
    if not query:
        raise HTTPException(400, "The query is empty - give at least one filter (type, conversation, date, text ...)")
    w, p = [], []
    conv_ids: list[int] | None = None
    q = str(query.get("q") or "").strip()
    if query.get("conversation"):
        from analyser.features import conversations as CV
        conv = CV._conversation(con, str(query["conversation"]))
        conv_ids = CV.conversation_ids(con, conv)
        if q:
            try:
                hits = CV.message_hits(con, conv_ids, q)
            except QueryError as e:
                raise HTTPException(400, str(e))
            if hits is not None:
                conv_ids = [a for a in conv_ids if a in hits]
            q = ""
    types = str_list(query.get("type"))
    if isinstance(query.get("type"), str):
        types = [t.strip() for t in query["type"].split(",") if t.strip()]
    if types:
        w.append(f"a.type IN ({qmarks(len(types))})")
        p += types
    cats = str_list(query.get("category"))
    if isinstance(query.get("category"), str):
        cats = [t.strip() for t in query["category"].split(",") if t.strip()]
    if cats:
        w.append(f"a.category IN ({qmarks(len(cats))})")
        p += cats
    if query.get("item_id") is not None:
        w.append("a.item_id = ?")
        p.append(int_list(query["item_id"])[0])
    df = time_param(query.get("date_from"), "date_from")
    dt = time_param(query.get("date_to"), "date_to", True)
    if df is not None:
        w.append("a.ts >= ?")
        p.append(df)
    if dt is not None:
        w.append("a.ts <= ?")
        p.append(dt)
    if query.get("locator"):
        loc = str(query["locator"])
        w.append("a.locator LIKE ? ESCAPE '\\'")
        p.append(loc.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if q:
        try:
            expr = fts_expression(q)
        except QueryError as e:
            raise HTTPException(400, str(e))
        if expr:
            w.append("a.id IN (SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH ?)")
            p.append(expr)
    tw, tp = tag_filter(query.get("tag"))
    if tw:
        w.append(tw)
        p += tp
    out: list[int] = []
    try:
        if conv_ids is not None:
            if not w:
                return sorted(conv_ids)[:limit]
            for part in chunks(conv_ids):
                out += [r[0] for r in con.execute(
                    f"SELECT a.id FROM artifacts a WHERE a.id IN ({qmarks(len(part))}) AND " + " AND ".join(w),
                    (*part, *p))]
            return sorted(out)[:limit]
        out = [r[0] for r in con.execute(
            "SELECT a.id FROM artifacts a WHERE " + " AND ".join(w) + " ORDER BY a.id LIMIT ?", (*p, limit))]
    except sqlite3.OperationalError as e:
        if "fts5" in str(e) or "no such column" in str(e):
            raise HTTPException(400, f"Invalid query: {str(e).replace('fts5: ', '')}")
        raise
    return out


def _existing(con, ids: list[int]) -> list[int]:
    out: list[int] = []
    for part in chunks(sorted(set(ids))):
        out += [r[0] for r in con.execute(f"SELECT id FROM artifacts WHERE id IN ({qmarks(len(part))})", part)]
    return out


def _targets(con, body: dict) -> tuple[list[int], dict]:
    ids = int_list(body.get("artifact_ids"))
    query = _norm_query(body.get("query"))
    if not ids and not query:
        raise HTTPException(400, "Give artifact_ids or a query")
    if query:
        ids += resolve_query(con, query)
    source = {"artifact_ids": len(int_list(body.get("artifact_ids")))}
    if query:
        source["query"] = query
    return _existing(con, ids), source


def _batch(con, actor, op: str, tag: dict | None, source: dict, matched: int) -> int:
    return con.execute("INSERT INTO artifact_tag_batches(at, actor, op, tag_id, tag_name, source, matched) "
                       "VALUES (?,?,?,?,?,?,?)", (time.time(), actor, op, tag["id"] if tag else None,
                                                  tag["name"] if tag else None,
                                                  json.dumps(source, sort_keys=True, default=str), matched)).lastrowid


def _delete_rows(con, bid: int, tid: int, ids: list[int]) -> int:
    """Delete artifact_tags rows (tag tid, given artifacts), logging each deleted row in the batch."""
    n = 0
    for part in chunks(ids):
        rows = con.execute(f"SELECT artifact_id, note, by_user, at FROM artifact_tags WHERE tag_id=? AND artifact_id "
                           f"IN ({qmarks(len(part))})", (tid, *part)).fetchall()
        if not rows:
            continue
        con.executemany("INSERT OR REPLACE INTO artifact_tag_batch_rows(batch_id, tag_id, artifact_id, change, note, "
                        "by_user, at) VALUES (?,?,?,'-',?,?,?)", [(bid, tid, r[0], r[1], r[2], r[3]) for r in rows])
        n += con.execute(f"DELETE FROM artifact_tags WHERE tag_id=? AND artifact_id IN ({qmarks(len(part))})",
                         (tid, *[r[0] for r in rows])).rowcount
    return n


def apply_tag(case, tag: dict, ids: list[int], actor, source: dict, note=None) -> dict:
    """Add tag to artifacts (ids must exist). Exclusive-group siblings are removed first. Audited; returns counts."""
    con = case.db
    tid = tag["id"]
    bid = _batch(con, actor, "add", tag, source, len(ids))
    excl = 0
    sibs = exclusive_siblings(con, tid)
    for s in sibs:
        excl += _delete_rows(con, bid, s, ids)
    now = time.time()
    added = 0
    note = (str(note).strip() or None) if note is not None else None
    for part in chunks(ids):
        have = {r[0] for r in con.execute(f"SELECT artifact_id FROM artifact_tags WHERE tag_id=? AND artifact_id IN "
                                          f"({qmarks(len(part))})", (tid, *part))}
        new = [a for a in part if a not in have]
        con.executemany("INSERT INTO artifact_tags(artifact_id, tag_id, note, by_user, at) VALUES (?,?,?,?,?)",
                        [(a, tid, note, actor, now) for a in new])
        con.executemany("INSERT OR REPLACE INTO artifact_tag_batch_rows(batch_id, tag_id, artifact_id, change, note, "
                        "by_user, at) VALUES (?,?,?,'+',?,?,?)", [(bid, tid, a, note, actor, now) for a in new])
        added += len(new)
        if note and have:
            hv = sorted(have)
            con.execute(f"UPDATE artifact_tags SET note=? WHERE tag_id=? AND artifact_id IN ({qmarks(len(hv))})",
                        (note, tid, *hv))
    con.execute("UPDATE artifact_tag_batches SET added=?, excl_removed=? WHERE id=?", (added, excl, bid))
    detail = {"tag_id": tid, "batch_id": bid, "matched": len(ids), "count": added, "artifacts": ids[:AUDIT_IDS],
              "source": source}
    if len(ids) > AUDIT_IDS:
        detail["artifacts_truncated"] = True
    if excl:
        detail["exclusive_removed"] = excl
        detail["exclusive_group_tags"] = sibs
    if note:
        detail["note"] = note[:500]
    case.audit("artifact_tag.add", actor=actor, target=tag["name"], detail=detail)
    return {"batch_id": bid, "matched": len(ids), "tagged": added, "excl_removed": excl}


def remove_tag(case, tag: dict, ids: list[int], actor, source: dict) -> dict:
    con = case.db
    bid = _batch(con, actor, "remove", tag, source, len(ids))
    n = _delete_rows(con, bid, tag["id"], ids)
    con.execute("UPDATE artifact_tag_batches SET removed=? WHERE id=?", (n, bid))
    detail = {"tag_id": tag["id"], "batch_id": bid, "matched": len(ids), "count": n, "artifacts": ids[:AUDIT_IDS],
              "source": source}
    if len(ids) > AUDIT_IDS:
        detail["artifacts_truncated"] = True
    case.audit("artifact_tag.remove", actor=actor, target=tag["name"], detail=detail)
    return {"batch_id": bid, "matched": len(ids), "untagged": n}


# ------------------------------------------------------------------------------------------------ routes
def summary(con) -> dict:
    if not has_table(con):
        return {"total_tagged": 0, "tags": []}
    items = {r[0]: r[1] for r in con.execute("SELECT tag_id, COUNT(*) FROM item_tags GROUP BY tag_id")}
    by_type: dict[int, dict] = {}
    arts: dict[int, int] = {}
    for tid, typ, n in con.execute("SELECT at.tag_id, a.type, COUNT(*) FROM artifact_tags at JOIN artifacts a "
                                   "ON a.id = at.artifact_id GROUP BY at.tag_id, a.type ORDER BY at.tag_id, a.type"):
        by_type.setdefault(tid, {})[typ] = n
        arts[tid] = arts.get(tid, 0) + n
    tags = []
    for tid, name, color in con.execute("SELECT id, name, color FROM tags ORDER BY name COLLATE NOCASE, id"):
        t = {"id": tid, "name": name, "color": color, "items": items.get(tid, 0), "artifacts": arts.get(tid, 0),
             "by_type": by_type.get(tid, {})}
        g = _group_of(con, tid)
        if g and g["exclusive"]:
            t["exclusive_group"] = g["name"]
        tags.append(t)
    total = con.execute("SELECT COUNT(DISTINCT artifact_id) FROM artifact_tags").fetchone()[0]
    return {"total_tagged": total, "tags": tags}


@router.get("/cases/{c}/artifact-tags")
def get_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return summary(case.db)


@router.get("/cases/{c}/artifact-tags/of")
def get_of(c: str, request: Request, ids: str = ""):
    try:
        want = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "ids must be a comma-separated list of artifact ids")
    if len(want) > 5000:
        raise HTTPException(400, "At most 5000 ids per request")
    with state_of(request).ro(c) as case:
        return {"tags": {str(k): v for k, v in tags_of(case.db, want).items()}}


@router.get("/cases/{c}/artifact-tags/count")
def get_count(c: str, request: Request, type: str | None = None, category: str | None = None,
              item_id: int | None = None, conversation: str | None = None, date_from: str | None = None,
              date_to: str | None = None, q: str | None = None, locator: str | None = None, tag: str | None = None):
    query = {"type": type, "category": category, "item_id": item_id, "conversation": conversation,
             "date_from": date_from, "date_to": date_to, "q": q, "locator": locator, "tag": tag}
    with state_of(request).ro(c) as case:
        ids = resolve_query(case.db, query)
    return {"matched": len(ids), "capped": len(ids) >= MAX_MATCH}


@router.post("/cases/{c}/artifact-tags/tag")
def post_tag(c: str, request: Request, body: dict = Body(...)):
    with state_of(request).rw(c) as case:
        tag = _tag(case.db, body.get("tag_id"))
        ids, source = _targets(case.db, body)
        return apply_tag(case, tag, ids, actor_of(request), source, body.get("note"))


@router.post("/cases/{c}/artifact-tags/untag")
def post_untag(c: str, request: Request, body: dict = Body(...)):
    with state_of(request).rw(c) as case:
        tag = _tag(case.db, body.get("tag_id"))
        ids, source = _targets(case.db, body)
        return remove_tag(case, tag, ids, actor_of(request), source)


def _batch_public(r) -> dict:
    keys = ("id", "at", "actor", "op", "tag_id", "tag_name", "source", "matched", "added", "removed", "excl_removed",
            "undo_of", "undone_at", "undone_by")
    d = dict(zip(keys, r))
    d["at"], d["undone_at"] = iso(d["at"]), iso(d["undone_at"])
    try:
        d["source"] = json.loads(d["source"]) if d["source"] else None
    except ValueError:
        pass
    return d


@router.get("/cases/{c}/artifact-tags/batches")
def get_batches(c: str, request: Request, limit: int = 50):
    limit = max(1, min(500, limit or 50))
    with state_of(request).ro(c) as case:
        if not has_table(case.db, "artifact_tag_batches"):
            return {"items": []}
        return {"items": [_batch_public(r) for r in case.db.execute(
            "SELECT id, at, actor, op, tag_id, tag_name, source, matched, added, removed, excl_removed, undo_of, "
            "undone_at, undone_by FROM artifact_tag_batches ORDER BY id DESC LIMIT ?", (limit,))]}


@router.post("/cases/{c}/artifact-tags/batches/{bid}/undo")
def undo_batch(c: str, bid: int, request: Request):
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        b = con.execute("SELECT id, op, tag_name, undone_at FROM artifact_tag_batches WHERE id=?", (bid,)).fetchone()
        if b is None:
            raise HTTPException(404, f"Batch not found: {bid}")
        if b[1] == "undo":
            raise HTTPException(400, "An undo cannot be undone; tag or untag again instead")
        if b[3] is not None:
            raise HTTPException(409, f"Batch {bid} was already undone")
        rows = con.execute("SELECT tag_id, artifact_id, change, note, by_user, at FROM artifact_tag_batch_rows "
                           "WHERE batch_id=?", (bid,)).fetchall()
        nb = _batch(con, actor, "undo", None, {"undo_of": bid}, len(rows))
        removed = restored = skipped = 0
        alive = set(_existing(con, [r[1] for r in rows]))
        for tid, aid, change, note, by, at in rows:
            if change == "+":
                cur = con.execute("SELECT note, by_user, at FROM artifact_tags WHERE tag_id=? AND artifact_id=?",
                                  (tid, aid)).fetchone()
                if cur is None:
                    continue
                con.execute("DELETE FROM artifact_tags WHERE tag_id=? AND artifact_id=?", (tid, aid))
                con.execute("INSERT OR REPLACE INTO artifact_tag_batch_rows VALUES (?,?,?,'-',?,?,?)",
                            (nb, tid, aid, *cur))
                removed += 1
            else:
                if aid not in alive or not con.execute("SELECT 1 FROM tags WHERE id=?", (tid,)).fetchone():
                    skipped += 1
                    continue
                cur = con.execute("INSERT OR IGNORE INTO artifact_tags(artifact_id, tag_id, note, by_user, at) "
                                  "VALUES (?,?,?,?,?)", (aid, tid, note, by, at))
                if cur.rowcount:
                    con.execute("INSERT OR REPLACE INTO artifact_tag_batch_rows VALUES (?,?,?,'+',?,?,?)",
                                (nb, tid, aid, note, by, at))
                    restored += 1
        now = time.time()
        con.execute("UPDATE artifact_tag_batches SET added=?, removed=?, undo_of=? WHERE id=?", (restored, removed, bid, nb))
        con.execute("UPDATE artifact_tag_batches SET undone_at=?, undone_by=? WHERE id=?", (now, actor, bid))
        case.audit("artifact_tag.undo", actor=actor, target=b[2],
                   detail={"batch_id": nb, "undo_of": bid, "removed": removed, "restored": restored,
                           "skipped": skipped})
        return {"batch_id": nb, "removed": removed, "restored": restored, "skipped": skipped}


@router.get("/cases/{c}/artifact-tags/removed")
def get_removed(c: str, request: Request, limit: int = 500):
    limit = max(1, min(5000, limit or 500))
    with state_of(request).ro(c) as case:
        if not has_table(case.db, "artifact_tags_removed"):
            return {"total": 0, "items": []}
        con = case.db
        total = con.execute("SELECT COUNT(*) FROM artifact_tags_removed").fetchone()[0]
        keys = ("id", "old_artifact_id", "tag_id", "tag_name", "item_id", "type", "locator", "title", "ts", "note",
                "by_user", "tagged_at", "removed_at")
        items = []
        for r in con.execute(f"SELECT {', '.join(keys)} FROM artifact_tags_removed ORDER BY id DESC LIMIT ?", (limit,)):
            d = dict(zip(keys, r))
            for k in ("ts", "tagged_at", "removed_at"):
                d[k] = iso(d[k])
            items.append(d)
        return {"total": total, "items": items}


# ------------------------------------------------------------------------------------------------ hooks
def on_ingest_finalise(case, actor):
    """Audit tags archived because their artifact was deleted (re-processing / a repeated ingest attempt)."""
    con = case.db
    if not has_table(con, "artifact_tags_removed"):
        return None
    rows = con.execute("SELECT id, tag_name, old_artifact_id, item_id FROM artifact_tags_removed WHERE audited = 0 "
                       "ORDER BY id").fetchall()
    if not rows:
        return None
    by_tag: dict[str, int] = {}
    for _, name, _, _ in rows:
        by_tag[name or "?"] = by_tag.get(name or "?", 0) + 1
    case.audit("artifact_tag.orphaned", actor=actor, target=None,
               detail={"count": len(rows), "by_tag": by_tag, "artifacts": [r[2] for r in rows][:AUDIT_IDS],
                       "note": "tagged records deleted by re-processing; the tags are kept in artifact_tags_removed"})
    ids = [r[0] for r in rows]
    for part in chunks(ids):
        con.execute(f"UPDATE artifact_tags_removed SET audited = 1 WHERE id IN ({qmarks(len(part))})", part)
    return {"orphaned": len(rows)}


# ------------------------------------------------------------------------------------------------ report
def report_section(b, letter: str | None = None) -> list[dict]:
    """Report-model blocks for the annex "Tagged messages and records" (include option ``tagged_messages``: true =
    every tag, list of tag ids = those tags). ``b`` is the report builder (model._Builder): times use the report's
    time zone and every source item is added to the file index."""
    con = b.con
    opt = (b.settings.get("include") or {}).get("tagged_messages")
    want = set(opt) if isinstance(opt, list) else None
    blocks: list[dict] = [{"t": "p", "text": (
        "Individual records (chat messages, calls, locations, web visits ...) that the examiner tagged, grouped by "
        "tag. Tags are the examiner's annotations, not evidence in themselves; each record is reproduced from the "
        "parsed data with its source item and locator.")}]
    if not any_tagged(con):
        blocks.append({"t": "note", "tone": "info", "text": "No records have been tagged."})
        return blocks
    from analyser.features import conversations as CV
    from analyser.features.report_render import common as C
    tags = [t for t in summary(con)["tags"] if t["artifacts"] and (not want or t["id"] in want)]
    if not tags:
        blocks.append({"t": "note", "tone": "info", "text": "No records carry the selected tags."})
        return blocks
    token = f"Annex {letter}" if letter else "Annex"
    cidx = None
    for t in tags:
        rows = con.execute(
            "SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, at.note, i.vpath, i.name "
            "FROM artifact_tags at JOIN artifacts a ON a.id = at.artifact_id LEFT JOIN items i ON i.id = a.item_id "
            "WHERE at.tag_id = ? ORDER BY a.type, a.item_id, a.ts IS NULL, a.ts, a.id", (t["id"],)).fetchall()
        blocks.append({"t": "subhead", "text": f"{t['name']} \u2014 {C.plural(len(rows), 'record')}"})
        chats: dict[tuple, list] = {}
        other = []
        for r in rows:
            d = json.loads(r[5]) if r[5] else {}
            d = d if isinstance(d, dict) else {}
            if r[2] == "chat.message":
                chats.setdefault((r[1], str(d.get("chat") or "")), []).append((r, d))
            else:
                other.append((r, d))
            b.ref(r[1], token)
        for (iid, chat), msgs in chats.items():
            if cidx is None:
                cidx = CV.conversation_index(con)
            conv = cidx.get((iid, chat))
            title = " \u2014 ".join(x for x in ((conv or {}).get("display_name") or chat,
                                                 (msgs[0][1].get("app") or "")) if x) or "Conversation"
            lines = []
            for r, d in msgs:
                txt = d.get("text")
                txt = txt if isinstance(txt, str) else ("" if txt is None else C.compact_json(txt))
                att = CV.attachments_of(d)
                if att:
                    txt = (txt + " " if txt else "") + f"[attachment: {', '.join(att)}]"
                if r[7]:
                    txt += f"  [note: {r[7]}]"
                lines.append({"ts": b.human_rec(r[3], d), "sender": C.s(d.get("sender")), "text": txt})
            first = msgs[0][0]
            blocks.append({"t": "chat", "title": title, "lines": lines, "hash_lines": [
                {"k": "Source", "v": f"item {iid} \u2014 {C.s(first[8] or first[9])}", "mono": True},
                {"k": "Records", "v": ", ".join(f"{r[0]} ({C.s(r[6])})" for r, _ in msgs)[:4000], "mono": True}]})
        if other:
            blocks.append({"t": "table", "columns": [
                {"label": "Time", "w": 17}, {"label": "Type", "w": 12}, {"label": "Record", "w": 37},
                {"label": "Source item / locator", "w": 26, "mono": True}, {"label": "Note", "w": 8}],
                "rows": [[b.human_rec(r[3], d), C.s(r[2]), C.s(r[4]),
                          f"{r[1]} {C.s(r[8] or r[9])} \u00b7 {C.s(r[6])} \u00b7 record {r[0]}", C.s(r[7])]
                         for r, d in other], "empty": "None."})
    return blocks
