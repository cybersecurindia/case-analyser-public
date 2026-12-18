"""Artifacts, entities, communications graph, timeline."""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from ..identity import identities, norm_name
from ..items import summaries
from ..search import QueryError, build_where, fts_expression, parse_query
from ..state import state_of
from ..util import chunks, iso, jloads, qmarks, time_param

router = APIRouter()
SANE_MIN = 315532800  # 1980-01-01: earlier timestamps are almost always bogus defaults


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def _page(page: int, page_size: int, default: int = 100, mx: int = 1000) -> tuple[int, int]:
    return max(1, page or 1), min(mx, max(1, page_size or default))


# ----------------------------------------------------------------- artifacts
@router.get("/cases/{c}/artifacts")
def artifacts(c: str, request: Request, type: str | None = None, category: str | None = None, q: str | None = None,
              item_id: int | None = None, date_from: str | None = None, date_to: str | None = None, page: int = 1,
              page_size: int = 100, sort: str = "ts", dir: str = "desc", locator: str | None = None,
              tag: str | None = None):
    page, page_size = _page(page, page_size)
    w, p = [], []
    if tag and tag.strip():   # artifact tags (analyser/features/artifact_tags.py): "any" | "none" | tag ids
        from analyser.features.artifact_tags import tag_filter
        tw_, tp_ = tag_filter(tag)
        w.append(tw_)
        p += tp_
    if locator:   # locator prefix, e.g. 'mobile:android:whatsapp:' (Devices & apps page -> artifacts of one app)
        w.append("a.locator LIKE ? ESCAPE '\\'")
        p.append(locator.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    cats = _csv(category)
    if cats:
        w.append(f"a.category IN ({qmarks(len(cats))})")
        p += cats
    if item_id is not None:
        w.append("a.item_id = ?")
        p.append(item_id)
    df, dt = time_param(date_from, "date_from"), time_param(date_to, "date_to", True)
    if df is not None:
        w.append("a.ts >= ?")
        p.append(df)
    if dt is not None:
        w.append("a.ts <= ?")
        p.append(dt)
    res = {"total": 0, "types": [], "items": []}
    if q and q.strip():
        try:
            expr = fts_expression(q)
        except QueryError as e:
            return dict(res, query_error=str(e))
        if expr:
            w.append("a.id IN (SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH ?)")
            p.append(expr)
    types = _csv(type)
    tw, tp = list(w), list(p)
    if types:
        tw.append(f"a.type IN ({qmarks(len(types))})")
        tp += types
    order_col = {"ts": "a.ts", "type": "a.type", "title": "a.title COLLATE NOCASE", "id": "a.id",
                 "category": "a.category"}.get(sort, "a.ts")
    d = "ASC" if dir.lower() == "asc" else "DESC"
    wsql = " WHERE " + " AND ".join(w) if w else ""
    twsql = " WHERE " + " AND ".join(tw) if tw else ""
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            res["types"] = [{"value": r[0], "count": r[1]} for r in con.execute(
                f"SELECT a.type, COUNT(*) FROM artifacts a{wsql} GROUP BY a.type ORDER BY 2 DESC", p)]
            res["total"] = con.execute(f"SELECT COUNT(*) FROM artifacts a{twsql}", tp).fetchone()[0]
            rows = con.execute(
                f"SELECT a.id, a.item_id, i.name, a.type, a.category, a.ts, a.title, a.data, a.locator FROM artifacts a "
                f"LEFT JOIN items i ON i.id = a.item_id{twsql} ORDER BY {order_col} IS NULL, {order_col} {d}, a.id "
                f"LIMIT ? OFFSET ?", (*tp, page_size, (page - 1) * page_size)).fetchall()
        except sqlite3.OperationalError as e:
            if "fts5" in str(e) or "no such column" in str(e):
                return dict(res, query_error=f"Invalid query: {str(e).replace('fts5: ', '')}")
            raise
        res["items"] = [{"id": r[0], "item_id": r[1], "item_name": r[2], "type": r[3], "category": r[4],
                         "ts": iso(r[5]), "title": r[6], "data": jloads(r[7], {}), "locator": r[8]} for r in rows]
        from analyser.features.artifact_tags import tags_of
        at = tags_of(con, [x["id"] for x in res["items"]])
        for x in res["items"]:
            if x["id"] in at:
                x["tags"] = [{"id": t["id"], "name": t["name"], "color": t["color"], "note": t["note"]}
                             for t in at[x["id"]]]
    return res


# ------------------------------------------------------------------ entities
@router.get("/cases/{c}/entities")
def entities(c: str, request: Request, type: str | None = None, q: str | None = None, page: int = 1,
             page_size: int = 100, sort: str = "items"):
    page, page_size = _page(page, page_size)
    w, p = [], []
    if q and q.strip():
        w.append("(e.value LIKE ? OR e.display LIKE ?)")
        p += [f"%{q.strip()}%", f"%{q.strip()}%"]
    types = _csv(type)
    tw, tp = list(w), list(p)
    if types:
        tw.append(f"e.type IN ({qmarks(len(types))})")
        tp += types
    wsql = " WHERE " + " AND ".join(w) if w else ""
    twsql = " WHERE " + " AND ".join(tw) if tw else ""
    order = "e.value COLLATE NOCASE ASC" if sort == "value" else "items DESC, hits DESC, e.value"
    with state_of(request).ro(c) as case:
        con = case.db
        type_facet = [{"value": r[0], "count": r[1]} for r in con.execute(
            f"SELECT e.type, COUNT(*) FROM entities e{wsql} GROUP BY e.type ORDER BY 2 DESC", p)]
        total = con.execute(f"SELECT COUNT(*) FROM entities e{twsql}", tp).fetchone()[0]
        rows = con.execute(
            f"SELECT e.id, e.type, e.value, e.display, COUNT(h.item_id) items, COALESCE(SUM(h.count),0) hits "
            f"FROM entities e LEFT JOIN entity_hits h ON h.entity_id = e.id{twsql} GROUP BY e.id ORDER BY {order} "
            f"LIMIT ? OFFSET ?", (*tp, page_size, (page - 1) * page_size)).fetchall()
        cust: dict[int, list] = {}
        for part in chunks([r[0] for r in rows]):
            for eid, name in con.execute(
                    f"SELECT DISTINCT h.entity_id, cu.name FROM entity_hits h JOIN items i ON i.id = h.item_id "
                    f"JOIN custodians cu ON cu.id = i.custodian_id WHERE h.entity_id IN ({qmarks(len(part))}) "
                    f"ORDER BY cu.name", part):
                cust.setdefault(eid, []).append(name)
        return {"total": total, "types": type_facet, "items": [
            {"id": r[0], "type": r[1], "value": r[2], "display": r[3] or r[2], "items": r[4], "hits": r[5],
             "custodians": cust.get(r[0], [])} for r in rows]}


@router.get("/cases/{c}/entities/{eid}")
def entity_detail(c: str, eid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        e = con.execute("SELECT e.id, e.type, e.value, e.display, COUNT(h.item_id), COALESCE(SUM(h.count),0) "
                        "FROM entities e LEFT JOIN entity_hits h ON h.entity_id=e.id WHERE e.id=? GROUP BY e.id",
                        (eid,)).fetchone()
        if e is None:
            raise HTTPException(404, f"Entity not found: {eid}")
        ids = [r[0] for r in con.execute("SELECT item_id FROM entity_hits WHERE entity_id=? ORDER BY count DESC, "
                                         "item_id LIMIT 500", (eid,))]
        return {"entity": {"id": e[0], "type": e[1], "value": e[2], "display": e[3] or e[2], "items": e[4],
                           "hits": e[5]}, "items": summaries(con, ids)}


# --------------------------------------------------------------------- graph
_PHONE = re.compile(r"^\+?[\d\s().-]{5,}$")


def node_type(ident: str) -> str:
    if "@" in ident:
        return "email"
    if _PHONE.match(ident):
        return "phone"
    return "name"


def _owners(con, idt) -> set[str]:
    """Canonical ids of participants that are the custodians themselves (device / mailbox owners)."""
    owners: set[str] = set()
    per: dict[int, dict[str, int]] = {}
    for cid, who, n in con.execute(
            "SELECT i.custodian_id, x.p, COUNT(*) FROM (SELECT item_id, sender p FROM comms UNION ALL "
            "SELECT item_id, recipient FROM comms) x JOIN items i ON i.id = x.item_id "
            "WHERE i.custodian_id IS NOT NULL GROUP BY 1, 2"):
        d = per.setdefault(cid, {})
        canon = idt.resolve(who)
        d[canon] = d.get(canon, 0) + n
    totals = {r[0]: r[1] for r in con.execute(
        "SELECT i.custodian_id, COUNT(*) FROM comms c JOIN items i ON i.id=c.item_id "
        "WHERE i.custodian_id IS NOT NULL GROUP BY 1")}
    names = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    for cid, d in per.items():
        ranked = sorted(d.items(), key=lambda kv: -kv[1])
        if ranked and ranked[0][1] >= 0.5 * totals.get(cid, 1):
            owners.add(ranked[0][0])
        cname = norm_name(names.get(cid))
        first = cname.split()[0] if cname else ""
        for who, _ in ranked[:20]:
            cands = [who, idt.labels.get(who, "")] + idt.aliases.get(who, [])
            for x in cands:
                nx = norm_name(x.split("@")[0] if "@" in x else x)
                if nx and (nx == cname or (len(first) >= 3 and nx.split()[0:1] == [first] and len(cname.split()) == 1)):
                    owners.add(who)
                    break
    return owners


def comm_edges(con, idt, channels: list[str] | None = None) -> tuple[dict, dict]:
    """Identity-resolved message counts per participant and undirected edges between canonical ids."""
    w, p = ["sender <> recipient"], []
    if channels:
        w.append(f"channel IN ({qmarks(len(channels))})")
        p += channels
    counts: dict[str, int] = {}
    edges: dict[tuple, dict] = {}
    for s, r, ch, n, first, last in con.execute(
            f"SELECT sender, recipient, channel, COUNT(*), MIN(ts), MAX(ts) FROM comms "
            f"WHERE {' AND '.join(w)} GROUP BY sender, recipient, channel", p):
        s, r = idt.resolve(s), idt.resolve(r)
        counts[s] = counts.get(s, 0) + n
        counts[r] = counts.get(r, 0) + n
        if s == r:
            continue
        key = (s, r) if s < r else (r, s)
        e = edges.get(key)
        if e is None:
            e = edges[key] = {"source": key[0], "target": key[1], "weight": 0, "first": None, "last": None,
                              "channels": set()}
        e["weight"] += n
        e["channels"].add(ch)
        if first is not None and (e["first"] is None or first < e["first"]):
            e["first"] = first
        if last is not None and (e["last"] is None or last > e["last"]):
            e["last"] = last
    return counts, edges


@router.get("/cases/{c}/graph")
def graph(c: str, request: Request, channel: str | None = None, min_weight: int = 1, limit: int = 150,
          focus: str | None = None):
    limit = min(2000, max(1, limit))
    with state_of(request).ro(c) as case:
        con = case.db
        idt = identities(con)
        counts, edges = comm_edges(con, idt, _csv(channel))
        owners = _owners(con, idt)
    if focus:
        focus = idt.resolve(focus)
        if focus not in counts:
            return {"nodes": [], "edges": []}
        nb = sorted(((e["weight"], e["target"] if e["source"] == focus else e["source"])
                     for e in edges.values() if focus in (e["source"], e["target"]) and e["weight"] >= min_weight),
                    reverse=True)[: limit - 1]
        keep = {focus} | {x[1] for x in nb}
    else:
        keep = set(sorted(counts, key=lambda k: (-counts[k], k))[:limit])
    out_edges = [e for e in edges.values() if e["source"] in keep and e["target"] in keep
                 and e["weight"] >= min_weight]
    out_edges.sort(key=lambda e: -e["weight"])
    nodes = [{"id": k, "label": idt.labels.get(k, k), "type": node_type(k), "count": counts[k],
              "custodian_owner": k in owners, "aliases": idt.aliases.get(k, [])}
             for k in sorted(keep, key=lambda k: -counts[k])]
    return {"nodes": nodes, "edges": [dict(e, first=iso(e["first"]), last=iso(e["last"]),
                                           channels=sorted(e["channels"])) for e in out_edges]}


@router.get("/cases/{c}/graph/messages")
def graph_messages(c: str, request: Request, a: str, b: str | None = None, page: int = 1, page_size: int = 100):
    page, page_size = _page(page, page_size)
    with state_of(request).ro(c) as case:
        con = case.db
        idt = identities(con)
        am = idt.raw_members(a)
        if b:
            bm = idt.raw_members(b)
            qa, qb = qmarks(len(am)), qmarks(len(bm))
            where = (f"((c.sender IN ({qa}) AND c.recipient IN ({qb})) OR "
                     f"(c.sender IN ({qb}) AND c.recipient IN ({qa})))")
            params = [*am, *bm, *bm, *am]
        else:
            qa = qmarks(len(am))
            where, params = f"(c.sender IN ({qa}) OR c.recipient IN ({qa}))", [*am, *am]
        total = con.execute(f"SELECT COUNT(*) FROM comms c WHERE {where}", params).fetchone()[0]
        rows = con.execute(
            f"SELECT c.ts, c.channel, c.sender, c.recipient, c.item_id, c.artifact_id, "
            f"COALESCE(ar.title, em.subject, i.name) FROM comms c LEFT JOIN artifacts ar ON ar.id=c.artifact_id "
            f"LEFT JOIN emails em ON em.item_id=c.item_id LEFT JOIN items i ON i.id=c.item_id WHERE {where} "
            f"ORDER BY c.ts IS NULL, c.ts, c.id LIMIT ? OFFSET ?", (*params, page_size, (page - 1) * page_size))
        return {"total": total, "items": [{"ts": iso(r[0]), "channel": r[1], "sender": r[2], "recipient": r[3],
                                           "item_id": r[4], "artifact_id": r[5], "title": r[6]} for r in rows]}


# ------------------------------------------------------------------ timeline
def _event_sources(con, date_from, date_to, category, q, sane: bool):
    """Returns (items_from_where, items_params, art_from_where|None, art_params)."""
    cats = _csv(category)
    pq = parse_query(q or "")
    iw, ip, _ = build_where(con, {"category": cats} if cats else {}, pq)
    iw.append("COALESCE(i.doc_time, i.mtime) IS NOT NULL")
    aw, ap = ["a.ts IS NOT NULL"], []
    if cats:
        aw.append(f"a.category IN ({qmarks(len(cats))})")
        ap += cats
    lo, hi = time_param(date_from, "date_from"), time_param(date_to, "date_to", True)
    if lo is None and hi is None and sane:
        lo, hi = SANE_MIN, time.time() + 2 * 365 * 86400
    if lo is not None:
        iw.append("COALESCE(i.doc_time, i.mtime) >= ?")
        ip.append(lo)
        aw.append("a.ts >= ?")
        ap.append(lo)
    if hi is not None:
        iw.append("COALESCE(i.doc_time, i.mtime) <= ?")
        ip.append(hi)
        aw.append("a.ts <= ?")
        ap.append(hi)
    if pq.match:
        isrc = "fts_items JOIN items i ON i.id = fts_items.rowid"
        iw.insert(0, "fts_items MATCH ?")
        ip.insert(0, pq.match)
    else:
        isrc = "items i"
        if pq.negative:
            iw.append("i.id NOT IN (SELECT rowid FROM fts_items WHERE fts_items MATCH ?)")
            ip.append(pq.negative)
    art = True
    if q and q.strip():
        if pq.match and ":" not in pq.match:
            aw.append("a.id IN (SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH ?)")
            ap.append(pq.match)
        elif not pq.match and not pq.negative and (pq.shortcuts or pq.size_ops):
            sw, sp, _ = build_where(con, {}, pq, include_dirs=True)
            aw.append(f"a.item_id IN (SELECT i.id FROM items i WHERE {' AND '.join(sw) or '1'})")
            ap += sp
        else:
            art = False
        if pq.shortcuts or pq.size_ops:
            if pq.match:
                sw, sp, _ = build_where(con, {}, pq, include_dirs=True)
                aw.append(f"a.item_id IN (SELECT i.id FROM items i WHERE {' AND '.join(sw) or '1'})")
                ap += sp
    items_fw = f"{isrc} WHERE " + " AND ".join(iw)
    art_fw = "artifacts a WHERE " + " AND ".join(aw) if art else None
    return items_fw, ip, art_fw, ap


BUCKETS = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d", "hour": "%Y-%m-%dT%H"}


def _bucket_start(key: str, bucket: str) -> datetime:
    if bucket == "year":
        return datetime(int(key), 1, 1, tzinfo=timezone.utc)
    if bucket == "month":
        y, m = key.split("-")
        return datetime(int(y), int(m), 1, tzinfo=timezone.utc)
    if bucket == "day":
        return datetime.strptime(key, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return datetime.strptime(key, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)


def _next_bucket(d: datetime, bucket: str) -> datetime:
    if bucket == "year":
        return d.replace(year=d.year + 1)
    if bucket == "month":
        return d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1)
    return datetime.fromtimestamp(d.timestamp() + (86400 if bucket == "day" else 3600), timezone.utc)


@router.get("/cases/{c}/timeline")
def timeline(c: str, request: Request, date_from: str | None = None, date_to: str | None = None,
             bucket: str = "auto", category: str | None = None, q: str | None = None):
    if bucket not in ("auto", *BUCKETS):
        raise HTTPException(400, f"Invalid bucket: {bucket}")
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            ifw, ip, afw, ap = _event_sources(con, date_from, date_to, category, q, sane=True)
        except QueryError as e:
            return {"bucket": bucket if bucket != "auto" else "month", "buckets": [], "query_error": str(e)}
        union = f"SELECT COALESCE(i.doc_time, i.mtime) AS ts, i.category AS cat FROM {ifw}"
        params = list(ip)
        if afw:
            union += f" UNION ALL SELECT a.ts, a.category FROM {afw}"
            params += ap
        try:
            if bucket == "auto":
                lo, hi = con.execute(f"SELECT MIN(ts), MAX(ts) FROM ({union})", params).fetchone()
                span = (hi - lo) if lo is not None else 0
                bucket = "year" if span > 6 * 365 * 86400 else "month" if span > 180 * 86400 else \
                    "day" if span > 3 * 86400 else "hour"
            rows = con.execute(f"SELECT strftime('{BUCKETS[bucket]}', ts, 'unixepoch') b, cat, COUNT(*) "
                               f"FROM ({union}) GROUP BY b, cat ORDER BY b", params).fetchall()
        except sqlite3.OperationalError as e:
            if "fts5" in str(e):
                return {"bucket": bucket, "buckets": [], "query_error": f"Invalid query: {e}"}
            raise
    agg: dict[str, dict] = {}
    for b, cat, n in rows:
        if b is None:
            continue
        d = agg.setdefault(b, {"count": 0, "by_category": {}})
        d["count"] += n
        d["by_category"][cat or "Unknown"] = d["by_category"].get(cat or "Unknown", 0) + n
    out = []
    keys = sorted(agg)
    if keys:
        cur, end = _bucket_start(keys[0], bucket), _bucket_start(keys[-1], bucket)
        fmt = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d", "hour": "%Y-%m-%dT%H"}[bucket]
        n_guard = 0
        while cur <= end and n_guard < 5000:
            k = cur.strftime(fmt)
            d = agg.get(k, {"count": 0, "by_category": {}})
            out.append({"t": cur.strftime("%Y-%m-%dT%H:%M:%SZ"), "count": d["count"], "by_category": d["by_category"]})
            cur = _next_bucket(cur, bucket)
            n_guard += 1
        if n_guard >= 5000:  # too sparse to gap-fill: return only populated buckets
            out = [{"t": _bucket_start(k, bucket).strftime("%Y-%m-%dT%H:%M:%SZ"), **agg[k]} for k in keys]
    return {"bucket": bucket, "buckets": out}


@router.get("/cases/{c}/timeline/events")
def timeline_events(c: str, request: Request, date_from: str | None = None, date_to: str | None = None,
                    category: str | None = None, q: str | None = None, page: int = 1, page_size: int = 100,
                    dir: str = "asc"):
    page, page_size = _page(page, page_size)
    d = "DESC" if dir.lower() == "desc" else "ASC"
    with state_of(request).ro(c) as case:
        con = case.db
        try:
            ifw, ip, afw, ap = _event_sources(con, date_from, date_to, category, q, sane=False)
        except QueryError as e:
            return {"total": 0, "items": [], "query_error": str(e)}
        union = (f"SELECT COALESCE(i.doc_time, i.mtime) AS ts, 'item' AS kind, i.id AS id, i.id AS item_id, "
                 f"i.category AS category, COALESCE((SELECT subject FROM emails em WHERE em.item_id = i.id), i.name) "
                 f"AS title, CASE WHEN i.doc_time IS NOT NULL THEN 'doc_time' ELSE 'mtime' END AS field FROM {ifw}")
        params = list(ip)
        if afw:
            union += (f" UNION ALL SELECT a.ts, 'artifact', a.id, a.item_id, a.category, a.title, a.type "
                      f"FROM {afw}")
            params += ap
        try:
            total = con.execute(f"SELECT COUNT(*) FROM ({union})", params).fetchone()[0]
            rows = con.execute(f"SELECT * FROM ({union}) ORDER BY ts {d}, kind, id LIMIT ? OFFSET ?",
                               (*params, page_size, (page - 1) * page_size)).fetchall()
        except sqlite3.OperationalError as e:
            if "fts5" in str(e):
                return {"total": 0, "items": [], "query_error": f"Invalid query: {e}"}
            raise
        return {"total": total, "items": [{"ts": iso(r[0]), "kind": r[1], "id": r[2], "item_id": r[3],
                                           "category": r[4], "title": r[5], "field": r[6]} for r in rows]}
