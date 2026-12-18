"""Tag statistics, review progress and keyboard review shortcuts (favourite tags).

Endpoints (all under /api/cases/{c}; actor = header X-Examiner):

  GET  /tag-shortcuts                     the examiner's favourite tags: {user, slots: [{slot 1..9, tag_id, name,
                                          color} | null tag]}
  PUT  /tag-shortcuts                     {slots: [tag_id | null, ...] (max 9)}                  audited tag.shortcuts
  GET  /tag-stats                         per tag: items, family-inclusive items, last change (when / by whom)
  GET  /tag-stats/breakdown?tag_ids=1,2   items per tag and custodian / per tag and evidence source
  GET  /tag-stats/progress?tag_ids=1,2[&saved_search_id=N | &search=<SearchRequest JSON>]
                                          review progress: an item of the population counts as reviewed when it
                                          carries ANY tag of the chosen set; totals and per custodian

Tagging itself is NOT done here: the Analyse keyboard shortcuts call the existing /tag-items and /untag-items
routes (analyser/api/routes/review.py), so every tag change keeps its audit entry (tag.add / tag.remove) and any
rule of those routes (e.g. exclusive tag groups) applies unchanged.

Statistics are read-only and computed from the case database on request (deterministic for the same case state).
Tags are examiner annotations - they record review decisions, they are not evidence in themselves.

Population of the review progress: the items matching the saved search / search request, or - when none is given -
every document (no folders, archives or mail stores, the same rule as the review workflow).
"""
from __future__ import annotations

import json
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.search import QueryError, matching_ids
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks

router = APIRouter()

SLOTS = 9
NON_DOC_CATEGORIES = ("Folder", "Archive", "Mail Store")     # same rule as analyser/features/review.py
NO_CUSTODIAN = "(no custodian)"
REPORT_ITEM_ROWS = 5000            # items listed per report annex (the Excel export is complete)
POPULATION_MAX = 2_000_000
LABEL = ("Tags are examiner annotations recorded during review. They record review decisions and are not evidence in "
         "themselves; every tag change is recorded in the case audit log (tag.add / tag.remove).")


# ============================================================================ helpers
def _ids_param(v) -> list[int]:
    if v is None or v == "":
        return []
    if isinstance(v, str):
        v = [x for x in v.replace(";", ",").split(",") if x.strip()]
    try:
        return sorted({int(x) for x in v})
    except (TypeError, ValueError):
        raise HTTPException(400, "tag_ids must be a comma-separated list of tag ids")


def _tags(con, tag_ids: list[int] | None = None) -> list[dict]:
    where, params = "", []
    if tag_ids:
        where, params = f"WHERE id IN ({qmarks(len(tag_ids))})", list(tag_ids)
    return [{"id": r[0], "name": r[1], "color": r[2]} for r in con.execute(
        f"SELECT id, name, color FROM tags {where} ORDER BY name COLLATE NOCASE, id", params)]


def _family_count(con, tag_id: int) -> int:
    """Distinct items that are tagged or belong to the family (e-mail + attachments, document + embedded) of a
    tagged item."""
    return con.execute(
        "SELECT COUNT(*) FROM (SELECT it.item_id AS id FROM item_tags it WHERE it.tag_id = ? "
        "UNION SELECT i.id FROM items i WHERE i.family_id IN (SELECT DISTINCT i2.family_id FROM item_tags it2 "
        "JOIN items i2 ON i2.id = it2.item_id WHERE it2.tag_id = ? AND i2.family_id IS NOT NULL))",
        (tag_id, tag_id)).fetchone()[0]


def _last_changes(con) -> dict[int, dict]:
    """tag id -> {at, by, action} of the latest audited tag change (add / remove / any tag.* entry with tag_id)."""
    out: dict[int, dict] = {}
    try:
        rows = con.execute(
            "SELECT a.at, a.actor, a.action, CAST(json_extract(a.detail, '$.tag_id') AS INTEGER) FROM audit a "
            "JOIN (SELECT CAST(json_extract(detail, '$.tag_id') AS INTEGER) AS tid, MAX(id) AS mid FROM audit "
            "WHERE action LIKE 'tag.%' AND detail IS NOT NULL AND json_valid(detail) "
            "AND json_extract(detail, '$.tag_id') IS NOT NULL GROUP BY tid) m ON m.mid = a.id").fetchall()
    except sqlite3.Error:
        rows = []
    for at, actor, action, tid in rows:
        out[tid] = {"at": at, "by": actor, "action": action}
    return out


