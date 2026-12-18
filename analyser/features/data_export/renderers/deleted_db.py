"""Deleted database records of the data export: ``db.recovered_record`` (WAL / rollback journal / free pages / free
space, analyser/extract/sqlite_sidecars.py) and ``sqlite.recovered_record`` (free space of SQLite databases found
on disk images, analyser/ingest/carve_ingest.py) as one table per source database and table.

Layout under ``out_dir`` (the engine passes ``<dest>/Deleted/Database records`` in the deleted mode):
  <database name> (item <id>)/<table>.csv|.xlsx|.html      columns: provenance + the recovered values by column name
  _index.csv|.xlsx                                         one row per database / table with counts per source
Records are reported as recovered, never merged into live rows; incomplete records are flagged (complete = No).
"""
from __future__ import annotations

import json
import os

from analyser.api.util import qmarks

from . import htmlpages as H
from .app_data import _Ctx, _Cancelled
from .common import RECOVERED_DB_TYPES, Clock, CsvOut, Names, RenderError, XlsxOut, load_data, query_where, \
    safe_name, text_of

SOURCE_TEXT = {"wal": "write-ahead log (-wal) page version", "journal": "rollback journal (-journal) page",
               "freelist": "free (unused) database page", "freespace": "free space inside a database page"}
PROV = [("aid", "Record ID", "int"), ("recovered", "Recovered from", "short"), ("method", "Method / detail", "text"),
        ("sidecar", "Sidecar file", "text"), ("frame", "WAL frame", "int"), ("jrec", "Journal record", "int"),
        ("page", "Page", "int"), ("offset", "Byte offset", "int"), ("offset_in", "Offset relative to", "text"),
        ("complete", "Complete", "short"), ("rowid", "Row ID", "int")]
TAIL = [("tags", "Tags", "text"), ("ke", "Key evidence (rank)", "int"), ("note", "Note", "long"),
        ("loc", "Locator", "text")]
MAX_VALUE_COLS = 120


def _norm(typ: str, d: dict) -> dict:
    """Both recovered-record shapes -> one provenance dict."""
    rec = d.get("recovered")
    src = d.get("source")
    if not isinstance(rec, str):
        rec = "freelist" if src == "freelist_page" else "freespace"
    method = d.get("wal_frame_state_text") or (str(src).replace("_", " ") if src else None) or SOURCE_TEXT.get(rec)
    return {"recovered": rec, "method": method, "sidecar": d.get("sidecar"), "frame": d.get("frame"),
            "jrec": d.get("record"), "page": d.get("page"), "offset": d.get("offset"),
            "offset_in": d.get("offset_in") or ("database file" if typ == "sqlite.recovered_record" else None),
            "complete": "Yes" if d.get("complete") else "No", "rowid": d.get("rowid"), "note": d.get("note"),
            "table": d.get("table") or "(unknown table)", "values": d.get("values") if isinstance(d.get("values"), dict)
            else {f"col{i}": v for i, v in enumerate(d.get("values") or [])}}


