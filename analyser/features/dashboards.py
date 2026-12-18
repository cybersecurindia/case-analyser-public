"""Dashboards / pivots: a measure broken down by up to two dimensions, as a pivot table and a chart.

  GET    /api/cases/{c}/dashboards/options          -> {measures, dimensions}   (dimension list incl. coding fields)
  POST   /api/cases/{c}/dashboards/pivot            Spec -> Pivot
  POST   /api/cases/{c}/dashboards/drill            {spec, row?, col?} -> {q, filters, count, exact, truncated}
  GET    /api/cases/{c}/dashboards                  -> {items: Saved[]}
  POST   /api/cases/{c}/dashboards                  {name, spec} -> Saved
  PUT    /api/cases/{c}/dashboards/{id}             {name?, spec?} -> Saved
  DELETE /api/cases/{c}/dashboards/{id}
  POST   /api/cases/{c}/dashboards/png              {png_base64, title?, spec?} -> {file, sha256, bytes}
  Excel: POST /api/cases/{c}/xlsx {kind: 'pivot', params: {spec}} (analyser/features/xlsx_export.py).

Spec: {measure: items|emails|messages|bytes|keyword_hits, rows: Dim|null, cols: Dim|null,
       chart: bar|stacked|line|heat, scope: SearchRequest|null, keyword_list: id|null, top: 1..200}
Dim: custodian | category | evidence | file_type | language | sender_domain | tag | coding:<field key> |
     year | month | week | day.

Counting rules (shown in the UI and in the Excel source sheet):
  items / bytes   every non-folder item (all copies of duplicates), its date = document date, else modified time
  emails          items with e-mail metadata; date = sent time (else document date / modified time)
  messages        chat-message records; date = message time; other dimensions come from the source item
  keyword_hits    sum of stored keyword-list hits (optionally one list); date = the item's date
  Multi-valued dimensions (tag, multi-choice coding) count an item once under each of its values; row and column
  totals are computed separately, so they count each unit once (a total may be less than the sum of its cells).
  Time buckets are UTC calendar periods; weeks start on Monday.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.search import QueryError, matching_ids
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, jloads, qmarks

router = APIRouter()

MEASURES = {"items": "Items", "emails": "E-mails", "messages": "Chat messages", "bytes": "Bytes",
            "keyword_hits": "Keyword hits"}
BASE_DIMS = {"custodian": "Custodian", "category": "Category", "evidence": "Evidence", "file_type": "File type",
             "language": "Language", "sender_domain": "Sender domain", "tag": "Tag", "year": "Year",
             "month": "Month", "week": "Week", "day": "Day"}
TIME_DIMS = ("year", "month", "week", "day")
CHARTS = ("bar", "stacked", "line", "heat")
DEFAULT_TOP = 30
MAX_TIME_BUCKETS = 400
DRILL_MAX_IDS = 2000
NO_DATE = "(no date)"


class SpecError(ValueError):
    pass


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ============================================================================ spec
def coding_fields(con) -> list[dict]:
    try:
        return [{"key": r[0], "label": r[1], "kind": r[2], "id": r[3]} for r in con.execute(
            "SELECT key, label, kind, id FROM review_fields WHERE active=1 AND kind IN ('single','multi','flag') "
            "ORDER BY position, id")]
    except Exception:  # noqa: BLE001 - review schema absent
        return []


def dim_label(con, d: str | None) -> str | None:
    if d is None:
        return None
    if d.startswith("coding:"):
        f = next((x for x in coding_fields(con) if x["key"] == d[7:]), None)
        return f"Coding: {f['label']}" if f else d
    return BASE_DIMS.get(d, d)


def normalise_spec(body: dict | None, con=None) -> dict:
    b = body or {}
    if not isinstance(b, dict):
        raise SpecError("spec must be an object")
    m = b.get("measure") or "items"
    if m not in MEASURES:
        raise SpecError(f"Unknown measure: {m}")
    dims = []
    for k in ("rows", "cols"):
        d = b.get(k) or None
        if d is not None:
            d = str(d)
            if d not in BASE_DIMS and not re.fullmatch(r"coding:[A-Za-z0-9_.-]{1,80}", d):
                raise SpecError(f"Unknown dimension: {d}")
        dims.append(d)
    if dims[0] is None and dims[1] is not None:
        dims = [dims[1], None]
    if dims[0] is not None and dims[0] == dims[1]:
        raise SpecError("Pick two different dimensions")
    chart = b.get("chart") or "bar"
    if chart not in CHARTS:
        raise SpecError(f"Unknown chart: {chart}")
    scope = b.get("scope")
    if scope is not None and not isinstance(scope, dict):
        raise SpecError("scope must be a search request object")
    if scope is not None and not (str(scope.get("q") or "").strip() or scope.get("filters")):
        scope = None
    try:
        top = max(1, min(200, int(b.get("top") or DEFAULT_TOP)))
        kl = int(b["keyword_list"]) if b.get("keyword_list") not in (None, "") else None
    except (TypeError, ValueError):
        raise SpecError("top and keyword_list must be numbers")
    return {"measure": m, "rows": dims[0], "cols": dims[1], "chart": chart,
            "scope": {k: scope.get(k) for k in ("q", "filters", "fuzzy") if scope.get(k) not in (None, "", {})}
            if scope else None, "keyword_list": kl, "top": top}


# ============================================================================ SQL
def _unit(spec: dict) -> tuple[str, list]:
    m = spec["measure"]
    if m in ("items", "bytes"):
        w = "COALESCE(i.size, 0)" if m == "bytes" else "1"
        return (f"SELECT i.id AS iid, {w} AS w, COALESCE(i.doc_time, i.mtime) AS ts FROM items i WHERE i.is_dir = 0",
                [])
    if m == "emails":
        return ("SELECT i.id AS iid, 1 AS w, COALESCE(e.sent_at, i.doc_time, i.mtime) AS ts FROM emails e "
                "JOIN items i ON i.id = e.item_id", [])
    if m == "messages":
        return ("SELECT a.item_id AS iid, 1 AS w, a.ts AS ts FROM artifacts a WHERE a.type = 'chat.message'", [])
    if spec.get("keyword_list"):
        return ("SELECT kh.item_id AS iid, kh.count AS w, COALESCE(i.doc_time, i.mtime) AS ts FROM keyword_hits kh "
                "JOIN keywords k ON k.id = kh.keyword_id JOIN items i ON i.id = kh.item_id WHERE k.list_id = ?",
                [spec["keyword_list"]])
    return ("SELECT kh.item_id AS iid, kh.count AS w, COALESCE(i.doc_time, i.mtime) AS ts FROM keyword_hits kh "
            "JOIN items i ON i.id = kh.item_id", [])


def _dim(con, d: str, n: int) -> tuple[str, str, list]:
    """(join sql, value expression, params) for dimension d; n disambiguates aliases."""
    a = f"d{n}"
    if d == "custodian":
        return f"LEFT JOIN custodians {a} ON {a}.id = i.custodian_id", f"COALESCE({a}.name, '(no custodian)')", []
    if d == "evidence":
        return f"LEFT JOIN evidence {a} ON {a}.id = i.evidence_id", f"COALESCE({a}.label, '(unknown)')", []
    if d == "category":
        return "", "COALESCE(NULLIF(i.category, ''), '(none)')", []
    if d == "file_type":
        return "", "COALESCE(NULLIF(i.ext, ''), '(no extension)')", []
    if d == "language":
        return "", "COALESCE(NULLIF(i.lang, ''), '(not detected)')", []
    if d == "sender_domain":
        return (f"LEFT JOIN emails {a} ON {a}.item_id = i.id",
                f"CASE WHEN {a}.item_id IS NULL THEN '(not an e-mail)' WHEN instr({a}.from_addr, '@') > 0 THEN "
                f"lower(substr({a}.from_addr, instr({a}.from_addr, '@') + 1)) ELSE '(no sender address)' END", [])
    if d == "tag":
        return (f"LEFT JOIN (SELECT it.item_id, t.name AS v FROM item_tags it JOIN tags t ON t.id = it.tag_id) {a} "
                f"ON {a}.item_id = i.id", f"COALESCE({a}.v, '(untagged)')", [])
    if d.startswith("coding:"):
        f = next((x for x in coding_fields(con) if x["key"] == d[7:]), None)
        if f is None:
            raise SpecError(f"Unknown coding field: {d[7:]}")
        return (f"LEFT JOIN (SELECT rc.item_id, CASE WHEN json_type(rc.value) = 'true' THEN 'Yes' ELSE j.value END "
                f"AS v FROM review_coding rc, json_each(CASE WHEN json_type(rc.value) = 'array' THEN rc.value ELSE "
                f"json_array(json(rc.value)) END) j WHERE rc.field_id = ?) {a} ON {a}.item_id = i.id",
                f"COALESCE({a}.v, '(not coded)')", [f["id"]])
    fmt = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d"}.get(d)
    if fmt:
        return "", f"COALESCE(strftime('{fmt}', u.ts, 'unixepoch'), '{NO_DATE}')", []
    if d == "week":
        return "", f"COALESCE(date(u.ts, 'unixepoch', '-6 days', 'weekday 1'), '{NO_DATE}')", []
    raise SpecError(f"Unknown dimension: {d}")


def _from(con, spec: dict, scoped: bool) -> tuple[str, list, list[str]]:
    usql, up = _unit(spec)
    joins, exprs, params = [], [], list(up)
    for n, d in enumerate((spec["rows"], spec["cols"])):
        if d is None:
            exprs.append("'__all'")
            continue
        j, e, p = _dim(con, d, n)
        if j:
            joins.append(j)
            params += p
        exprs.append(e)
    where = " WHERE i.id IN (SELECT id FROM temp._dscope)" if scoped else " WHERE 1"
    sql = f"FROM ({usql}) u JOIN items i ON i.id = u.iid {' '.join(joins)}{where}"
    return sql, params, exprs


def _agg(spec: dict) -> str:
    return "COALESCE(SUM(u.w), 0)" if spec["measure"] in ("bytes", "keyword_hits") else "COUNT(*)"


def _scope(con, spec: dict) -> bool:
    con.execute("DROP TABLE IF EXISTS temp._dscope")
    if not spec.get("scope"):
        return False
    try:
        ids = matching_ids(con, spec["scope"])
    except QueryError as e:
        raise SpecError(f"Scope query: {e}")
    con.execute("CREATE TEMP TABLE _dscope(id INTEGER PRIMARY KEY)")
    con.executemany("INSERT INTO temp._dscope(id) VALUES (?)", [(x,) for x in ids])
    return True


def _label(d: str | None, k: str) -> str:
    if d == "week" and k != NO_DATE:
        return f"Week of {k}"
    if d == "month" and k != NO_DATE:
        try:
            dt = datetime.strptime(k, "%Y-%m")
            return dt.strftime("%b %Y")
        except ValueError:
            return k
    return k


def _order_keys(d: str | None, totals: dict, top: int) -> tuple[list[str], int]:
    keys = list(totals)
    if d in TIME_DIMS:
        keys.sort(key=lambda k: (k == NO_DATE, k))
        if len(keys) > MAX_TIME_BUCKETS:
            return keys[:MAX_TIME_BUCKETS], len(keys) - MAX_TIME_BUCKETS
        return keys, 0
    keys.sort(key=lambda k: (-totals[k], k.lower()))
    return keys[:top], max(0, len(keys) - top)


def _fill_time(d: str | None, keys: list[str]) -> list[str]:
    """Insert empty periods between the first and last dated bucket (month/week/day/year) so charts read true."""
    if d not in TIME_DIMS:
        return keys
    dated = [k for k in keys if k != NO_DATE]
    if len(dated) < 2:
        return keys
    out: list[str] = []
    try:
        if d == "year":
            out = [str(y) for y in range(int(dated[0]), int(dated[-1]) + 1)]
        elif d == "month":
            y, m = map(int, dated[0].split("-"))
            ey, em = map(int, dated[-1].split("-"))
            while (y, m) <= (ey, em):
                out.append(f"{y:04d}-{m:02d}")
                y, m = (y + (m == 12), m % 12 + 1)
        else:
            step = 7 if d == "week" else 1
            cur, end = date.fromisoformat(dated[0]), date.fromisoformat(dated[-1])
            while cur <= end:
                out.append(cur.isoformat())
                cur += timedelta(days=step)
    except ValueError:
        return keys
    if len(out) > MAX_TIME_BUCKETS:
        return keys
    return out + ([NO_DATE] if NO_DATE in keys else [])


def pivot(con, spec: dict) -> dict:
    """Compute the pivot (spec = normalise_spec output)."""
    t0 = time.perf_counter()
    scoped = _scope(con, spec)
    try:
        frm, params, (er, ec) = _from(con, spec, scoped)
        agg = _agg(spec)
        grand = con.execute(f"SELECT {agg} FROM ({_unit(spec)[0]}) u JOIN items i ON i.id = u.iid"
                            + (" WHERE i.id IN (SELECT id FROM temp._dscope)" if scoped else ""),
                            _unit(spec)[1]).fetchone()[0]
        rt = {str(k): v for k, v in con.execute(f"SELECT {er} AS r, {agg} {frm} GROUP BY r", params)}
        ct = {str(k): v for k, v in con.execute(f"SELECT {ec} AS c, {agg} {frm} GROUP BY c", params)}
        cells: dict[tuple, float] = {(str(r), str(c)): v for r, c, v in con.execute(
            f"SELECT {er} AS r, {ec} AS c, {agg} {frm} GROUP BY r, c", params)}
    finally:
        con.execute("DROP TABLE IF EXISTS temp._dscope")
    rkeys, rmore = _order_keys(spec["rows"], rt, spec["top"])
    ckeys, cmore = _order_keys(spec["cols"], ct, max(1, min(spec["top"], 40)))
    rkeys, ckeys = _fill_time(spec["rows"], rkeys), _fill_time(spec["cols"], ckeys)
    matrix = [[cells.get((r, c), 0) for c in ckeys] for r in rkeys]
    mlabel = MEASURES[spec["measure"]]
    return {
        "spec": spec, "measure": spec["measure"], "measure_label": mlabel,
        "row_dim": spec["rows"], "col_dim": spec["cols"],
        "row_label": dim_label(con, spec["rows"]), "col_label": dim_label(con, spec["cols"]),
        "rows": [{"key": k, "label": _label(spec["rows"], k) if spec["rows"] else mlabel, "total": rt.get(k, 0)}
                 for k in rkeys],
        "cols": [{"key": k, "label": _label(spec["cols"], k) if spec["cols"] else mlabel, "total": ct.get(k, 0)}
                 for k in ckeys],
        "values": matrix, "grand_total": grand,
        "rows_omitted": rmore, "cols_omitted": cmore,
        "multi_valued": any(d and (d == "tag" or d.startswith("coding:")) for d in (spec["rows"], spec["cols"])),
        "time_basis": "UTC calendar periods; weeks start on Monday",
        "took_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


# ============================================================================ drill-down
def _date_range(d: str, k: str) -> tuple[str, str] | None:
    if k == NO_DATE:
        return None
    if d == "week":
        start = date.fromisoformat(k)
        return start.isoformat(), (start + timedelta(days=6)).isoformat()
    return k, k                      # year / month / day: parse_time end_of_period covers the whole period


def drill(con, spec: dict, row: str | None, col: str | None) -> dict:
    """Search request (q + filters) that lists the items behind a cell (or a row / column total)."""
    dims = [(spec["rows"], row), (spec["cols"], col)]
    dims = [(d, v) for d, v in dims if d is not None and v is not None]
    filters: dict = {}
    exact = spec["measure"] in ("items", "bytes") and not spec.get("scope")
    for d, v in dims:
        if not exact:
            break
        if d == "custodian" and v != "(no custodian)":
            filters["custodian"] = [v]
        elif d == "category" and v != "(none)":
            filters["category"] = [v]
        elif d == "file_type" and v != "(no extension)":
            filters["ext"] = [v]
        elif d == "evidence":
            ids = [r[0] for r in con.execute("SELECT id FROM evidence WHERE label=?", (v,))]
            if len(ids) == 1:
                filters["evidence"] = ids
            else:
                exact = False
        elif d == "tag" and v != "(untagged)":
            r = con.execute("SELECT id FROM tags WHERE name=?", (v,)).fetchone()
            if r:
                filters["tag"] = [r[0]]
            else:
                exact = False
        elif d in TIME_DIMS and _date_range(d, v) and "date_from" not in filters:
            filters["date_from"], filters["date_to"] = _date_range(d, v)
            filters["date_field"] = "doc_time"
        else:
            exact = False
    if exact:
        return {"q": "", "filters": filters, "exact": True, "truncated": False}
    scoped = _scope(con, spec)
    try:
        frm, params, (er, ec) = _from(con, spec, scoped)
        w, p = [], []
        if spec["rows"] is not None and row is not None:
            w.append(f"{er} = ?")
            p.append(row)
        if spec["cols"] is not None and col is not None:
            w.append(f"{ec} = ?")
            p.append(col)
        cond = "".join(f" AND {x}" for x in w)
        ids = [r[0] for r in con.execute(f"SELECT DISTINCT i.id {frm}{cond} ORDER BY i.id LIMIT ?",
                                         (*params, *p, DRILL_MAX_IDS + 1))]
    finally:
        con.execute("DROP TABLE IF EXISTS temp._dscope")
    trunc = len(ids) > DRILL_MAX_IDS
    return {"q": "", "filters": {"ids": ids[:DRILL_MAX_IDS]}, "exact": False, "truncated": trunc,
            "count": min(len(ids), DRILL_MAX_IDS)}


# ============================================================================ Excel
def xlsx_sheet(book, res: dict):
    from .xlsx_export import col
    rl = res["row_label"] or res["measure_label"]
    num = "num" if res["measure"] == "bytes" else "int"
    cols = [col("r", rl, "text", 28)] + [col(f"c{i}", str(c["label"]), num, 14) for i, c in enumerate(res["cols"])]
    if res["col_dim"]:
        cols.append(col("t", "Total", num, 14))
    sh = book.sheet("Pivot", cols)
    for r, vals in zip(res["rows"], res["values"]):
        sh.append([r["label"], *vals] + ([r["total"]] if res["col_dim"] else []))
    if res["row_dim"]:
        sh.append(["Total", *[c["total"] for c in res["cols"]]] + ([res["grand_total"]] if res["col_dim"] else []))
    notes = book.sheet("Pivot notes", [col("k", "Item", "text", 26), col("v", "Value", "long", 100)])
    for k, v in (("Measure", res["measure_label"]), ("Rows", res["row_label"] or "—"),
                 ("Columns", res["col_label"] or "—"), ("Grand total", res["grand_total"]),
                 ("Row values omitted (beyond top N)", res["rows_omitted"]),
                 ("Column values omitted (beyond top N)", res["cols_omitted"]),
                 ("Time buckets", res["time_basis"]),
                 ("Counting rules", "Items/bytes: every non-folder item incl. duplicate copies; e-mails: items with "
                                    "e-mail metadata; messages: chat-message records; keyword hits: stored hit counts. "
                                    "Multi-valued dimensions (tags, multi-choice coding) count an item under each "
                                    "value; totals count each unit once.")):
        notes.append([k, v])


# ============================================================================ endpoints
def _spec_or_400(body, con=None) -> dict:
    try:
        return normalise_spec(body, con)
    except SpecError as e:
        _bad(str(e))


@router.get("/cases/{c}/dashboards/options")
def options(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        dims = [{"key": k, "label": v} for k, v in BASE_DIMS.items()]
        dims += [{"key": f"coding:{f['key']}", "label": f"Coding: {f['label']}"} for f in coding_fields(con)]
        lists = [{"id": r[0], "name": r[1]} for r in con.execute("SELECT id, name FROM keyword_lists ORDER BY name")]
    return {"measures": [{"key": k, "label": v} for k, v in MEASURES.items()], "dimensions": dims,
            "charts": list(CHARTS), "keyword_lists": lists}


@router.post("/cases/{c}/dashboards/pivot")
def pivot_endpoint(c: str, request: Request, body: dict = Body(...)):
    spec = _spec_or_400(body)
    with state_of(request).ro(c) as case:
        try:
            return pivot(case.db, spec)
        except SpecError as e:
            _bad(str(e))


@router.post("/cases/{c}/dashboards/drill")
def drill_endpoint(c: str, request: Request, body: dict = Body(...)):
    spec = _spec_or_400((body or {}).get("spec"))
    with state_of(request).ro(c) as case:
        try:
            return drill(case.db, spec, body.get("row"), body.get("col"))
        except SpecError as e:
            _bad(str(e))


def _saved(r) -> dict:
    return {"id": r["id"], "name": r["name"], "spec": jloads(r["spec"], {}), "created_at": iso(r["created_at"]),
            "created_by": r["created_by"], "updated_at": iso(r["updated_at"]), "updated_by": r["updated_by"]}


@router.get("/cases/{c}/dashboards")
def list_saved(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return {"items": [_saved(r) for r in case.db.execute("SELECT * FROM dashboards ORDER BY name COLLATE NOCASE, id")]}


def _name(v) -> str:
    n = " ".join(str(v or "").split())[:120]
    if not n:
        _bad("name is required")
    return n


@router.post("/cases/{c}/dashboards")
def create_saved(c: str, request: Request, body: dict = Body(...)):
    name = _name((body or {}).get("name"))
    spec = _spec_or_400((body or {}).get("spec"))
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        cur = case.db.execute("INSERT INTO dashboards(name, spec, created_at, created_by) VALUES (?,?,?,?)",
                              (name, json.dumps(spec, sort_keys=True), time.time(), actor))
        did = cur.lastrowid
        case.audit("dashboard.create", actor=actor, target=str(did), detail={"name": name, "spec": spec})
        return _saved(case.db.execute("SELECT * FROM dashboards WHERE id=?", (did,)).fetchone())


@router.put("/cases/{c}/dashboards/{did}")
def update_saved(c: str, did: int, request: Request, body: dict = Body(...)):
    body = body or {}
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT * FROM dashboards WHERE id=?", (did,)).fetchone()
        if r is None:
            _bad(f"Dashboard not found: {did}", 404)
        name = _name(body["name"]) if "name" in body else r["name"]
        spec = _spec_or_400(body["spec"]) if "spec" in body else jloads(r["spec"], {})
        case.db.execute("UPDATE dashboards SET name=?, spec=?, updated_at=?, updated_by=? WHERE id=?",
                        (name, json.dumps(spec, sort_keys=True), time.time(), actor, did))
        case.audit("dashboard.update", actor=actor, target=str(did), detail={"name": name, "spec": spec})
        return _saved(case.db.execute("SELECT * FROM dashboards WHERE id=?", (did,)).fetchone())


@router.delete("/cases/{c}/dashboards/{did}")
def delete_saved(c: str, did: int, request: Request):
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT * FROM dashboards WHERE id=?", (did,)).fetchone()
        if r is None:
            _bad(f"Dashboard not found: {did}", 404)
        case.db.execute("DELETE FROM dashboards WHERE id=?", (did,))
        case.audit("dashboard.delete", actor=actor_of(request), target=str(did), detail={"name": r["name"]})
    return {"deleted": did}


@router.post("/cases/{c}/dashboards/png")
def save_png(c: str, request: Request, body: dict = Body(...)):
    raw = str((body or {}).get("png_base64") or "")
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception:  # noqa: BLE001
        _bad("png_base64 is not valid base64")
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 20 * 1024 * 1024:
        _bad("Not a PNG image (or larger than 20 MB)")
    st = state_of(request)
    with st.rw(c) as case:
        out = os.path.join(case.path, "exports")
        os.makedirs(out, exist_ok=True)
        name = f"dashboard-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}.png"
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
        sha = hashlib.sha256(data).hexdigest()
        case.audit("dashboard.export_png", actor=actor_of(request), target=name, detail={
            "file": name, "sha256": sha, "bytes": len(data), "title": (body or {}).get("title"),
            "spec": (body or {}).get("spec")})
    return {"file": name, "sha256": sha, "bytes": len(data)}
