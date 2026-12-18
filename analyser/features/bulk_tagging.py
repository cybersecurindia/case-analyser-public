"""Bulk tagging - mass tag / untag with preview, exact undo, tag-from-list and exclusive tag groups
(Relativity / Intella style mass tagging). docs/validation/bulk-tagging.md.

Endpoints (all under /api/cases/{c}; actor = header X-Examiner; every change is audited in the same transaction):

  POST /tag-bulk/preview        {tag_id, op: add|remove, item_ids?, search?, list?: {text, kind}, include_family?,
                                 note?}  -> counts only, nothing is changed (dry run)
  POST /tag-bulk/apply          same + confirm_count (required when more than CONFIRM_OVER items are targeted;
                                 must equal the targeted count, else 409 with a fresh preview)    tag.add / tag.remove
  POST /tag-bulk/resolve-list   {text, kind: auto|md5|sha1|sha256|id|path} -> matched / unmatched entries
  POST /tag-bulk/resolve-list.csv  same -> CSV of the unmatched entries
  GET  /tag-batches             recent tag batches (who / when / tag / counts / undone)
  GET  /tag-batches/{id}        one batch
  POST /tag-batches/{id}/undo   {dry_run?} -> restores the exact prior state; 409 if rows changed since   tag.undo
  GET  /tag-groups              groups with member tags
  POST /tag-groups              {name, exclusive?, tag_ids?}                                     tag.group.create
  PUT  /tag-groups/{id}         {name?, exclusive?, tag_ids?}                                    tag.group.update
  DELETE /tag-groups/{id}       (tags are kept, they just leave the group)                       tag.group.delete
  PUT  /tags/{tid}/group        {group_id | null}                                                tag.group.member

Every tag change made through /tag-items, /untag-items (analyser/api/routes/review.py) or /tag-bulk/apply is a
*batch*: tag_batch_rows records exactly which item_tags rows were inserted, deleted (with their note / examiner /
time) or had their note replaced, so undo puts back precisely what was there. Undo refuses (409) when any of those
rows was changed after the batch, and reports how many. Item data is never modified.
"""
from __future__ import annotations

import csv
import io
import json
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from analyser.api.search import QueryError, _materialise
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, qmarks

router = APIRouter()

BULK_MAX = 1_000_000        # hard cap on the items one batch may touch (set-based SQL; refused above, never cut)
CONFIRM_OVER = 10_000       # above this the caller must echo the targeted count (typed confirmation)
LIST_MAX = 500_000          # entries accepted in one pasted / imported list
LIST_TEXT_MAX = 64 * 1024 * 1024
LIST_KINDS = ("auto", "md5", "sha1", "sha256", "id", "path")
_HASH_LEN = {32: "md5", 40: "sha1", 64: "sha256"}
_HEX = re.compile(r"^[0-9a-fA-F]+$")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


class Conflict(Exception):
    """409 with a structured body ({detail: message, ...extra}); raised inside a write context so it rolls back."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.body = {"detail": message, **extra}

    def response(self) -> JSONResponse:
        return JSONResponse(self.body, status_code=409)


def _alower(s: str) -> str:
    """ASCII-only lower case, identical to SQLite lower() (so Python and SQL keys agree)."""
    return s.translate(_ASCII_LOWER)


# ------------------------------------------------------------------------------------------------ tags
def tag_row(con, tid: int) -> dict:
    r = con.execute("SELECT id, name, color FROM tags WHERE id=?", (tid,)).fetchone()
    if r is None:
        _bad(f"Tag not found: {tid}", 404)
    return {"id": r[0], "name": r[1], "color": r[2]}


def group_of(con, tid: int) -> dict | None:
    r = con.execute("SELECT g.id, g.name, g.exclusive FROM tag_group_members m JOIN tag_groups g ON g.id = m.group_id "
                    "WHERE m.tag_id=?", (tid,)).fetchone()
    return {"id": r[0], "name": r[1], "exclusive": bool(r[2])} if r else None


def exclusive_others(con, tid: int) -> list[tuple[int, str]]:
    """Other tags of tid's group when that group is exclusive (these are removed when tid is applied)."""
    return [(r[0], r[1]) for r in con.execute(
        "SELECT t.id, t.name FROM tag_group_members m JOIN tag_group_members me ON me.group_id = m.group_id "
        "JOIN tag_groups g ON g.id = m.group_id JOIN tags t ON t.id = m.tag_id "
        "WHERE me.tag_id=? AND m.tag_id<>? AND g.exclusive=1 ORDER BY t.name COLLATE NOCASE", (tid, tid))]