def _value(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(v, bytes):
        return v.hex()
    return v


def deleted_db_records(case, query: dict | None, out_dir: str, formats=("csv", "xlsx"), tz: str | None = "Asia/Kolkata",
                       *, generated_at: float | None = None, actor: str | None = None, page_size: int = H.PAGE_SIZE,
                       progress=None, cancel=None) -> dict:
    """Write the recovered database records selected by ``query`` (common.query_where; the recovered record types
    are added automatically). formats: csv, xlsx, html. Returns {files, rows: {"<db folder>/<table>": n},
    databases, tables, by_source: {wal|journal|freelist|freespace: n}, warnings, zone, cancelled}."""
    ctx = _Ctx(case, out_dir, [f for f in (formats or ("csv", "xlsx")) if f != "kml"], tz, None, generated_at, actor,
               page_size, progress, cancel)
    con = ctx.con
    where, params, _ = query_where(con, query)
    tq = f"a.type IN ({qmarks(len(RECOVERED_DB_TYPES))})"
    # group: (item_id, table) -> ids (ids only; rows are read per table in batches)
    groups: dict[tuple[int, str], list[int]] = {}
    for aid, iid, table in con.execute(
            f"SELECT a.id, a.item_id, COALESCE(json_extract(a.data, '$.table'), '(unknown table)') FROM artifacts a "
            f"WHERE ({where}) AND {tq} ORDER BY a.item_id, a.id", (*params, *RECOVERED_DB_TYPES)):
        groups.setdefault((iid, str(table)), []).append(aid)
    if not groups:
        return {"files": [], "rows": {}, "databases": 0, "tables": 0, "by_source": {}, "warnings": [],
                "zone": ctx.clock.label, "cancelled": False}
    os.makedirs(ctx.out_dir, exist_ok=True)
    items = ctx.items(sorted({k[0] for k in groups}))
    db_names, folders, tnames = Names(), {}, {}
    for iid in sorted({k[0] for k in groups}):
        it = items.get(iid)
        folders[iid] = db_names.take(safe_name(f"{(it[4] if it else None) or 'database'} (item {iid})", 100))
        tnames[iid] = Names()
    by_source: dict[str, int] = {}
    index_rows = []
    links = []
    cancelled = False
    try:
        for (iid, table), ids in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1].lower())):
            folder = os.path.join(ctx.out_dir, folders[iid])
            os.makedirs(folder, exist_ok=True)
            stem = tnames[iid].take(safe_name(table, 80))
            n, counts, first_html = _table(ctx, iid, table, ids, folder, stem, items.get(iid))
            for k, v in counts.items():
                by_source[k] = by_source.get(k, 0) + v
            ctx.rows[f"{folders[iid]}/{stem}"] = n
            it = items.get(iid) or (iid, None, None, None, None, None)
            index_rows.append([folders[iid], table, n, *(counts.get(k, 0) for k in SOURCE_TEXT), iid, it[1], it[2],
                               ctx._ev.get(it[3]), f"{folders[iid]}/{stem}"])
            if first_html:
                links.append((f"{folders[iid]} \u2014 {table}", f"{folders[iid]}/{first_html}", f"{n:,} records"))
    except _Cancelled:
        cancelled = True
    head = ["Database folder", "Table", "Records", "From WAL", "From journal", "From free pages", "From free space",
            "Source item ID", "Source path (virtual)", "Source SHA-256", "Evidence", "Files (relative, no extension)"]
    if "csv" in ctx.formats:
        p = os.path.join(ctx.out_dir, "_index.csv")
        w = CsvOut(p, head)
        for r in index_rows:
            w.row(r)
        w.close()
        ctx.record(p, "csv", "deleted_db", w.rows)
    if "xlsx" in ctx.formats:
        p = os.path.join(ctx.out_dir, "_index.xlsx")
        x = XlsxOut(p, ctx.clock)
        types = ["text", "text", "int", "int", "int", "int", "int", "int", "path", "hash", "text", "path"]
        sh = x.sheet("Recovered records", [(f"c{i}", h, t) for i, (h, t) in enumerate(zip(head, types))])
        for r in index_rows:
            sh.append(r)
        x.save(ctx.source_rows("Recovered database records", [("Sources", "; ".join(
            f"{k}: {v}" for k, v in SOURCE_TEXT.items()))]), ctx.gen)
        ctx.record(p, "xlsx", "deleted_db", sh.rows)
    if "html" in ctx.formats and links and not cancelled:
        p = os.path.join(ctx.out_dir, "index.html")
        H.write_index(p, "Recovered database records", ctx.html_meta([]), [("Tables", links)])
        ctx.record(p, "html", "deleted_db")
    return {"files": ctx.files, "rows": ctx.rows, "databases": len(folders), "tables": len(groups),
            "by_source": dict(sorted(by_source.items())), "warnings": ctx.warnings, "zone": ctx.clock.label,
            "cancelled": cancelled}


