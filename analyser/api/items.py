"""Batch loading of ItemSummary objects (no N+1: one query per relation per page)."""
from __future__ import annotations

import sqlite3

from .util import chunks, iso, jloads, qmarks

ITEM_COLS = ("i.id, i.name, i.vpath, i.ext, i.category, i.mime, i.size, i.mtime, i.ctime, i.doc_time, "
             "i.custodian_id, i.evidence_id, i.status, i.is_dir, i.is_container, i.archive_depth, "
             "i.is_duplicate, i.family_id, i.parent_id, i.thumb_sha256, i.ext_mismatch")


def hash_cat_order(col: str = "category") -> str:
    """SQL sort key for hash-set hit categories, most significant first (known_bad, alert, custom, known_good)."""
    return (f"CASE {col} WHEN 'known_bad' THEN 0 WHEN 'alert' THEN 1 WHEN 'custom' THEN 2 "
            f"WHEN 'known_good' THEN 3 ELSE 4 END")


def _custodian_names(con: sqlite3.Connection) -> dict[int, str]:
    return {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}


def image_flags(con: sqlite3.Connection, ids: list[int]) -> tuple[set[int], set[int]]:
    """(deleted ids, listed-only ids) among ids - items from disk images (fs_meta.deleted,
    meta.processing='listed_only'); empty sets for folder evidence."""
    deleted: set[int] = set()
    listed: set[int] = set()
    try:
        if not con.execute("SELECT 1 FROM fs_meta LIMIT 1").fetchone():
            return deleted, listed
    except sqlite3.OperationalError:
        return deleted, listed
    for part in chunks(ids):
        qm = qmarks(len(part))
        deleted.update(r[0] for r in con.execute(
            f"SELECT item_id FROM fs_meta WHERE deleted=1 AND item_id IN ({qm})", part))
        listed.update(r[0] for r in con.execute(
            f"SELECT id FROM items WHERE id IN ({qm}) AND meta LIKE '%listed_only%' "
            f"AND CASE WHEN json_valid(meta) THEN json_extract(meta, '$.processing') END='listed_only'", part))
    return deleted, listed


def summarise_rows(con: sqlite3.Connection, rows: list) -> list[dict]:
    """rows: sqlite3.Row with ITEM_COLS (any order). Returns ItemSummary dicts in the same order."""
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    cust = _custodian_names(con)
    child: dict[int, int] = {}
    tags: dict[int, list] = {}
    emails: dict[int, dict] = {}
    hits: dict[int, list] = {}
    nfind: dict[int, int] = {}
    for part in chunks(ids):
        qm = qmarks(len(part))
        for pid, n in con.execute(
                f"SELECT parent_id, COUNT(*) FROM items WHERE parent_id IN ({qm}) GROUP BY parent_id", part):
            child[pid] = n
        for iid, tid, name, color in con.execute(
                f"SELECT it.item_id, t.id, t.name, t.color FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                f"WHERE it.item_id IN ({qm}) ORDER BY t.name", part):
            tags.setdefault(iid, []).append({"id": tid, "name": name, "color": color})
        for e in con.execute(
                f"SELECT item_id, from_addr, from_name, to_addrs, subject, sent_at, attachment_count "
                f"FROM emails WHERE item_id IN ({qm})", part):
            emails[e[0]] = {"from": e[1], "from_name": e[2], "to": jloads(e[3], []) or [],
                            "subject": e[4], "sent_at": iso(e[5]), "attachment_count": e[6] or 0}
        try:   # schema v2 tables (docs/FEATURES_B1.md); absent in a database that was never upgraded
            for iid, suid, sname, cat, on, label in con.execute(
                    f"SELECT item_id, set_uid, set_name, category, matched_on, label FROM hash_hits "
                    f"WHERE item_id IN ({qm}) ORDER BY {hash_cat_order()}, set_name COLLATE NOCASE", part):
                hits.setdefault(iid, []).append({"set_name": sname, "category": cat, "set_uid": suid,
                                                 "matched_on": on, "label": label})
        except sqlite3.OperationalError:
            pass
        try:
            # distinct findings that target the item, or that the examiner linked it to (auto links would be badge noise)
            for iid, n in con.execute(
                    f"SELECT item_id, COUNT(DISTINCT fid) FROM (SELECT item_id, id AS fid FROM findings "
                    f"WHERE item_id IN ({qm}) UNION SELECT item_id, finding_id FROM finding_links "
                    f"WHERE source='examiner' AND item_id IN ({qm})) GROUP BY item_id", part + part):
                nfind[iid] = n
        except sqlite3.OperationalError:
            pass
    deleted, listed = image_flags(con, ids)
    try:   # signature analysis status (analyser/features/recovery.py)
        from analyser.features.recovery import sig_status_of
        sigst = sig_status_of(con, ids)
    except ImportError:
        sigst = {}
    out = []
    for r in rows:
        iid = r["id"]
        out.append({
            "id": iid, "name": r["name"], "vpath": r["vpath"], "ext": r["ext"] or "",
            "category": r["category"] or "Unknown", "mime": r["mime"], "size": r["size"],
            "mtime": iso(r["mtime"]), "ctime": iso(r["ctime"]), "doc_time": iso(r["doc_time"]),
            "custodian": cust.get(r["custodian_id"]), "evidence_id": r["evidence_id"],
            "status": r["status"] or "ok", "is_dir": bool(r["is_dir"]), "is_container": bool(r["is_container"]),
            "archive_depth": r["archive_depth"] or 0, "is_duplicate": bool(r["is_duplicate"]),
            "family_id": r["family_id"], "parent_id": r["parent_id"], "child_count": child.get(iid, 0),
            "has_thumb": bool(r["thumb_sha256"]), "ext_mismatch": bool(r["ext_mismatch"]),
            "tags": tags.get(iid, []), "email": emails.get(iid),
            "hash_hits": hits.get(iid, []), "finding_count": nfind.get(iid, 0),
            "deleted": iid in deleted, "listed_only": iid in listed, "sig_status": sigst.get(iid),
        })
    return out


def summaries(con: sqlite3.Connection, ids: list[int]) -> list[dict]:
    """ItemSummary for ids, preserving the given order (missing ids skipped)."""
    if not ids:
        return []
    rows = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT {ITEM_COLS} FROM items i WHERE i.id IN ({qmarks(len(part))})", part):
            rows[r["id"]] = r
    return summarise_rows(con, [rows[i] for i in ids if i in rows])


def summaries_where(con: sqlite3.Connection, where: str, params=(), order: str = "i.id", limit: int = 200,
                    offset: int = 0) -> list[dict]:
    rows = con.execute(f"SELECT {ITEM_COLS} FROM items i WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                       (*params, limit, offset)).fetchall()
    return summarise_rows(con, rows)