def tag_stats(con) -> dict:
    """Counts per tag (items, family-inclusive items), last change and who made it."""
    counts = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT tag_id, COUNT(*), MAX(at) FROM item_tags GROUP BY tag_id")}
    last_by = {r[0]: r[1] for r in con.execute(
        "SELECT it.tag_id, it.by_user FROM item_tags it JOIN (SELECT tag_id, MAX(at) AS m FROM item_tags "
        "GROUP BY tag_id) x ON x.tag_id = it.tag_id AND x.m = it.at ORDER BY it.item_id DESC")}
    audit = _last_changes(con)
    tags = []
    for t in _tags(con):
        n, last_at = counts.get(t["id"], (0, None))
        a = audit.get(t["id"])
        if a and (last_at is None or a["at"] >= last_at):
            when, who, what = a["at"], a["by"], a["action"]
        else:
            when, who, what = last_at, last_by.get(t["id"]), "tag.add" if last_at else None
        tags.append({**t, "items": n, "family_items": _family_count(con, t["id"]) if n else 0,
                     "last_changed": iso(when), "last_changed_at": when, "last_changed_by": who, "last_action": what})
    total = con.execute("SELECT COUNT(DISTINCT item_id) FROM item_tags").fetchone()[0]
    return {"tags": tags, "tagged_items": total, "tag_count": len(tags)}


def breakdown(con, tag_ids: list[int] | None = None) -> dict:
    tags = _tags(con, tag_ids)
    ids = [t["id"] for t in tags]
    if not ids:
        return {"tags": [], "by_custodian": [], "by_evidence": []}
    qm = qmarks(len(ids))
    by_c = [{"tag_id": r[0], "custodian": r[1] or NO_CUSTODIAN, "items": r[2]} for r in con.execute(
        f"SELECT it.tag_id, c.name, COUNT(*) FROM item_tags it JOIN items i ON i.id = it.item_id "
        f"LEFT JOIN custodians c ON c.id = i.custodian_id WHERE it.tag_id IN ({qm}) GROUP BY it.tag_id, c.name "
        f"ORDER BY it.tag_id, c.name IS NULL, c.name COLLATE NOCASE", ids)]
    by_e = [{"tag_id": r[0], "evidence_id": r[1], "evidence": r[2] or f"Evidence {r[1]}", "items": r[3]}
            for r in con.execute(
                f"SELECT it.tag_id, i.evidence_id, e.label, COUNT(*) FROM item_tags it JOIN items i ON "
                f"i.id = it.item_id LEFT JOIN evidence e ON e.id = i.evidence_id WHERE it.tag_id IN ({qm}) "
                f"GROUP BY it.tag_id, i.evidence_id ORDER BY it.tag_id, i.evidence_id", ids)]
    return {"tags": tags, "by_custodian": by_c, "by_evidence": by_e}


