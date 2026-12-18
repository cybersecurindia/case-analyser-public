"""Bounded, deterministic table sampling and column profiling.

Sample per table (rowid tables): the first ``HEAD`` rows, the last ``TAIL`` rows and ``PROBES`` x ``PROBE_ROWS``
rows read at evenly spaced rowid positions between min(rowid) and max(rowid) - no RANDOM(), so the same database
always gives the same sample. WITHOUT ROWID tables / views: first rows only. Each column is then profiled from the
sample: storage-class mix, null %, distinct ratio, text length statistics, scripts, and the fraction of values
carrying each classifier tag (analyser/extract/app_finder/classifiers.py). Classification is cached per distinct
value and capped at ``MAX_CLASSIFY`` distinct values per column.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time

from . import classifiers as C

HEAD, TAIL, PROBES, PROBE_ROWS = 200, 200, 20, 10
MAX_CLASSIFY = 400
MAX_TABLES = 400
MAX_COLUMNS = 80
MIN_ROWS = 2
SYSTEM_TABLES = {"android_metadata", "sqlite_sequence", "sqlite_stat1", "sqlite_stat2", "sqlite_stat3", "sqlite_stat4",
                 "room_master_table", "metadata", "z_metadata", "z_primarykey", "z_modelcache", "grdb_migrations",
                 "alembic_version", "schema_version", "schema_migrations", "migrations", "__migrations",
                 "flyway_schema_history", "db_version", "version", "_sqliteexpertspecialtable",
                 "sync_state", "properties", "ext_meta", "android_meta"}
FTS_SHADOW = re.compile(r"_(content|segments|segdir|docsize|stat|config|data|idx)$", re.I)


def q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def open_db(path: str) -> sqlite3.Connection:
    import pathlib
    uri = pathlib.Path(path).as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, check_same_thread=False)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    con.execute("PRAGMA query_only=1")
    return con


def list_tables(con) -> list[dict]:
    """User tables worth profiling: {name, sql, skip_reason} sorted by name (system / FTS shadow / virtual skipped)."""
    out = []
    rows = con.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    virtual = {n for n, s in rows if (s or "").upper().lstrip().startswith("CREATE VIRTUAL")}
    for name, sql in rows:
        low = name.lower()
        reason = None
        if low.startswith("sqlite_") or low in SYSTEM_TABLES:
            reason = "system table"
        elif name in virtual:
            reason = "virtual table (full-text index)"
        elif FTS_SHADOW.search(name) and any(name.lower().startswith(v.lower() + "_") for v in virtual):
            reason = "full-text index shadow table"
        out.append({"name": name, "sql": sql or "", "skip": reason})
    return out[:MAX_TABLES]


def columns(con, table: str) -> list[dict]:
    cols = []
    for cid, name, decl, notnull, dflt, pk in con.execute(f"PRAGMA table_info({q(table)})"):
        cols.append({"cid": cid, "name": name, "decl": (decl or "").upper(), "pk": int(pk or 0)})
    return cols


def has_rowid(con, table: str) -> bool:
    try:
        con.execute(f"SELECT rowid FROM {q(table)} LIMIT 1").fetchall()
        return True
    except sqlite3.Error:
        return False


def row_count(con, table: str, deadline: float | None = None) -> int:
    if deadline is not None:
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
    try:
        return int(con.execute(f"SELECT count(*) FROM {q(table)}").fetchone()[0])
    except sqlite3.OperationalError:
        # interrupted: estimate from the rowid range (cheap for rowid tables)
        con.set_progress_handler(None, 0)
        try:
            r = con.execute(f"SELECT max(rowid) FROM {q(table)}").fetchone()
            return int(r[0] or 0)
        except sqlite3.Error:
            return 0
    finally:
        con.set_progress_handler(None, 0)


def sample_rows(con, table: str, cols: list[dict], count: int) -> tuple[list[str], list[tuple], bool]:
    """(column names, rows, rowid_available). Row tuples start with the rowid (or None) followed by the columns."""
    names = [c["name"] for c in cols][:MAX_COLUMNS]
    sel = ", ".join(q(n) for n in names) or "1"
    rid = has_rowid(con, table)
    t = q(table)
    if not rid:
        rows = con.execute(f"SELECT NULL, {sel} FROM {t} LIMIT {HEAD + TAIL}").fetchall()
        return names, rows, False
    if count <= HEAD + TAIL + PROBES * PROBE_ROWS:
        return names, con.execute(f"SELECT rowid, {sel} FROM {t} ORDER BY rowid").fetchall(), True
    seen = set()
    out = []

    def add(rows):
        for r in rows:
            if r[0] not in seen:
                seen.add(r[0])
                out.append(r)
    add(con.execute(f"SELECT rowid, {sel} FROM {t} ORDER BY rowid LIMIT {HEAD}").fetchall())
    lo, hi = con.execute(f"SELECT min(rowid), max(rowid) FROM {t}").fetchone()
    if lo is not None and hi is not None and hi > lo:
        for k in range(1, PROBES + 1):
            pos = lo + (hi - lo) * k // (PROBES + 1)
            add(con.execute(f"SELECT rowid, {sel} FROM {t} WHERE rowid >= ? ORDER BY rowid LIMIT {PROBE_ROWS}",
                            (pos,)).fetchall())
    tail = con.execute(f"SELECT rowid, {sel} FROM {t} ORDER BY rowid DESC LIMIT {TAIL}").fetchall()
    add(reversed(tail))
    out.sort(key=lambda r: r[0])
    return names, out, True


def _stats(xs: list[float]) -> dict:
    if not xs:
        return {}
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / n)
    return {"min": min(xs), "max": max(xs), "avg": round(m, 2), "sd": round(sd, 2)}


def _short(v) -> object:
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return {"blob": len(b), "hex": b[:24].hex()}
    if isinstance(v, str):
        return v[:120]
    return v


def profile_column(name: str, decl: str, pk: int, values: list) -> dict:
    n = len(values)
    nn = [v for v in values if v is not None]
    types = {"int": 0, "float": 0, "text": 0, "blob": 0}
    for v in nn:
        if isinstance(v, bool) or isinstance(v, int):
            types["int"] += 1
        elif isinstance(v, float):
            types["float"] += 1
        elif isinstance(v, (bytes, bytearray, memoryview)):
            types["blob"] += 1
        else:
            types["text"] += 1
    # distinct + tag cache
    counts: dict = {}
    for v in nn:
        k = bytes(v) if isinstance(v, (bytearray, memoryview)) else v
        try:
            counts[k] = counts.get(k, 0) + 1
        except TypeError:
            counts[repr(k)] = counts.get(repr(k), 0) + 1
    distinct = len(counts)
    tagc: dict = {}
    classified = 0
    lens: list = []
    scripts: dict = {}
    words: list = []
    json_keys: dict = {}
    nums: list = []
    for i, (v, c) in enumerate(sorted(counts.items(), key=lambda kv: (-kv[1], repr(kv[0])[:200]))):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            nums.append(float(v))
        if i >= MAX_CLASSIFY:
            continue
        classified += c
        tags = C.tags_of(v)
        for t in tags:
            tagc[t] = tagc.get(t, 0) + c
        if isinstance(v, str):
            s = v.strip()
            lens.extend([len(s)] * min(c, 50))
            words.extend([len(s.split())] * min(c, 50))
            if "prose" in tags or "word" in tags:
                for ch in s[:200]:
                    if C.is_letter(ch):
                        k = C.script_of(ch)
                        scripts[k] = scripts.get(k, 0) + 1
            if "json" in tags:
                _json_keys(s, json_keys)
        elif isinstance(v, bytes) and "json" in tags:
            _json_keys(v.decode("utf-8", "replace"), json_keys)
    frac = {t: round(cnt / classified, 4) for t, cnt in sorted(tagc.items())} if classified else {}
    p = {"name": name, "decl": decl, "pk": pk, "n": n, "nulls": n - len(nn),
         "null_pct": round((n - len(nn)) / n, 4) if n else 0.0, "types": types, "distinct": distinct,
         "distinct_ratio": round(distinct / len(nn), 4) if nn else 0.0, "tags": frac}
    if lens:
        p["len"] = _stats(lens)
        p["words"] = _stats(words)
    if nums:
        p["num"] = {"min": min(nums), "max": max(nums)}
        if len(nums) >= 3:
            srt = sorted(nums)
            p["num"]["median"] = srt[len(srt) // 2]
    if scripts:
        tot = sum(scripts.values())
        p["scripts"] = {k: round(v / tot, 3) for k, v in sorted(scripts.items(), key=lambda kv: -kv[1])}
    if json_keys:
        p["json_keys"] = [k for k, _ in sorted(json_keys.items(), key=lambda kv: (-kv[1], kv[0]))[:20]]
    if distinct <= 8:
        p["values"] = [[_short(v), c] for v, c in sorted(counts.items(), key=lambda kv: (-kv[1], repr(kv[0])[:200]))]
    p["examples"] = [_short(v) for v, _c in sorted(counts.items(), key=lambda kv: (-kv[1], repr(kv[0])[:200]))[:3]]
    # time format decision for the column
    p["ts"] = ts_decision(p, nn)
    return p


def _json_keys(s: str, acc: dict):
    import json
    try:
        o = json.loads(s)
    except ValueError:
        return
    if isinstance(o, list) and o and isinstance(o[0], dict):
        o = o[0]
    if isinstance(o, dict):
        for k in list(o)[:50]:
            acc[str(k)] = acc.get(str(k), 0) + 1


def ts_decision(p: dict, nn: list) -> dict | None:
    """Best time format for the column: the format with the most values in the window (zeros ignored); ties go to
    the format giving the later median time, then to the fixed order of formats."""
    tags = p["tags"]
    nonzero = 1.0 - tags.get("zero", 0.0) - tags.get("empty", 0.0)
    if nonzero <= 0:
        return None
    best = None
    for f in C.NUM_FORMATS + C.TEXT_FORMATS:
        fr = tags.get("ts:" + f, 0.0) / nonzero
        if fr < 0.6:
            continue
        med = None
        if f in C.NUM_FORMATS and p.get("num", {}).get("median") is not None:
            med = C.to_epoch(p["num"]["median"], f)
        key = (round(fr, 2), med or 0.0, -(C.NUM_FORMATS + C.TEXT_FORMATS).index(f))
        if best is None or key > best[0]:
            best = (key, f, fr)
    if best is None:
        return None
    f, fr = best[1], best[2]
    lo = hi = None
    if f in C.NUM_FORMATS and p.get("num"):
        vals = sorted(C.to_epoch(x, f) for x in (float(v) for v in nn if isinstance(v, (int, float)) and v)
                      if C.WIN_MIN <= (C.to_epoch(x, f) or 0) <= C.WIN_MAX)
        if vals:
            lo, hi = vals[0], vals[-1]
    out = {"format": f, "fraction": round(min(1.0, fr), 4)}
    if lo is not None:
        import datetime as _dt
        out["min"] = _dt.datetime.fromtimestamp(lo, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out["max"] = _dt.datetime.fromtimestamp(hi, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if f == "dmy":
        out["pattern"] = C.STRPTIME["dmy"]
    return out


def profile_table(con, table: str, deadline: float | None = None) -> dict:
    cols = columns(con, table)
    cnt = row_count(con, table, deadline)
    prof = {"table": table, "row_count": cnt, "columns": [], "sampled": 0}
    if not cols or cnt < 1:
        return prof
    names, rows, rid = sample_rows(con, table, cols, cnt)
    prof["sampled"] = len(rows)
    prof["rowid"] = rid
    by = {c["name"]: c for c in cols}
    for i, nme in enumerate(names):
        vals = [r[i + 1] for r in rows]
        c = by[nme]
        prof["columns"].append(profile_column(nme, c["decl"], c["pk"], vals))
    prof["_rows"] = rows          # internal: kept for FK / decoding hints, stripped before storing
    prof["_names"] = names
    try:
        prof["fks"] = [{"column": r[3], "ref_table": r[2], "ref_key": r[4]} for r in
                       con.execute(f"PRAGMA foreign_key_list({q(table)})")]
    except sqlite3.Error:
        prof["fks"] = []
    return prof