def _table(ctx: _Ctx, iid: int, table: str, ids: list[int], folder: str, stem: str, item):
    con = ctx.con
    # column names: every value key in first-seen order (schema order for known tables)
    cols: list[str] = []
    seen = set()
    rows_cache = []
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for aid, typ, raw, loc in con.execute(f"SELECT id, type, data, locator FROM artifacts WHERE id IN "
                                              f"({qmarks(len(part))}) ORDER BY id", part):
            nd = _norm(typ, load_data(raw))
            for k in nd["values"]:
                if k not in seen and len(cols) < MAX_VALUE_COLS:
                    seen.add(k)
                    cols.append(k)
            if len(rows_cache) < 100_000:
                rows_cache.append((aid, typ, nd, loc))
    cached = len(rows_cache) == len(ids)
    value_cols = [f"{c}" for c in cols]
    head = [x[1] for x in PROV] + value_cols + [x[1] for x in TAIL]
    title = f"Recovered records \u2014 {table}"
    csvw = CsvOut(os.path.join(folder, f"{stem}.csv"), head) if "csv" in ctx.formats else None
    xl = sh = None
    if "xlsx" in ctx.formats:
        xl = XlsxOut(os.path.join(folder, f"{stem}.xlsx"), ctx.clock)
        sh = xl.sheet(table, [*PROV, *((f"v:{c}", c, "text") for c in value_cols), *TAIL])
    pager = None
    if "html" in ctx.formats:
        meta = ctx.html_meta([("Database", f"item {iid} \u2014 {(item[1] if item else '') or ''}", True),
                              ("Database SHA-256", (item[2] if item else "") or "", True), ("Table", table, False),
                              ("Records", f"{len(ids):,}", False)])
        pager = H.Pager(folder, stem, title, meta, len(ids), ctx.page_size, wide=True, table_head=H.table_head(head),
                        note="Recovered records are NOT part of the database as the app sees it. They are shown "
                             "as found; values may be an earlier version of a live row or incomplete "
                             "(Complete = No).")
    counts: dict[str, int] = {}

    def gen():
        if cached:
            yield from rows_cache
            return
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for aid, typ, raw, loc in con.execute(f"SELECT id, type, data, locator FROM artifacts WHERE id IN "
                                                  f"({qmarks(len(part))}) ORDER BY id", part):
                yield aid, typ, _norm(typ, load_data(raw)), loc
    n = 0
    pending: list = []

    def flush():
        tags, ke = ctx.marks.of([p[0] for p in pending])
        for aid, typ, nd, loc in pending:
            counts[nd["recovered"]] = counts.get(nd["recovered"], 0) + 1
            prov = [aid, nd["recovered"], nd["method"], nd["sidecar"], nd["frame"], nd["jrec"], nd["page"],
                    nd["offset"], nd["offset_in"], nd["complete"], nd["rowid"]]
            vals = [_value(nd["values"].get(c)) for c in value_cols]
            tail = [tags.get(aid), ke.get(aid), nd["note"], loc]
            if csvw:
                csvw.row(prov + vals + tail)
            if sh is not None:
                sh.append(prov + [text_of(v) if v is not None else None for v in vals] + tail)
            if pager:
                pager.add(H.table_row(prov + vals + tail, deleted=False))
        ctx.tick(len(pending))
        pending.clear()
    for r in gen():
        pending.append(r)
        n += 1
        if len(pending) >= 500:
            flush()
    if pending:
        flush()
    if csvw:
        csvw.close()
        ctx.record(csvw.path, "csv", "deleted_db", csvw.rows, source_item_id=iid, table=table)
    if xl:
        xl.save(ctx.source_rows(title, [("Database", f"item {iid} {(item[1] if item else '') or ''}"),
                                        ("Database SHA-256", item[2] if item else None), ("Table", table)]), ctx.gen)
        ctx.record(xl.path, "xlsx", "deleted_db", sh.rows, source_item_id=iid, table=table)
    first = None
    if pager:
        pages = pager.close()
        for p in pages:
            ctx.record(p, "html", "deleted_db", None, source_item_id=iid, table=table)
        first = os.path.basename(pages[0])
    return n, counts, first


__all__ = ["deleted_db_records", "RenderError"]
