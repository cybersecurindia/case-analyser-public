"""Turn an accepted App Finder mapping into a custom artifact definition (analyser/extract/custom, kind sqlite).

The definition reproduces the mapping with one read-only SELECT (LEFT JOINs for the display columns, CASE for the
direction rule), typed fields (timestamp preset = the mapping's time format) and, for chats / calls, the comms
block - so the same app database is decoded automatically in later ingests by the custom artifacts engine (same
provenance rules: definition id, version and SHA-256 on every record).

Differences from an accepted candidate, by design of the custom artifacts format: chats become ``chat.message``
(conversation), every other kind becomes the definition's own type ``custom.appfinder.<kind>`` (built-in types are
reserved for built-in parsers). The App Finder heuristic flag is kept in the definition description.
"""
from __future__ import annotations

import os

from ..custom import defs as D
from .profile import q

CATEGORY = {"chat": "Chat", "call": "Log", "contact": "Contacts", "location": "Data File", "web": "Web History",
            "transaction": "Financial", "other": "Data File"}
PRESET = {"unix_s": "unix_s", "unix_ms": "unix_ms", "unix_us": "unix_us", "unix_ns": "unix_ns", "cocoa_s": "cocoa_s",
          "cocoa_ns": "cocoa_ns", "webkit_us": "webkit_us", "filetime": "filetime", "iso": "iso"}