# ------------------------------------------------------------------------------------------- tag lists
def parse_list(text: str, kind: str = "auto") -> list[dict]:
    """Entries of a pasted / imported list: one per line; '#' comments and blank lines skipped; duplicates dropped.
    auto: 32/40/64 hex -> MD5 / SHA-1 / SHA-256 (first token, so md5sum / CSV lines work), digits -> item id,
    anything else -> file path."""
    if kind not in LIST_KINDS:
        _bad(f"kind must be one of {', '.join(LIST_KINDS)}")
    out, seen = [], set()
    for line in str(text or "").splitlines():
        s = line.strip().lstrip("\ufeff").strip()
        if not s or s.startswith("#") and not s[1:].strip().isdigit():
            continue
        e = None
        if kind in ("auto", "md5", "sha1", "sha256"):
            tok = re.split(r"[\s,;|]+", s, maxsplit=1)[0].strip("\"'*")
            hk = _HASH_LEN.get(len(tok)) if _HEX.match(tok or "x") else None
            if hk and (kind in ("auto", hk)):
                e = {"value": tok, "kind": hk, "key": tok.lower()}
            elif kind != "auto":
                e = {"value": s, "kind": kind, "key": None, "reason": f"not a valid {kind.upper().replace('SHA', 'SHA-')} value"}
        if e is None and kind in ("auto", "id"):
            t = s.strip("\"'").lstrip("#")
            if t.isdigit() and len(t) < 19:
                e = {"value": s, "kind": "id", "key": int(t)}
            elif kind == "id":
                e = {"value": s, "kind": "id", "key": None, "reason": "not an item id"}
        if e is None:
            e = {"value": s, "kind": "path", "key": s.strip("\"'")}
        k = (e["kind"], e["key"] if e["key"] is not None else e["value"])
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
        if len(out) > LIST_MAX:
            _bad(f"The list has more than {LIST_MAX:,} entries - split it into smaller lists")
    return out


def _path_keys(con, raw: str) -> list[tuple[str, str]]:
    """(kind, key) lookups for a path: 'vfull' compares with the whole vpath, 'vrest' with the vpath after the
    evidence prefix ('ev1:'). Case-insensitive; '\\' == '/'; the evidence prefix may be the evidence label."""
    p = _alower(raw.replace("\\", "/")).strip()
    if len(p) > 1:
        p = p.rstrip("/") or "/"
    keys = []
    m = re.match(r"^([^/:]+):(/.*)?$", p)
    if m:
        prefix, rest = m.group(1), m.group(2) or "/"
        ev = _evidence_prefixes(con)
        if prefix in ev:
            keys.append(("vfull", f"{ev[prefix]}:{rest}"))
        elif re.match(r"^ev\d+$", prefix):
            keys.append(("vfull", p))
        if len(prefix) == 1:                 # drive letter: C:/Users/x -> /Users/x
            keys.append(("vrest", rest))
        keys.append(("vrest", "/" + p))
    else:
        keys.append(("vrest", p if p.startswith("/") else "/" + p))
    return keys


def _evidence_prefixes(con) -> dict[str, str]:
    out = {}
    for eid, label in con.execute("SELECT id, label FROM evidence"):
        out[f"ev{eid}"] = f"ev{eid}"
        if label:
            out.setdefault(_alower(label.replace("\\", "/")).strip(), f"ev{eid}")
    return out


def resolve_list(con, entries: list[dict]) -> tuple[list[int], list[dict]]:
    """Match entries against the case; fills entry['item_ids']. Returns (sorted distinct item ids, entries)."""
    con.execute("DROP TABLE IF EXISTS temp._bl")
    con.execute("CREATE TEMP TABLE _bl(n INTEGER NOT NULL, kind TEXT NOT NULL, key)")
    rows = []
    for n, e in enumerate(entries):
        e["item_ids"] = []
        if e["key"] is None:
            continue
        if e["kind"] == "path":
            rows += [(n, k, v) for k, v in _path_keys(con, e["key"])]
        else:
            rows.append((n, e["kind"], e["key"]))
    try:
        con.executemany("INSERT INTO temp._bl(n, kind, key) VALUES (?,?,?)", rows)
        con.execute("CREATE INDEX temp.ix_bl ON _bl(kind, key)")
        kinds = {r[0] for r in con.execute("SELECT DISTINCT kind FROM temp._bl")}
        queries = {
            # indexed columns: drive from the list
            "id": "SELECT v.n, i.id FROM temp._bl v CROSS JOIN items i ON i.id = v.key WHERE v.kind='id'",
            "sha256": "SELECT v.n, i.id FROM temp._bl v CROSS JOIN items i ON i.sha256 = v.key WHERE v.kind='sha256'",
            # unindexed / computed: one pass over items, probing the list index
            "md5": "SELECT v.n, i.id FROM items i CROSS JOIN temp._bl v ON v.kind='md5' AND v.key = lower(i.md5) "
                   "WHERE i.md5 IS NOT NULL",
            "sha1": "SELECT v.n, i.id FROM items i CROSS JOIN temp._bl v ON v.kind='sha1' AND v.key = lower(i.sha1) "
                    "WHERE i.sha1 IS NOT NULL",
            "vfull": "SELECT v.n, i.id FROM items i CROSS JOIN temp._bl v ON v.kind='vfull' AND v.key = lower(i.vpath)",
            "vrest": "SELECT v.n, i.id FROM items i CROSS JOIN temp._bl v ON v.kind='vrest' "
                     "AND v.key = lower(substr(i.vpath, instr(i.vpath, ':') + 1))",
        }
        ids: set[int] = set()
        for k in sorted(kinds):
            for n, iid in con.execute(queries[k]):
                e = entries[n]
                if iid not in e["item_ids"]:
                    e["item_ids"].append(iid)
                ids.add(iid)
        if "sha256" in kinds:     # tolerate upper-case stored hashes (some imports)
            for n, iid in con.execute("SELECT v.n, i.id FROM temp._bl v CROSS JOIN items i ON i.sha256 = upper(v.key) "
                                      "WHERE v.kind='sha256'"):
                if iid not in entries[n]["item_ids"]:
                    entries[n]["item_ids"].append(iid)
                ids.add(iid)
    finally:
        con.execute("DROP TABLE IF EXISTS temp._bl")
    for e in entries:
        e["item_ids"].sort()
        if e["key"] is not None and not e["item_ids"]:
            e["reason"] = {"path": "no item with this path", "id": "no item with this id"}.get(
                e["kind"], f"no item with this {e['kind'].upper().replace('SHA', 'SHA-')}")
    return sorted(ids), entries


