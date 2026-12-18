"""Decode rows of a table through an App Finder mapping, and turn decoded rows into ordinary artifacts.

The mapping (contract: app finder) names the table, optional joins and the fields::

    {"table": t,
     "joins": [{"column": c, "ref_table": t2, "ref_key": k, "display": [cols], "from": <index of a previous join>?}],
     "fields": {"ts": {"column": c, "format": "unix_ms|unix_s|unix_us|unix_ns|cocoa_s|cocoa_ns|webkit_us|filetime|iso|
                        rfc2822|dmy|ymd_slash|format", "tz": "UTC", "pattern": strptime (format only)},
                "text": c, "sender": c, "recipient": c, "conversation": c,
                "direction": {"column": c, "outgoing": [values], "missed": [values]?},
                "lat": c, "lon": c, "coord_scale": 1 | 1e6 | 1e7, "duration": c, "number": c, "name": c, "email": c,
                "url": c, "title": c, "amount": c, "counterparty": c, "media": c}}

A field naming a column that is the ``column`` of a join (without ``from``) is shown through the join's display
columns (name / number of the referenced row); a join with ``from: i`` continues from join i's referenced row
(conversation -> peer), used when the first join has no display value. Every table / column name in a mapping is
checked against the database schema before any query is built (mappings come from the examiner's browser).
Referenced tables are read once into memory (bounded) so decoding never runs a correlated query per row.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import sqlite3

from ..custom import timeconv
from . import classifiers as C
from .profile import q

KINDS = ("chat", "call", "contact", "location", "web", "transaction", "other")
COLUMN_FIELDS = ("text", "sender", "recipient", "conversation", "lat", "lon", "duration", "number", "name", "email",
                 "url", "title", "amount", "counterparty", "media")
TS_FORMATS = ("unix_s", "unix_ms", "unix_us", "unix_ns", "cocoa_s", "cocoa_ns", "webkit_us", "filetime", "iso",
              "rfc2822", "dmy", "ymd_slash", "format")
MAX_JOIN_ROWS = 500_000
MAX_DECODE = 500_000
DEVICE_OWNER = "(device owner)"
ARTIFACT_TYPE = {"other": "note", "chat": "chat.message", "call": "phone.call", "contact": "contact", "location": "media.gps",
                 "web": "web.visit", "transaction": "finance.transaction"}
CATEGORY = {"note": "Text", "chat.message": "Chat", "phone.call": "Log", "contact": "Contacts", "media.gps": "Picture",
            "web.visit": "Web History", "finance.transaction": "Financial"}


class MappingError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _cols(con, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA table_info({q(table)})")]


def _tables(con) -> dict:
    return {r[0].lower(): r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}


def mapping_hash(mapping: dict) -> str:
    return hashlib.sha256(json.dumps(mapping, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def validate_mapping(con, mapping, kind: str | None = None) -> dict:
    """Normalised copy of ``mapping`` or MappingError listing every problem (unknown table / column, bad format)."""
    errs: list[str] = []
    if not isinstance(mapping, dict):
        raise MappingError(["mapping must be an object"])
    tables = _tables(con)
    t = tables.get(str(mapping.get("table") or "").lower())
    if not t:
        raise MappingError([f"table {mapping.get('table')!r} does not exist in this database"])
    cols = {c.lower(): c for c in _cols(con, t)}

    def col(v, where):
        if v in (None, ""):
            return None
        if not isinstance(v, str) or v.lower() not in cols:
            errs.append(f"{where}: column {v!r} is not a column of {t}")
            return None
        return cols[v.lower()]
    joins = []
    for i, j in enumerate(mapping.get("joins") or []):
        if not isinstance(j, dict):
            errs.append(f"joins[{i}] must be an object")
            continue
        fr = j.get("from")
        if fr is not None:
            if not isinstance(fr, int) or not 0 <= fr < i or fr >= len(joins):
                errs.append(f"joins[{i}].from must be the index of an earlier join")
                continue
            src_t = joins[fr]["ref_table"]
            src_cols = {c.lower(): c for c in _cols(con, src_t)}
            c = src_cols.get(str(j.get("column") or "").lower())
            if not c:
                errs.append(f"joins[{i}]: column {j.get('column')!r} is not a column of {src_t}")
                continue
        else:
            c = col(j.get("column"), f"joins[{i}]")
            if not c:
                continue
        rt = tables.get(str(j.get("ref_table") or "").lower())
        if not rt:
            errs.append(f"joins[{i}]: table {j.get('ref_table')!r} does not exist")
            continue
        rcols = {x.lower(): x for x in _cols(con, rt)}
        rk = str(j.get("ref_key") or "")
        if rk.lower() != "rowid" and rk.lower() not in rcols:
            errs.append(f"joins[{i}]: key {rk!r} is not a column of {rt}")
            continue
        disp = []
        for d in j.get("display") or []:
            if isinstance(d, str) and d.lower() in rcols:
                disp.append(rcols[d.lower()])
            else:
                errs.append(f"joins[{i}]: display column {d!r} is not a column of {rt}")
        o = {"column": c, "ref_table": rt, "ref_key": "rowid" if rk.lower() == "rowid" else rcols[rk.lower()],
             "display": disp[:4]}
        if fr is not None:
            o["from"] = fr
        joins.append(o)
    f_in = mapping.get("fields") or {}
    if not isinstance(f_in, dict):
        raise MappingError(["fields must be an object"])
    fields: dict = {}
    ts = f_in.get("ts")
    if isinstance(ts, str):
        ts = {"column": ts, "format": "unix_s"}
    if isinstance(ts, dict) and ts.get("column"):
        c = col(ts.get("column"), "fields.ts")
        fmt = ts.get("format") or "unix_s"
        if fmt not in TS_FORMATS:
            errs.append(f"fields.ts.format must be one of {', '.join(TS_FORMATS)}")
        tz = ts.get("tz") or "UTC"
        try:
            timeconv.parse_tz(tz)
        except ValueError as e:
            errs.append(f"fields.ts.tz: {e}")
        if c:
            fields["ts"] = {"column": c, "format": fmt, "tz": tz}
            if fmt in ("format", "dmy") and ts.get("pattern"):
                fields["ts"]["pattern"] = str(ts["pattern"])[:80]
            elif fmt == "format":
                errs.append("fields.ts.pattern (strptime) is required for format 'format'")
    for k in COLUMN_FIELDS:
        if f_in.get(k) not in (None, ""):
            c = col(f_in.get(k), f"fields.{k}")
            if c:
                fields[k] = c
    d = f_in.get("direction")
    if isinstance(d, dict) and d.get("column"):
        c = col(d.get("column"), "fields.direction")
        if c:
            out = d.get("outgoing") if isinstance(d.get("outgoing"), list) else [d.get("outgoing")]
            fields["direction"] = {"column": c, "outgoing": [v for v in out if isinstance(v, (str, int, float))
                                                             or v is None][:20]}
            if isinstance(d.get("missed"), list):
                fields["direction"]["missed"] = [v for v in d["missed"] if isinstance(v, (str, int, float))][:20]
    if f_in.get("coord_scale") not in (None, "", 1, 1.0):
        try:
            sc = float(f_in["coord_scale"])
            if sc not in (1e5, 1e6, 1e7):
                raise ValueError
            fields["coord_scale"] = sc
        except (TypeError, ValueError):
            errs.append("fields.coord_scale must be 1, 1e5, 1e6 or 1e7")
    need = {"other": ("text",), "chat": ("text",), "call": (), "contact": (), "location": ("lat", "lon"), "web": ("url",),
            "transaction": ("amount",)}.get(kind or "", ())
    for k in need:
        if k not in fields:
            errs.append(f"a {kind} mapping needs fields.{k}")
    if kind == "call" and not ({"number", "name"} & set(fields)):
        errs.append("a call mapping needs fields.number or fields.name")
    if kind == "contact" and not ({"number", "name", "email"} & set(fields)):
        errs.append("a contact mapping needs fields.name, number or email")
    if errs:
        raise MappingError(errs)
    return {"table": t, "joins": joins, "fields": fields}


# ------------------------------------------------------------------ values
def norm_key(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    return str(v)


def jsonable(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return {"hex": b[:256].hex(), "length": len(b)}
    return v


def text_of(v) -> str | None:
    """Readable text of a cell; JSON objects (text or blob) are lightly decoded to their message-like value."""
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            v = b.decode("utf-8")
        except UnicodeDecodeError:
            return f"[binary {len(b)} bytes]"
    s = str(v)
    st = s.strip()
    if st[:1] in "{[" and len(st) < 200_000:
        try:
            o = json.loads(st)
        except ValueError:
            return s
        if isinstance(o, dict):
            for k in ("text", "body", "message", "msg", "content", "caption", "title", "value"):
                if isinstance(o.get(k), str) and o[k].strip():
                    return o[k]
    return s


def convert_ts(raw, ts: dict | None):
    """(epoch | None, basis) - numeric formats via analyser.extract.custom.timeconv (same code as custom artifacts)."""
    if raw is None or ts is None or raw == "" or raw == 0:
        return None, ""
    fmt = ts.get("format") or "unix_s"
    if fmt in ("rfc2822", "dmy", "ymd_slash", "format"):
        pat = ts.get("pattern") or C.STRPTIME.get(fmt)
        r, basis = timeconv.convert(raw, "format", ts.get("tz"), pat)
        if r is None and fmt == "dmy":
            r, basis = timeconv.convert(raw, "format", ts.get("tz"), C.STRPTIME["dmy_hm"])
        return r, basis
    if fmt in C.NUM_FORMATS and isinstance(raw, str):
        raw = raw.strip()
    return timeconv.convert(raw, fmt, ts.get("tz"))


def iso(ts):
    if ts is None:
        return None
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def party(s) -> str:
    from ..parsers.chats import normalise_party
    s = "" if s is None else str(s)
    p = normalise_party(s)
    if "@" in p and " " not in p:
        p = p.lower()
        if p.endswith("@s.whatsapp.net") and p.split("@")[0].isdigit():
            p = "+" + p.split("@")[0]
    return p


# ------------------------------------------------------------------ joins
class Resolver:
    """In-memory key -> display tuple maps of the referenced tables (each read once, bounded)."""

    def __init__(self, con, mapping: dict):
        self.joins = mapping.get("joins") or []
        self.maps: list[dict] = []
        self.next_key: list[dict] = []
        for i, j in enumerate(self.joins):
            kexpr = "rowid" if j["ref_key"] == "rowid" else q(j["ref_key"])
            disp = j.get("display") or []
            chained = [j2 for j2 in self.joins if j2.get("from") == i]
            extra = [c2["column"] for c2 in chained]
            sel = ", ".join([kexpr] + [q(d) for d in disp] + [q(e) for e in extra])
            m, nk = {}, {}
            try:
                for r in con.execute(f"SELECT {sel} FROM {q(j['ref_table'])} LIMIT {MAX_JOIN_ROWS}"):
                    k = norm_key(r[0])
                    if k is None or k in m:
                        continue
                    m[k] = tuple(r[1:1 + len(disp)])
                    nk[k] = dict(zip(extra, r[1 + len(disp):]))
            except sqlite3.Error:
                pass
            self.maps.append(m)
            self.next_key.append(nk)

    def by_column(self, column: str) -> int | None:
        for i, j in enumerate(self.joins):
            if j.get("from") is None and j["column"] == column:
                return i
        return None

    def resolve(self, i: int, value, depth: int = 0) -> dict | None:
        """{"name", "id", "raw"} of the referenced row for join i (following chained joins when empty)."""
        if value is None or depth > 3:
            return None
        k = norm_key(value)
        row = self.maps[i].get(k)
        if row is None:
            return None
        j = self.joins[i]
        name = ident = None
        for col, v in zip(j.get("display") or [], row):
            if v in (None, ""):
                continue
            tags = C.tags_of(v)
            if not ident and tags & {"phone", "email", "jid", "upi", "handle"}:
                ident = v if not isinstance(v, bytes) else None
            elif not name:
                name = text_of(v)
        if name is None and ident is None:
            for i2, j2 in enumerate(self.joins):
                if j2.get("from") == i:
                    r2 = self.resolve(i2, self.next_key[i].get(k, {}).get(j2["column"]), depth + 1)
                    if r2:
                        return r2
        if name is None and ident is None:
            return None
        return {"name": None if name is None else str(name), "id": None if ident is None else str(ident)}


def _field(rec_get, res: Resolver, column: str | None):
    """(display text, identifier, name, raw) of a mapped people / conversation field."""
    if not column:
        return None, None, None, None
    raw = rec_get(column)
    i = res.by_column(column)
    if i is not None:
        r = res.resolve(i, raw)
        if r:
            ident = party(r["id"]) if r["id"] else None
            if ident is None and isinstance(raw, str) and C.tags_of(raw) & {"phone", "email", "jid", "upi"}:
                ident = party(raw)       # the join key itself identifies the person (contacts.jid)
            name = r["name"]
            return (name or ident), (ident or name), name, raw
    if raw in (None, ""):
        return None, None, None, raw
    v = text_of(raw)
    p = party(v)
    nm = None if (C.tags_of(v) & {"phone", "email", "jid", "upi"}) else v
    return v, p or v, nm, raw


def _match(v, vals: list) -> bool:
    for x in vals or []:
        if x is None and v is None:
            return True
        if x is None or v is None:
            continue
        if norm_key(v).strip().lower() == norm_key(x).strip().lower():
            return True
    return False


def _num(v):
    if v is None or isinstance(v, (bytes, bytearray)):
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip().replace(",", "")
    for p in ("₹", "Rs.", "Rs", "INR", "rs.", "rs", "inr", "$", "USD"):
        s = s.replace(p, "")
    try:
        return float(s.strip())
    except ValueError:
        return None


def decode_record(kind: str, mapping: dict, get, res: Resolver, rowid=None, recovered: str | None = None) -> dict:
    """One normalised record from a row accessor ``get(column) -> raw value``."""
    f = mapping["fields"]
    rec: dict = {"rowid": rowid}
    if recovered:
        rec["recovered"] = recovered
    raw: dict = {}
    if f.get("ts"):
        r = get(f["ts"]["column"])
        raw[f["ts"]["column"]] = jsonable(r)
        ts, basis = convert_ts(r, f["ts"])
        rec["ts"], rec["ts_iso"], rec["ts_basis"] = ts, iso(ts), basis or None
        rec["ts_raw"] = None if r is None else str(r)
    else:
        rec["ts"] = rec["ts_iso"] = None
    for k in COLUMN_FIELDS:
        if f.get(k):
            raw[f[k]] = jsonable(get(f[k]))
    d = f.get("direction")
    direction = None
    if d:
        dv = get(d["column"])
        raw[d["column"]] = jsonable(dv)
        if _match(dv, d.get("missed")):
            direction = "missed"
        elif _match(dv, d.get("outgoing")):
            direction = "out"
        else:
            direction = "in"
    rec["direction"] = direction
    if kind == "chat":
        rec["text"] = text_of(get(f["text"])) if f.get("text") else None
        s_disp, s_id, s_name, _ = _field(get, res, f.get("sender"))
        r_disp, r_id, _rn, _ = _field(get, res, f.get("recipient"))
        c_disp, c_id, _cn, c_raw = _field(get, res, f.get("conversation"))
        rec["sender"], rec["sender_name"], rec["recipient"] = s_id, s_name, r_id
        conv = c_disp or (str(c_raw) if c_raw not in (None, "") else None)
        if direction == "out":
            rec["sender"] = DEVICE_OWNER if not s_id or (d and d["column"] == f.get("sender")) else s_id
            if d and d["column"] == f.get("sender"):
                rec["sender_name"] = None
            rec["recipient"] = r_id or (c_id if c_disp else None) or conv
            rec["conversation"] = conv or r_disp or rec["recipient"]
        else:
            rec["sender"] = s_id or (c_id if c_disp else None) or conv
            rec["recipient"] = r_id or DEVICE_OWNER
            rec["conversation"] = conv or s_disp or rec["sender"]
        if f.get("media"):
            m = get(f["media"])
            rec["media"] = None if m in (None, "") else text_of(m)
    elif kind == "call":
        n_disp, n_id, n_name, _ = _field(get, res, f.get("number"))
        rec["number"] = n_id
        rec["name"] = text_of(get(f["name"])) if f.get("name") else n_name
        dur = _num(get(f["duration"])) if f.get("duration") else None
        rec["duration_s"] = dur
    elif kind == "contact":
        rec["name"] = text_of(get(f["name"])) if f.get("name") else None
        n_disp, n_id, _nn, _ = _field(get, res, f.get("number"))
        rec["number"] = n_id
        rec["email"] = (text_of(get(f["email"])) or "").lower() or None if f.get("email") else None
    elif kind == "location":
        sc = float(f.get("coord_scale") or 1.0)
        la, lo = _num(get(f["lat"])), _num(get(f["lon"]))
        rec["lat"] = None if la is None else round(la / sc, 7)
        rec["lon"] = None if lo is None else round(lo / sc, 7)
        if rec["lat"] is not None and not (-90 <= rec["lat"] <= 90 and -180 <= rec["lon"] <= 180):
            rec["error"] = "coordinates out of range"
    elif kind == "web":
        rec["url"] = text_of(get(f["url"]))
        rec["title"] = text_of(get(f["title"])) if f.get("title") else None
    elif kind == "transaction":
        rec["amount"] = _num(get(f["amount"]))
        rec["amount_raw"] = None if get(f["amount"]) is None else str(get(f["amount"]))
        cp_disp, cp_id, cp_name, _ = _field(get, res, f.get("counterparty"))
        rec["counterparty"] = cp_disp
        rec["counterparty_id"] = cp_id if cp_id != cp_disp else None
        rec["text"] = text_of(get(f["text"])) if f.get("text") else None
        if direction:
            rec["direction"] = {"out": "debit", "in": "credit", "missed": "failed"}[direction]
    else:
        for k in COLUMN_FIELDS:
            if f.get(k):
                rec[k] = text_of(get(f[k]))
    rec["raw"] = raw
    return rec


def _main_cols(mapping: dict) -> list[str]:
    f = mapping["fields"]
    out = []
    for k, v in f.items():
        c = v.get("column") if isinstance(v, dict) else (v if k in COLUMN_FIELDS else None)
        if c and c not in out:
            out.append(c)
    for j in mapping.get("joins") or []:
        if j.get("from") is None and j["column"] not in out:
            out.append(j["column"])
    return out


def iter_rows(con, mapping: dict, kind: str, limit: int | None = None, offset: int = 0, deadline: float | None = None):
    """Yield decoded records in rowid order (validated mapping)."""
    t = mapping["table"]
    cols = _main_cols(mapping)
    try:
        con.execute(f"SELECT rowid FROM {q(t)} LIMIT 1").fetchall()
        rid = True
    except sqlite3.Error:
        rid = False
    sel = ", ".join([("rowid" if rid else "NULL")] + [q(c) for c in cols])
    sql = f"SELECT {sel} FROM {q(t)}" + (" ORDER BY rowid" if rid else "")
    lim = MAX_DECODE if limit is None else min(int(limit), MAX_DECODE)
    sql += f" LIMIT {int(lim)} OFFSET {max(0, int(offset))}"
    res = Resolver(con, mapping)
    idx = {c: i + 1 for i, c in enumerate(cols)}
    n = offset
    for r in con.execute(sql):
        n += 1
        if deadline is not None and n % 1000 == 0:
            import time
            if time.monotonic() > deadline:
                return
        yield decode_record(kind, mapping, lambda c, r=r: r[idx[c]] if c in idx else None, res,
                            rowid=r[0] if rid else f"row{n}")


def decode_rows(con, mapping: dict, kind: str, limit: int = 50, offset: int = 0) -> list[dict]:
    m = validate_mapping(con, mapping, kind)
    return list(iter_rows(con, m, kind, limit, offset))


def decode_recovered(con, mapping: dict, kind: str, recovered: list[dict]) -> list[dict]:
    """Recovered records (db.recovered_record artifacts: {"id", "data": {table, rowid, values, recovered}}) of the
    mapped table, decoded with the same mapping and marked ``recovered``."""
    res = Resolver(con, mapping)
    out = []
    for a in recovered:
        d = a.get("data") or {}
        vals = d.get("values") or {}
        if not isinstance(vals, dict) or str(d.get("table") or "").lower() != mapping["table"].lower():
            continue
        low = {str(k).lower(): v for k, v in vals.items()}
        rec = decode_record(kind, mapping, lambda c: low.get(c.lower()), res, rowid=d.get("rowid"),
                            recovered=d.get("recovered") or "recovered")
        rec["recovered_artifact_id"] = a.get("id")
        rec["complete"] = bool(d.get("complete", True))
        out.append(rec)
    return out


# ------------------------------------------------------------------ artifacts
def to_artifact(kind: str, rec: dict, cand_id: int, app: str, mhash: str, table: str) -> tuple[dict, list, list]:
    """(artifact, comms rows, entity tuples) for one decoded record."""
    typ = ARTIFACT_TYPE[kind]
    loc_tail = f"recovered-{rec['recovered_artifact_id']}" if rec.get("recovered") else str(rec.get("rowid"))
    data: dict = {"app": app, "heuristic": True, "candidate_id": cand_id, "mapping_hash": mhash, "source_table": table,
                  "db_rowid": rec.get("rowid"),
                  "note": "Decoded by App Finder (heuristic mapping accepted by the examiner) - verify against the "
                          "source database"}
    if rec.get("recovered"):
        data["recovered"] = rec["recovered"]
        data["recovered_artifact_id"] = rec.get("recovered_artifact_id")
    if rec.get("ts_raw") is not None:
        data["ts_raw"] = rec["ts_raw"]
        data["ts_basis"] = rec.get("ts_basis")
        data["time_basis"] = "utc" if (rec.get("ts_basis") or "").split(":")[0] in C.NUM_FORMATS or \
            "offset in value" in (rec.get("ts_basis") or "") else "local_assumed"
    data["_raw"] = rec.get("raw") or {}
    comms: list = []
    ents: list = []
    ts = rec.get("ts")
    pre = "[recovered] " if rec.get("recovered") else ""

    def ent_of(v):
        if not v:
            return
        s = str(v)
        if s.startswith("+") and s[1:].isdigit():
            ents.append(("phone", s, s))
        elif "@" in s and " " not in s and "." in s.split("@")[-1] and not s.endswith("whatsapp.net"):
            ents.append(("email", s.lower(), s))
    if kind == "chat":
        data.update(chat=rec.get("conversation") or rec.get("sender") or table, sender=rec.get("sender") or "",
                    recipient=rec.get("recipient"), text=rec.get("text") or "", direction=rec.get("direction"))
        if rec.get("sender_name"):
            data["sender_name"] = rec["sender_name"]
        if rec.get("media"):
            data["attachment"] = rec["media"]
        who = rec.get("sender_name") or rec.get("sender") or "?"
        title = f"{pre}{who}: {(rec.get('text') or rec.get('media') or '')[:120]}"
        if rec.get("sender") and rec.get("recipient"):
            comms.append({"channel": "chat", "sender": rec["sender"], "recipient": rec["recipient"], "ts": ts})
        ent_of(rec.get("sender"))
        ent_of(rec.get("recipient"))
    elif kind == "call":
        data.update(number=rec.get("number"), name=rec.get("name"), direction=rec.get("direction"),
                    duration_s=rec.get("duration_s"))
        lab = rec.get("name") or rec.get("number") or "(unknown)"
        if rec.get("name") and rec.get("number"):
            lab = f"{rec['name']} ({rec['number']})"
        arrow = {"out": "Outgoing call to", "in": "Incoming call from", "missed": "Missed call from"}.get(
            rec.get("direction") or "", "Call with")
        title = f"{pre}{arrow} {lab}" + (f" ({int(rec['duration_s'])} s)" if rec.get("duration_s") else "")
        other = rec.get("number") or rec.get("name")
        if other:
            s, r = (DEVICE_OWNER, other) if rec.get("direction") == "out" else (other, DEVICE_OWNER)
            comms.append({"channel": "call", "sender": s, "recipient": r, "ts": ts})
        ent_of(rec.get("number"))
    elif kind == "contact":
        data.update(name=rec.get("name"), number=rec.get("number"), email=rec.get("email"))
        if rec.get("number"):
            data["phones"] = [rec["number"]]
        if rec.get("email"):
            data["emails"] = [rec["email"]]
        title = f"{pre}{rec.get('name') or rec.get('number') or rec.get('email') or '(contact)'}" + \
            (f" ({rec['number']})" if rec.get("name") and rec.get("number") else "")
        ent_of(rec.get("number"))
        ent_of(rec.get("email"))
    elif kind == "location":
        data.update(lat=rec.get("lat"), lon=rec.get("lon"), source="app_finder")
        title = f"{pre}Location {rec.get('lat')}, {rec.get('lon')}"
    elif kind == "web":
        data.update(url=rec.get("url"), title=rec.get("title"))
        title = f"{pre}{rec.get('title') or rec.get('url') or ''}"
    elif kind == "other":
        data.update(text=rec.get("text") or "", title=rec.get("title"))
        title = f"{pre}{rec.get('title') or (rec.get('text') or '')[:120]}"
    else:   # transaction
        data.update(amount=rec.get("amount"), amount_raw=rec.get("amount_raw"), counterparty=rec.get("counterparty"),
                    counterparty_id=rec.get("counterparty_id"), direction=rec.get("direction"), note=rec.get("text"))
        amt = rec.get("amount")
        amt_s = rec.get("amount_raw") if amt is None else (f"{amt:,.2f}" if isinstance(amt, float) and amt != int(amt)
                                                           else f"{int(amt):,}")
        title = f"{pre}{app or 'App'} {rec.get('direction') or 'transaction'} {amt_s}" + \
            (f" - {rec['counterparty']}" if rec.get("counterparty") else "")
        ent_of(rec.get("counterparty_id"))
    data = {k: v for k, v in data.items() if v not in (None, "", [], {}) or k in ("text", "sender")}
    loc = f"appfinder:{cand_id}:{loc_tail}"
    return ({"type": typ, "category": CATEGORY[typ], "ts": ts, "title": title[:300], "data": data, "locator": loc},
            comms, ents)