def _lit(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _in(expr: str, vals: list) -> str:
    parts = []
    nn = [v for v in vals if v is not None]
    if any(v is None for v in vals):
        parts.append(f"{expr} IS NULL")
    if nn:
        parts.append(f"{expr} IN ({', '.join(_lit(v) for v in nn)})")
    return " OR ".join(parts) or "0"


def build_sql(mapping: dict, kind: str) -> tuple[str, list[dict], dict]:
    """(SELECT, fields, comms) for a VALIDATED mapping."""
    from . import classifiers as C
    f = mapping["fields"]
    joins = mapping.get("joins") or []
    sel = ["t.rowid AS _rowid"]
    fields: list[dict] = []
    frm = [f"FROM {q(mapping['table'])} AS t"]
    for i, j in enumerate(joins):
        src = f"j{j['from']}" if j.get("from") is not None else "t"
        key = "rowid" if j["ref_key"] == "rowid" else q(j["ref_key"])
        frm.append(f"LEFT JOIN {q(j['ref_table'])} AS j{i} ON j{i}.{key} = {src}.{q(j['column'])}")

    def people(col: str, ident_first: bool = True) -> str:
        exprs = []
        for i, j in enumerate(joins):
            if j.get("from") is None and j["column"] == col:
                disp = [f"NULLIF(j{i}.{q(d)}, '')" for d in j.get("display") or []]
                if ident_first:
                    disp = disp[::-1]
                exprs += disp
                for i2, j2 in enumerate(joins):
                    if j2.get("from") == i:
                        d2 = [f"NULLIF(j{i2}.{q(d)}, '')" for d in j2.get("display") or []]
                        exprs += d2[::-1] if ident_first else d2
        exprs.append(f"t.{q(col)}")
        return exprs[0] if len(exprs) == 1 else f"COALESCE({', '.join(exprs)})"

    def add(name: str, expr: str, typ: str = "text", **kw):
        sel.append(f"{expr} AS {name}")
        fields.append({"name": name, "source": name, "type": typ, **kw})
    ts = f.get("ts")
    if ts:
        fmt = ts["format"]
        if fmt in PRESET:
            add("ts", f"t.{q(ts['column'])}", "timestamp", preset=PRESET[fmt], tz=ts.get("tz") or "UTC")
        else:
            add("ts", f"t.{q(ts['column'])}", "timestamp", preset="format", tz=ts.get("tz") or "UTC",
                format=ts.get("pattern") or C.STRPTIME.get(fmt) or "%Y-%m-%d %H:%M:%S")
    d = f.get("direction")
    if d:
        col = f"t.{q(d['column'])}"
        case = "CASE"
        if d.get("missed"):
            case += f" WHEN {_in(col, d['missed'])} THEN 'missed'"
        case += f" WHEN {_in(col, d.get('outgoing') or [])} THEN 'out' ELSE 'in' END"
        add("direction", case)
    comms = None
    if kind == "chat":
        add("text", f"t.{q(f['text'])}")
        party_cols = [c for c in (f.get("sender"), f.get("conversation"), f.get("recipient")) if c]
        if party_cols:
            if d and f.get("sender") and d["column"] == f["sender"]:
                # outgoing rows have the owner as sender: the party is the conversation / recipient
                other = [c for c in (f.get("conversation"), f.get("recipient")) if c]
                p_in = people(f["sender"])
                p_out = people(other[0]) if other else "NULL"
                cond = _in(f"t.{q(d['column'])}", d.get("outgoing") or [])
                add("party", f"CASE WHEN {cond} THEN {p_out} ELSE {p_in} END", entity="auto")
            else:
                add("party", people(party_cols[0]), entity="auto")
        if f.get("conversation"):
            add("chat", people(f["conversation"], ident_first=False))
        if f.get("media"):
            add("media", f"t.{q(f['media'])}")
        if party_cols:
            comms = {"channel": "chat", "party": "party", "text": "text", "conversation": True,
                     **({"direction_field": "direction", "outgoing": ["out"]} if d else {}),
                     **({"chat": "chat"} if f.get("conversation") else {})}
    elif kind == "call":
        if f.get("number"):
            add("number", people(f["number"]), entity="phone")
        if f.get("name"):
            add("name", f"t.{q(f['name'])}")
        if f.get("duration"):
            add("duration", f"t.{q(f['duration'])}", "float")
        if f.get("number"):
            comms = {"channel": "call", "party": "number", **({"direction_field": "direction", "outgoing": ["out"]}
                                                              if d else {})}
    elif kind == "contact":
        if f.get("name"):
            add("name", f"t.{q(f['name'])}")
        if f.get("number"):
            add("number", people(f["number"]), entity="phone")
        if f.get("email"):
            add("email", f"t.{q(f['email'])}", entity="email")
    elif kind == "location":
        sc = float(f.get("coord_scale") or 1.0)
        div = "" if sc == 1.0 else f" / {sc!r}"
        add("lat", f"t.{q(f['lat'])}{div}", "float")
        add("lon", f"t.{q(f['lon'])}{div}", "float")
    elif kind == "web":
        add("url", f"t.{q(f['url'])}", entity="auto")
        if f.get("title"):
            add("title", f"t.{q(f['title'])}")
    elif kind == "transaction":
        add("amount", f"t.{q(f['amount'])}")
        if f.get("counterparty"):
            add("counterparty", people(f["counterparty"], ident_first=False), entity="auto")
        if f.get("text"):
            add("note", f"t.{q(f['text'])}")
    sql = "SELECT " + ", ".join(sel) + " " + " ".join(frm) + " ORDER BY t.rowid"
    return sql, fields, comms


TITLES = {"chat": "{party}: {text}", "call": "Call {direction} {number} ({duration} s)", "contact": "{name} {number}",
          "location": "Location {lat}, {lon}", "web": "{title} {url}", "transaction": "{direction} {amount} {counterparty}"}


def to_definition(mapping: dict, kind: str, *, app_name: str, item_name: str, candidate_id: int,
                  engine_version: str, mapping_hash: str) -> dict:
    """A custom artifact definition (not yet validated / stamped; the caller saves it through the custom artifacts
    store so it gets a version and SHA-256)."""
    sql, fields, comms = build_sql(mapping, kind)
    names = {x["name"] for x in fields}
    title = " ".join(p for p in TITLES.get(kind, "").split() if not p.startswith("{") or p.strip("{}():s,")
                     in names or p in ("(", ")")).strip()
    base = os.path.splitext(item_name or "db")[0]
    tables = [mapping["table"]] + sorted({j["ref_table"] for j in mapping.get("joins") or []})
    cols = sorted({c for c in _mapped_cols(mapping)})
    out = {"name": "records" if kind == "other" else kind, "artifact_type": f"custom.appfinder.{kind}",
           "category": CATEGORY.get(kind, "Data File"), "sql": sql, "fields": fields,
           "title": title, "ts_field": "ts" if "ts" in names else ""}
    if comms:
        out["comms"] = comms
    defn = {"schema": D.SCHEMA, "id": D.slug(f"appfinder-{app_name or base}-{mapping['table']}")[:80],
            "name": f"{app_name or base}: {mapping['table']} ({kind})"[:200],
            "description": (f"Created from App Finder candidate #{candidate_id} ({engine_version}, mapping "
                            f"{mapping_hash[:16]}). HEURISTIC mapping accepted by the examiner: verify decoded records "
                            f"against the source database."),
            "kind": "sqlite", "enabled": True,
            "match": {"name": [item_name] if item_name else ["*.db"], "tables": tables,
                      "columns": {mapping["table"]: cols}},
            "outputs": [out]}
    return defn


def _mapped_cols(mapping: dict) -> list[str]:
    out = []
    for k, v in mapping["fields"].items():
        if isinstance(v, dict) and v.get("column"):
            out.append(v["column"])
        elif isinstance(v, str):
            out.append(v)
    return out
