"""Custom artifact DEFINITIONS: schema, validation, canonical SHA-256.

A definition is plain JSON (no YAML dependency) so it can be e-mailed / shared between labs and diffed. See
docs/CUSTOM_ARTIFACTS.md for the full reference. Shape::

    {"schema": "case-analyser/custom-artifact@1", "id": "android-calllog", "name": "...", "version": 3,
     "author": "...", "created": "2026-...Z", "modified": "...", "description": "...", "enabled": false,
     "kind": "sqlite" | "regex" | "json" | "csv" | "xml" | "python",
     "match": {"name": ["calllog.db"], "path": [], "mime": [], "content": "", "max_size_mb": 512,
               "tables": [], "columns": {}, "keys": [], "root": "", "headers": []},
     "outputs": [{"name": "calls", "artifact_type": "custom.android.call", "category": "Contacts",
                  "sql" | "pattern" + "mode" + "flags" | "records" | "xpath" | "delimiter" + "header": ...,
                  "fields": [{"name", "source", "type", "preset", "tz", "format", "entity", "label"}],
                  "title": "{number} ({duration}s)", "ts_field": "date",
                  "comms": {"channel": "call", "party": "number", "direction_field": "type",
                            "outgoing": ["2"], "conversation": false}}],
     "code": "...python module source (kind python only)..."}

``sha256`` = SHA-256 of the canonical JSON of the definition's CONTENT (everything except the bookkeeping keys in
NON_CONTENT). It is recorded on every artifact the definition produces and in the audit log, so a parsed record
always names the exact parser logic that produced it.
"""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import re

from ...core.categories import ARTIFACT_TYPES, CATEGORIES
from . import paths, timeconv
from .sqlsafe import SqlError, validate_select

SCHEMA = "case-analyser/custom-artifact@1"
KINDS = ("sqlite", "regex", "json", "csv", "xml", "python")
KIND_LABEL = {"sqlite": "SQLite database", "regex": "Text / regex", "json": "JSON", "csv": "CSV / TSV",
              "xml": "XML", "python": "Python plugin (examiner code)"}
