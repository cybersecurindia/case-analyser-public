"""Personal / financial identifiers (PII): summary, items with PII, and a re-scan job.

  GET  /cases/{c}/pii/summary        counts by identifier type, items with PII, by custodian
  GET  /cases/{c}/pii/items?type=    items that contain identifiers (optionally of one type / custodian)
  POST /cases/{c}/pii/rescan         re-extract identifiers and names from the text already stored in the case
                                     (fts_items) - no source files needed, no re-ingest. Idempotent, audited.

Everything here is DERIVED data: identifiers are detected in the extracted text of an item by
analyser/extract/pii_in.py (checksums + context scoring) and analyser/extract/names.py (rules + gazetteers).
Original item data is never modified; every result is traceable to item_id + vpath + sha256.
Aadhaar numbers and virtual IDs are returned masked (`display`); the full value stays in entities.value.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks
from analyser.core.case import Case
from analyser.extract import pii_in
from analyser.extract.entities import extract_entities

router = APIRouter()

PII_TYPES = list(pii_in.TYPES) + ["card", "iban"]
_LABELS = {**{t: v[0] for t, v in pii_in.TYPES.items()}, "card": "Payment card numbers", "iban": "IBANs"}
_VALIDATION = {**{t: v[2] for t, v in pii_in.TYPES.items()},
               "card": "13-19 digits, known issuer prefix, Luhn checksum", "iban": "country length, mod-97 checksum"}
# Re-scan: hits of these types come only from the item text, so they are replaced; 'person' hits can also come
# from e-mail headers, so persons found in the text are only added.
RESCAN_REPLACE = list(pii_in.TYPES) + ["phone", "org", "place"]
RESCAN_ADD = ["person"]
MAX_PAGE_SIZE = 500


def type_info(t: str) -> dict:
    return {"type": t, "label": _LABELS.get(t, t), "sensitive": t in pii_in.SENSITIVE,
            "validation": _VALIDATION.get(t, "")}


def summary(con) -> dict:
    qm = qmarks(len(PII_TYPES))
    by_type = {r[0]: (r[1], r[2], r[3]) for r in con.execute(
        f"SELECT e.type, COUNT(DISTINCT e.id), COUNT(DISTINCT h.item_id), COALESCE(SUM(h.count), 0) FROM entities e "
        f"JOIN entity_hits h ON h.entity_id = e.id WHERE e.type IN ({qm}) GROUP BY e.type", PII_TYPES)}
    types = [{**type_info(t), "entities": by_type[t][0], "items": by_type[t][1], "occurrences": by_type[t][2]}
             for t in PII_TYPES if t in by_type]
    total = con.execute(
        f"SELECT COUNT(DISTINCT h.item_id) FROM entity_hits h JOIN entities e ON e.id = h.entity_id "
        f"WHERE e.type IN ({qm})", PII_TYPES).fetchone()[0]
    cust: dict = {}
    for name, t, n in con.execute(
            f"SELECT c.name, e.type, COUNT(DISTINCT h.item_id) FROM entity_hits h JOIN entities e ON e.id = h.entity_id "
            f"JOIN items i ON i.id = h.item_id LEFT JOIN custodians c ON c.id = i.custodian_id "
            f"WHERE e.type IN ({qm}) GROUP BY c.name, e.type", PII_TYPES):
        cust.setdefault(name, {})[t] = n
    cust_items = {r[0]: r[1] for r in con.execute(
        f"SELECT c.name, COUNT(DISTINCT h.item_id) FROM entity_hits h JOIN entities e ON e.id = h.entity_id "
        f"JOIN items i ON i.id = h.item_id LEFT JOIN custodians c ON c.id = i.custodian_id "
        f"WHERE e.type IN ({qm}) GROUP BY c.name", PII_TYPES)}
    by_custodian = sorted(({"custodian": k, "items": cust_items.get(k, 0), "types": v} for k, v in cust.items()),
                          key=lambda d: (-d["items"], d["custodian"] or ""))
    last = con.execute("SELECT at, actor, detail FROM audit WHERE action = 'pii.rescan' ORDER BY id DESC LIMIT 1"
                       ).fetchone()
    return {"derived": True, "threshold": pii_in.THRESHOLD, "items_with_pii": total, "types": types,
            "by_custodian": by_custodian, "all_types": [type_info(t) for t in PII_TYPES],
            "last_rescan": {"at": iso(last[0]), "actor": last[1]} if last else None}


def items_page(con, etype: str | None, custodian: str | None, page: int, page_size: int) -> dict:
    types = [etype] if etype else PII_TYPES
    where, p = [f"e.type IN ({qmarks(len(types))})"], list(types)
    if custodian:
        where.append("c.name = ?")
        p.append(custodian)
    base = (f"FROM entity_hits h JOIN entities e ON e.id = h.entity_id JOIN items i ON i.id = h.item_id "
            f"LEFT JOIN custodians c ON c.id = i.custodian_id WHERE {' AND '.join(where)}")
    total = con.execute(f"SELECT COUNT(DISTINCT h.item_id) {base}", p).fetchone()[0]
    rows = con.execute(
        f"SELECT i.id, i.name, i.vpath, i.sha256, i.category, c.name, COUNT(DISTINCT e.id) n, SUM(h.count) {base} "
        f"GROUP BY i.id ORDER BY n DESC, i.id LIMIT ? OFFSET ?", (*p, page_size, (page - 1) * page_size)).fetchall()
    ids = [r[0] for r in rows]
    ents: dict[int, list] = {}
    if ids:
        for iid, eid, t, value, display, n in con.execute(
                f"SELECT h.item_id, e.id, e.type, e.value, e.display, h.count FROM entity_hits h "
                f"JOIN entities e ON e.id = h.entity_id WHERE h.item_id IN ({qmarks(len(ids))}) "
                f"AND e.type IN ({qmarks(len(types))}) ORDER BY e.type, e.id", (*ids, *types)):
            ents.setdefault(iid, []).append({"entity_id": eid, "type": t, "label": _LABELS.get(t, t),
                                             "display": pii_in.mask(t, display or value), "count": n,
                                             "sensitive": t in pii_in.SENSITIVE})
    return {"derived": True, "total": total, "page": page, "page_size": page_size,
            "items": [{"item_id": r[0], "name": r[1], "vpath": r[2], "sha256": r[3], "category": r[4],
                       "custodian": r[5], "entities": r[6], "occurrences": r[7], "pii": ents.get(r[0], [])}
                      for r in rows]}


# ------------------------------------------------------------------ re-scan
def _type_counts(db) -> dict:
    types = RESCAN_REPLACE + RESCAN_ADD
    return {r[0]: [r[1], r[2]] for r in db.execute(
        f"SELECT e.type, COUNT(DISTINCT e.id), COUNT(*) FROM entities e JOIN entity_hits h ON h.entity_id = e.id "
        f"WHERE e.type IN ({qmarks(len(types))}) GROUP BY e.type", types)}


def _entity_refs(db) -> list[tuple[str, str]]:
    """(table, column) pairs outside entity_hits that reference entities.id (findings, links, ...)."""
    out = []
    for (tbl,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                             "AND name NOT LIKE 'fts_%'").fetchall():
        if tbl in ("entities", "entity_hits"):
            continue
        for col in db.execute(f'PRAGMA table_info("{tbl}")').fetchall():
            if col[1] == "entity_id":
                out.append((tbl, col[1]))
    return out


def rescan(db, progress=None, cancelled=None, batch: int = 200) -> dict:
    """Re-extract identifiers and names for every item from its stored text. Caller commits / audits.

    Idempotent: for each item the hits of RESCAN_REPLACE types are replaced by what the current detectors find
    in the stored text, persons are added. Entities left without any hit are removed unless something else in
    the case (a finding, a link) refers to them."""
    want = set(RESCAN_REPLACE) | set(RESCAN_ADD)
    replace = RESCAN_REPLACE
    before = _type_counts(db)
    total = db.execute("SELECT COUNT(*) FROM fts_items").fetchone()[0]
    if progress:
        progress(0, total)
    cache: dict[tuple[str, str], int] = {}
    done = scanned = 0
    last = 0
    while True:
        rows = db.execute("SELECT rowid, content FROM fts_items WHERE rowid > ? ORDER BY rowid LIMIT ?",
                          (last, batch)).fetchall()
        if not rows:
            break
        if cancelled and cancelled():
            raise case_jobs.Cancelled()
        for iid, text in rows:
            last = iid
            done += 1
            db.execute(f"DELETE FROM entity_hits WHERE item_id = ? AND entity_id IN "
                       f"(SELECT id FROM entities WHERE type IN ({qmarks(len(replace))}))", (iid, *replace))
            if not text:
                continue
            scanned += 1
            hits = {}
            for e in extract_entities(text, want=want):
                key = (e["type"], e["value"])
                eid = cache.get(key)
                if eid is None:
                    db.execute("INSERT OR IGNORE INTO entities(type, value, display) VALUES (?,?,?)",
                               (key[0], key[1], e.get("display") or key[1]))
                    eid = cache[key] = db.execute("SELECT id FROM entities WHERE type = ? AND value = ?",
                                                  key).fetchone()[0]
                hits[eid] = hits.get(eid, 0) + int(e.get("count") or 1)
            if hits:
                db.executemany("INSERT OR REPLACE INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)",
                               [(eid, iid, n) for eid, n in hits.items()])
        db.commit()
        if progress:
            progress(done, total)
    keep = " AND ".join(f'id NOT IN (SELECT "{col}" FROM "{tbl}" WHERE "{col}" IS NOT NULL)'
                        for tbl, col in _entity_refs(db))
    cur = db.execute(f"DELETE FROM entities WHERE type IN ({qmarks(len(replace))}) AND id NOT IN "
                     f"(SELECT entity_id FROM entity_hits)" + (f" AND {keep}" if keep else ""), replace)
    removed = cur.rowcount
    after = _type_counts(db)
    return {"items": done, "items_with_text": scanned, "orphan_entities_removed": removed,
            "threshold": pii_in.THRESHOLD,
            "types": {t: {"entities_before": before.get(t, [0, 0])[0], "hits_before": before.get(t, [0, 0])[1],
                          "entities": after.get(t, [0, 0])[0], "hits": after.get(t, [0, 0])[1]}
                      for t in sorted(set(before) | set(after))}}


def run_job(case_path: str, job_id: int, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "rescan")
        res = rescan(case.db, progress=lambda d, t: case.job_update(job_id, done=d, total=t),
                     cancelled=lambda: case_jobs._cancelled(case, job_id))
        case.audit("pii.rescan", actor, None, res)
        case.db.commit()
        n = sum(v["entities"] for t, v in res["types"].items() if t in pii_in.TYPES)
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(),
                        message=f"{res['items_with_text']} item(s) re-scanned from stored text; "
                                f"{n} Indian identifier(s) on record")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ------------------------------------------------------------------ API
@router.get("/cases/{c}/pii/summary")
def pii_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return summary(case.db)


@router.get("/cases/{c}/pii/items")
def pii_items(c: str, request: Request, type: str | None = None, custodian: str | None = None, page: int = 1,
              page_size: int = 100):
    if type and type not in PII_TYPES:
        raise HTTPException(400, f"Invalid type {type!r}; expected one of {', '.join(PII_TYPES)}")
    page, page_size = max(1, page or 1), min(MAX_PAGE_SIZE, max(1, page_size or 100))
    with state_of(request).ro(c) as case:
        return items_page(case.db, type or None, custodian or None, page, page_size)


@router.post("/cases/{c}/pii/rescan")
def pii_rescan(c: str, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        busy = case.db.execute("SELECT id, kind FROM jobs WHERE status IN ('queued', 'running') AND "
                               "kind IN ('ingest', 'pii_rescan') ORDER BY id LIMIT 1").fetchone()
        if busy:
            raise HTTPException(409, f"A {busy[1]} job (#{busy[0]}) is still active on this case; "
                                     f"re-scan when it has finished")
        job_id = case.job_create("pii_rescan", {"replace": RESCAN_REPLACE, "add": RESCAN_ADD,
                                                "actor": actor_of(request)})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, actor_of(request))
    return {"job_id": job_id}