def list_summary(entries: list[dict], ids: list[int], sample: int = 2000) -> dict:
    matched = [e for e in entries if e["item_ids"]]
    unmatched = [e for e in entries if not e["item_ids"]]
    by_kind: dict[str, int] = {}
    for e in entries:
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    return {"entries": len(entries), "matched_entries": len(matched), "unmatched_entries": len(unmatched),
            "items": len(ids), "kinds": by_kind,
            "matched": [{"value": e["value"], "kind": e["kind"], "items": len(e["item_ids"]),
                         "item_ids": e["item_ids"][:20]} for e in matched[:sample]],
            "unmatched": [{"value": e["value"], "kind": e["kind"], "reason": e.get("reason")} for e in unmatched[:sample]],
            "truncated": len(matched) > sample or len(unmatched) > sample}


def _list_body(body: dict) -> tuple[str, str]:
    lst = body.get("list") if isinstance(body.get("list"), dict) else body
    text = lst.get("text")
    if not isinstance(text, str) or not text.strip():
        _bad("text is required (one hash, item id or path per line)")
    if len(text) > LIST_TEXT_MAX:
        _bad("The list is too large")
    return text, str(lst.get("kind") or "auto")


# ------------------------------------------------------------------------------------------- the target
def build_target(con, item_ids=None, search: dict | None = None, list_spec: dict | None = None,
                 include_family: bool = False) -> dict:
    """Fill temp._bt with the target item ids (existing items only). Caller must call drop_target()."""
    con.execute("DROP TABLE IF EXISTS temp._bt")
    con.execute("CREATE TEMP TABLE _bt(id INTEGER PRIMARY KEY)")
    src: dict = {"kind": [], "include_family": bool(include_family)}
    ids = int_list(item_ids)
    if ids:
        src["kind"].append("items")
        src["item_ids"] = len(ids)
        for part in chunks(sorted(set(ids))):
            con.execute(f"INSERT OR IGNORE INTO temp._bt SELECT id FROM items WHERE id IN ({qmarks(len(part))})", part)
    if isinstance(search, dict):
        src["kind"].append("search")
        src["search"] = {k: search.get(k) for k in ("q", "filters", "fuzzy", "exclude_alts", "include_dirs")
                         if search.get(k) not in (None, "", {}, [])}
        try:
            _materialise(con, search, table="_btm")
        except QueryError as e:
            _bad(str(e))
        con.execute("INSERT OR IGNORE INTO temp._bt SELECT id FROM temp._btm")
        con.execute("DROP TABLE IF EXISTS temp._btm")
    info: dict = {}
    if isinstance(list_spec, dict):
        text, kind = _list_body({"list": list_spec})
        found, entries = resolve_list(con, parse_list(text, kind))
        info["list"] = list_summary(entries, found, sample=200)
        src["kind"].append("list")
        src["list"] = {k: info["list"][k] for k in ("entries", "matched_entries", "unmatched_entries", "items", "kinds")}
        for part in chunks(found, 5000):
            con.executemany("INSERT OR IGNORE INTO temp._bt(id) VALUES (?)", [(i,) for i in part])
    matched = con.execute("SELECT COUNT(*) FROM temp._bt").fetchone()[0]
    if include_family and matched:
        con.execute("INSERT OR IGNORE INTO temp._bt SELECT i.id FROM items i WHERE i.family_id IN "
                    "(SELECT DISTINCT x.family_id FROM temp._bt b JOIN items x ON x.id = b.id "
                    "WHERE x.family_id IS NOT NULL)")
    targeted = con.execute("SELECT COUNT(*) FROM temp._bt").fetchone()[0]
    src["kind"] = "+".join(src["kind"]) or "items"
    info.update({"matched": matched, "family_added": targeted - matched, "targeted": targeted, "source": src})
    return info


def drop_target(con):
    con.execute("DROP TABLE IF EXISTS temp._bt")
    con.execute("DROP TABLE IF EXISTS temp._btm")


