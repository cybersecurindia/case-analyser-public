"""Findings — examiner bookmarks organised in folders (docs/FEATURES_B1.md §1).

Endpoints (all under /api/cases/{c}; actor = header X-Examiner; every write is audited in the same transaction):

  GET    /findings/folders                     tree order (depth-first; siblings by position, id)
  POST   /findings/folders                     {name, parent_id?, description?}            finding.folder.create
  PUT    /findings/folders/{id}                {name?, description?, parent_id?, position?} finding.folder.update
  DELETE /findings/folders/{id}                folder + sub-folders; their findings -> Unfiled  finding.folder.delete
  GET    /findings?folder_id=&significance=&q=&page=&page_size=   folder_id=unfiled for Unfiled
  POST   /findings                             see docs                                    finding.create
  POST   /findings/reorder                     {folder_id, ids}                            finding.reorder
  GET    /findings/{id}
  PUT    /findings/{id}                        {title?, comment?, significance?, folder_id?, position?}  finding.update
  DELETE /findings/{id}                                                                   finding.delete
  POST   /findings/{id}/links                  {item_id?|artifact_id?|entity_id?, kind?: 'related', label?}
                                                                                           finding.link.add
  PUT    /findings/{id}/links/{lid}            {included}                                  finding.link.update
  DELETE /findings/{id}/links/{lid}            examiner links only (auto links: exclude)  finding.link.delete
  POST   /findings/{id}/refresh-links          recompute auto links, keep examiner links   finding.links.refresh
  GET    /items/{id}/findings                  findings that target or link the item

Positions are 0-based indexes inside a folder (or inside Unfiled). Item data is never modified.
Report builder entry point: load_report_findings(con, folder_ids=None).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.items import summaries
from analyser.api.routes.items import TEXT_CAP
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_VERSION

from .linking import KIND_ORDER, chat_line, compute_auto_links, describe, link_key, type_label

router = APIRouter()

SIGNIFICANCE = ("key", "supporting", "review")
TARGET_KINDS = ("item", "artifact", "entity", "excerpt")
TITLE_MAX = 500
COMMENT_MAX = 100_000
FOLDER_NAME_MAX = 200
DESCRIPTION_MAX = 10_000
LABEL_MAX = 500
TEXT_EXCERPT_MAX = 1024 * 1024        # UTF-16 code units
CHAT_EXCERPT_MAX = 500                # messages
HEX_EXCERPT_MAX = 1024 * 1024         # bytes
HEX_PREVIEW = 256                     # bytes kept as hex preview
TITLE_FROM_EXCERPT = 80
UNFILED = ("unfiled", "null", "none")
_KIND_SQL = "CASE l.kind " + " ".join(f"WHEN '{k}' THEN {i}" for i, k in enumerate(KIND_ORDER)) + " ELSE 99 END"


# ======================================================================== validation helpers
def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _as_int(v, name: str) -> int:
    if isinstance(v, bool) or v is None:
        _bad(f"{name} must be an integer, got {json.dumps(v)}")
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    _bad(f"{name} must be an integer, got {json.dumps(v) if isinstance(v, (str, float, list, dict)) else repr(v)}")


def _opt_id(body: dict, key: str, name: str | None = None) -> int | None:
    v = body.get(key)
    return None if v is None else _as_int(v, name or key)


def _text(v, name: str, maxlen: int, allow_empty: bool = True) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        _bad(f"{name} must be a string")
    if len(v) > maxlen:
        _bad(f"{name} is too long ({len(v)} characters, maximum {maxlen})")
    if not allow_empty and not v.strip():
        _bad(f"{name} must not be empty")
    return v


def _significance(v) -> str:
    if v not in SIGNIFICANCE:
        _bad(f"significance must be one of {', '.join(SIGNIFICANCE)}; got {json.dumps(v)}")
    return v


def _body_dict(body, name: str = "body") -> dict:
    if not isinstance(body, dict):
        _bad(f"{name} must be a JSON object")
    return body


def _begin(case):
    """Short write transaction; take the write lock up front (no deferred-upgrade SQLITE_BUSY with the ingest
    process or the audit writer; busy_timeout applies)."""
    case.db.execute("BEGIN IMMEDIATE")


@contextmanager
def snapshot(con):
    """One consistent read snapshot (WAL) for a sequence of reads, e.g. while the ingest process commits.
    No-op if the connection already has an open transaction."""
    if con.in_transaction:
        yield con
        return
    con.execute("BEGIN")
    try:
        yield con
    finally:
        if con.in_transaction:
            con.rollback()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_SEQ_TABLES = ("finding_folders", "findings", "finding_links")


def alloc_ids(con, table: str, n: int = 1) -> int:
    """Reserve n new ids for `table` (call inside the write transaction); returns the first. Ids are never reused,
    even after deletions (the tables have no AUTOINCREMENT), so an id in the audit log always names one object.
    High-water marks are kept in case_info ('seq.<table>')."""
    if table not in _SEQ_TABLES:
        raise ValueError(table)
    key = f"seq.{table}"
    r = con.execute("SELECT value FROM case_info WHERE key=?", (key,)).fetchone()
    hw = int(r[0]) if r and str(r[0] or "").isdigit() else 0
    first = max(hw, con.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]) + 1
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES (?, ?)", (key, str(first + n - 1)))
    return first


# ======================================================================== shapes
def _folder_rows(con) -> list[dict]:
    """Folders in tree order with depth and path: [{id, parent_id, name, description, position, count, depth, path}]."""
    rows = con.execute("SELECT id, parent_id, name, description, position FROM finding_folders").fetchall()
    counts = {r[0]: r[1] for r in con.execute(
        "SELECT folder_id, COUNT(*) FROM findings WHERE folder_id IS NOT NULL GROUP BY folder_id")}
    ids = {r[0] for r in rows}
    kids: dict = {}
    for r in rows:
        parent = r[1] if r[1] in ids else None
        kids.setdefault(parent, []).append(r)
    for v in kids.values():
        v.sort(key=lambda r: (r[4], r[0]))
    out, seen = [], set()

    def walk(parent, depth, path):
        for r in kids.get(parent, []):
            if r[0] in seen:
                continue
            seen.add(r[0])
            p = path + [r[2]]
            out.append({"id": r[0], "parent_id": r[1], "name": r[2], "description": r[3], "position": r[4],
                        "count": counts.get(r[0], 0), "depth": depth, "path": " / ".join(p)})
            walk(r[0], depth + 1, p)

    walk(None, 0, [])
    return out


def _folder_public(f: dict) -> dict:
    return {k: f[k] for k in ("id", "parent_id", "name", "description", "position", "count")}


def _finding_base(r) -> dict:
    return {"id": r["id"], "folder_id": r["folder_id"], "position": r["position"], "title": r["title"],
            "comment": r["comment"], "significance": r["significance"], "target_kind": r["target_kind"],
            "item_id": r["item_id"], "artifact_id": r["artifact_id"], "entity_id": r["entity_id"],
            "excerpt": jloads(r["excerpt"], None), "provenance": jloads(r["provenance"], {}) or {},
            "created_at": iso(r["created_at"]), "created_by": r["created_by"], "updated_at": iso(r["updated_at"]),
            "updated_by": r["updated_by"]}


def _artifacts(con, ids) -> dict[int, dict]:
    out = {}
    for part in chunks(sorted({i for i in ids if i is not None})):
        for r in con.execute(
                f"SELECT a.id, a.item_id, i.name, a.type, a.category, a.ts, a.title, a.data, a.locator "
                f"FROM artifacts a LEFT JOIN items i ON i.id = a.item_id WHERE a.id IN ({qmarks(len(part))})", part):
            out[r[0]] = {"id": r[0], "item_id": r[1], "item_name": r[2], "type": r[3], "category": r[4],
                         "ts": iso(r[5]), "title": r[6], "data": jloads(r[7], {}), "locator": r[8]}
    return out


def _entities(con, ids) -> dict[int, dict]:
    out = {}
    for part in chunks(sorted({i for i in ids if i is not None})):
        qm = qmarks(len(part))
        stats = {r[0]: (r[1], r[2]) for r in con.execute(
            f"SELECT entity_id, COUNT(*), COALESCE(SUM(count), 0) FROM entity_hits WHERE entity_id IN ({qm}) "
            f"GROUP BY entity_id", part)}
        for r in con.execute(f"SELECT id, type, value, display FROM entities WHERE id IN ({qm})", part):
            n, h = stats.get(r[0], (0, 0))
            out[r[0]] = {"id": r[0], "type": r[1], "value": r[2], "display": r[3] or r[2], "items": n, "hits": h}
    return out


def _resolve(con, objs: list[dict]):
    """Attach item / artifact / entity (ItemSummary / Artifact / Entity) to findings or links, batched."""
    items = {s["id"]: s for s in summaries(con, sorted({o["item_id"] for o in objs if o.get("item_id")}))}
    arts = _artifacts(con, [o.get("artifact_id") for o in objs])
    ents = _entities(con, [o.get("entity_id") for o in objs])
    for o in objs:
        if o.get("item_id") is not None and o["item_id"] in items:
            o["item"] = items[o["item_id"]]
        if o.get("artifact_id") is not None and o["artifact_id"] in arts:
            o["artifact"] = arts[o["artifact_id"]]
        if o.get("entity_id") is not None and o["entity_id"] in ents:
            o["entity"] = ents[o["entity_id"]]


def _link_rows(con, finding_ids: list[int], included_only: bool = False) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    inc = " AND l.included = 1" if included_only else ""
    for part in chunks(finding_ids):
        for r in con.execute(
                f"SELECT l.id, l.finding_id, l.kind, l.item_id, l.artifact_id, l.entity_id, l.label, l.source, "
                f"l.included FROM finding_links l WHERE l.finding_id IN ({qmarks(len(part))}){inc} "
                f"ORDER BY l.finding_id, l.source = 'examiner', {_KIND_SQL}, l.id", part):
            out.setdefault(r[1], []).append(
                {"id": r[0], "kind": r[2], "item_id": r[3], "artifact_id": r[4], "entity_id": r[5], "label": r[6],
                 "source": r[7], "included": bool(r[8])})
    return out


def _link_counts(con, finding_ids: list[int]) -> dict[int, int]:
    out = {}
    for part in chunks(finding_ids):
        for fid, n in con.execute(f"SELECT finding_id, COUNT(*) FROM finding_links WHERE finding_id IN "
                                  f"({qmarks(len(part))}) GROUP BY finding_id", part):
            out[fid] = n
    return out


def _findings_full(con, rows, with_links: bool = True, included_only: bool = False) -> list[dict]:
    fs = [_finding_base(r) for r in rows]
    if not fs:
        return fs
    ids = [f["id"] for f in fs]
    if with_links:
        links = _link_rows(con, ids, included_only)
        all_links = []
        for f in fs:
            f["links"] = links.get(f["id"], [])
            all_links += f["links"]
        _resolve(con, fs + all_links)
    else:
        counts = _link_counts(con, ids)
        by_kind: dict[int, dict[str, int]] = {}
        for part in chunks(ids):
            for fid, kind, n in con.execute(
                    f"SELECT finding_id, kind, COUNT(*) FROM finding_links WHERE finding_id IN "
                    f"({qmarks(len(part))}) GROUP BY finding_id, kind", part):
                by_kind.setdefault(fid, {})[kind] = n
        for f in fs:
            f["link_count"] = counts.get(f["id"], 0)
            f["link_counts"] = by_kind.get(f["id"], {})
        _resolve(con, fs)
    return fs


def _finding_row(con, fid: int):
    r = con.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
    if r is None:
        _bad(f"Finding not found: {fid}", 404)
    return r


def get_finding(con, fid: int) -> dict:
    return _findings_full(con, [_finding_row(con, fid)])[0]


def _audit_link(link) -> dict:
    """Compact, self-describing link record for audit details (link = sqlite3.Row or dict)."""
    keys = set(link.keys())
    d = {k: link[k] for k in ("kind", "item_id", "artifact_id", "entity_id", "label")}
    if "source" in keys:
        d["source"] = link["source"]
    if "included" in keys:
        d["included"] = bool(link["included"])
    return d


# ======================================================================== provenance / excerpts
def _item(con, iid: int):
    r = con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if r is None:
        _bad(f"Item not found: {iid}", 404)
    return r


def provenance(con, it, now: float, *, artifact=None, excerpt: dict | None = None, locator: str | None = None) -> dict:
    """Provenance snapshot of an item-based target at bookmark time (docs/FEATURES_B1.md §1)."""
    ev = con.execute("SELECT id, label, source_root, manifest_sha256 FROM evidence WHERE id=?",
                     (it["evidence_id"],)).fetchone()
    cust = con.execute("SELECT name FROM custodians WHERE id=?", (it["custodian_id"],)).fetchone() \
        if it["custodian_id"] is not None else None
    times = {"mtime": iso(it["mtime"]), "ctime": iso(it["ctime"]), "atime": iso(it["atime"]),
             "doc_time": iso(it["doc_time"])}
    em = con.execute("SELECT sent_at FROM emails WHERE item_id=?", (it["id"],)).fetchone()
    if em is not None:
        times["sent_at"] = iso(em[0])
    p = {"item_id": it["id"], "vpath": it["vpath"], "name": it["name"], "size": it["size"], "md5": it["md5"],
         "sha1": it["sha1"], "sha256": it["sha256"], "mime": it["mime"], "category": it["category"],
         "evidence": {"id": ev[0], "label": ev[1], "source_root": ev[2], "manifest_sha256": ev[3]} if ev else None,
         "custodian": cust[0] if cust else None, "times": times}
    if locator is not None:
        p["locator"] = locator
    if artifact is not None:
        p["artifact"] = {"type": artifact["type"], "locator": artifact["locator"], "ts": iso(artifact["ts"])}
    if excerpt is not None:
        p["excerpt_sha256"] = excerpt["sha256"]
    p["captured_at"] = iso(now)
    p["tool_version"] = TOOL_VERSION
    return p


def _collapse(s: str) -> str:
    return " ".join((s or "").split())


def _title_from(s: str) -> str:
    s = _collapse(s)
    return s if len(s) <= TITLE_FROM_EXCERPT else s[:TITLE_FROM_EXCERPT] + "…"


def _excerpt_text(con, it, ex: dict) -> tuple[dict, str, str]:
    start, end = _as_int(ex.get("start"), "excerpt.start"), _as_int(ex.get("end"), "excerpt.end")
    if start < 0 or end <= start:
        _bad(f"excerpt.start must be >= 0 and excerpt.end greater than excerpt.start (got {start}..{end})")
    if end - start > TEXT_EXCERPT_MAX:
        _bad(f"Text excerpt too long ({end - start} UTF-16 code units, maximum {TEXT_EXCERPT_MAX})")
    r = con.execute("SELECT content FROM fts_items WHERE rowid=?", (it["id"],)).fetchone()
    text = ((r[0] if r else None) or "")[:TEXT_CAP]          # exactly what GET /items/{id}/text serves
    if not text:
        _bad(f"Item {it['id']} has no indexed text")
    u16 = text.encode("utf-16-le", "surrogatepass")
    n = len(u16) // 2
    if end > n:
        _bad(f"excerpt.end ({end}) is beyond the end of the item's indexed text ({n} UTF-16 code units)")
    try:
        piece = u16[2 * start: 2 * end].decode("utf-16-le")
    except UnicodeDecodeError:
        _bad("excerpt boundaries split a UTF-16 surrogate pair; adjust start/end to whole characters")
    stored = {"type": "text", "start": start, "end": end, "text": piece, "sha256": _sha(piece.encode("utf-8")),
              "source_text_sha256": _sha(text.encode("utf-8", "surrogatepass"))}
    locator = f"indexed text, UTF-16 offsets {start}–{end} (end exclusive)"
    return stored, locator, _title_from(piece) or it["name"]


def _excerpt_chat(con, it, ex: dict) -> tuple[dict, str, str]:
    ids = ex.get("artifact_ids")
    if not isinstance(ids, list) or not ids:
        _bad("excerpt.artifact_ids must be a non-empty array of chat message artifact ids")
    ids = [_as_int(x, "excerpt.artifact_ids[]") for x in ids]
    if len(set(ids)) != len(ids):
        _bad("excerpt.artifact_ids contains duplicates")
    if len(ids) > CHAT_EXCERPT_MAX:
        _bad(f"Chat excerpt too long ({len(ids)} messages, maximum {CHAT_EXCERPT_MAX})")
    rows = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT id, item_id, type, ts, data, locator, json_extract(data, '$.chat') AS chat "
                             f"FROM artifacts WHERE id IN ({qmarks(len(part))})", part):
            rows[r["id"]] = r
    for a in ids:
        r = rows.get(a)
        if r is None:
            _bad(f"Artifact not found: {a}", 404)
        if r["item_id"] != it["id"]:
            _bad(f"Artifact {a} belongs to item {r['item_id']}, not to item {it['id']}")
        if r["type"] != "chat.message":
            _bad(f"Artifact {a} is a '{r['type']}' record, not a chat message")
    chats = {rows[a]["chat"] for a in ids}
    if len(chats) != 1:
        _bad("A chat excerpt must contain messages of one conversation (same chat)")
    chat = chats.pop()
    msgs = sorted((rows[a] for a in ids), key=lambda r: (r["ts"] is None, r["ts"] or 0, r["id"]))
    if len(msgs) > 1:
        key = "(ts IS NULL, COALESCE(ts, 0), id)"
        f, la = msgs[0], msgs[-1]
        between = con.execute(
            f"SELECT id FROM artifacts WHERE item_id = ? AND type = 'chat.message' "
            f"AND json_extract(data, '$.chat') IS ? AND {key} > (?, ?, ?) AND {key} < (?, ?, ?) "
            f"ORDER BY ts IS NULL, COALESCE(ts, 0), id",
            (it["id"], chat, int(f["ts"] is None), f["ts"] or 0, f["id"], int(la["ts"] is None), la["ts"] or 0,
             la["id"])).fetchall()
        missing = [r[0] for r in between if r[0] not in rows]
        if missing:
            _bad(f"A chat excerpt must be contiguous: {len(missing)} message(s) of this conversation lie between the "
                 f"selected messages (first missing artifact id: {missing[0]})")
    lines, messages = [], []
    for r in msgs:
        d = jloads(r["data"], {}) or {}
        if not isinstance(d, dict):
            d = {}
        text = d.get("text")
        if text is None:
            text = d.get("body") or ""
        lines.append(chat_line(r["ts"], d.get("sender"), str(text)))
        messages.append({"artifact_id": r["id"], "ts": iso(r["ts"]), "sender": d.get("sender"), "text": str(text),
                         "locator": r["locator"]})
    text = "\n".join(lines)
    stored = {"type": "chat", "artifact_ids": [r["id"] for r in msgs], "chat": chat, "text": text,
              "sha256": _sha(text.encode("utf-8")), "messages": messages}
    first_loc, last_loc = msgs[0]["locator"], msgs[-1]["locator"]
    span = first_loc if len(msgs) == 1 else f"{first_loc} … {last_loc}"
    locator = (f"chat “{chat}”, {len(msgs)} message(s): artifact ids "
               f"{', '.join(str(r['id']) for r in msgs)}" + (f" (source {span})" if first_loc else ""))
    return stored, locator, _title_from(text) or it["name"]


def _excerpt_hex(case, it, ex: dict) -> tuple[dict, str, str]:
    off, length = _as_int(ex.get("offset"), "excerpt.offset"), _as_int(ex.get("length"), "excerpt.length")
    if off < 0:
        _bad("excerpt.offset must be >= 0")
    if length < 1 or length > HEX_EXCERPT_MAX:
        _bad(f"excerpt.length must be between 1 and {HEX_EXCERPT_MAX} bytes (got {length})")
    if it["is_dir"]:
        _bad("Folders have no native content")
    sha = it["sha256"]
    if not (it["stored"] and sha and case.cas.has(sha)):
        _bad(f"The native content of item {it['id']} is not stored in the case store; hex excerpts are taken from "
             f"the stored native only", 409)
    size = case.cas.size(sha)
    if off + length > size:
        _bad(f"Byte range {off}..{off + length - 1} is beyond the end of the native ({size} bytes)")
    data = case.cas.read(sha, off, off + length)
    if len(data) != length:
        _bad(f"Could not read {length} bytes at offset {off} from the case store (got {len(data)})", 500)
    stored = {"type": "hex", "offset": off, "length": length, "sha256": _sha(data),
              "preview_hex": data[:HEX_PREVIEW].hex()}
    locator = f"native bytes {off}–{off + length - 1} (offset 0x{off:X}, {length} bytes)"
    return stored, locator, f"{it['name']} — {length} bytes at offset 0x{off:X}"


def _resolve_target(case, target, now: float) -> dict:
    """Validate a POST /findings target and build the stored fields (no writes)."""
    con = case.db
    target = _body_dict(target, "target")
    kind = target.get("kind")
    if kind not in TARGET_KINDS:
        _bad(f"target.kind must be one of {', '.join(TARGET_KINDS)}; got {json.dumps(kind)}")
    out = {"target_kind": kind, "item_id": None, "artifact_id": None, "entity_id": None, "excerpt": None}
    if kind == "item":
        it = _item(con, _as_int(target.get("item_id"), "target.item_id"))
        out.update(item_id=it["id"], provenance=provenance(con, it, now), title=it["name"])
    elif kind == "artifact":
        aid = _as_int(target.get("artifact_id"), "target.artifact_id")
        a = con.execute("SELECT id, item_id, type, ts, title, locator FROM artifacts WHERE id=?", (aid,)).fetchone()
        if a is None:
            _bad(f"Artifact not found: {aid}", 404)
        it = _item(con, a["item_id"])
        out.update(item_id=it["id"], artifact_id=aid,
                   provenance=provenance(con, it, now, artifact=a, locator=a["locator"]),
                   title=_collapse(a["title"])[:TITLE_MAX] or f"{a['type']} record in {it['name']}")
    elif kind == "entity":
        eid = _as_int(target.get("entity_id"), "target.entity_id")
        e = con.execute("SELECT id, type, value, display FROM entities WHERE id=?", (eid,)).fetchone()
        if e is None:
            _bad(f"Entity not found: {eid}", 404)
        n, h = con.execute("SELECT COUNT(*), COALESCE(SUM(count), 0) FROM entity_hits WHERE entity_id=?",
                           (eid,)).fetchone()
        custs = [r[0] for r in con.execute(
            "SELECT DISTINCT cu.name FROM entity_hits h JOIN items i ON i.id = h.item_id JOIN custodians cu "
            "ON cu.id = i.custodian_id WHERE h.entity_id = ? ORDER BY cu.name", (eid,))]
        out.update(entity_id=eid, title=e["display"] or e["value"], provenance={
            "item_id": None,
            "entity": {"id": eid, "type": e["type"], "value": e["value"], "display": e["display"] or e["value"],
                       "items": n, "hits": h, "custodians": custs},
            "captured_at": iso(now), "tool_version": TOOL_VERSION})
    else:
        it = _item(con, _as_int(target.get("item_id"), "target.item_id"))
        ex = _body_dict(target.get("excerpt"), "target.excerpt")
        et = ex.get("type")
        if et == "text":
            stored, locator, title = _excerpt_text(con, it, ex)
        elif et == "chat":
            stored, locator, title = _excerpt_chat(con, it, ex)
        elif et == "hex":
            stored, locator, title = _excerpt_hex(case, it, ex)
        else:
            _bad(f"target.excerpt.type must be one of text, chat, hex; got {json.dumps(et)}")
        out.update(item_id=it["id"], excerpt=stored, title=title,
                   provenance=provenance(con, it, now, excerpt=stored, locator=locator))
    return out


def _insert_links(con, fid: int, links: list[dict], now: float, included: list[int] | None = None) -> list[int]:
    """Insert auto links in their computed order with freshly allocated ids; returns the ids."""
    if not links:
        return []
    first = alloc_ids(con, "finding_links", len(links))
    ids = list(range(first, first + len(links)))
    inc = included or [1] * len(links)
    con.executemany("INSERT INTO finding_links(id, finding_id, kind, item_id, artifact_id, entity_id, label, source, "
                    "included, created_at) VALUES (?,?,?,?,?,?,?,'auto',?,?)",
                    [(lid, fid, x["kind"], x["item_id"], x["artifact_id"], x["entity_id"], x["label"], i, now)
                     for lid, x, i in zip(ids, links, inc, strict=True)])
    return ids


# ======================================================================== positions
def _order(con, folder_id, exclude: int | None = None) -> list[int]:
    return [r[0] for r in con.execute("SELECT id FROM findings WHERE folder_id IS ? AND id IS NOT ? "
                                      "ORDER BY position, id", (folder_id, exclude))]


def _renumber(con, ids: list[int]):
    con.executemany("UPDATE findings SET position=? WHERE id=? AND position IS NOT ?",
                    [(i, fid, i) for i, fid in enumerate(ids)])


def _folder_order(con, parent_id, exclude: int | None = None) -> list[int]:
    return [r[0] for r in con.execute("SELECT id FROM finding_folders WHERE parent_id IS ? AND id IS NOT ? "
                                      "ORDER BY position, id", (parent_id, exclude))]


def _require_folder(con, fid, name: str = "folder_id"):
    if fid is not None and con.execute("SELECT 1 FROM finding_folders WHERE id=?", (fid,)).fetchone() is None:
        _bad(f"Finding folder not found: {fid} ({name})", 404)


# ======================================================================== folders
@router.get("/cases/{c}/findings/folders")
def list_folders(c: str, request: Request):
    with state_of(request).ro(c) as case, snapshot(case.db):
        return [_folder_public(f) for f in _folder_rows(case.db)]


def _check_sibling_name(con, parent_id, name: str, exclude: int | None = None):
    for (other,) in con.execute("SELECT name FROM finding_folders WHERE parent_id IS ? AND id IS NOT ?",
                                (parent_id, exclude)):
        if other.strip().casefold() == name.strip().casefold():
            _bad(f"A folder named “{name.strip()}” already exists at this level", 409)


@router.post("/cases/{c}/findings/folders")
def create_folder(c: str, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    name = _text(body.get("name"), "name", FOLDER_NAME_MAX, allow_empty=False)
    if name is None:
        _bad("name is required")
    name = name.strip()
    description = _text(body.get("description"), "description", DESCRIPTION_MAX)
    parent_id = _opt_id(body, "parent_id")
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        _require_folder(con, parent_id, "parent_id")
        _check_sibling_name(con, parent_id, name)
        pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM finding_folders WHERE parent_id IS ?",
                          (parent_id,)).fetchone()[0]
        now = time.time()
        fid = alloc_ids(con, "finding_folders")
        con.execute("INSERT INTO finding_folders(id, parent_id, name, description, position, created_at, created_by) "
                    "VALUES (?,?,?,?,?,?,?)", (fid, parent_id, name, description, pos, now, actor))
        case.audit("finding.folder.create", actor, f"finding_folder:{fid}",
                   {"id": fid, "name": name, "parent_id": parent_id, "description": description, "position": pos})
    return {"id": fid, "parent_id": parent_id, "name": name, "description": description, "position": pos, "count": 0}


def _descendants(con, fid: int) -> list[int]:
    return [r[0] for r in con.execute(
        "WITH RECURSIVE d(id, lvl) AS (SELECT id, 0 FROM finding_folders WHERE id = ? UNION ALL "
        "SELECT f.id, d.lvl + 1 FROM finding_folders f JOIN d ON f.parent_id = d.id WHERE d.lvl < 1000) "
        "SELECT id FROM d ORDER BY lvl, id", (fid,))]


@router.put("/cases/{c}/findings/folders/{fid}")
def update_folder(c: str, fid: int, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = con.execute("SELECT id, parent_id, name, description, position FROM finding_folders WHERE id=?",
                        (fid,)).fetchone()
        if r is None:
            _bad(f"Finding folder not found: {fid}", 404)
        before = {"name": r["name"], "description": r["description"], "parent_id": r["parent_id"],
                  "position": r["position"]}
        after = dict(before)
        if "name" in body:
            n = _text(body["name"], "name", FOLDER_NAME_MAX, allow_empty=False)
            if n is None:
                _bad("name must not be null")
            after["name"] = n.strip()
        if "description" in body:
            after["description"] = _text(body["description"], "description", DESCRIPTION_MAX)
        if "parent_id" in body:
            pid = _opt_id(body, "parent_id")
            if pid is not None:
                _require_folder(con, pid, "parent_id")
                if pid in _descendants(con, fid):
                    _bad("A folder cannot be moved into itself or one of its sub-folders")
            after["parent_id"] = pid
        if after["name"] != before["name"] or after["parent_id"] != before["parent_id"]:
            _check_sibling_name(con, after["parent_id"], after["name"], exclude=fid)
        moved = after["parent_id"] != before["parent_id"]
        if "position" in body and body["position"] is not None:
            want = _as_int(body["position"], "position")
            if want < 0:
                _bad("position must be >= 0")
        else:
            want = None
        if moved or want is not None:
            sib = _folder_order(con, after["parent_id"], exclude=fid)
            idx = len(sib) if want is None else min(want, len(sib))
            sib.insert(idx, fid)
            con.execute("UPDATE finding_folders SET parent_id=? WHERE id=?", (after["parent_id"], fid))
            con.executemany("UPDATE finding_folders SET position=? WHERE id=? AND position IS NOT ?",
                            [(i, x, i) for i, x in enumerate(sib)])
            after["position"] = idx
        con.execute("UPDATE finding_folders SET name=?, description=? WHERE id=?",
                    (after["name"], after["description"], fid))
        changed = [k for k in before if before[k] != after[k]]
        if changed:
            case.audit("finding.folder.update", actor, f"finding_folder:{fid}",
                       {"id": fid, "before": {k: before[k] for k in changed}, "after": {k: after[k] for k in changed}})
    with st.ro(c) as case:
        for f in _folder_rows(case.db):
            if f["id"] == fid:
                return _folder_public(f)
    _bad(f"Finding folder not found: {fid}", 404)


@router.delete("/cases/{c}/findings/folders/{fid}")
def delete_folder(c: str, fid: int, request: Request):
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = con.execute("SELECT id, parent_id, name FROM finding_folders WHERE id=?", (fid,)).fetchone()
        if r is None:
            _bad(f"Finding folder not found: {fid}", 404)
        sub = _descendants(con, fid)
        folders = []
        for part in chunks(sub):
            folders += [{"id": x[0], "parent_id": x[1], "name": x[2]} for x in con.execute(
                f"SELECT id, parent_id, name FROM finding_folders WHERE id IN ({qmarks(len(part))}) ORDER BY id", part)]
        # findings of the whole sub-tree go to the end of Unfiled, keeping their tree / position order
        order = {f: i for i, f in enumerate(x["id"] for x in _folder_rows(con))}
        moved = []
        for part in chunks(sub):
            moved += con.execute(f"SELECT id, folder_id, position FROM findings WHERE folder_id IN "
                                 f"({qmarks(len(part))})", part).fetchall()
        moved.sort(key=lambda m: (order.get(m[1], 1 << 30), m[2], m[0]))
        start = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM findings "
                            "WHERE folder_id IS NULL").fetchone()[0]
        now = time.time()
        con.executemany("UPDATE findings SET folder_id=NULL, position=?, updated_at=?, updated_by=? WHERE id=?",
                        [(start + i, now, actor, m[0]) for i, m in enumerate(moved)])
        for part in chunks(list(reversed(sub))):
            con.execute(f"DELETE FROM finding_folders WHERE id IN ({qmarks(len(part))})", part)
        _renumber_folders(con, r["parent_id"])
        case.audit("finding.folder.delete", actor, f"finding_folder:{fid}",
                   {"id": fid, "name": r["name"], "parent_id": r["parent_id"], "deleted_folders": folders,
                    "moved_to_unfiled": [{"id": m[0], "from_folder_id": m[1]} for m in moved]})
    return {"ok": True, "deleted_folders": [f["id"] for f in folders], "moved_findings": [m[0] for m in moved]}


def _renumber_folders(con, parent_id):
    con.executemany("UPDATE finding_folders SET position=? WHERE id=? AND position IS NOT ?",
                    [(i, x, i) for i, x in enumerate(_folder_order(con, parent_id))])


# ======================================================================== findings
def _folder_filter(v: str | None):
    """None -> no filter; 'unfiled' -> IS NULL; int -> that folder."""
    if v is None or v == "":
        return False, None
    s = str(v).strip().lower()
    if s in UNFILED:
        return True, None
    try:
        return True, int(s)
    except ValueError:
        _bad(f"folder_id must be an integer or 'unfiled', got {v!r}")


@router.get("/cases/{c}/findings")
def list_findings(c: str, request: Request, folder_id: str | None = None, significance: str | None = None,
                  q: str | None = None, page: int = 1, page_size: int = 1000):
    page, page_size = max(1, page), min(10_000, max(1, page_size))
    has_folder, fid = _folder_filter(folder_id)
    w, p = [], []
    if has_folder:
        w.append("f.folder_id IS ?")
        p.append(fid)
    if significance:
        sigs = [s.strip() for s in significance.split(",") if s.strip()]
        for s in sigs:
            _significance(s)
        w.append(f"f.significance IN ({qmarks(len(sigs))})")
        p += sigs
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        w.append("(f.title LIKE ? ESCAPE '\\' OR f.comment LIKE ? ESCAPE '\\' OR "
                 "json_extract(f.excerpt, '$.text') LIKE ? ESCAPE '\\' OR "
                 "json_extract(f.provenance, '$.vpath') LIKE ? ESCAPE '\\' OR "
                 "json_extract(f.provenance, '$.entity.display') LIKE ? ESCAPE '\\')")
        p += [like] * 5
    where = " WHERE " + " AND ".join(w) if w else ""
    with state_of(request).ro(c) as case, snapshot(case.db):
        con = case.db
        if has_folder and fid is not None:
            _require_folder(con, fid)
        order = {f["id"]: i for i, f in enumerate(_folder_rows(con))}
        keys = con.execute(f"SELECT f.id, f.folder_id, f.position FROM findings f{where}", p).fetchall()
        keys.sort(key=lambda k: (order.get(k[1], 1 << 30) if k[1] is not None else 1 << 31, k[2], k[0]))
        ids = [k[0] for k in keys[(page - 1) * page_size: page * page_size]]
        rows = {}
        for part in chunks(ids):
            for r in con.execute(f"SELECT * FROM findings WHERE id IN ({qmarks(len(part))})", part):
                rows[r["id"]] = r
        items = _findings_full(con, [rows[i] for i in ids if i in rows], with_links=False)
        return {"total": len(keys), "items": items}


@router.post("/cases/{c}/findings")
def create_finding(c: str, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    title = _text(body.get("title"), "title", TITLE_MAX)
    comment = _text(body.get("comment"), "comment", COMMENT_MAX)
    significance = _significance(body.get("significance") or "supporting")
    folder_id = _opt_id(body, "folder_id")
    if "target" not in body:
        _bad("target is required")
    st, actor = state_of(request), actor_of(request)
    now = time.time()
    # 1) validate + resolve + compute links on a read connection (no write lock held meanwhile)
    with st.ro(c) as case, snapshot(case.db):
        if folder_id is not None:
            _require_folder(case.db, folder_id)
        t = _resolve_target(case, body["target"], now)
        links = compute_auto_links(case.db, t)
    title = (title or "").strip() or (t["title"] or "Untitled finding")[:TITLE_MAX]
    # 2) short write transaction: finding + links + audit
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        _require_folder(con, folder_id)
        pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM findings WHERE folder_id IS ?",
                          (folder_id,)).fetchone()[0]
        excerpt_json = json.dumps(t["excerpt"], ensure_ascii=False) if t["excerpt"] is not None else None
        fid = alloc_ids(con, "findings")
        con.execute(
            "INSERT INTO findings(id, folder_id, position, title, comment, significance, target_kind, item_id, "
            "artifact_id, entity_id, excerpt, provenance, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, folder_id, pos, title, comment, significance, t["target_kind"], t["item_id"], t["artifact_id"],
             t["entity_id"], excerpt_json, json.dumps(t["provenance"], ensure_ascii=False), now, actor))
        _insert_links(con, fid, links, now)
        ex = t["excerpt"]
        detail = {"id": fid, "folder_id": folder_id, "position": pos, "title": title, "significance": significance,
                  "target_kind": t["target_kind"], "item_id": t["item_id"], "artifact_id": t["artifact_id"],
                  "entity_id": t["entity_id"], "item_sha256": t["provenance"].get("sha256"),
                  "comment_sha256": _sha(comment.encode("utf-8")) if comment else None,
                  "auto_links": describe(links)}
        if ex is not None:
            detail["excerpt"] = {k: v for k, v in ex.items() if k not in ("text", "messages", "preview_hex")}
            detail["excerpt_sha256"] = ex["sha256"]
        case.audit("finding.create", actor, f"finding:{fid}", detail)
    with st.ro(c) as case, snapshot(case.db):
        return get_finding(case.db, fid)


@router.post("/cases/{c}/findings/reorder")
def reorder_findings(c: str, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    if "folder_id" not in body:
        _bad("folder_id is required (null for Unfiled)")
    folder_id = _opt_id(body, "folder_id")
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        _bad("ids must be a non-empty array of finding ids")
    ids = [_as_int(x, "ids[]") for x in ids]
    if len(set(ids)) != len(ids):
        _bad("ids contains duplicates")
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        _require_folder(con, folder_id)
        cur = {}
        for part in chunks(ids):
            for r in con.execute(f"SELECT id, folder_id FROM findings WHERE id IN ({qmarks(len(part))})", part):
                cur[r[0]] = r[1]
        missing = [i for i in ids if i not in cur]
        if missing:
            _bad(f"Finding not found: {missing[0]}", 404)
        before = _order(con, folder_id)
        moved = [{"id": i, "from_folder_id": cur[i]} for i in ids if cur[i] != folder_id]
        now = time.time()
        if moved:
            con.executemany("UPDATE findings SET folder_id=?, updated_at=?, updated_by=? WHERE id=?",
                            [(folder_id, now, actor, m["id"]) for m in moved])
        given = set(ids)
        after = ids + [i for i in before if i not in given]
        _renumber(con, after)
        for src in sorted({m["from_folder_id"] for m in moved}, key=lambda x: (x is None, x or 0)):
            _renumber(con, _order(con, src))
        case.audit("finding.reorder", actor, f"finding_folder:{folder_id}" if folder_id is not None else "unfiled",
                   {"folder_id": folder_id, "ids": ids, "order_before": before, "order_after": after,
                    "moved": moved})
    return {"ok": True, "folder_id": folder_id, "order": after}


@router.get("/cases/{c}/findings/{fid}")
def read_finding(c: str, fid: int, request: Request):
    with state_of(request).ro(c) as case, snapshot(case.db):
        return get_finding(case.db, fid)


@router.put("/cases/{c}/findings/{fid}")
def update_finding(c: str, fid: int, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = _finding_row(con, fid)
        before = {k: r[k] for k in ("title", "comment", "significance", "folder_id", "position")}
        after = dict(before)
        if "title" in body:
            t = _text(body["title"], "title", TITLE_MAX, allow_empty=False)
            if t is None:
                _bad("title must not be null")
            after["title"] = t.strip()
        if "comment" in body:
            after["comment"] = _text(body["comment"], "comment", COMMENT_MAX)
        if "significance" in body:
            after["significance"] = _significance(body["significance"])
        if "folder_id" in body:
            after["folder_id"] = _opt_id(body, "folder_id")
            _require_folder(con, after["folder_id"])
        want = None
        if body.get("position") is not None:
            want = _as_int(body["position"], "position")
            if want < 0:
                _bad("position must be >= 0")
        moved = after["folder_id"] != before["folder_id"]
        if moved or want is not None:
            order = _order(con, after["folder_id"], exclude=fid)
            idx = len(order) if want is None else min(want, len(order))
            order.insert(idx, fid)
            con.execute("UPDATE findings SET folder_id=? WHERE id=?", (after["folder_id"], fid))
            _renumber(con, order)
            if moved:
                _renumber(con, _order(con, before["folder_id"]))
            after["position"] = idx
        changed = [k for k in before if before[k] != after[k]]
        if changed:
            con.execute("UPDATE findings SET title=?, comment=?, significance=?, updated_at=?, updated_by=? WHERE id=?",
                        (after["title"], after["comment"], after["significance"], time.time(), actor, fid))
            case.audit("finding.update", actor, f"finding:{fid}",
                       {"id": fid, "before": {k: before[k] for k in changed}, "after": {k: after[k] for k in changed}})
    with st.ro(c) as case, snapshot(case.db):
        return get_finding(case.db, fid)


@router.delete("/cases/{c}/findings/{fid}")
def delete_finding(c: str, fid: int, request: Request):
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = _finding_row(con, fid)
        links = con.execute("SELECT kind, item_id, artifact_id, entity_id, label, source, included FROM finding_links "
                            "WHERE finding_id=? ORDER BY id", (fid,)).fetchall()
        ex = jloads(r["excerpt"], None)
        snapshot = {k: r[k] for k in ("folder_id", "position", "title", "comment", "significance", "target_kind",
                                      "item_id", "artifact_id", "entity_id", "created_by", "updated_by")}
        snapshot.update(created_at=iso(r["created_at"]), updated_at=iso(r["updated_at"]),
                        provenance=jloads(r["provenance"], {}),
                        excerpt={k: v for k, v in ex.items() if k not in ("text", "messages", "preview_hex")}
                        if isinstance(ex, dict) else None,
                        links=[_audit_link(x) for x in links])
        con.execute("DELETE FROM finding_links WHERE finding_id=?", (fid,))
        con.execute("DELETE FROM findings WHERE id=?", (fid,))
        _renumber(con, _order(con, r["folder_id"]))
        case.audit("finding.delete", actor, f"finding:{fid}", {"id": fid, "finding": snapshot})
    return {"ok": True, "id": fid}


# ======================================================================== links
@router.post("/cases/{c}/findings/{fid}/links")
def add_link(c: str, fid: int, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    given = [k for k in ("item_id", "artifact_id", "entity_id") if body.get(k) is not None]
    if len(given) != 1:
        _bad("Exactly one of item_id, artifact_id or entity_id is required")
    key = given[0]
    ref = _as_int(body[key], key)
    kind = body.get("kind") or "related"
    if kind != "related":
        _bad(f"kind must be 'related' for examiner links (auto kinds are computed); got {json.dumps(kind)}")
    label = _text(body.get("label"), "label", LABEL_MAX)
    st, actor = state_of(request), actor_of(request)
    with st.ro(c) as case:
        con = case.db
        _finding_row(con, fid)
        if key == "item_id":
            default = _item(con, ref)["name"]
        elif key == "artifact_id":
            a = con.execute("SELECT type, title FROM artifacts WHERE id=?", (ref,)).fetchone()
            if a is None:
                _bad(f"Artifact not found: {ref}", 404)
            default = a["title"] or a["type"]
        else:
            e = con.execute("SELECT type, value, display FROM entities WHERE id=?", (ref,)).fetchone()
            if e is None:
                _bad(f"Entity not found: {ref}", 404)
            default = f"{type_label(e['type'])} {e['display'] or e['value']}"
    label = (label or "").strip() or _collapse(default)[:LABEL_MAX]
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        _finding_row(con, fid)
        if con.execute(f"SELECT 1 FROM finding_links WHERE finding_id=? AND source='examiner' AND {key}=?",
                       (fid, ref)).fetchone():
            _bad(f"This {key.replace('_id', '')} is already linked to finding {fid} by the examiner", 409)
        now = time.time()
        row = {"item_id": None, "artifact_id": None, "entity_id": None, key: ref}
        lid = alloc_ids(con, "finding_links")
        con.execute("INSERT INTO finding_links(id, finding_id, kind, item_id, artifact_id, entity_id, label, source, "
                    "included, created_at) VALUES (?,?,?,?,?,?,?,'examiner',1,?)",
                    (lid, fid, kind, row["item_id"], row["artifact_id"], row["entity_id"], label, now))
        con.execute("UPDATE findings SET updated_at=?, updated_by=? WHERE id=?", (now, actor, fid))
        case.audit("finding.link.add", actor, f"finding:{fid}",
                   {"finding_id": fid, "link_id": lid, "kind": kind, **row, "label": label, "source": "examiner"})
    with st.ro(c) as case:
        return _one_link(case.db, fid, lid)


def _one_link(con, fid: int, lid: int) -> dict:
    for link in _link_rows(con, [fid]).get(fid, []):
        if link["id"] == lid:
            _resolve(con, [link])
            return link
    _bad(f"Link {lid} not found on finding {fid}", 404)


def _link_row(con, fid: int, lid: int):
    _finding_row(con, fid)
    r = con.execute("SELECT id, kind, item_id, artifact_id, entity_id, label, source, included FROM finding_links "
                    "WHERE id=? AND finding_id=?", (lid, fid)).fetchone()
    if r is None:
        _bad(f"Link {lid} not found on finding {fid}", 404)
    return r


@router.put("/cases/{c}/findings/{fid}/links/{lid}")
def update_link(c: str, fid: int, lid: int, request: Request, body: dict = Body(...)):
    body = _body_dict(body)
    inc = body.get("included")
    if isinstance(inc, int) and not isinstance(inc, bool) and inc in (0, 1):
        inc = bool(inc)
    if not isinstance(inc, bool):
        _bad("included (boolean) is required")
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = _link_row(con, fid, lid)
        if bool(r["included"]) != inc:
            now = time.time()
            con.execute("UPDATE finding_links SET included=? WHERE id=?", (int(inc), lid))
            con.execute("UPDATE findings SET updated_at=?, updated_by=? WHERE id=?", (now, actor, fid))
            case.audit("finding.link.update", actor, f"finding:{fid}",
                       {"finding_id": fid, "link_id": lid, **_audit_link(r),
                        "before": {"included": bool(r["included"])}, "after": {"included": inc}})
    with st.ro(c) as case:
        return _one_link(case.db, fid, lid)


@router.delete("/cases/{c}/findings/{fid}/links/{lid}")
def delete_link(c: str, fid: int, lid: int, request: Request):
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        r = _link_row(con, fid, lid)
        if r["source"] != "examiner":
            _bad("Auto links cannot be deleted (they are recomputed from the case data); exclude it from reports "
                 "with PUT {included: false}", 409)
        con.execute("DELETE FROM finding_links WHERE id=?", (lid,))
        con.execute("UPDATE findings SET updated_at=?, updated_by=? WHERE id=?", (time.time(), actor, fid))
        case.audit("finding.link.delete", actor, f"finding:{fid}", {"finding_id": fid, "link_id": lid,
                                                                     **_audit_link(r)})
    return {"ok": True, "id": lid}


@router.post("/cases/{c}/findings/{fid}/refresh-links")
def refresh_links(c: str, fid: int, request: Request):
    st, actor = state_of(request), actor_of(request)
    with st.ro(c) as case, snapshot(case.db):
        r = _finding_row(case.db, fid)
        links = compute_auto_links(case.db, r)
    with st.rw(c) as case:
        con = case.db
        _begin(case)
        _finding_row(con, fid)
        old = con.execute("SELECT id, kind, item_id, artifact_id, entity_id, label, source, included "
                          "FROM finding_links WHERE finding_id=? AND source='auto' ORDER BY id", (fid,)).fetchall()
        old_by_key = {}
        for o in old:
            old_by_key.setdefault(link_key(o), o)
        new_keys = {link_key(x) for x in links}
        now = time.time()
        # fresh ids for the recomputed links (ids are never reused; id order = computed order); the audit maps
        # old -> new ids of the links that were kept
        incl = []
        for x in links:
            o = old_by_key.get(link_key(x))
            incl.append(int(o["included"]) if o is not None else 1)
        new_ids = _insert_links(con, fid, links, now, incl)
        preserved, renumbered = [], []
        for x, lid, inc in zip(links, new_ids, incl, strict=True):
            o = old_by_key.get(link_key(x))
            if o is not None:
                renumbered.append([o["id"], lid])
                if not inc:
                    preserved.append(_audit_link(x))
        old_ids = [o["id"] for o in old]
        for part in chunks(old_ids):
            con.execute(f"DELETE FROM finding_links WHERE id IN ({qmarks(len(part))})", part)
        con.execute("UPDATE findings SET updated_at=?, updated_by=? WHERE id=?", (now, actor, fid))
        case.audit("finding.links.refresh", actor, f"finding:{fid}", {
            "finding_id": fid,
            "added": [_audit_link(x) for x in links if link_key(x) not in old_by_key],
            "removed": [_audit_link(o) for o in old if link_key(o) not in new_keys],
            "kept": sum(1 for x in links if link_key(x) in old_by_key),
            "excluded_preserved": preserved, "link_ids": renumbered, "auto_links": describe(links)})
    with st.ro(c) as case, snapshot(case.db):
        return get_finding(case.db, fid)


# ======================================================================== per item
@router.get("/cases/{c}/items/{iid}/findings")
def item_findings(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case, snapshot(case.db):
        con = case.db
        _item(con, iid)
        match: dict[int, dict] = {}
        for (fid,) in con.execute("SELECT id FROM findings WHERE item_id=? OR artifact_id IN "
                                  "(SELECT id FROM artifacts WHERE item_id=?)", (iid, iid)):
            match[fid] = {"match": "target", "link_kinds": set()}
        for fid, kind in con.execute("SELECT finding_id, kind FROM finding_links WHERE item_id=? OR artifact_id IN "
                                     "(SELECT id FROM artifacts WHERE item_id=?)", (iid, iid)):
            m = match.setdefault(fid, {"match": "link", "link_kinds": set()})
            m["link_kinds"].add(kind)
        ids = sorted(match)
        rows = []
        for part in chunks(ids):
            rows += con.execute(f"SELECT * FROM findings WHERE id IN ({qmarks(len(part))})", part).fetchall()
        rows.sort(key=lambda r: r["id"])
        items = _findings_full(con, rows, with_links=False)
        for f in items:
            m = match[f["id"]]
            f["match"] = m["match"]
            f["link_kinds"] = sorted(m["link_kinds"], key=lambda k: KIND_ORDER.index(k) if k in KIND_ORDER else 99)
        return {"total": len(items), "items": items}


# ======================================================================== report builder API
def load_report_findings(con, folder_ids: list[int] | None = None) -> list[dict]:
    """Findings for the court report, grouped by folder (read-only; deterministic).

    con: an open case DB connection (e.g. Case.db; any row_factory — it is set to sqlite3.Row for the duration
         of the call and restored).
    folder_ids: None -> every folder in tree order (depth-first; siblings by position, then id), followed by the
         synthetic "Unfiled" folder if it holds findings. A list -> exactly those folders in the given order
         (sub-folders are not added implicitly); an element None or 0 selects "Unfiled" at that point.
         Unknown folder ids raise ValueError.

    Returns [{"folder": {id, parent_id, name, description, position, count, depth, path},
              "findings": [Finding, ...]}, ...] — empty folders included. "Unfiled" has id None, parent_id None,
    name "Unfiled", position None, depth 0, path "Unfiled".
    Each Finding (findings of a folder ordered by position, then id) is the GET /findings/{id} shape:
      {id, folder_id, position, title, comment, significance, target_kind, item_id, artifact_id, entity_id,
       excerpt, provenance, created_at, created_by, updated_at, updated_by,
       item?: ItemSummary, artifact?: Artifact, entity?: Entity,
       links: [FindingLink] — ONLY links with included = true, ordered auto links by kind (family, thread,
              conversation, participant, identifier, connected, duplicate, near_duplicate) then examiner links;
              each {id, kind, item_id, artifact_id, entity_id, label, source, included, item?, artifact?, entity?}}
    For artifact targets item_id is the artifact's source item; entity targets have item_id None and their
    provenance is {item_id: None, entity: {id, type, value, display, items, hits, custodians}, captured_at,
    tool_version}. Timestamps are ISO-8601 UTC strings.
    """
    saved = con.row_factory
    con.row_factory = sqlite3.Row
    try:
        with snapshot(con):
            return _load_report(con, folder_ids)
    finally:
        con.row_factory = saved


def _load_report(con, folder_ids) -> list[dict]:
    folders = _folder_rows(con)
    by_id = {f["id"]: f for f in folders}
    n_unfiled = con.execute("SELECT COUNT(*) FROM findings WHERE folder_id IS NULL").fetchone()[0]
    unfiled = {"id": None, "parent_id": None, "name": "Unfiled", "description": None, "position": None,
               "count": n_unfiled, "depth": 0, "path": "Unfiled"}
    if folder_ids is None:
        selected = folders + ([unfiled] if n_unfiled else [])
    else:
        selected = []
        for x in folder_ids:
            if x is None or x == 0:
                selected.append(unfiled)
            elif x in by_id:
                selected.append(by_id[x])
            else:
                raise ValueError(f"Unknown finding folder id: {x}")
    out = []
    for f in selected:
        rows = con.execute("SELECT * FROM findings WHERE folder_id IS ? ORDER BY position, id",
                           (f["id"],)).fetchall()
        out.append({"folder": dict(f), "findings": _findings_full(con, rows, with_links=True, included_only=True)})
    return out