FIELD_TYPES = ("text", "int", "float", "bool", "timestamp", "hex")
NON_CONTENT = {"sha256", "enabled", "plugin_ack", "version", "created", "modified", "author", "example", "scope",
               "source", "code_sha256", "schema"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
COMM_CHANNELS = ("sms", "chat", "call", "email", "other")
DEVICE_OWNER = "(device owner)"
MAX_OUTPUTS = 20
MAX_FIELDS = 100
MAX_CODE = 200_000
PLUGIN_ACK_TEXT = "I understand this plugin runs examiner-supplied Python code on this computer"
# chat.message is allowed only through comms.conversation (so the Conversations view picks the messages up)
RESERVED_TYPES = set(ARTIFACT_TYPES)


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(defn: dict) -> str:
    body = {k: v for k, v in (defn or {}).items() if k not in NON_CONTENT}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_of(defn: dict) -> str:
    return hashlib.sha256(canonical(defn).encode("utf-8")).hexdigest()


def code_sha256(defn: dict) -> str | None:
    c = (defn or {}).get("code")
    return hashlib.sha256(c.encode("utf-8")).hexdigest() if isinstance(c, str) and c else None


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", (s or "").lower()).strip("-._")
    return (s or "definition")[:80]


def _list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[\n,]", v) if x.strip()]
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _err(errs: list, path: str, msg: str):
    errs.append({"path": path, "message": msg})


def validate(defn) -> tuple[dict, list[dict], list[dict]]:
    """(normalised definition, errors, warnings). Never raises for bad input: every problem becomes an error entry
    with a JSON path the editor can point at."""
    errs: list[dict] = []
    warns: list[dict] = []
    if not isinstance(defn, dict):
        return {}, [{"path": "", "message": "Definition must be a JSON object"}], []
    d = copy.deepcopy(defn)
    d["schema"] = SCHEMA
    d["name"] = str(d.get("name") or "").strip()[:200]
    if not d["name"]:
        _err(errs, "name", "Name is required")
    d["id"] = str(d.get("id") or slug(d["name"])).strip()
    if not ID_RE.match(d["id"]):
        _err(errs, "id", "Id: 2-80 characters, lower-case letters, digits, '.', '_' or '-'")
    d["description"] = str(d.get("description") or "")[:4000]
    d["author"] = str(d.get("author") or "")[:200]
    d["enabled"] = bool(d.get("enabled"))
    kind = d.get("kind")
    if kind not in KINDS:
        _err(errs, "kind", f"Kind must be one of {', '.join(KINDS)}")
    m = d.get("match") if isinstance(d.get("match"), dict) else {}
    mm = {"name": _list(m.get("name")), "path": _list(m.get("path")), "mime": _list(m.get("mime"))}
    if m.get("content"):
        mm["content"] = str(m["content"])
        try:
            re.compile(mm["content"], re.I | re.M)
        except re.error as e:
            _err(errs, "match.content", f"Invalid content regex: {e}")
    try:
        mm["max_size_mb"] = max(1, min(4096, int(m.get("max_size_mb") or (2048 if kind == "sqlite" else 256))))
    except (TypeError, ValueError):
        _err(errs, "match.max_size_mb", "max_size_mb must be a number")
        mm["max_size_mb"] = 256
    if kind == "sqlite":
        mm["tables"] = _list(m.get("tables"))
        cols = m.get("columns") or {}
        if not isinstance(cols, dict):
            _err(errs, "match.columns", "columns must be an object {table: [column, ...]}")
            cols = {}
        mm["columns"] = {str(t): _list(c) for t, c in cols.items() if str(t).strip()}
    if kind == "json":
        mm["keys"] = _list(m.get("keys"))
        for i, k in enumerate(mm["keys"]):
            try:
                paths.compile_path(k)
            except paths.PathError as e:
                _err(errs, f"match.keys[{i}]", str(e))
    if kind == "xml" and m.get("root"):
        mm["root"] = str(m["root"]).strip()
    if kind == "csv":
        mm["headers"] = _list(m.get("headers"))
    if not (mm["name"] or mm["path"] or mm["mime"] or mm.get("content") or mm.get("tables")
                                 or mm.get("keys") or mm.get("root") or mm.get("headers")):
        _err(errs, "match", "Give at least one match rule (file name, path, MIME type, content, tables, keys ...)")
    d["match"] = mm

    outs = d.get("outputs")
    if kind == "python":
        code = d.get("code")
        if not isinstance(code, str) or not code.strip():
            _err(errs, "code", "Python plugin code is required")
        elif len(code) > MAX_CODE:
            _err(errs, "code", "Plugin code is too long")
        else:
            try:
                compile(code, f"<plugin {d['id']}>", "exec")
            except SyntaxError as e:
                _err(errs, "code", f"Syntax error line {e.lineno}: {e.msg}")
            if "def parse" not in code:
                _err(errs, "code", "Plugin must define parse(stream, info)")
        if not outs:
            outs = [{"name": "records", "artifact_type": f"custom.{d['id']}", "fields": []}]
    else:
        d.pop("code", None)
    if not isinstance(outs, list) or not outs:
        _err(errs, "outputs", "At least one output (record source + field mapping) is required")
        outs = []
    if len(outs) > MAX_OUTPUTS:
        _err(errs, "outputs", f"At most {MAX_OUTPUTS} outputs")
        outs = outs[:MAX_OUTPUTS]
    norm_outs = []
    seen_names = set()
    for i, o in enumerate(outs):
        norm_outs.append(_validate_output(o if isinstance(o, dict) else {}, i, kind, d, errs, warns, seen_names))
    d["outputs"] = norm_outs
    d["sha256"] = sha256_of(d)
    if kind == "python":
        d["code_sha256"] = code_sha256(d)
    try:
        d["version"] = max(1, int(d.get("version") or 1))
    except (TypeError, ValueError):
        d["version"] = 1
    return d, errs, warns


def _validate_output(o: dict, i: int, kind, d: dict, errs: list, warns: list, seen: set) -> dict:
    p = f"outputs[{i}]"
    out = {"name": str(o.get("name") or f"output{i + 1}").strip()[:64]}
    if out["name"] in seen:
        _err(errs, f"{p}.name", f"Duplicate output name {out['name']!r}")
    seen.add(out["name"])
    at = str(o.get("artifact_type") or f"custom.{d.get('id') or 'artifact'}.{out['name']}").strip().lower()
    out["artifact_type"] = at
    if not TYPE_RE.match(at):
        _err(errs, f"{p}.artifact_type", "Artifact type: lower-case letters, digits, '.', '_' or '-'")
    elif at in RESERVED_TYPES:
        _err(errs, f"{p}.artifact_type", f"{at!r} is a built-in artifact type; choose your own name (e.g. custom.{at})")
    cat = o.get("category") or "Data File"
    if cat not in CATEGORIES:
        _err(errs, f"{p}.category", f"Category must be one of: {', '.join(CATEGORIES)}")
    out["category"] = cat
    try:
        out["max_records"] = max(1, min(1_000_000, int(o.get("max_records") or 200_000)))
    except (TypeError, ValueError):
        out["max_records"] = 200_000
    if kind == "sqlite":
        out["sql"] = str(o.get("sql") or "")
        try:
            validate_select(out["sql"])
        except SqlError as e:
            _err(errs, f"{p}.sql", str(e))
        try:
            out["timeout"] = max(1, min(600, int(o.get("timeout") or 30)))
        except (TypeError, ValueError):
            out["timeout"] = 30
    elif kind == "regex":
        out["pattern"] = str(o.get("pattern") or "")
        out["mode"] = o.get("mode") if o.get("mode") in ("line", "multiline") else "line"
        out["flags"] = "".join(sorted(set(c for c in str(o.get("flags") or "") if c in "imsx")))
        out["encoding"] = str(o.get("encoding") or "auto")
        try:
            rx = re.compile(out["pattern"], _flags(out["flags"]))
            if not out["pattern"]:
                _err(errs, f"{p}.pattern", "Regex pattern is required")
            elif not rx.groupindex:
                _err(errs, f"{p}.pattern", "Use named groups, e.g. (?P<amount>[0-9.]+): each group becomes a field")
        except re.error as e:
            _err(errs, f"{p}.pattern", f"Invalid regex: {e}")
    elif kind == "json":
        out["records"] = str(o.get("records") or "$")
        out["jsonl"] = bool(o.get("jsonl"))
        try:
            paths.compile_path(out["records"])
        except paths.PathError as e:
            _err(errs, f"{p}.records", str(e))
    elif kind == "csv":
        dl = o.get("delimiter")
        out["delimiter"] = "\t" if dl in ("\\t", "tab", "\t") else (str(dl)[:1] if dl else "")
        out["header"] = o.get("header", True) is not False
        out["skip_rows"] = max(0, int(o.get("skip_rows") or 0)) if str(o.get("skip_rows") or "0").isdigit() else 0
        out["encoding"] = str(o.get("encoding") or "auto")
    elif kind == "xml":
        out["xpath"] = str(o.get("xpath") or ".//*")
        if out["xpath"].startswith("/"):
            out["xpath"] = "." + out["xpath"]
        try:
            import xml.etree.ElementPath as EP
            list(EP.xpath_tokenizer(out["xpath"]))
            import xml.etree.ElementTree as ET
            ET.Element("x").findall(out["xpath"])
        except Exception as e:  # noqa: BLE001
            _err(errs, f"{p}.xpath", f"Invalid XPath (ElementTree subset): {e}")
    fields = o.get("fields") if isinstance(o.get("fields"), list) else []
    if len(fields) > MAX_FIELDS:
        _err(errs, f"{p}.fields", f"At most {MAX_FIELDS} fields")
    nf = []
    names = set()
    for j, f in enumerate(fields[:MAX_FIELDS]):
        f = f if isinstance(f, dict) else {}
        fp = f"{p}.fields[{j}]"
        name = str(f.get("name") or f.get("source") or "").strip()
        if not NAME_RE.match(name):
            _err(errs, f"{fp}.name", "Field name: letters, digits and '_' (start with a letter)")
        if name in names:
            _err(errs, f"{fp}.name", f"Duplicate field {name!r}")
        names.add(name)
        typ = f.get("type") or "text"
        if typ not in FIELD_TYPES:
            _err(errs, f"{fp}.type", f"Type must be one of {', '.join(FIELD_TYPES)}")
        nfd = {"name": name, "source": str(f.get("source") if f.get("source") not in (None, "") else name),
               "type": typ}
        if f.get("label"):
            nfd["label"] = str(f["label"])[:120]
        if typ == "timestamp":
            preset = f.get("preset") or "auto"
            if preset not in timeconv.PRESETS:
                _err(errs, f"{fp}.preset", f"Timestamp preset must be one of {', '.join(timeconv.PRESETS)}")
            nfd["preset"] = preset
            if f.get("tz"):
                try:
                    timeconv.parse_tz(f["tz"])
                    nfd["tz"] = str(f["tz"])
                except ValueError as e:
                    _err(errs, f"{fp}.tz", str(e))
            if preset == "format":
                if not f.get("format"):
                    _err(errs, f"{fp}.format", "A strptime format is required for preset 'format'")
                nfd["format"] = str(f.get("format") or "")
        ent = f.get("entity")
        if ent:
            from ...core.categories import ENTITY_TYPES
            if ent is True or ent == "auto":
                nfd["entity"] = "auto"
            elif ent in ENTITY_TYPES:
                nfd["entity"] = ent
            else:
                _err(errs, f"{fp}.entity", "entity must be 'auto' or an entity type (phone, email, upi ...)")
        if kind == "json":
            try:
                paths.compile_path(nfd["source"])
            except paths.PathError as e:
                _err(errs, f"{fp}.source", str(e))
        nf.append(nfd)
    if not nf and kind != "python":
        if kind == "regex" and out.get("pattern"):
            try:
                nf = [{"name": g, "source": g, "type": "text"} for g in re.compile(out["pattern"]).groupindex]
                warns.append({"path": f"{p}.fields", "message": "No fields mapped: every named group is kept as text"})
            except re.error:
                pass
        else:
            warns.append({"path": f"{p}.fields", "message": "No fields mapped: every column / key is kept as text"})
    out["fields"] = nf
    fnames = {f["name"] for f in nf}
    out["title"] = str(o.get("title") or "")[:500]
    for ref in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", out["title"]):
        if nf and ref not in fnames:
            warns.append({"path": f"{p}.title", "message": f"Title uses {{{ref}}} which is not a mapped field"})
    tsf = o.get("ts_field") or ""
    if tsf:
        if nf and tsf not in fnames:
            _err(errs, f"{p}.ts_field", f"ts_field {tsf!r} is not a mapped field")
        elif nf and next(f for f in nf if f["name"] == tsf)["type"] != "timestamp":
            _err(errs, f"{p}.ts_field", f"ts_field {tsf!r} must be a timestamp field")
    out["ts_field"] = tsf
    c = o.get("comms")
    if isinstance(c, dict) and any(c.get(k) for k in ("sender", "recipient", "party")):
        cc = {"channel": c.get("channel") if c.get("channel") in COMM_CHANNELS else "chat"}
        for k in ("sender", "recipient", "party", "direction_field", "chat", "text"):
            if c.get(k):
                cc[k] = str(c[k])
                if nf and cc[k] not in fnames:
                    _err(errs, f"{p}.comms.{k}", f"{cc[k]!r} is not a mapped field")
        cc["outgoing"] = _list(c.get("outgoing"))
        cc["owner"] = str(c.get("owner") or DEVICE_OWNER)[:200]
        cc["conversation"] = bool(c.get("conversation"))
        if "party" in cc and "direction_field" not in cc:
            warns.append({"path": f"{p}.comms", "message": "party without direction_field: every record is treated "
                                                            "as incoming (party -> device owner)"})
        if "party" not in cc and not ("sender" in cc and "recipient" in cc):
            _err(errs, f"{p}.comms", "Map either sender + recipient, or party (+ direction_field)")
        if cc["conversation"] and cc["channel"] not in ("sms", "chat"):
            _err(errs, f"{p}.comms.conversation", "Only sms / chat records can be shown as conversations")
        out["comms"] = cc
    return out


def _flags(s: str) -> int:
    f = 0
    for ch in s or "":
        f |= {"i": re.I, "m": re.M, "s": re.S, "x": re.X}.get(ch, 0)
    return f


def new_template(kind: str) -> dict:
    """A starting definition for the editor's "New" button."""
    base = {"schema": SCHEMA, "id": "", "name": "", "version": 1, "description": "", "enabled": False,
            "kind": kind, "match": {"name": []}, "outputs": []}
    o = {"name": "records", "artifact_type": "custom.app.record", "category": "Data File", "fields": [],
         "title": "", "ts_field": ""}
    if kind == "sqlite":
        base["match"] = {"name": ["*.db", "*.sqlite"], "tables": []}
        o["sql"] = "SELECT rowid AS _rowid, * FROM some_table"
    elif kind == "regex":
        base["match"] = {"name": ["*.log", "*.txt"]}
        o.update(pattern=r"^(?P<time>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\s+(?P<message>.*)$", mode="line")
    elif kind == "json":
        base["match"] = {"name": ["*.json"], "keys": []}
        o["records"] = "items[*]"
    elif kind == "csv":
        base["match"] = {"name": ["*.csv"], "headers": []}
        o.update(delimiter="", header=True)
    elif kind == "xml":
        base["match"] = {"name": ["*.xml"], "root": ""}
        o["xpath"] = ".//record"
    elif kind == "python":
        base["match"] = {"name": ["*.bin"]}
        base["code"] = PLUGIN_TEMPLATE
    base["outputs"] = [o]
    return base


PLUGIN_TEMPLATE = '''"""Custom artifact plugin. RUNS AS EXAMINER-SUPPLIED CODE: review it before enabling.

match(info) -> bool      info = {"name", "vpath", "size", "mime", "category", "head": first 4 KiB as bytes}
parse(stream, info)      stream = read-only binary file object; yield one dict per record.
                         Optional keys: "_ts" (epoch seconds UTC), "_title", "_locator".
"""


def match(info):
    return info["name"].lower().endswith(".bin")


def parse(stream, info):
    data = stream.read(1024 * 1024)
    for n, line in enumerate(data.splitlines(), 1):
        if line.strip():
            yield {"line": n, "text": line.decode("utf-8", "replace"), "_locator": f"line={n}"}
'''