def plan(con, tid: int, op: str, note: str | None = None) -> dict:
    """Counts for the current temp._bt target; changes nothing."""
    already = con.execute("SELECT COUNT(*) FROM temp._bt b JOIN item_tags it ON it.item_id = b.id AND it.tag_id=?",
                          (tid,)).fetchone()[0]
    targeted = con.execute("SELECT COUNT(*) FROM temp._bt").fetchone()[0]
    out = {"op": op, "already": already, "excl_removals": [], "excl_items": 0, "noted": 0}
    if op == "remove":
        out["would_change"] = already
        return out
    out["would_change"] = targeted - already
    others = exclusive_others(con, tid)
    if others:
        oids = [o[0] for o in others]
        for otid, oname in others:
            n = con.execute("SELECT COUNT(*) FROM item_tags it JOIN temp._bt b ON b.id = it.item_id WHERE it.tag_id=?",
                            (otid,)).fetchone()[0]
            if n:
                out["excl_removals"].append({"tag_id": otid, "name": oname, "items": n})
        out["excl_items"] = con.execute(
            f"SELECT COUNT(DISTINCT it.item_id) FROM item_tags it JOIN temp._bt b ON b.id = it.item_id "
            f"WHERE it.tag_id IN ({qmarks(len(oids))})", oids).fetchone()[0]
    if note:
        out["noted"] = con.execute("SELECT COUNT(*) FROM item_tags it JOIN temp._bt b ON b.id = it.item_id "
                                   "WHERE it.tag_id=? AND it.note IS NOT ?", (tid, note)).fetchone()[0]
    return out


def apply_batch(con, tid: int, op: str, actor: str | None, note: str | None, info: dict) -> dict:
    """Apply op to temp._bt, recording every row change in tag_batch_rows. Returns counts + batch_id (None when
    nothing changed). The caller audits and commits."""
    t = tag_row(con, tid)
    now = time.time()
    cur = con.execute("INSERT INTO tag_batches(at, actor, op, tag_id, tag_name, source, matched, targeted) "
                      "VALUES (?,?,?,?,?,?,?,?)", (now, actor, op, tid, t["name"], json.dumps(info.get("source") or {}),
                                                   info.get("matched", 0), info.get("targeted", 0)))
    bid = cur.lastrowid
    added = removed = excl = noted = 0
    excl_by: dict[str, int] = {}
    if op == "add":
        if note:
            noted = con.execute(
                "INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at, new_note) "
                "SELECT ?, it.tag_id, it.item_id, '~', it.note, it.by_user, it.at, ? FROM item_tags it "
                "JOIN temp._bt b ON b.id = it.item_id WHERE it.tag_id=? AND it.note IS NOT ?",
                (bid, note, tid, note)).rowcount
            con.execute("UPDATE item_tags SET note=? WHERE tag_id=? AND item_id IN "
                        "(SELECT item_id FROM tag_batch_rows WHERE batch_id=? AND change='~')", (note, tid, bid))
        added = con.execute(
            "INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at) "
            "SELECT ?, ?, b.id, '+', ?, ?, ? FROM temp._bt b WHERE NOT EXISTS "
            "(SELECT 1 FROM item_tags it WHERE it.item_id = b.id AND it.tag_id=?)",
            (bid, tid, note, actor, now, tid)).rowcount
        con.execute("INSERT INTO item_tags(item_id, tag_id, note, by_user, at) SELECT item_id, tag_id, note, by_user, at "
                    "FROM tag_batch_rows WHERE batch_id=? AND change='+'", (bid,))
        others = exclusive_others(con, tid)
        if others:
            oids = [o[0] for o in others]
            excl = con.execute(
                f"INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at) "
                f"SELECT ?, it.tag_id, it.item_id, '-', it.note, it.by_user, it.at FROM item_tags it "
                f"JOIN temp._bt b ON b.id = it.item_id WHERE it.tag_id IN ({qmarks(len(oids))})", (bid, *oids)).rowcount
            if excl:
                con.execute("DELETE FROM item_tags WHERE (item_id, tag_id) IN "
                            "(SELECT item_id, tag_id FROM tag_batch_rows WHERE batch_id=? AND change='-')", (bid,))
                names = dict(others)
                for otid, n in con.execute("SELECT tag_id, COUNT(*) FROM tag_batch_rows WHERE batch_id=? AND change='-' "
                                           "GROUP BY tag_id", (bid,)):
                    excl_by[names.get(otid, str(otid))] = n
    elif op == "remove":
        removed = con.execute(
            "INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at) "
            "SELECT ?, it.tag_id, it.item_id, '-', it.note, it.by_user, it.at FROM item_tags it "
            "JOIN temp._bt b ON b.id = it.item_id WHERE it.tag_id=?", (bid, tid)).rowcount
        con.execute("DELETE FROM item_tags WHERE tag_id=? AND item_id IN "
                    "(SELECT item_id FROM tag_batch_rows WHERE batch_id=? AND change='-')", (tid, bid))
    else:
        _bad("op must be add or remove")
    if not (added or removed or excl or noted):
        con.execute("DELETE FROM tag_batches WHERE id=?", (bid,))
        bid = None
    else:
        con.execute("UPDATE tag_batches SET added=?, removed=?, excl_removed=?, noted=? WHERE id=?",
                    (added, removed, excl, noted, bid))
    return {"batch_id": bid, "tag": t, "added": added, "removed": removed, "excl_removed": excl,
            "excl_by_tag": excl_by, "noted": noted, "at": now}