def _population_ids(con, saved_search_id: int | None, search: dict | None) -> tuple[list[int] | None, dict]:
    """(ids or None for 'all documents', description)."""
    if saved_search_id is not None:
        r = con.execute("SELECT name, query FROM saved_searches WHERE id=?", (saved_search_id,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Saved search not found: {saved_search_id}")
        try:
            req = json.loads(r[1])
        except ValueError:
            raise HTTPException(400, "The saved search is not a valid search request")
        desc = {"kind": "saved_search", "id": saved_search_id, "name": r[0], "query": req}
    elif search is not None:
        req, desc = search, {"kind": "search", "query": search}
    else:
        return None, {"kind": "documents", "name": "All documents (no folders, archives or mail stores)"}
    if not isinstance(req, dict):
        raise HTTPException(400, "search must be a SearchRequest object")
    try:
        return matching_ids(con, req, limit=POPULATION_MAX), desc
    except QueryError as e:
        raise HTTPException(400, str(e))


def progress(con, tag_ids: list[int], saved_search_id: int | None = None, search: dict | None = None) -> dict:
    tags = _tags(con, tag_ids)
    if tag_ids and len(tags) != len(set(tag_ids)):
        missing = sorted(set(tag_ids) - {t["id"] for t in tags})
        raise HTTPException(404, f"Tag not found: {', '.join(map(str, missing))}")
    tids = [t["id"] for t in tags] if tag_ids else []
    ids, desc = _population_ids(con, saved_search_id, search)
    tagged = (f"EXISTS (SELECT 1 FROM item_tags it WHERE it.item_id = i.id AND it.tag_id IN ({qmarks(len(tids))}))"
              if tids else "0")
    if ids is None:
        src = (f"FROM items i LEFT JOIN custodians c ON c.id = i.custodian_id WHERE i.is_dir = 0 AND "
               f"COALESCE(i.category, '') NOT IN ({qmarks(len(NON_DOC_CATEGORIES))})")
        params = tids + list(NON_DOC_CATEGORIES)
    else:
        con.execute("DROP TABLE IF EXISTS temp._tag_pop")
        con.execute("CREATE TEMP TABLE _tag_pop(id INTEGER PRIMARY KEY)")
        con.executemany("INSERT OR IGNORE INTO temp._tag_pop(id) VALUES (?)", [(i,) for i in ids])
        src = "FROM temp._tag_pop p JOIN items i ON i.id = p.id LEFT JOIN custodians c ON c.id = i.custodian_id"
        params = list(tids)
    try:
        rows = con.execute(f"SELECT c.name, COUNT(*), SUM(CASE WHEN {tagged} THEN 1 ELSE 0 END) {src} "
                           f"GROUP BY c.name ORDER BY c.name IS NULL, c.name COLLATE NOCASE", params).fetchall()
    finally:
        if ids is not None:
            con.execute("DROP TABLE IF EXISTS temp._tag_pop")

    def row(name, total, done):
        done = int(done or 0)
        return {"custodian": name, "total": total, "reviewed": done, "remaining": total - done,
                "pct": round(100.0 * done / total, 1) if total else 0.0}
    per = [row(r[0] or NO_CUSTODIAN, r[1], r[2]) for r in rows]
    tot = row("All custodians", sum(p["total"] for p in per), sum(p["reviewed"] for p in per))
    return {"tags": tags, "population": desc, "rule": "An item counts as reviewed when it carries any tag of the "
                                                         "chosen set.", **{k: tot[k] for k in
                                                                           ("total", "reviewed", "remaining", "pct")},
            "by_custodian": per}


# ============================================================================ shortcuts
def _user(request: Request) -> str:
    return actor_of(request) or ""


def shortcuts(con, user: str) -> dict:
    slots: list[dict] = [{"slot": n, "tag_id": None, "name": None, "color": None} for n in range(1, SLOTS + 1)]
    try:
        for slot, tid, name, color in con.execute(
                "SELECT s.slot, t.id, t.name, t.color FROM tag_shortcuts s JOIN tags t ON t.id = s.tag_id "
                "WHERE s.user = ? ORDER BY s.slot", (user,)):
            if 1 <= slot <= SLOTS:
                slots[slot - 1] = {"slot": slot, "tag_id": tid, "name": name, "color": color}
    except sqlite3.OperationalError:     # older read-only case without the table
        pass
    return {"user": user or None, "slots": slots}


@router.get("/cases/{c}/tag-shortcuts")
def get_shortcuts(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return shortcuts(case.db, _user(request))


@router.put("/cases/{c}/tag-shortcuts")
def put_shortcuts(c: str, request: Request, body: dict = Body(...)):
    raw = body.get("slots") if isinstance(body, dict) else None
    if not isinstance(raw, list) or len(raw) > SLOTS:
        raise HTTPException(400, f"slots must be a list of at most {SLOTS} tag ids (null = empty slot)")
    want: list[int | None] = []
    for v in raw:
        if v in (None, "", 0):
            want.append(None)
            continue
        try:
            want.append(int(v))
        except (TypeError, ValueError):
            raise HTTPException(400, f"Invalid tag id: {v!r}")
    user = _user(request)
    with state_of(request).rw(c) as case:
        con = case.db
        real = {t["id"]: t["name"] for t in _tags(con, [t for t in want if t is not None])} if any(want) else {}
        bad = [t for t in want if t is not None and t not in real]
        if bad:
            raise HTTPException(404, f"Tag not found: {', '.join(map(str, bad))}")
        before = shortcuts(con, user)["slots"]
        con.execute("DELETE FROM tag_shortcuts WHERE user = ?", (user,))
        now = time.time()
        con.executemany("INSERT INTO tag_shortcuts(user, slot, tag_id, set_at) VALUES (?,?,?,?)",
                        [(user, n + 1, t, now) for n, t in enumerate(want) if t is not None])
        after = shortcuts(con, user)
        case.audit("tag.shortcuts", actor=actor_of(request), target=user or None, detail={
            "slots": {str(s["slot"]): s["name"] for s in after["slots"] if s["tag_id"]},
            "before": {str(s["slot"]): s["name"] for s in before if s["tag_id"]}})
        return after


# ============================================================================ statistics endpoints
@router.get("/cases/{c}/tag-stats")
def get_stats(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return tag_stats(case.db)


@router.get("/cases/{c}/tag-stats/breakdown")
def get_breakdown(c: str, request: Request, tag_ids: str = ""):
    ids = _ids_param(tag_ids)
    with state_of(request).ro(c) as case:
        return breakdown(case.db, ids or None)


@router.get("/cases/{c}/tag-stats/progress")
def get_progress(c: str, request: Request, tag_ids: str = "", saved_search_id: int | None = None, search: str = ""):
    ids = _ids_param(tag_ids)
    req = None
    if search:
        try:
            req = json.loads(search)
        except ValueError:
            raise HTTPException(400, "search must be a SearchRequest JSON object")
    with state_of(request).ro(c) as case:
        return progress(case.db, ids, saved_search_id, req)


# ============================================================================ report annex + Excel
def report_tag_ids(con, settings: dict) -> list[int] | None:
    """include.tags: True = every tag, list = those tags."""
    v = ((settings or {}).get("include") or {}).get("tags")
    if isinstance(v, list):
        return [int(x) for x in v]
    return None


def tagged_items(con, tag_ids: list[int], limit: int | None = None):
    if not tag_ids:
        return
    sql = (f"SELECT t.name, i.id, i.vpath, i.sha256, i.md5, i.doc_time, i.size, c.name, e.label, it.by_user, it.at, "
           f"it.note, i.category, i.name FROM item_tags it JOIN tags t ON t.id = it.tag_id JOIN items i ON "
           f"i.id = it.item_id LEFT JOIN custodians c ON c.id = i.custodian_id LEFT JOIN evidence e ON "
           f"e.id = i.evidence_id WHERE it.tag_id IN ({qmarks(len(tag_ids))}) "
           f"ORDER BY t.name COLLATE NOCASE, t.id, i.id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    yield from con.execute(sql, tag_ids)


def report_section(con, settings: dict) -> list[dict]:
    """Annex "Tag summary" (include option ``tags``: true = all tags, list of tag ids = those tags)."""
    from .report_render import common as C
    want = report_tag_ids(con, settings)
    st = tag_stats(con)
    tags = [t for t in st["tags"] if want is None or t["id"] in want]
    blocks: list[dict] = [{"t": "p", "text": LABEL}]
    if not tags:
        blocks.append({"t": "note", "tone": "info", "text": "No tags have been created in this case."})
        return blocks
    blocks.append({"t": "p", "text": (
        "Counts per tag. \u201cWith family\u201d also counts the other members of each tagged item's family (e-mail "
        "with its attachments, document with embedded files). \u201cLast change\u201d is the latest audited tag "
        "change (adding or removing the tag) and the examiner who made it.")})
    blocks.append({"t": "table", "columns": [
        {"label": "Tag", "w": 24}, {"label": "Items", "w": 10, "align": "right"},
        {"label": "With family", "w": 12, "align": "right"}, {"label": "Last change (UTC)", "w": 22},
        {"label": "By", "w": 16}, {"label": "Action", "w": 16}],
        "rows": [[t["name"], C.num(t["items"]), C.num(t["family_items"]), C.fmt_utc(t["last_changed_at"]),
                  C.s(t["last_changed_by"]), C.s(t["last_action"])] for t in tags],
        "empty": "No tags."})
    ids = [t["id"] for t in tags]
    names = {t["id"]: t["name"] for t in tags}
    b = breakdown(con, ids)
    blocks.append({"t": "subhead", "text": "Tagged items per custodian"})
    blocks.append({"t": "table", "columns": [{"label": "Tag", "w": 34}, {"label": "Custodian", "w": 46},
                                             {"label": "Items", "w": 20, "align": "right"}],
                   "rows": [[names[r["tag_id"]], r["custodian"], C.num(r["items"])] for r in b["by_custodian"]],
                   "empty": "No tagged items."})
    blocks.append({"t": "subhead", "text": "Tagged items per evidence source"})
    blocks.append({"t": "table", "columns": [{"label": "Tag", "w": 34}, {"label": "Evidence", "w": 46},
                                             {"label": "Items", "w": 20, "align": "right"}],
                   "rows": [[names[r["tag_id"]], r["evidence"], C.num(r["items"])] for r in b["by_evidence"]],
                   "empty": "No tagged items."})
    listed = [t for t in tags if want is not None or t["items"]]
    n_total = sum(t["items"] for t in listed)
    blocks.append({"t": "subhead", "text": "Items per tag"})
    rows = [[r[0], str(r[1]), C.s(r[2]), C.s(r[3]), C.fmt_utc(r[5])]
            for r in tagged_items(con, [t["id"] for t in listed], REPORT_ITEM_ROWS)]
    blocks.append({"t": "table", "columns": [
        {"label": "Tag", "w": 14}, {"label": "Item", "w": 8, "align": "right"},
        {"label": "Virtual path", "w": 38, "mono": True}, {"label": "SHA-256", "w": 26, "mono": True, "hash": True},
        {"label": "Document time (UTC)", "w": 14}], "rows": rows, "empty": "No tagged items."})
    if n_total > len(rows):
        blocks.append({"t": "note", "tone": "info", "text": (
            f"The first {len(rows):,} of {n_total:,} tagged items are listed; the Excel export "
            "(kind \u201ctags\u201d) contains every item.")})
    return blocks


def xlsx_build(book, con, params: dict, info: dict):
    """Excel kind 'tags' (features/xlsx_export.py): summary, per custodian, per evidence, every tagged item."""
    from .xlsx_export import col
    want = _ids_param(params.get("tag_ids")) if params.get("tag_ids") not in (None, "", []) else None
    st = tag_stats(con)
    tags = [t for t in st["tags"] if want is None or t["id"] in want]
    info["tags"] = ", ".join(t["name"] for t in tags) or "(none)"
    info["note"] = LABEL
    s = book.sheet("Tag summary", [col("name", "Tag", "text", 28), col("items", "Items", "int"),
                                   col("fam", "Items with family", "int"), col("at", "Last change", "date"),
                                   col("by", "Last change by", "text", 20), col("act", "Last action", "short")])
    for t in tags:
        s.append([t["name"], t["items"], t["family_items"], t["last_changed_at"], t["last_changed_by"],
                  t["last_action"]])
    ids = [t["id"] for t in tags]
    names = {t["id"]: t["name"] for t in tags}
    b = breakdown(con, ids) if ids else {"by_custodian": [], "by_evidence": []}
    sc = book.sheet("By custodian", [col("tag", "Tag", "text", 28), col("c", "Custodian", "text", 30),
                                     col("n", "Items", "int")])
    for r in b["by_custodian"]:
        sc.append([names[r["tag_id"]], r["custodian"], r["items"]])
    se = book.sheet("By evidence", [col("tag", "Tag", "text", 28), col("e", "Evidence", "text", 30),
                                    col("n", "Items", "int")])
    for r in b["by_evidence"]:
        se.append([names[r["tag_id"]], r["evidence"], r["items"]])
    si = book.sheet("Tagged items", [
        col("tag", "Tag", "text", 22), col("id", "Item ID", "int"), col("name", "Name", "text", 30),
        col("cat", "Category", "text", 16), col("path", "Path (virtual)", "path"), col("sha256", "SHA-256", "hash"),
        col("md5", "MD5", "hash"), col("doc", "Document date", "date"), col("size", "Size (bytes)", "int"),
        col("cust", "Custodian", "text", 18), col("ev", "Evidence", "text", 18), col("by", "Tagged by", "text", 16),
        col("at", "Tagged at", "date"), col("note", "Tag note", "long", 40)])
    for r in tagged_items(con, ids):
        si.append([r[0], r[1], r[13], r[12], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11]])