def changed_ids(con, bid: int | None, change: str, limit: int = 1000) -> list[int]:
    if bid is None:
        return []
    return [r[0] for r in con.execute("SELECT item_id FROM tag_batch_rows WHERE batch_id=? AND change=? "
                                      "ORDER BY item_id LIMIT ?", (bid, change, limit))]


def audit_batch(case, actor, res: dict, info: dict, op: str):
    """tag.add / tag.remove audit row for a batch (same transaction)."""
    con = case.db
    if op == "add":
        detail = {"tag_id": res["tag"]["id"], "count": res["added"], "items": changed_ids(con, res["batch_id"], "+")}
        if res["excl_removed"]:
            detail["exclusive_removed"] = res["excl_by_tag"]
        if res["noted"]:
            detail["notes_replaced"] = res["noted"]
    else:
        detail = {"tag_id": res["tag"]["id"], "count": res["removed"], "items": changed_ids(con, res["batch_id"], "-")}
    detail.update({"batch_id": res["batch_id"], "matched": info.get("matched"), "targeted": info.get("targeted"),
                   "source": (info.get("source") or {}).get("kind")})
    case.audit("tag.add" if op == "add" else "tag.remove", actor=actor, target=res["tag"]["name"], detail=detail)


def run(case, tid: int, op: str, actor, *, item_ids=None, search=None, list_spec=None, include_family=False,
        note=None, confirm_count=None, require_confirm: bool = False) -> dict:
    """Build the target, check the cap / confirmation, apply, audit. Used by /tag-items, /untag-items and
    /tag-bulk/apply."""
    con = case.db
    tag_row(con, tid)
    try:
        info = build_target(con, item_ids, search, list_spec, include_family)
        if info["targeted"] > BULK_MAX:
            _bad(f"{info['targeted']:,} items targeted - one bulk tag change is limited to {BULK_MAX:,} items. "
                 f"Narrow the search or split it.")
        if require_confirm and info["targeted"] > CONFIRM_OVER:
            try:
                ok = int(confirm_count) == info["targeted"]
            except (TypeError, ValueError):
                ok = False
            if not ok:
                p = plan(con, tid, op, note)
                raise Conflict(f"Confirmation required: type the number of targeted items ({info['targeted']:,}). "
                               f"The set may have changed since the preview.",
                               preview=_preview_out(con, tid, op, info, p))
        res = apply_batch(con, tid, op, actor, note, info)
        audit_batch(case, actor, res, info, op)
    finally:
        drop_target(con)
    return {**res, "matched": info["matched"], "targeted": info["targeted"], "family_added": info["family_added"],
            **({"list": info["list"]} if "list" in info else {})}


def _preview_out(con, tid, op, info, p) -> dict:
    return {"tag": tag_row(con, tid), "group": group_of(con, tid), "op": op, "matched": info["matched"],
            "family_added": info["family_added"], "targeted": info["targeted"], **p,
            "cap": BULK_MAX, "over_cap": info["targeted"] > BULK_MAX, "confirm_over": CONFIRM_OVER,
            "confirm_required": info["targeted"] > CONFIRM_OVER, **({"list": info["list"]} if "list" in info else {})}


def _op(body: dict) -> str:
    op = str(body.get("op") or "add")
    if op not in ("add", "remove"):
        _bad("op must be add or remove")
    return op


def _tid(body: dict) -> int:
    if body.get("tag_id") is None:
        _bad("tag_id is required")
    try:
        return int(body["tag_id"])
    except (TypeError, ValueError):
        _bad("tag_id must be a number")


def _has_target(body: dict):
    if not (body.get("item_ids") or isinstance(body.get("search"), dict) or isinstance(body.get("list"), dict)):
        _bad("Give item_ids, search or list")


@router.post("/cases/{c}/tag-bulk/preview")
def preview(c: str, request: Request, body: dict = Body(...)):
    tid, op = _tid(body), _op(body)
    _has_target(body)
    with state_of(request).ro(c) as case:
        con = case.db
        tag_row(con, tid)
        try:
            info = build_target(con, body.get("item_ids"), body.get("search"), body.get("list"),
                                bool(body.get("include_family")))
            p = plan(con, tid, op, body.get("note"))
            return _preview_out(con, tid, op, info, p)
        finally:
            drop_target(con)


@router.post("/cases/{c}/tag-bulk/apply")
def apply(c: str, request: Request, body: dict = Body(...)):
    tid, op = _tid(body), _op(body)
    _has_target(body)
    try:
        with state_of(request).rw(c) as case:
            r = run(case, tid, op, actor_of(request), item_ids=body.get("item_ids"), search=body.get("search"),
                    list_spec=body.get("list"), include_family=bool(body.get("include_family")),
                    note=body.get("note") if op == "add" else None, confirm_count=body.get("confirm_count"),
                    require_confirm=True)
    except Conflict as e:
        return e.response()
    r.pop("at", None)
    return r


@router.post("/cases/{c}/tag-bulk/resolve-list")
def resolve(c: str, request: Request, body: dict = Body(...)):
    text, kind = _list_body(body)
    entries = parse_list(text, kind)
    with state_of(request).ro(c) as case:
        ids, entries = resolve_list(case.db, entries)
    return list_summary(entries, ids)


@router.post("/cases/{c}/tag-bulk/resolve-list.csv")
def resolve_csv(c: str, request: Request, body: dict = Body(...)):
    text, kind = _list_body(body)
    entries = parse_list(text, kind)
    with state_of(request).ro(c) as case:
        _ids, entries = resolve_list(case.db, entries)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["value", "kind", "reason"])
    for e in entries:
        if not e["item_ids"]:
            w.writerow([_csv_safe(e["value"]), e["kind"], e.get("reason") or ""])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="unmatched.csv"'})


def _csv_safe(v: str) -> str:
    """Neutralise spreadsheet formula injection in exported values."""
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


# --------------------------------------------------------------------------------------------- history
def _batch_out(r) -> dict:
    (bid, at, actor, op, tag_id, tag_name, source, matched, targeted, added, removed, excl, noted, undo_of,
     undone_at, undone_by, undo_batch) = r
    try:
        src = json.loads(source) if source else {}
    except ValueError:
        src = {}
    return {"id": bid, "at": iso(at), "actor": actor, "op": op, "tag_id": tag_id, "tag_name": tag_name,
            "source": src, "matched": matched, "targeted": targeted, "added": added, "removed": removed,
            "excl_removed": excl, "noted": noted, "undo_of": undo_of, "undone_at": iso(undone_at),
            "undone_by": undone_by, "undo_batch": undo_batch,
            "undoable": op in ("add", "remove") and undone_at is None}


_BCOLS = ("id, at, actor, op, tag_id, tag_name, source, matched, targeted, added, removed, excl_removed, noted, "
          "undo_of, undone_at, undone_by, undo_batch")


@router.get("/cases/{c}/tag-batches")
def batches(c: str, request: Request, limit: int = 30, tag_id: int | None = None):
    limit = max(1, min(500, int(limit)))
    with state_of(request).ro(c) as case:
        where, params = ("WHERE tag_id=?", [tag_id]) if tag_id is not None else ("", [])
        rows = case.db.execute(f"SELECT {_BCOLS} FROM tag_batches {where} ORDER BY id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        total = case.db.execute(f"SELECT COUNT(*) FROM tag_batches {where}", params).fetchone()[0]
    return {"total": total, "batches": [_batch_out(r) for r in rows]}


def _get_batch(con, bid: int) -> dict:
    r = con.execute(f"SELECT {_BCOLS} FROM tag_batches WHERE id=?", (bid,)).fetchone()
    if r is None:
        _bad(f"Tag batch not found: {bid}", 404)
    return _batch_out(r)


@router.get("/cases/{c}/tag-batches/{bid}")
def batch(c: str, bid: int, request: Request):
    with state_of(request).ro(c) as case:
        out = _get_batch(case.db, bid)
        out["rows"] = {ch: n for ch, n in case.db.execute(
            "SELECT change, COUNT(*) FROM tag_batch_rows WHERE batch_id=? GROUP BY change", (bid,))}
        out["check"] = undo_check(case.db, bid)
    return out


def undo_check(con, bid: int) -> dict:
    """How many of the batch's rows no longer have the state the batch left them in."""
    plus = con.execute(
        "SELECT COUNT(*) FROM tag_batch_rows r WHERE r.batch_id=? AND r.change='+' AND NOT EXISTS "
        "(SELECT 1 FROM item_tags it WHERE it.item_id = r.item_id AND it.tag_id = r.tag_id AND it.at = r.at "
        "AND it.by_user IS r.by_user AND it.note IS r.note)", (bid,)).fetchone()[0]
    minus = con.execute(
        "SELECT COUNT(*) FROM tag_batch_rows r WHERE r.batch_id=? AND r.change='-' AND (EXISTS "
        "(SELECT 1 FROM item_tags it WHERE it.item_id = r.item_id AND it.tag_id = r.tag_id) "
        "OR NOT EXISTS (SELECT 1 FROM items i WHERE i.id = r.item_id))", (bid,)).fetchone()[0]
    tilde = con.execute(
        "SELECT COUNT(*) FROM tag_batch_rows r WHERE r.batch_id=? AND r.change='~' AND NOT EXISTS "
        "(SELECT 1 FROM item_tags it WHERE it.item_id = r.item_id AND it.tag_id = r.tag_id "
        "AND it.note IS r.new_note)", (bid,)).fetchone()[0]
    missing_tags = [r[0] for r in con.execute(
        "SELECT DISTINCT r.tag_id FROM tag_batch_rows r WHERE r.batch_id=? AND NOT EXISTS "
        "(SELECT 1 FROM tags t WHERE t.id = r.tag_id)", (bid,))]
    total = con.execute("SELECT COUNT(*) FROM tag_batch_rows WHERE batch_id=?", (bid,)).fetchone()[0]
    return {"rows": total, "conflicts": plus + minus + tilde, "changed_added": plus, "changed_removed": minus,
            "changed_notes": tilde, "deleted_tags": missing_tags}


@router.post("/cases/{c}/tag-batches/{bid}/undo")
def undo(c: str, bid: int, request: Request, body: dict | None = Body(None)):
    try:
        return _undo(c, bid, request, body or {})
    except Conflict as e:
        return e.response()


def _undo(c: str, bid: int, request: Request, body: dict):
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        b = _get_batch(con, bid)
        if b["op"] == "undo":
            _bad("An undo cannot itself be undone - tag or untag the items again instead", 409)
        if b["undone_at"]:
            _bad(f"Batch {bid} was already undone ({b['undone_at']} by {b['undone_by'] or 'unknown'})", 409)
        chk = undo_check(con, bid)
        if chk["deleted_tags"]:
            raise Conflict("A tag changed by this batch has since been deleted - it cannot be undone.", check=chk)
        if chk["conflicts"]:
            raise Conflict(f"Cannot undo: {chk['conflicts']:,} of the {chk['rows']:,} tag changes in this batch were "
                           f"changed again afterwards. Nothing was changed.", check=chk)
        if body.get("dry_run"):
            return {"ok": True, "dry_run": True, "check": chk, "batch": b}
        now = time.time()
        nid = con.execute("INSERT INTO tag_batches(at, actor, op, tag_id, tag_name, source, undo_of) "
                          "VALUES (?,?,?,?,?,?,?)", (now, actor, "undo", b["tag_id"], b["tag_name"],
                                                     json.dumps({"kind": "undo", "batch_id": bid}), bid)).lastrowid
        # '+' -> delete (recorded as '-' with the row as it was), '-' -> re-insert exactly, '~' -> old note back
        removed = con.execute("INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at) "
                              "SELECT ?, tag_id, item_id, '-', note, by_user, at FROM tag_batch_rows "
                              "WHERE batch_id=? AND change='+'", (nid, bid)).rowcount
        con.execute("DELETE FROM item_tags WHERE (item_id, tag_id) IN "
                    "(SELECT item_id, tag_id FROM tag_batch_rows WHERE batch_id=? AND change='+')", (bid,))
        restored = con.execute("INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at) "
                               "SELECT ?, tag_id, item_id, '+', note, by_user, at FROM tag_batch_rows "
                               "WHERE batch_id=? AND change='-'", (nid, bid)).rowcount
        con.execute("INSERT INTO item_tags(item_id, tag_id, note, by_user, at) SELECT item_id, tag_id, note, by_user, "
                    "at FROM tag_batch_rows WHERE batch_id=? AND change='-'", (bid,))
        notes = con.execute("INSERT INTO tag_batch_rows(batch_id, tag_id, item_id, change, note, by_user, at, new_note) "
                            "SELECT ?, tag_id, item_id, '~', new_note, by_user, at, note FROM tag_batch_rows "
                            "WHERE batch_id=? AND change='~'", (nid, bid)).rowcount
        if notes:
            con.execute("UPDATE item_tags SET note = (SELECT r.note FROM tag_batch_rows r WHERE r.batch_id=? AND "
                        "r.change='~' AND r.tag_id = item_tags.tag_id AND r.item_id = item_tags.item_id) "
                        "WHERE (item_id, tag_id) IN (SELECT item_id, tag_id FROM tag_batch_rows WHERE batch_id=? "
                        "AND change='~')", (bid, bid))
        con.execute("UPDATE tag_batches SET added=?, removed=?, noted=?, targeted=? WHERE id=?",
                    (restored, removed, notes, restored + removed + notes, nid))
        con.execute("UPDATE tag_batches SET undone_at=?, undone_by=?, undo_batch=? WHERE id=?", (now, actor, nid, bid))
        case.audit("tag.undo", actor=actor, target=b["tag_name"],
                   detail={"batch_id": nid, "undo_of": bid, "removed": removed, "restored": restored,
                           "notes_restored": notes, "items_removed": changed_ids(con, nid, "-"),
                           "items_restored": changed_ids(con, nid, "+")})
        out = _get_batch(con, nid)
    return {"ok": True, "batch": out}


# ------------------------------------------------------------------------------------------- tag groups
def _groups(con) -> list[dict]:
    gs = {r[0]: {"id": r[0], "name": r[1], "exclusive": bool(r[2]), "created_at": iso(r[3]), "created_by": r[4],
                 "tag_ids": [], "conflicts": 0}
          for r in con.execute("SELECT id, name, exclusive, created_at, created_by FROM tag_groups "
                               "ORDER BY name COLLATE NOCASE")}
    for tid, gid in con.execute("SELECT m.tag_id, m.group_id FROM tag_group_members m JOIN tags t ON t.id = m.tag_id "
                                "ORDER BY t.name COLLATE NOCASE"):
        if gid in gs:
            gs[gid]["tag_ids"].append(tid)
    for g in gs.values():
        if g["exclusive"] and len(g["tag_ids"]) > 1:
            g["conflicts"] = _group_conflicts(con, g["id"])
    return list(gs.values())


def _group_conflicts(con, gid: int) -> int:
    """Items that already carry more than one tag of the group (left as they are; shown so they can be fixed)."""
    return con.execute("SELECT COUNT(*) FROM (SELECT it.item_id FROM item_tags it JOIN tag_group_members m "
                       "ON m.tag_id = it.tag_id WHERE m.group_id=? GROUP BY it.item_id HAVING COUNT(*) > 1)",
                       (gid,)).fetchone()[0]


def _group(con, gid: int) -> dict:
    for g in _groups(con):
        if g["id"] == gid:
            return g
    _bad(f"Tag group not found: {gid}", 404)


def _set_members(con, gid: int, tag_ids) -> list[int]:
    ids = sorted(set(int_list(tag_ids)))
    for t in ids:
        tag_row(con, t)
    con.execute("DELETE FROM tag_group_members WHERE group_id=?", (gid,))
    con.executemany("INSERT OR REPLACE INTO tag_group_members(tag_id, group_id) VALUES (?,?)", [(t, gid) for t in ids])
    return ids


@router.get("/cases/{c}/tag-groups")
def get_groups(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return _groups(case.db)


@router.post("/cases/{c}/tag-groups")
def create_group(c: str, request: Request, body: dict = Body(...)):
    name = str(body.get("name") or "").strip()
    if not name:
        _bad("name is required")
    if len(name) > 200:
        _bad("name is too long")
    with state_of(request).rw(c) as case:
        con = case.db
        if con.execute("SELECT 1 FROM tag_groups WHERE name=?", (name,)).fetchone():
            _bad(f"A tag group named “{name}” already exists", 409)
        gid = con.execute("INSERT INTO tag_groups(name, exclusive, created_at, created_by) VALUES (?,?,?,?)",
                          (name, int(bool(body.get("exclusive"))), time.time(), actor_of(request))).lastrowid
        members = _set_members(con, gid, body.get("tag_ids")) if body.get("tag_ids") is not None else []
        case.audit("tag.group.create", actor=actor_of(request), target=name,
                   detail={"group_id": gid, "exclusive": bool(body.get("exclusive")), "tag_ids": members})
        return _group(con, gid)


@router.put("/cases/{c}/tag-groups/{gid}")
def update_group(c: str, gid: int, request: Request, body: dict = Body(...)):
    with state_of(request).rw(c) as case:
        con = case.db
        old = _group(con, gid)
        changes = {}
        if body.get("name") is not None:
            name = str(body["name"]).strip()
            if not name:
                _bad("name is required")
            if con.execute("SELECT 1 FROM tag_groups WHERE name=? AND id<>?", (name, gid)).fetchone():
                _bad(f"A tag group named “{name}” already exists", 409)
            con.execute("UPDATE tag_groups SET name=? WHERE id=?", (name, gid))
            changes["name"] = [old["name"], name]
        if body.get("exclusive") is not None:
            con.execute("UPDATE tag_groups SET exclusive=? WHERE id=?", (int(bool(body["exclusive"])), gid))
            changes["exclusive"] = [old["exclusive"], bool(body["exclusive"])]
        if body.get("tag_ids") is not None:
            changes["tag_ids"] = [old["tag_ids"], _set_members(con, gid, body["tag_ids"])]
        g = _group(con, gid)
        case.audit("tag.group.update", actor=actor_of(request), target=g["name"],
                   detail={"group_id": gid, "changes": changes, "existing_conflicts": g["conflicts"]})
        return g


@router.delete("/cases/{c}/tag-groups/{gid}")
def delete_group(c: str, gid: int, request: Request):
    with state_of(request).rw(c) as case:
        g = _group(case.db, gid)
        case.db.execute("DELETE FROM tag_group_members WHERE group_id=?", (gid,))
        case.db.execute("DELETE FROM tag_groups WHERE id=?", (gid,))
        case.audit("tag.group.delete", actor=actor_of(request), target=g["name"],
                   detail={"group_id": gid, "tag_ids": g["tag_ids"]})
        return {"ok": True}


@router.put("/cases/{c}/tags/{tid}/group")
def set_tag_group(c: str, tid: int, request: Request, body: dict = Body(...)):
    gid = body.get("group_id")
    with state_of(request).rw(c) as case:
        con = case.db
        t = tag_row(con, tid)
        old = group_of(con, tid)
        if gid is None:
            con.execute("DELETE FROM tag_group_members WHERE tag_id=?", (tid,))
        else:
            g = _group(con, int(gid))
            con.execute("INSERT OR REPLACE INTO tag_group_members(tag_id, group_id) VALUES (?,?)", (tid, g["id"]))
        case.audit("tag.group.member", actor=actor_of(request), target=t["name"],
                   detail={"tag_id": tid, "from": old and old["id"], "to": None if gid is None else int(gid)})
        return {"tag_id": tid, "group": group_of(con, tid)}
